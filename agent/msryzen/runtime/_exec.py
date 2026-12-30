"""Internal L2 execution primitives: shell-free argv spawning, staging, outputs, and batch summaries."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil

from ..models import ToolError, WorkerItemSpec
from ..protocol import CompiledCommand, ParamSpec, ProtocolError, StageOp, Tool, to_virtual
from ..utils import (
    clean_shell_env,
    is_pid_alive,
    kill_process_tree,
    link_or_copy,
    now_iso,
    process_start_token,
    python_subprocess_argv,
    read_json,
    read_log_tail_bounded,
    write_json_atomic,
)

RUNS_DIR = "runs"
FG_WAIT_FILENAME = ".fg_wait"
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "partial_error", "error", "cancelled"})
_CREATE_NO_WINDOW = 0x08000000
_COMMAND_SCRIPT_TIMEOUT_S = 60.0
_REAP_WAIT_S = 5.0


class RuntimeExecutionError(ProtocolError):
    """Structured runtime error carrying optional partially persisted run record."""

    def __init__(self, code: str, message: str, next_step: str, *, record: dict[str, Any] | None = None) -> None:
        super().__init__(code, message, next_step)
        self.record: dict[str, Any] = dict(record) if record is not None else {}

    def to_tool_error(self) -> ToolError:
        """Convert to L0 ToolError contract."""
        return ToolError(error_code=self.code, message=self.message, next_step=self.next_step)


@dataclass(frozen=True)
class ProcessOutcome:
    """Result of spawning and waiting for a single subprocess argv execution."""

    exit_code: int | None
    timed_out: bool
    cancelled: bool
    duration_s: float
    pid: int | None = None
    start_token: str | None = None


@dataclass(frozen=True)
class SpawnOptions:
    """Shell-free subprocess execution options shared by foreground and background runners."""

    argv: list[str]
    cwd: Path
    env: dict[str, str]
    log_path: Path
    stdout_path: Path | None = None
    timeout_s: float = 3600.0
    cancel_files: tuple[Path, ...] = ()
    poll_interval_s: float = 0.05


def _is_cancelled(cancel_event: threading.Event | None, cancel_files: Sequence[Path]) -> bool:
    return (cancel_event is not None and cancel_event.is_set()) or any(m.exists() for m in cancel_files)


def _reap_process(proc: subprocess.Popen[bytes]) -> int | None:
    try:
        return proc.wait(timeout=_REAP_WAIT_S)
    except subprocess.TimeoutExpired:
        return proc.poll()


def _open_process_streams(options: SpawnOptions) -> tuple[Any, Any]:
    options.log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fh = options.log_path.open("wb")
    if options.stdout_path is None:
        return log_fh, None
    try:
        options.stdout_path.parent.mkdir(parents=True, exist_ok=True)
        out_fh = options.stdout_path.open("wb")
    except BaseException:
        log_fh.close()
        raise
    return log_fh, out_fh


def _close_process_streams(log_fh: Any, out_fh: Any) -> None:
    if out_fh is not None and out_fh is not log_fh:
        out_fh.close()
    if log_fh is not None:
        log_fh.close()


def _popen_kwargs(options: SpawnOptions, log_fh: Any, out_fh: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "cwd": str(options.cwd),
        "env": options.env,
        "stdin": subprocess.DEVNULL,
        "stdout": out_fh if out_fh is not None else log_fh,
        "stderr": log_fh if out_fh is not None else subprocess.STDOUT,
        "shell": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | _CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    return kwargs


def _poll_until_done(
    proc: subprocess.Popen[bytes],
    options: SpawnOptions,
    cancel_event: threading.Event | None,
    started: float,
    start_token: str | None,
) -> ProcessOutcome:
    deadline = started + max(0.0, options.timeout_s)
    interval = max(0.01, options.poll_interval_s)
    while True:
        code = proc.poll()
        cancelled_now = _is_cancelled(cancel_event, options.cancel_files)
        elapsed = time.monotonic() - started
        if code is not None:
            # Classify a non-zero exit raced with cancellation as cancelled rather than failed.
            return ProcessOutcome(code, False, (cancelled_now and code != 0), elapsed, proc.pid, start_token)
        if cancelled_now:
            kill_process_tree(proc.pid)
            return ProcessOutcome(_reap_process(proc), False, True, elapsed, proc.pid, start_token)
        if time.monotonic() >= deadline:
            kill_process_tree(proc.pid)
            _reap_process(proc)
            return ProcessOutcome(124, True, False, elapsed, proc.pid, start_token)
        time.sleep(interval)


def spawn_and_wait_argv(
    options: SpawnOptions,
    *,
    cancel_event: threading.Event | None = None,
    on_spawn: Callable[[int, str | None], None] | None = None,
) -> ProcessOutcome:
    """Spawn argv directly with shell=False, report PID immediately, and enforce cancel/timeout."""
    if _is_cancelled(cancel_event, options.cancel_files):
        return ProcessOutcome(exit_code=None, timed_out=False, cancelled=True, duration_s=0.0)
    started = time.monotonic()
    log_fh, out_fh = _open_process_streams(options)
    proc: subprocess.Popen[bytes] | None = None
    try:
        proc = subprocess.Popen(options.argv, **_popen_kwargs(options, log_fh, out_fh))
        start_token = process_start_token(proc.pid)
        if on_spawn is not None:
            on_spawn(proc.pid, start_token)
        return _poll_until_done(proc, options, cancel_event, started, start_token)
    except BaseException:
        if proc is not None and proc.poll() is None:
            kill_process_tree(proc.pid)
            _reap_process(proc)
        raise
    finally:
        _close_process_streams(log_fh, out_fh)


def _clamp_threads(value: int, spec: ParamSpec) -> int:
    if spec.min is not None:
        value = max(int(spec.min) + (1 if spec.exclusive_min else 0), value)
    if spec.max is not None:
        value = min(int(spec.max) - (1 if spec.exclusive_max else 0), value)
    return max(1, value)


def _auto_concurrency(tool: Tool, item_count: int, threads_per_item: int | None) -> int:
    cpus = os.cpu_count() or 2
    slots = cpus // threads_per_item if (threads_per_item is not None and threads_per_item > 0) else cpus // 2
    concurrency = min(item_count, max(1, slots))
    memory_gb = tool.spec.resources.memory_gb
    if memory_gb is not None and memory_gb > 0:
        mem_cap = max(1, int(psutil.virtual_memory().available * 0.85 / (memory_gb * 1024**3)))
        concurrency = min(concurrency, mem_cap)
    return max(1, concurrency)


def resolve_concurrency(
    tool: Tool,
    item_count: int,
    max_concurrency: int | None = None,
    threads_per_item: int | None = None,
) -> tuple[int, int | None]:
    """Compute CPU- and RAM-bounded batch concurrency plus auto-divided threads_per_item."""
    bounded_count = max(1, item_count)
    if max_concurrency is not None:
        if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or max_concurrency < 1:
            raise RuntimeExecutionError(
                "INVALID_PARAM",
                f"max_concurrency must be an integer >= 1, got {max_concurrency!r}.",
                "Pass a positive integer.",
            )
        concurrency = min(bounded_count, max_concurrency)
    else:
        concurrency = _auto_concurrency(tool, bounded_count, threads_per_item)
    if threads_per_item is not None:
        return concurrency, threads_per_item
    thread_spec = next((spec for spec in tool.spec.params.values() if spec.resource == "threads"), None)
    if concurrency > 1 and thread_spec is not None:
        return concurrency, _clamp_threads(max(1, (os.cpu_count() or 2) // concurrency), thread_spec)
    return concurrency, None


def _copy_entry(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)


def stage_inputs(stage_ops: Sequence[StageOp], *, allow_hardlink: bool = False) -> None:
    """Materialize L1 StageOps into the run directory using L0 link_or_copy or copy."""
    for op in stage_ops:
        if op.mode == "as_is":
            continue
        if op.destination.exists() or op.destination.is_symlink():
            raise RuntimeExecutionError(
                "COMMAND_BUILD_FAILED",
                f"Two inputs map to the same file name {op.destination.name}.",
                "Rename one of the inputs.",
            )
        if op.mode == "link":
            # Windows NTFS symlinks report lstat size 0 to .NET FileInfo.Length; prefer hardlink first.
            is_win = os.name == "nt"
            link_or_copy(
                op.source,
                op.destination,
                allow_hardlink=allow_hardlink or is_win,
                prefer_hardlink=is_win,
            )
        else:
            _copy_entry(op.source, op.destination)


def _safe_virtual_path(path: Path, workspace_root: Path) -> tuple[Path, str] | None:
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(workspace_root):
            return None
        return resolved, to_virtual(resolved, workspace_root)
    except (OSError, ValueError):
        return None


def _output_dict(resolved: Path, virtual_path: str, kind: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"path": virtual_path, "kind": kind, "type": kind}
    if resolved.is_file():
        entry["bytes"] = resolved.stat().st_size
    return entry


def collect_outputs(
    run_dir: Path,
    workspace_root: Path,
    declared_outputs: Sequence[Mapping[str, Any]],
    *,
    stdout_file: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Collect declared run outputs within workspace_root; shared by foreground and background workers."""
    root = workspace_root.resolve()
    outputs: list[dict[str, Any]] = []
    missing: list[str] = []
    for item in declared_outputs:
        pattern = str(item["pattern"])
        kind = str(item.get("kind") or item.get("type") or "file")
        matched = False
        for hit in sorted(run_dir.glob(pattern)):
            safe = _safe_virtual_path(hit, root)
            if safe is not None:
                matched = True
                outputs.append(_output_dict(safe[0], safe[1], kind))
        if item.get("required") and not matched:
            missing.append(pattern)
    if stdout_file and (run_dir / stdout_file).is_file():
        safe = _safe_virtual_path(run_dir / stdout_file, root)
        if safe is not None:
            outputs.append(_output_dict(safe[0], safe[1], "stdout"))
    return outputs, missing


def _compute_batch_status(counts: Mapping[str, int], *, finished: bool) -> str:
    if not finished:
        return "running"
    if counts["cancelled"] > 0 and counts["completed"] == 0 and counts["error"] == 0:
        return "cancelled"
    if counts["error"] == 0 and counts["cancelled"] == 0:
        return "completed"
    return "partial_error" if counts["completed"] > 0 else "error"


def _compact_batch_item(rec: Mapping[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {
        "run_id": rec["run_id"],
        "status": rec.get("status", "pending"),
        "error_code": rec.get("error_code"),
        "duration_s": rec.get("duration_s"),
        "outputs": list(rec.get("outputs", [])),
    }
    if rec.get("error_message") is not None:
        item["error_message"] = rec["error_message"]
    if rec.get("label") is not None:
        item["label"] = rec["label"]
    return item


def summarize_batch(
    batch_meta: Mapping[str, Any],
    item_records: Sequence[Mapping[str, Any]],
    *,
    finished: bool = False,
) -> dict[str, Any]:
    """Compute canonical batch.json payload; shared by foreground batch and background worker."""
    counts = {"completed": 0, "error": 0, "cancelled": 0, "running": 0, "pending": 0}
    for rec in item_records:
        raw_status = str(rec.get("status", "pending"))
        key = "completed" if raw_status == "success" else raw_status
        counts[key if key in counts else "error"] += 1
    summary: dict[str, Any] = {
        **batch_meta,
        "protocol": 1,
        "kind": "tool_batch",
        "status": _compute_batch_status(counts, finished=finished),
        "total": len(item_records),
        "completed": counts["completed"],
        "succeeded": counts["completed"],
        "failed": counts["error"],
        "cancelled": counts["cancelled"],
        "running": counts["running"],
        "pending": counts["pending"],
        "runs": [_compact_batch_item(rec) for rec in item_records],
    }
    if finished:
        summary["finished_at"] = now_iso()
    return summary


def _write_command_files(run_dir: Path, files: Any) -> None:
    if not isinstance(files, Mapping):
        raise ValueError("command script 'files' must be a JSON object")
    root = run_dir.resolve()
    for rel, text in files.items():
        if not isinstance(rel, str) or not isinstance(text, str):
            raise ValueError("command script 'files' keys and values must be strings")
        target = (run_dir / rel).resolve()
        if not target.is_relative_to(root):
            raise ValueError(f"file outside run directory: {rel}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def _parse_command_script_output(out_json: Path, stdout_bytes: bytes) -> dict[str, Any]:
    if out_json.is_file() and out_json.stat().st_size > 0:
        raw_text = out_json.read_text(encoding="utf-8")
    else:
        raw_text = stdout_bytes.decode("utf-8", errors="replace").strip()
        if raw_text:
            out_json.write_text(raw_text, encoding="utf-8")
    parsed = json.loads(raw_text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("argv"), list):
        raise ValueError("command script output must be a JSON object with an 'argv' list")
    return parsed


def _invoke_script_process(
    argv: list[str],
    run_dir: Path,
    in_json: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[bytes]:
    kwargs: dict[str, Any] = {
        "cwd": str(run_dir),
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "timeout": _COMMAND_SCRIPT_TIMEOUT_S,
        "shell": False,
        "check": False,
    }
    if os.name == "nt":
        kwargs["creationflags"] = _CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    try:
        # Supply in_json via both argv[1] and stdin so file-arg and stdin/stdout scripts both work.
        with in_json.open("rb") as in_fh:
            return subprocess.run(argv, stdin=in_fh, **kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeExecutionError(
            "COMMAND_BUILD_FAILED",
            f"Command script failed to execute: {exc}",
            "Fix the plugin's command script.",
        ) from None


def run_command_script(
    compiled: CompiledCommand,
    run_dir: Path,
    workspace_root: Path,
    tool_env: Mapping[str, str],
) -> tuple[list[str], dict[str, str]]:
    """Run a plugin command_script with shell=False and sanitized environment."""
    assert compiled.command_script is not None and compiled.command_script_payload is not None
    in_json = run_dir / ".command_request.json"
    out_json = run_dir / ".command.json"
    write_json_atomic(in_json, compiled.command_script_payload)
    script_env = clean_shell_env(workspace_root.resolve(), extra=dict(tool_env))
    argv = python_subprocess_argv(str(compiled.command_script), str(in_json), str(out_json))
    proc = _invoke_script_process(argv, run_dir, in_json, script_env)
    if proc.returncode != 0:
        err_tail = proc.stderr.decode("utf-8", errors="replace")[-500:]
        raise RuntimeExecutionError(
            "COMMAND_BUILD_FAILED",
            f"Command script exited with {proc.returncode}. {err_tail}",
            "Fix the plugin's command script.",
        )
    try:
        built = _parse_command_script_output(out_json, proc.stdout)
        if built.get("files") is not None:
            _write_command_files(run_dir, built["files"])
        extra_env = built.get("env") or {}
        if not isinstance(extra_env, dict):
            raise ValueError("command script 'env' must be a JSON object")
        return [str(arg) for arg in built["argv"]], {str(k): str(v) for k, v in extra_env.items()}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeExecutionError(
            "COMMAND_BUILD_FAILED",
            f"Command script output invalid: {exc}",
            "Fix the plugin's command script.",
        ) from None


def new_run_dir(workspace_root: Path, slug: str, label: str | None = None) -> Path:
    """Atomically reserve a unique UTC-stamped directory under workspace/runs/."""
    runs_root = workspace_root / RUNS_DIR
    runs_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    suffix = f"-{re.sub(r'[^A-Za-z0-9_-]', '_', label)}" if label else ""
    base = f"{stamp}-{slug}{suffix}"
    index = 1
    while True:
        candidate = runs_root / (base if index == 1 else f"{base}-{index}")
        try:
            candidate.mkdir(parents=False, exist_ok=False)
            return candidate
        except FileExistsError:
            index += 1


def spec_extra_str(spec: WorkerItemSpec, key: str) -> str | None:
    """Read an optional non-empty string field from WorkerItemSpec attributes or extra fields."""
    val = getattr(spec, key, None)
    if val is None:
        val = (spec.model_extra or {}).get(key)
    return val if isinstance(val, str) and val else None


def _spec_exit_codes(spec: WorkerItemSpec) -> tuple[int, ...]:
    raw = spec.exit_codes
    if isinstance(raw, list) and all(isinstance(v, int) and not isinstance(v, bool) for v in raw):
        return tuple(raw)
    return (0,)


def _apply_outcome_status(
    record: dict[str, Any],
    spec: WorkerItemSpec,
    outcome: ProcessOutcome,
    missing: list[str],
    finished: str,
) -> None:
    if outcome.cancelled:
        msg = "Cancelled by user."
        record.update(status="cancelled", error_code=None, error_message=msg, message=msg, cancelled_at=finished)
    elif outcome.timed_out:
        msg = f"Timed out after {spec.timeout_s}s."
        record.update(
            status="error", error_code="TIMEOUT", error_message=msg, message=msg,
            next_step="Check log_tail; reduce the input or raise the tool timeout.",
        )
    elif outcome.exit_code not in _spec_exit_codes(spec):
        msg = f"Exited with code {outcome.exit_code}."
        record.update(
            status="error", error_code="EXECUTION_FAILED", error_message=msg, message=msg,
            next_step="Read log_tail and run.log in the run directory.",
        )
    elif missing:
        msg = f"Required outputs missing: {missing}."
        record.update(
            status="error", error_code="MISSING_REQUIRED_OUTPUT", error_message=msg, message=msg,
            next_step="Read log_tail and check the inputs.",
        )
    else:
        record.update(status="completed", error_code=None, error_message=None)


def finalize_run_record(record: dict[str, Any], spec: WorkerItemSpec, outcome: ProcessOutcome) -> dict[str, Any]:
    """Finalize a run.json dict from ProcessOutcome + collected outputs; shared by fg/bg."""
    run_dir = Path(spec.run_dir)
    workspace = Path(spec.workspace_root).resolve()
    outputs, missing = collect_outputs(
        run_dir, workspace, spec.declared_outputs, stdout_file=spec_extra_str(spec, "stdout")
    )
    finished = now_iso()
    record.update(
        exit_code=outcome.exit_code,
        duration_s=round(outcome.duration_s, 1),
        log_tail=read_log_tail_bounded(run_dir / "run.log"),
        outputs=outputs,
        finished_at=finished,
    )
    if outcome.pid is not None:
        record["pid"] = outcome.pid
    if outcome.start_token is not None:
        record["start_token"] = outcome.start_token
        record["pid_start_token"] = outcome.start_token
    _apply_outcome_status(record, spec, outcome, missing, finished)
    return record


def write_fg_wait(job_dir: Path) -> None:
    """Record active foreground waiter PID and start token to suppress duplicate wakes."""
    pid = os.getpid()
    write_json_atomic(
        job_dir / FG_WAIT_FILENAME,
        {"pid": pid, "start_token": process_start_token(pid)},
    )


def clear_fg_wait(job_dir: Path) -> None:
    """Remove the .fg_wait marker once foreground wait finishes or hands off."""
    try:
        (job_dir / FG_WAIT_FILENAME).unlink(missing_ok=True)
    except OSError:
        pass


def is_fg_wait_active(job_dir: Path) -> bool:
    """Return True only when .fg_wait exists and its recorded waiter PID is still alive."""
    data = read_json(job_dir / FG_WAIT_FILENAME)
    if data is None:
        return False
    pid = data.get("pid")
    raw_token = data.get("start_token")
    token = raw_token if isinstance(raw_token, str) and raw_token else None
    return is_pid_alive(pid, expected_start_token=token)
