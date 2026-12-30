"""Pure L2 background job lifecycle: detached launch, reconciliation, cancellation, and wake sweeping."""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..models import NotifyTarget, WorkerItemSpec
from ..protocol import ProtocolError
from ..utils import (
    clean_shell_env,
    is_pid_alive,
    kill_process_tree,
    now_iso,
    process_start_token,
    python_subprocess_argv,
    read_json,
    read_log_tail_bounded,
    write_json_atomic,
)
from .launch import resolve_api_url
from .runner import RUNS_DIR, TERMINAL_STATUSES, new_run_dir, summarize_batch
from .worker import notify_agent_server

_IS_WINDOWS = os.name == "nt"
_CREATE_NO_WINDOW = 0x08000000
_AGENT_DIR = str(Path(__file__).resolve().parents[2])


def _safe_run_dir(workspace_root: Path, job_id: str) -> Path | None:
    if not job_id or "/" in job_id or "\\" in job_id or job_id in (".", "..") or "\x00" in job_id:
        return None
    runs_root = (workspace_root / RUNS_DIR).resolve()
    candidate = (runs_root / job_id).resolve()
    if not candidate.is_relative_to(runs_root) or candidate == runs_root:
        return None
    return candidate


def _infer_workspace_root(run_dir: Path, workspace_root: Path | None) -> Path:
    if workspace_root is not None:
        return workspace_root.resolve()
    resolved = run_dir.resolve()
    if resolved.parent.name == RUNS_DIR:
        return resolved.parent.parent
    return resolved.parent


def _is_valid_pid(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _token_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def mark_notified(run_dir: Path) -> None:
    """Persist .notified marker in run_dir so wake sweepers skip future delivery."""
    if run_dir.is_dir():
        try:
            (run_dir / ".notified").write_text(now_iso(), encoding="utf-8")
        except OSError:
            pass


def launch_detached_worker(
    spec_path: Path,
    run_dir: Path,
    workspace_root: Path,
) -> tuple[int, str | None]:
    """Launch python -m msryzen.runtime.worker detached, write .worker.json, and reap on exit."""
    worker_env = clean_shell_env(workspace_root.resolve(), extra={"PYTHONPATH": _AGENT_DIR})
    kwargs: dict[str, Any] = {
        "cwd": str(spec_path.parent),
        "env": worker_env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "shell": False,
    }
    if _IS_WINDOWS:
        # Avoid combining DETACHED_PROCESS with CREATE_NO_WINDOW (Win32 ignores the latter).
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | _CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(python_subprocess_argv("-m", "msryzen.runtime.worker", str(spec_path)), **kwargs)
    start_token = process_start_token(proc.pid)
    # Reap exited worker while parent process stays up so no <defunct> zombies accumulate.
    threading.Thread(target=proc.wait, daemon=True).start()
    write_json_atomic(
        run_dir / ".worker.json",
        {"worker_pid": proc.pid, "worker_start_token": start_token, "launched_at": now_iso()},
    )
    return proc.pid, start_token


def _worker_liveness_info(
    run_dir: Path,
    record: Mapping[str, Any],
    *,
    include_owner: bool = False,
) -> tuple[int | None, str | None]:
    if _is_valid_pid(record.get("worker_pid")):
        return int(record["worker_pid"]), _token_or_none(record.get("worker_start_token"))
    if _is_valid_pid(record.get("pid")):
        token = _token_or_none(record.get("start_token")) or _token_or_none(record.get("pid_start_token"))
        return int(record["pid"]), token
    sidecar = read_json(run_dir / ".worker.json")
    if sidecar and _is_valid_pid(sidecar.get("worker_pid")):
        return int(sidecar["worker_pid"]), _token_or_none(sidecar.get("worker_start_token"))
    if include_owner and _is_valid_pid(record.get("owner_pid")):
        return int(record["owner_pid"]), _token_or_none(record.get("owner_start_token"))
    return None, None


def _elapsed_seconds(started_at: Any) -> float | None:
    if not isinstance(started_at, str):
        return None
    try:
        dt = datetime.fromisoformat(started_at)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return max(0.0, round((datetime.now(UTC) - dt).total_seconds(), 1))


def _reconcile_lost_child(
    item_dir: Path | None,
    item_rec: dict[str, Any] | None,
    fallback_item: Mapping[str, Any],
    finished_at: str,
) -> dict[str, Any]:
    target = dict(item_rec) if item_rec is not None else dict(fallback_item)
    if target.get("status") not in TERMINAL_STATUSES:
        msg = "Background worker is no longer running."
        target.update(
            status="error",
            error_code="WORKER_LOST",
            error_message=msg,
            message=msg,
            next_step="Inspect run.log in the run directory and re-run if needed.",
            finished_at=finished_at,
        )
        if item_dir is not None and item_rec is not None:
            write_json_atomic(item_dir / "run.json", target)
    return target


def _reconcile_lost_batch(workspace_root: Path, run_dir: Path, record: dict[str, Any]) -> dict[str, Any]:
    finished_at = now_iso()
    final_items: list[dict[str, Any]] = []
    for item in record.get("runs", []):
        item_id = item.get("run_id") if isinstance(item, Mapping) else None
        item_dir = _safe_run_dir(workspace_root, item_id) if isinstance(item_id, str) else None
        item_rec = read_json(item_dir / "run.json") if item_dir is not None else None
        final_items.append(_reconcile_lost_child(item_dir, item_rec, item, finished_at))
    msg = "Background worker is no longer running."
    batch_base = {k: v for k, v in record.items() if k != "runs"}
    updated = summarize_batch(batch_base, final_items, finished=True)
    updated.update(
        status="error",
        error_code="WORKER_LOST",
        error_message=msg,
        message=msg,
        next_step="Inspect run.log in the run directory and re-run if needed.",
        running=0,
        pending=0,
        finished_at=finished_at,
    )
    write_json_atomic(run_dir / "batch.json", updated)
    return updated


def _kill_if_alive(pid: int | None, token: str | None) -> None:
    if pid is None or pid == os.getpid():
        return
    if is_pid_alive(pid, expected_start_token=token):
        kill_process_tree(pid)


def _cancel_batch_child(workspace_root: Path, item: Mapping[str, Any], finished_at: str) -> dict[str, Any]:
    item_id = item.get("run_id")
    item_dir = _safe_run_dir(workspace_root, item_id) if isinstance(item_id, str) else None
    item_rec = reconcile_record(item_dir, workspace_root=workspace_root, include_log_tail=False) if item_dir else None
    if item_rec is not None and item_rec.get("status") not in TERMINAL_STATUSES:
        child_pid = int(item_rec["pid"]) if _is_valid_pid(item_rec.get("pid")) else None
        child_token = _token_or_none(item_rec.get("start_token")) or _token_or_none(item_rec.get("pid_start_token"))
        _kill_if_alive(child_pid, child_token)
        item_rec.update(
            status="cancelled",
            error_code=None,
            error_message="Cancelled by user.",
            message="Cancelled by user.",
            cancelled_at=finished_at,
            finished_at=finished_at,
        )
        if item_dir is not None:
            write_json_atomic(item_dir / "run.json", item_rec)
    return item_rec if item_rec is not None else dict(item)


def _force_cancel_batch(
    workspace_root: Path,
    run_dir: Path,
    record: dict[str, Any],
    worker_info: tuple[int | None, str | None],
) -> dict[str, Any]:
    # Kill the batch worker first so it cannot race and overwrite child run.json files.
    worker_pid, worker_token = worker_info
    _kill_if_alive(worker_pid, worker_token)
    latest = read_json(run_dir / "batch.json") or record
    finished_at = now_iso()
    final_items = [_cancel_batch_child(workspace_root, item, finished_at) for item in latest.get("runs", [])]
    batch_base = {k: v for k, v in latest.items() if k != "runs"}
    updated = summarize_batch(batch_base, final_items, finished=True)
    updated.update(status="cancelled", running=0, pending=0, finished_at=finished_at)
    write_json_atomic(run_dir / "batch.json", updated)
    return updated


def _reconcile_dead_record(
    workspace_root: Path,
    run_dir: Path,
    record_path: Path,
    record: dict[str, Any],
    *,
    include_log_tail: bool,
) -> dict[str, Any]:
    if (run_dir / ".cancel").exists():
        if record.get("kind") == "tool_batch":
            return _force_cancel_batch(workspace_root, run_dir, record, (None, None))
        finished = now_iso()
        record.update(
            status="cancelled",
            error_code=None,
            error_message="Cancelled by user.",
            message="Cancelled by user.",
            cancelled_at=finished,
            finished_at=finished,
        )
    elif record.get("kind") == "tool_batch":
        return _reconcile_lost_batch(workspace_root, run_dir, record)
    else:
        msg = (
            "Foreground runner process exited before recording completion."
            if record.get("mode") == "foreground"
            else "Background worker is no longer running."
        )
        record.update(
            status="error",
            error_code="WORKER_LOST",
            error_message=msg,
            message=msg,
            next_step="Inspect run.log in the run directory and re-run if needed.",
            finished_at=now_iso(),
        )
    if include_log_tail and record.get("kind") == "tool_run":
        record["log_tail"] = read_log_tail_bounded(run_dir / "run.log")
    write_json_atomic(record_path, record)
    return record


def reconcile_record(
    run_dir: Path,
    *,
    workspace_root: Path | None = None,
    include_log_tail: bool = True,
) -> dict[str, Any] | None:
    """Read run.json or batch.json in run_dir and reconcile dead worker/owner processes."""
    if not run_dir.is_dir():
        return None
    ws_root = _infer_workspace_root(run_dir, workspace_root)
    batch_json = run_dir / "batch.json"
    record_path = batch_json if batch_json.is_file() else (run_dir / "run.json")
    record = read_json(record_path)
    if record is None or record.get("status") != "running":
        return record
    pid, start_token = _worker_liveness_info(run_dir, record, include_owner=True)
    if pid is not None and not is_pid_alive(pid, expected_start_token=start_token):
        return _reconcile_dead_record(ws_root, run_dir, record_path, record, include_log_tail=include_log_tail)
    elapsed = _elapsed_seconds(record.get("started_at"))
    if elapsed is not None:
        record["elapsed_s"] = elapsed
    if record.get("mode") == "background":
        record["completion_delivery"] = "auto_notify"
    if include_log_tail and record.get("kind") == "tool_run":
        record["log_tail"] = read_log_tail_bounded(run_dir / "run.log")
    return record


def reconcile_job(
    workspace_root: Path,
    job_id: str,
    *,
    include_log_tail: bool = True,
) -> dict[str, Any] | None:
    """Safely look up runs/<job_id> under workspace_root and reconcile its record."""
    run_dir = _safe_run_dir(workspace_root, job_id)
    if run_dir is None:
        return None
    return reconcile_record(run_dir, workspace_root=workspace_root, include_log_tail=include_log_tail)


def _compact_summary(rec: Mapping[str, Any]) -> dict[str, Any]:
    if rec.get("kind") == "tool_batch":
        return {
            "kind": "tool_batch",
            "batch_id": rec.get("batch_id"),
            "tool": rec.get("tool"),
            "thread_id": rec.get("thread_id"),
            "status": rec.get("status"),
            "total": rec.get("total"),
            "completed": rec.get("completed", rec.get("succeeded")),
            "failed": rec.get("failed"),
            "cancelled": rec.get("cancelled"),
            "started_at": rec.get("started_at"),
            "finished_at": rec.get("finished_at"),
        }
    return {
        "kind": "tool_run",
        "run_id": rec.get("run_id"),
        "tool": rec.get("tool"),
        "thread_id": rec.get("thread_id"),
        "status": rec.get("status"),
        "error_code": rec.get("error_code"),
        "duration_s": rec.get("duration_s"),
        "started_at": rec.get("started_at"),
        "finished_at": rec.get("finished_at"),
    }


def list_recent_runs(
    workspace_root: Path,
    *,
    thread_id: str | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """List compact summaries of recent top-level runs and batches, newest first."""
    runs_root = workspace_root / RUNS_DIR
    if not runs_root.is_dir() or limit <= 0:
        return []
    entries: list[dict[str, Any]] = []
    for child in sorted(runs_root.iterdir(), key=lambda p: p.name, reverse=True):
        if not child.is_dir():
            continue
        rec = reconcile_record(child, workspace_root=workspace_root, include_log_tail=False)
        if rec is None:
            continue
        if rec.get("kind") == "tool_run" and rec.get("batch_id"):
            continue
        if thread_id is not None and rec.get("thread_id") != thread_id:
            continue
        entries.append(_compact_summary(rec))
        if len(entries) >= limit:
            break
    return entries


def _wait_worker_graceful_exit(pid: int | None, token: str | None, timeout_s: float) -> bool:
    if pid is None:
        return True
    deadline = time.monotonic() + max(0.0, timeout_s)
    while time.monotonic() < deadline:
        if not is_pid_alive(pid, expected_start_token=token):
            return True
        time.sleep(0.05)
    return not is_pid_alive(pid, expected_start_token=token)


def cancel_job(
    workspace_root: Path,
    job_id: str,
    *,
    grace_s: float = 3.0,
) -> dict[str, Any] | None:
    """Signal graceful cancellation, guard self-PID/owner_pid, then force-kill stragglers."""
    run_dir = _safe_run_dir(workspace_root, job_id)
    if run_dir is None or not run_dir.is_dir():
        return None
    record = reconcile_record(run_dir, workspace_root=workspace_root, include_log_tail=False)
    if record is None or record.get("status") in TERMINAL_STATUSES:
        return record

    # Write markers before signalling so worker classifies exit as cancelled and suppresses wake.
    (run_dir / ".cancel").write_text(now_iso(), encoding="utf-8")
    mark_notified(run_dir)

    worker_pid, worker_token = _worker_liveness_info(run_dir, record, include_owner=False)
    if worker_pid == os.getpid():
        worker_pid, worker_token = None, None
    if worker_pid is not None and not _IS_WINDOWS and is_pid_alive(worker_pid, expected_start_token=worker_token):
        try:
            os.kill(worker_pid, signal.SIGTERM)
        except OSError:
            pass

    if _wait_worker_graceful_exit(worker_pid, worker_token, grace_s):
        refreshed = reconcile_record(run_dir, workspace_root=workspace_root)
        if refreshed is not None and refreshed.get("status") in TERMINAL_STATUSES:
            return refreshed

    # Re-read record after grace window to capture any late-spawned child PID.
    latest_path = (run_dir / "batch.json") if (run_dir / "batch.json").is_file() else (run_dir / "run.json")
    record = read_json(latest_path) or record
    if record.get("kind") == "tool_batch":
        return _force_cancel_batch(workspace_root, run_dir, record, (worker_pid, worker_token))

    _kill_if_alive(worker_pid, worker_token)
    child_pid = int(record["pid"]) if _is_valid_pid(record.get("pid")) else None
    child_token = _token_or_none(record.get("start_token")) or _token_or_none(record.get("pid_start_token"))
    _kill_if_alive(child_pid, child_token)
    finished = now_iso()
    record.update(
        status="cancelled",
        error_code=None,
        error_message="Cancelled by user.",
        message="Cancelled by user.",
        log_tail=read_log_tail_bounded(run_dir / "run.log"),
        cancelled_at=finished,
        finished_at=finished,
    )
    write_json_atomic(run_dir / "run.json", record)
    return record


def _is_batch_child_dir(run_dir: Path) -> bool:
    if (run_dir / "batch.json").is_file():
        return False
    raw = read_json(run_dir / "run.json")
    return bool(raw and raw.get("kind") == "tool_run" and raw.get("batch_id"))


def _should_notify_swept_record(record: Mapping[str, Any] | None) -> bool:
    if record is None or record.get("mode") != "background":
        return False
    if record.get("kind") == "tool_run" and record.get("batch_id"):
        return False
    status = record.get("status")
    return status in TERMINAL_STATUSES and status != "cancelled" and isinstance(record.get("thread_id"), str)


def _resolve_sweep_notify_target(
    run_dir: Path,
    record: Mapping[str, Any],
    api_url: str | None,
) -> NotifyTarget:
    spec = read_json(run_dir / ".job_spec.json") or {}
    raw_notify = spec.get("notify") if isinstance(spec.get("notify"), Mapping) else {}
    resolved_url = (
        api_url
        or (raw_notify.get("url") if isinstance(raw_notify.get("url"), str) else None)
        or (raw_notify.get("api_url") if isinstance(raw_notify.get("api_url"), str) else None)
        or resolve_api_url()
    )
    assistant_id = raw_notify.get("assistant_id") if isinstance(raw_notify.get("assistant_id"), str) else "deepagent"
    approval_mode = raw_notify.get("approval_mode") if isinstance(raw_notify.get("approval_mode"), str) else "auto"
    job_id = str(record.get("batch_id") or record.get("run_id") or run_dir.name)
    return NotifyTarget(
        url=resolved_url,
        thread_id=str(record["thread_id"]),
        assistant_id=assistant_id,
        approval_mode=approval_mode,
        job_id=job_id,
    )


def _sweep_workspace(workspace_root: Path, api_url: str | None, limit_per_workspace: int) -> int:
    runs_root = workspace_root / RUNS_DIR
    if not runs_root.is_dir() or limit_per_workspace <= 0:
        return 0
    delivered = 0
    scanned = 0
    for child in sorted(runs_root.iterdir(), key=lambda p: p.name, reverse=True):
        if scanned >= limit_per_workspace:
            break
        # Filter non-directories and batch children before counting toward the scan budget.
        if not child.is_dir() or _is_batch_child_dir(child):
            continue
        scanned += 1
        if (child / ".notified").exists() or (child / ".cancel").exists():
            continue
        record = reconcile_record(child, workspace_root=workspace_root, include_log_tail=False)
        if not _should_notify_swept_record(record):
            continue
        assert record is not None
        target = _resolve_sweep_notify_target(child, record, api_url)
        if notify_agent_server(child, record, target):
            delivered += 1
    return delivered


@dataclass(frozen=True)
class ShellBackgroundConfig:
    """Configuration for launching a detached background shell command inside a workspace."""

    workspace_root: Path
    command: str
    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: Path
    label: str | None = None
    thread_id: str | None = None
    timeout_s: int = 3600
    notify: NotifyTarget | None = None


def launch_shell_background_job(config: ShellBackgroundConfig) -> dict[str, Any]:
    """Prepare runs/<run_id> and launch a detached worker for a workspace-confined shell command."""
    resolved_ws = config.workspace_root.resolve()
    resolved_cwd = config.cwd.resolve()
    if not resolved_cwd.is_relative_to(resolved_ws) or not resolved_cwd.is_dir():
        raise ProtocolError(
            "PATH_OUTSIDE_WORKSPACE",
            f"Background command cwd must be an existing directory inside workspace: {config.cwd}",
            "Use a relative or virtual path inside the workspace root (default '/').",
        )
    run_dir = new_run_dir(resolved_ws, "shell", label=config.label)
    run_id = run_dir.name
    notify = config.notify
    if notify is not None and not notify.job_id:
        notify = notify.model_copy(update={"job_id": run_id})
    record: dict[str, Any] = {
        "protocol": 1,
        "kind": "tool_run",
        "tool": "shell",
        "thread_id": config.thread_id,
        "run_id": run_id,
        "label": config.label,
        "mode": "background",
        "status": "running",
        "started_at": now_iso(),
        "command": config.command,
        "inputs": {},
        "params": {},
        "outputs": [],
        "log": f"/{RUNS_DIR}/{run_id}/run.log",
        "completion_delivery": "auto_notify",
    }
    spec = WorkerItemSpec(
        kind="tool_run",
        run_id=run_id,
        run_dir=str(run_dir),
        workspace_root=str(resolved_ws),
        argv=list(config.argv),
        cwd=str(resolved_cwd),
        env=dict(config.env),
        tool="shell",
        label=config.label,
        thread_id=config.thread_id,
        timeout_s=int(config.timeout_s),
        notify=notify,
    )
    write_json_atomic(run_dir / "run.json", record)
    spec_path = run_dir / ".job_spec.json"
    write_json_atomic(spec_path, spec.to_json_dict())
    worker_pid, _ = launch_detached_worker(spec_path, run_dir, resolved_ws)
    record["worker_pid"] = worker_pid
    return record


def sweep_unnotified_jobs(
    workspace_roots: Sequence[Path],
    *,
    api_url: str | None = None,
    limit_per_workspace: int = 20,
) -> int:
    """Reconcile dead jobs and deliver missed wakes for unnotified terminal background jobs."""
    return sum(_sweep_workspace(ws, api_url, limit_per_workspace) for ws in workspace_roots)
