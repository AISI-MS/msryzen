"""L2 high-level run and batch preparation plus foreground async execution."""
from __future__ import annotations

import asyncio
import os
import shutil
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..models import NotifyTarget, RunMode, WorkerBatchSpec, WorkerItemSpec
from ..protocol import (
    CompileContext,
    CompiledCommand,
    ProtocolError,
    Registry,
    ResolvedProgram,
    Tool,
    compile_command,
    render_template,
    resolve_program,
    to_virtual,
)
from ..utils import clean_shell_env, merge_env, now_iso, process_start_token, read_json, write_json_atomic
from ._exec import (
    RUNS_DIR,
    TERMINAL_STATUSES,
    ProcessOutcome,
    RuntimeExecutionError,
    SpawnOptions,
    collect_outputs,
    finalize_run_record,
    new_run_dir,
    resolve_concurrency,
    run_command_script,
    spawn_and_wait_argv,
    spec_extra_str,
    stage_inputs,
    summarize_batch,
)

_CANCEL_SHIELD_WAIT_S = 5.0

__all__ = [
    "RUNS_DIR",
    "TERMINAL_STATUSES",
    "BatchExecutionConfig",
    "PreparedBatch",
    "PreparedItem",
    "ProcessOutcome",
    "RunExecutionConfig",
    "RuntimeEnvironment",
    "RuntimeExecutionError",
    "SpawnOptions",
    "collect_outputs",
    "execute_foreground_batch",
    "execute_foreground_run",
    "execute_item_sync",
    "finalize_run_record",
    "new_run_dir",
    "prepare_batch_items",
    "prepare_item",
    "resolve_concurrency",
    "run_command_script",
    "spawn_and_wait_argv",
    "stage_inputs",
    "summarize_batch",
]


@dataclass(frozen=True)
class RuntimeEnvironment:
    """Workspace, plugin registry, and tool discovery configuration."""

    registry: Registry
    workspace_root: Path
    locations: Mapping[str, str]
    tools_root: Path
    base_env: Mapping[str, str] | None = None
    user_locations: Mapping[str, str] | None = None


@dataclass(frozen=True)
class RunExecutionConfig:
    """Configuration for executing a single tool run."""

    runtime: RuntimeEnvironment
    tool_id: str
    inputs: Mapping[str, str | list[str]]
    params: Mapping[str, Any] = field(default_factory=dict)
    extra_args: tuple[str, ...] = ()
    label: str | None = None
    thread_id: str | None = None
    mode: RunMode = "foreground"
    notify: NotifyTarget | None = None
    allow_hardlink: bool = False


@dataclass(frozen=True)
class BatchExecutionConfig:
    """Configuration for executing a concurrent batch of tool runs."""

    runtime: RuntimeEnvironment
    tool_id: str
    batch_inputs: Sequence[Mapping[str, str | list[str]]]
    params: Mapping[str, Any] = field(default_factory=dict)
    extra_args: tuple[str, ...] = ()
    label: str | None = None
    thread_id: str | None = None
    mode: RunMode = "foreground"
    max_concurrency: int | None = None
    threads_per_item: int | None = None
    notify: NotifyTarget | None = None
    allow_hardlink: bool = False


@dataclass(frozen=True)
class PreparedItem:
    """Validated, staged, and compiled single run ready for foreground or worker execution."""

    tool: Tool
    run_dir: Path
    record: dict[str, Any]
    staged: dict[str, list[Path]]
    argv: list[str]
    env: dict[str, str]
    worker_spec: WorkerItemSpec


@dataclass(frozen=True)
class PreparedBatch:
    """Validated and prepared concurrent batch ready for foreground or worker execution."""

    tool: Tool
    batch_dir: Path
    concurrency: int
    threads_per_item: int | None
    items: list[PreparedItem]
    batch_record: dict[str, Any]
    worker_spec: WorkerBatchSpec


def _parent_run(path: Path, workspace_root: Path) -> str | None:
    try:
        rel = path.resolve().relative_to((workspace_root / RUNS_DIR).resolve())
    except ValueError:
        return None
    return rel.parts[0] if len(rel.parts) > 1 else None


def _input_records(resolved_inputs: Mapping[str, list[Path]], workspace_root: Path) -> dict[str, list[dict[str, Any]]]:
    root = workspace_root.resolve()
    return {
        name: [{"path": to_virtual(p.resolve(), root), "parent_run": _parent_run(p, root)} for p in paths]
        for name, paths in resolved_inputs.items()
    }


def _shown_params(tool: Tool, values: Mapping[str, Any], workspace_root: Path) -> dict[str, Any]:
    root = workspace_root.resolve()
    shown: dict[str, Any] = {}
    for key, val in values.items():
        if tool.spec.params[key].type != "path":
            shown[key] = val
        elif isinstance(val, list):
            shown[key] = [to_virtual(Path(item).resolve(), root) for item in val]
        else:
            shown[key] = to_virtual(Path(val).resolve(), root)
    return shown


def _declared_outputs_for_spec(tool: Tool, compiled: CompiledCommand, registry: Registry) -> list[dict[str, Any]]:
    return [
        {
            "pattern": render_template(out.pattern, compiled.resolved_inputs, filetypes=registry.filetypes, tool=tool),
            "type": out.type,
            "kind": out.type,
            "required": out.required,
        }
        for out in tool.spec.outputs
    ]


def _resolve_runtime_env(
    env_cfg: RuntimeEnvironment,
    resolved: ResolvedProgram,
    extra_env: Mapping[str, str],
) -> dict[str, str]:
    workspace = env_cfg.workspace_root.resolve()
    case_insensitive = env_cfg.registry.platform == "win-64"
    base = (
        dict(env_cfg.base_env)
        if env_cfg.base_env is not None
        else clean_shell_env(workspace, is_windows=case_insensitive)
    )
    # utils.merge_env prepends PATH/LD_LIBRARY_PATH/DYLD_LIBRARY_PATH with target-OS separator.
    with_plugin = merge_env(base, resolved.env, case_insensitive=case_insensitive)
    merged = merge_env(with_plugin, dict(extra_env), case_insensitive=case_insensitive)
    # Debian/Ubuntu Wine 9.0 ntdll calls free() on the raw secure_getenv("TMPDIR") pointer.
    if resolved.via == "wine" and env_cfg.registry.platform != "win-64":
        merged.pop("TMPDIR", None)
    return merged


def _lookup_tool(runtime: RuntimeEnvironment, tool_id: str) -> Tool:
    tool = runtime.registry.tools.get(tool_id)
    if tool is None:
        raise RuntimeExecutionError(
            "TOOL_NOT_FOUND",
            f"No tool '{tool_id}'.",
            f"Available tools: {sorted(runtime.registry.tools)}.",
        )
    return tool


def _source_inputs_from_compiled(compiled: CompiledCommand) -> dict[str, list[Path]]:
    staged_sources: dict[str, list[Path]] = {}
    for op in compiled.stage_ops:
        staged_sources.setdefault(op.input_name, []).append(op.source)
    return {name: staged_sources.get(name, list(paths)) for name, paths in compiled.resolved_inputs.items()}


def _build_initial_record(
    tool: Tool,
    run_dir: Path,
    config: RunExecutionConfig,
    compiled: CompiledCommand,
    batch_meta: tuple[str, int] | None,
) -> dict[str, Any]:
    workspace = config.runtime.workspace_root.resolve()
    record: dict[str, Any] = {
        "protocol": 1,
        "kind": "tool_run",
        "tool": tool.spec.id,
        "thread_id": config.thread_id,
        "run_id": run_dir.name,
        "plugin": tool.plugin.id,
        "version": tool.plugin.version,
        "tool_source": "user" if tool.is_user else "builtin",
        "label": config.label,
        "mode": config.mode,
        "run_dir": to_virtual(run_dir, workspace),
        "status": "pending" if batch_meta is not None else "running",
        "started_at": now_iso(),
        "params": _shown_params(tool, compiled.resolved_params, workspace),
        "inputs": _input_records(_source_inputs_from_compiled(compiled), workspace),
    }
    if tool.spec.category:
        record["category"] = tool.spec.category
    if config.extra_args:
        record["extra_args"] = list(config.extra_args)
    if config.mode == "foreground":
        record["owner_pid"] = os.getpid()
        record["owner_start_token"] = process_start_token(os.getpid())
    if batch_meta is not None:
        record["batch_id"], record["batch_index"] = batch_meta
    return record


def _materialize_item(
    config: RunExecutionConfig,
    compiled: CompiledCommand,
    program: ResolvedProgram,
    run_dir: Path,
    record: dict[str, Any],
) -> tuple[list[str], dict[str, str]]:
    workspace = config.runtime.workspace_root.resolve()
    try:
        stage_inputs(compiled.stage_ops, allow_hardlink=config.allow_hardlink)
        if compiled.command_script is not None:
            return run_command_script(compiled, run_dir, workspace, program.env)
        return list(compiled.argv), {}
    except ProtocolError as exc:
        record.update(
            status="error",
            error_code=exc.code,
            error_message=exc.message,
            message=exc.message,
            next_step=exc.next_step,
            finished_at=now_iso(),
        )
        write_json_atomic(run_dir / "run.json", record)
        raise RuntimeExecutionError(exc.code, exc.message, exc.next_step, record=record) from None
    except OSError as exc:
        msg = f"Failed to stage inputs: {exc}"
        record.update(
            status="error",
            error_code="STAGING_FAILED",
            error_message=msg,
            message=msg,
            next_step="Check file permissions and available disk space.",
            finished_at=now_iso(),
        )
        write_json_atomic(run_dir / "run.json", record)
        raise RuntimeExecutionError("STAGING_FAILED", msg, record["next_step"], record=record) from None


def _build_worker_item_spec(
    tool: Tool,
    run_dir: Path,
    config: RunExecutionConfig,
    compiled: CompiledCommand,
    exec_tuple: tuple[list[str], dict[str, str], dict[str, Any]],
) -> WorkerItemSpec:
    argv, final_env, record = exec_tuple
    workspace = config.runtime.workspace_root.resolve()
    return WorkerItemSpec(
        run_id=run_dir.name,
        run_dir=str(run_dir),
        workspace_root=str(workspace),
        argv=argv,
        cwd=str(run_dir),
        env=final_env,
        tool=tool.spec.id,
        plugin=tool.plugin.id,
        version=tool.plugin.version,
        label=config.label,
        thread_id=config.thread_id,
        batch_id=record.get("batch_id"),
        inputs=record["inputs"],
        params=record["params"],
        declared_outputs=_declared_outputs_for_spec(tool, compiled, config.runtime.registry),
        timeout_s=tool.spec.resources.timeout_s,
        notify=config.notify,
        stdout=tool.spec.stdout,
        exit_codes=list(tool.spec.success.exit_codes),
    )


def prepare_item(
    config: RunExecutionConfig,
    *,
    resolved_program: ResolvedProgram | None = None,
    batch_meta: tuple[str, int] | None = None,
) -> PreparedItem:
    """Validate, stage, compile, and persist initial run.json for a single tool execution."""
    runtime = config.runtime
    workspace = runtime.workspace_root.resolve()
    tool = _lookup_tool(runtime, config.tool_id)
    program = resolved_program or resolve_program(
        tool,
        runtime.registry.platform,
        runtime.locations,
        runtime.tools_root,
        user_locations=runtime.user_locations,
    )
    # Validate inputs/params before creating a run directory so invalid requests fail closed cleanly.
    probe_ctx = CompileContext.from_registry(runtime.registry, workspace, workspace / RUNS_DIR / "_probe", program)
    compile_command(tool, probe_ctx, config.inputs, config.params, config.extra_args)

    run_dir = new_run_dir(workspace, tool.spec.id, config.label)
    ctx = CompileContext.from_registry(runtime.registry, workspace, run_dir, program)
    compiled = compile_command(tool, ctx, config.inputs, config.params, config.extra_args)
    record = _build_initial_record(tool, run_dir, config, compiled, batch_meta)
    write_json_atomic(run_dir / "run.json", record)
    argv, script_env = _materialize_item(config, compiled, program, run_dir, record)
    final_env = _resolve_runtime_env(runtime, program, script_env)
    record["command"] = argv
    write_json_atomic(run_dir / "run.json", record)
    worker_spec = _build_worker_item_spec(tool, run_dir, config, compiled, (argv, final_env, record))
    return PreparedItem(tool, run_dir, record, compiled.resolved_inputs, argv, final_env, worker_spec)


def _resolve_batch_params(config: BatchExecutionConfig, tool: Tool) -> tuple[int, int | None, dict[str, Any]]:
    thread_param = next((name for name, spec in tool.spec.params.items() if spec.resource == "threads"), None)
    explicit_threads = config.threads_per_item
    if explicit_threads is None and thread_param is not None:
        raw_t = config.params.get(thread_param)
        if isinstance(raw_t, int) and not isinstance(raw_t, bool) and raw_t > 0:
            explicit_threads = raw_t
    concurrency, resolved_threads = resolve_concurrency(
        tool, len(config.batch_inputs), config.max_concurrency, explicit_threads
    )
    adjusted = dict(config.params)
    if resolved_threads is not None:
        for name, spec in tool.spec.params.items():
            if spec.resource == "threads" and adjusted.get(name) is None:
                adjusted[name] = resolved_threads
    return concurrency, resolved_threads, adjusted


def _initial_batch_meta(
    config: BatchExecutionConfig,
    tool: Tool,
    batch_dir: Path,
    concurrency: int,
    threads_per_item: int | None,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "protocol": 1,
        "kind": "tool_batch",
        "batch_id": batch_dir.name,
        "batch_dir": to_virtual(batch_dir, config.runtime.workspace_root.resolve()),
        "tool": tool.spec.id,
        "plugin": tool.plugin.id,
        "version": tool.plugin.version,
        "label": config.label,
        "thread_id": config.thread_id,
        "mode": config.mode,
        "max_concurrency": concurrency,
        "threads_per_item": threads_per_item,
        "started_at": now_iso(),
    }
    if config.mode == "foreground":
        meta["owner_pid"] = os.getpid()
        meta["owner_start_token"] = process_start_token(os.getpid())
    return meta


def _prepare_batch_children(
    config: BatchExecutionConfig,
    program: ResolvedProgram,
    adjusted_params: Mapping[str, Any],
    batch_dir: Path,
) -> list[PreparedItem]:
    prepared: list[PreparedItem] = []
    try:
        for idx, item_inputs in enumerate(config.batch_inputs):
            item_label = f"{config.label}-{idx + 1}" if config.label else f"item{idx + 1}"
            item_cfg = RunExecutionConfig(
                runtime=config.runtime,
                tool_id=config.tool_id,
                inputs=item_inputs,
                params=adjusted_params,
                extra_args=config.extra_args,
                label=item_label,
                thread_id=config.thread_id,
                mode=config.mode,
                allow_hardlink=config.allow_hardlink,
            )
            prepared.append(prepare_item(item_cfg, resolved_program=program, batch_meta=(batch_dir.name, idx)))
    except (ProtocolError, OSError):
        for item in prepared:
            shutil.rmtree(item.run_dir, ignore_errors=True)
        shutil.rmtree(batch_dir, ignore_errors=True)
        raise
    return prepared


def prepare_batch_items(config: BatchExecutionConfig) -> PreparedBatch:
    """Validate all batch inputs fail-closed, reserve batch_dir, and prepare each item."""
    if not config.batch_inputs:
        raise RuntimeExecutionError(
            "INVALID_INPUT", "Batch inputs list cannot be empty.", "Provide at least one input mapping."
        )
    runtime = config.runtime
    workspace = runtime.workspace_root.resolve()
    tool = _lookup_tool(runtime, config.tool_id)
    program = resolve_program(
        tool,
        runtime.registry.platform,
        runtime.locations,
        runtime.tools_root,
        user_locations=runtime.user_locations,
    )
    concurrency, resolved_threads, adjusted_params = _resolve_batch_params(config, tool)
    probe_ctx = CompileContext.from_registry(runtime.registry, workspace, workspace / RUNS_DIR / "_probe", program)
    for item_inputs in config.batch_inputs:
        compile_command(tool, probe_ctx, item_inputs, adjusted_params, config.extra_args)

    batch_dir = new_run_dir(workspace, f"{tool.spec.id}-batch", config.label)
    prepared = _prepare_batch_children(config, program, adjusted_params, batch_dir)
    batch_meta = _initial_batch_meta(config, tool, batch_dir, concurrency, resolved_threads)
    batch_record = summarize_batch(batch_meta, [item.record for item in prepared], finished=False)
    write_json_atomic(batch_dir / "batch.json", batch_record)
    worker_spec = WorkerBatchSpec(
        batch_id=batch_dir.name,
        batch_dir=str(batch_dir),
        workspace_root=str(workspace),
        tool=tool.spec.id,
        plugin=tool.plugin.id,
        version=tool.plugin.version,
        label=config.label,
        thread_id=config.thread_id,
        max_concurrency=concurrency,
        threads_per_item=resolved_threads,
        items=[item.worker_spec for item in prepared],
        notify=config.notify,
    )
    return PreparedBatch(tool, batch_dir, concurrency, resolved_threads, prepared, batch_record, worker_spec)


def execute_item_sync(
    item: PreparedItem,
    *,
    cancel_event: threading.Event | None = None,
    batch_cancel_marker: Path | None = None,
) -> dict[str, Any]:
    """Synchronously run a prepared item via spawn_and_wait_argv and persist run.json."""
    spec = item.worker_spec
    run_dir = item.run_dir
    run_json = run_dir / "run.json"
    record = dict(item.record)
    stdout_file = spec_extra_str(spec, "stdout")
    cancel_files = (run_dir / ".cancel", batch_cancel_marker) if batch_cancel_marker else (run_dir / ".cancel",)

    def _on_spawn(pid: int, token: str | None) -> None:
        record.update(
            status="running", pid=pid, start_token=token, pid_start_token=token,
            started_at=record.get("started_at") or now_iso(),
        )
        write_json_atomic(run_json, record)

    options = SpawnOptions(
        argv=list(spec.argv),
        cwd=Path(spec.cwd) if spec.cwd else run_dir,
        env=dict(spec.env),
        log_path=run_dir / "run.log",
        stdout_path=(run_dir / stdout_file) if stdout_file else None,
        timeout_s=float(spec.timeout_s),
        cancel_files=cancel_files,
    )
    try:
        outcome = spawn_and_wait_argv(options, cancel_event=cancel_event, on_spawn=_on_spawn)
        record = finalize_run_record(record, spec, outcome)
    except (OSError, ValueError, RuntimeError) as exc:
        msg = f"Execution error: {exc}"
        record.update(
            status="error", error_code="EXECUTION_FAILED", error_message=msg, message=msg,
            next_step="Check plugin installation and run.log.", finished_at=now_iso(),
        )
    write_json_atomic(run_json, record)
    return record


async def _await_shielded_cancel(worker_task: asyncio.Task[dict[str, Any]]) -> None:
    try:
        await asyncio.wait_for(asyncio.shield(worker_task), timeout=_CANCEL_SHIELD_WAIT_S)
    except (TimeoutError, asyncio.CancelledError):
        pass


def _persist_cancelled_record(item: PreparedItem) -> None:
    finished = now_iso()
    record = dict(item.record)
    record.update(
        status="cancelled", error_code=None, error_message="Cancelled while running.",
        message="Cancelled while running.", cancelled_at=finished, finished_at=finished,
    )
    write_json_atomic(item.run_dir / "run.json", record)


async def _run_item_cancellable(
    item: PreparedItem,
    cancel_event: threading.Event,
    *,
    batch_cancel_marker: Path | None = None,
) -> dict[str, Any]:
    worker_task = asyncio.create_task(
        asyncio.to_thread(
            execute_item_sync,
            item,
            cancel_event=cancel_event,
            batch_cancel_marker=batch_cancel_marker,
        )
    )
    try:
        return await worker_task
    except asyncio.CancelledError:
        cancel_event.set()
        await _await_shielded_cancel(worker_task)
        if not worker_task.done():
            await asyncio.to_thread(_persist_cancelled_record, item)
        raise


async def execute_foreground_run(config: RunExecutionConfig) -> dict[str, Any]:
    """Execute a single tool run in the foreground with clean asyncio cancellation and tree kill."""
    fg_config = RunExecutionConfig(
        runtime=config.runtime, tool_id=config.tool_id, inputs=config.inputs, params=config.params,
        extra_args=config.extra_args, label=config.label, thread_id=config.thread_id,
        mode="foreground", notify=None, allow_hardlink=config.allow_hardlink,
    )
    item = await asyncio.to_thread(prepare_item, fg_config)
    return await _run_item_cancellable(item, threading.Event())


def _cancel_remaining_batch_items(prepared: PreparedBatch, item_records: list[dict[str, Any]]) -> None:
    finished = now_iso()
    for idx, item in enumerate(prepared.items):
        on_disk = read_json(item.run_dir / "run.json")
        if on_disk is not None and on_disk.get("status") in TERMINAL_STATUSES:
            item_records[idx] = on_disk
            continue
        if item_records[idx].get("status") not in TERMINAL_STATUSES:
            item_records[idx].update(
                status="cancelled", error_code=None, error_message="Cancelled while running.",
                message="Cancelled while running.", cancelled_at=finished, finished_at=finished,
            )
            write_json_atomic(item.run_dir / "run.json", item_records[idx])


async def execute_foreground_batch(config: BatchExecutionConfig) -> dict[str, Any]:
    """Execute a concurrent batch in the foreground with initial batch.json and clean cancellation."""
    fg_config = BatchExecutionConfig(
        runtime=config.runtime, tool_id=config.tool_id, batch_inputs=config.batch_inputs, params=config.params,
        extra_args=config.extra_args, label=config.label, thread_id=config.thread_id, mode="foreground",
        max_concurrency=config.max_concurrency, threads_per_item=config.threads_per_item,
        notify=None, allow_hardlink=config.allow_hardlink,
    )
    prepared = await asyncio.to_thread(prepare_batch_items, fg_config)
    item_records = [dict(item.record) for item in prepared.items]
    batch_meta = {k: v for k, v in prepared.batch_record.items() if k != "runs"}
    batch_lock = asyncio.Lock()
    cancel_event = threading.Event()
    batch_cancel_marker = prepared.batch_dir / ".cancel"
    sem = asyncio.Semaphore(prepared.concurrency)

    async def _persist_batch(*, finished: bool) -> dict[str, Any]:
        async with batch_lock:
            snap = summarize_batch(batch_meta, item_records, finished=finished)
            await asyncio.to_thread(write_json_atomic, prepared.batch_dir / "batch.json", snap)
            return snap

    async def _run_one(idx: int, item: PreparedItem) -> None:
        async with sem:
            if cancel_event.is_set() or batch_cancel_marker.exists():
                cancel_event.set()
                return
            item_records[idx]["status"] = "running"
            await asyncio.to_thread(write_json_atomic, item.run_dir / "run.json", item_records[idx])
            await _persist_batch(finished=False)
            item_records[idx] = await _run_item_cancellable(
                item, cancel_event, batch_cancel_marker=batch_cancel_marker
            )
            await _persist_batch(finished=False)

    tasks = [asyncio.create_task(_run_one(idx, item)) for idx, item in enumerate(prepared.items)]
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        cancel_event.set()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(_cancel_remaining_batch_items, prepared, item_records)
        await _persist_batch(finished=True)
        raise
    if cancel_event.is_set() or batch_cancel_marker.exists():
        await asyncio.to_thread(_cancel_remaining_batch_items, prepared, item_records)
    return await _persist_batch(finished=True)
