"""L3 thin LangChain tools delegating execution and job lifecycle to L2 runtime."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Annotated, Any

from langchain.tools import tool as lc_tool
from langchain_core.messages import ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool
from langgraph.config import get_stream_writer
from langgraph.types import Command
from pydantic import BaseModel, Field, field_validator

from ..models import NotifyTarget
from ..protocol import ProtocolError
from ..runtime import (
    TERMINAL_STATUSES,
    BatchExecutionConfig,
    RunExecutionConfig,
    RuntimeEnvironment,
    RuntimeExecutionError,
    ShellBackgroundConfig,
    cancel_job,
    execute_batch_with_auto_background,
    execute_single_with_auto_background,
    launch_detached_worker,
    launch_shell_background_job,
    list_recent_runs,
    mark_notified,
    prepare_batch_items,
    prepare_item,
    reconcile_job,
    resolve_api_url,
)
from ..utils import now_iso, parse_json_container, write_json_atomic
from ._virtual_paths import detect_unscoped_root_scan
from .backend import build_shell_argv_and_env


class RunToolInput(BaseModel):
    """Pydantic schema for the run_tool StructuredTool."""

    tool: str = Field(description="Tool id (the skill name). Read the tool's SKILL.md first.")
    inputs: dict[str, str | list[str]] | list[dict[str, str | list[str]]] = Field(
        description="Single input mapping ({name: path}) OR a list of input mappings for concurrent batch execution."
    )
    params: dict[str, Any] | None = Field(
        default=None,
        description="Parameter name -> value; only parameters declared in tool.yml are accepted.",
    )
    extra_args: list[str] | None = Field(
        default=None,
        description="Raw extra command-line arguments, only for tools that allow them.",
    )
    label: str | None = Field(default=None, description="Short suffix for the run or batch directory name.")
    background: bool = Field(
        default=False,
        description="Set True for long-running jobs so the tool runs detached and notifies on completion.",
    )
    max_concurrency: int | None = Field(
        default=None,
        description="Optional maximum concurrent runs when inputs is a list (defaults to safe CPU-aware concurrency).",
    )
    tool_call_id: Annotated[str, InjectedToolCallId]

    @field_validator("inputs", "params", "extra_args", mode="before")
    @classmethod
    def _decode_json_container_fields(cls, value: Any) -> Any:
        return parse_json_container(value)


def job_entry_from_record(record: Mapping[str, Any], *, notified: bool) -> dict[str, Any]:
    """Build a BackgroundJob state dictionary from a run.json or batch.json record."""
    return {
        "job_id": str(record.get("batch_id") or record.get("run_id")),
        "kind": "tool_batch" if record.get("kind") == "tool_batch" else "tool_run",
        "tool": str(record.get("tool", "")),
        "status": str(record.get("status", "running")),
        "started_at": str(record.get("started_at", now_iso())),
        "notified": notified,
    }


def _thread_id_from_config(config: RunnableConfig) -> str | None:
    configurable = config.get("configurable") if isinstance(config, Mapping) else None
    raw = configurable.get("thread_id") if isinstance(configurable, Mapping) else None
    return raw if isinstance(raw, str) and raw else None


def _notify_target_from_config(config: RunnableConfig) -> NotifyTarget | None:
    thread_id = _thread_id_from_config(config)
    if not thread_id:
        return None
    configurable = config.get("configurable") if isinstance(config, Mapping) else {}
    metadata = config.get("metadata") if isinstance(config, Mapping) else {}
    assistant_id = (
        (metadata.get("assistant_id") if isinstance(metadata, Mapping) else None)
        or (configurable.get("assistant_id") if isinstance(configurable, Mapping) else None)
        or "deepagent"
    )
    approval_mode = (
        (configurable.get("approval_mode") if isinstance(configurable, Mapping) else None)
        or (metadata.get("approval_mode") if isinstance(metadata, Mapping) else None)
        or "auto"
    )
    workspace_id = metadata.get("workspace_id") if isinstance(metadata, Mapping) else None
    return NotifyTarget(
        url=resolve_api_url(),
        thread_id=thread_id,
        assistant_id=str(assistant_id),
        workspace_id=str(workspace_id) if isinstance(workspace_id, str) else None,
        approval_mode=str(approval_mode),
    )


def _mark_launch_failed(record_path: Path, record: dict[str, Any], exc: OSError) -> RuntimeExecutionError:
    msg = f"Failed to launch background worker: {exc}"
    failed = {
        **record,
        "status": "error",
        "error_code": "WORKER_LAUNCH_FAILED",
        "error_message": msg,
        "message": msg,
        "next_step": "Check permissions and disk space, then retry.",
    }
    write_json_atomic(record_path, failed)
    return RuntimeExecutionError("WORKER_LAUNCH_FAILED", msg, failed["next_step"], record=failed)


async def _launch_background_single(
    run_cfg: RunExecutionConfig,
    workspace: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    item = await asyncio.to_thread(prepare_item, run_cfg)
    spec = item.worker_spec
    if spec.notify is not None and not spec.notify.job_id:
        spec = spec.model_copy(update={"notify": spec.notify.model_copy(update={"job_id": item.run_dir.name})})
    spec_path = item.run_dir / ".job_spec.json"
    try:
        await asyncio.to_thread(write_json_atomic, spec_path, spec.to_json_dict())
        worker_pid, _ = await asyncio.to_thread(launch_detached_worker, spec_path, item.run_dir, workspace)
    except OSError as exc:
        raise await asyncio.to_thread(_mark_launch_failed, item.run_dir / "run.json", item.record, exc) from None
    record = {**item.record, "worker_pid": worker_pid, "completion_delivery": "auto_notify"}
    return record, job_entry_from_record(record, notified=False)


async def _launch_background_batch(
    batch_cfg: BatchExecutionConfig,
    workspace: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    prepared = await asyncio.to_thread(prepare_batch_items, batch_cfg)
    spec = prepared.worker_spec
    if spec.notify is not None and not spec.notify.job_id:
        spec = spec.model_copy(update={"notify": spec.notify.model_copy(update={"job_id": prepared.batch_dir.name})})
    spec_path = prepared.batch_dir / ".job_spec.json"
    try:
        await asyncio.to_thread(write_json_atomic, spec_path, spec.to_json_dict())
        worker_pid, _ = await asyncio.to_thread(launch_detached_worker, spec_path, prepared.batch_dir, workspace)
    except OSError as exc:
        err = await asyncio.to_thread(_mark_launch_failed, prepared.batch_dir / "batch.json", prepared.batch_record, exc)
        raise err from None
    record = {**prepared.batch_record, "worker_pid": worker_pid, "completion_delivery": "auto_notify"}
    return record, job_entry_from_record(record, notified=False)


def _emit_tool_run_started(tool_call_id: str, record: Mapping[str, Any]) -> None:
    try:
        writer = get_stream_writer()
    except (RuntimeError, KeyError, AttributeError):
        return
    if not callable(writer):
        return
    writer({
        "type": "tool_run_started",
        "tool_call_id": tool_call_id,
        "run_id": str(record.get("batch_id") or record.get("run_id") or ""),
        "tool": str(record.get("tool", "")),
        "kind": str(record.get("kind", "tool_run")),
        "started_at": str(record.get("started_at") or now_iso()),
    })


async def _dispatch_run(
    runtime_env: RuntimeEnvironment,
    req: RunToolInput,
    config: RunnableConfig,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    thread_id = _thread_id_from_config(config)
    notify = _notify_target_from_config(config)
    extra = tuple(req.extra_args or ())
    params = dict(req.params or {})
    if isinstance(req.inputs, list):
        batch_cfg = BatchExecutionConfig(
            runtime=runtime_env,
            tool_id=req.tool,
            batch_inputs=req.inputs,
            params=params,
            extra_args=extra,
            label=req.label,
            thread_id=thread_id,
            mode="background" if req.background else "foreground",
            max_concurrency=req.max_concurrency,
            notify=notify,
        )
        if req.background:
            return await _launch_background_batch(batch_cfg, runtime_env.workspace_root)
        record, auto_bg = await execute_batch_with_auto_background(
            batch_cfg,
            on_started=lambda rec: _emit_tool_run_started(req.tool_call_id, rec),
        )
        return record, (job_entry_from_record(record, notified=False) if auto_bg else None)
    run_cfg = RunExecutionConfig(
        runtime=runtime_env,
        tool_id=req.tool,
        inputs=req.inputs,
        params=params,
        extra_args=extra,
        label=req.label,
        thread_id=thread_id,
        mode="background" if req.background else "foreground",
        notify=notify,
    )
    if req.background:
        return await _launch_background_single(run_cfg, runtime_env.workspace_root)
    record, auto_bg = await execute_single_with_auto_background(
        run_cfg,
        on_started=lambda rec: _emit_tool_run_started(req.tool_call_id, rec),
    )
    return record, (job_entry_from_record(record, notified=False) if auto_bg else None)


def make_run_tool(runtime_env: RuntimeEnvironment | Callable[[], RuntimeEnvironment]) -> BaseTool:
    """Create the thin run_tool StructuredTool backed by L2 runtime execution."""
    initial_env = runtime_env() if callable(runtime_env) else runtime_env
    description = (
        "Run a registered computational tool through its tool.yml contract and record the run. "
        "Supports concurrent batches (`inputs=[{...}, ...]`, `max_concurrency`) and detached "
        "long-running execution (`background=True`). "
        f"Available tools: {', '.join(sorted(initial_env.registry.tools))}. "
        "Read the tool's SKILL.md before calling."
    )

    async def _run_tool(config: RunnableConfig, **kwargs: Any) -> ToolMessage | Command[Any]:
        req = RunToolInput.model_validate(kwargs)
        try:
            active_env = await asyncio.to_thread(runtime_env) if callable(runtime_env) else runtime_env
            record, job = await _dispatch_run(active_env, req, config)
        except ProtocolError as exc:
            extra_rec = exc.record if isinstance(exc, RuntimeExecutionError) else {}
            err = {**extra_rec, "ok": False, "error_code": exc.code, "message": exc.message, "next_step": exc.next_step}
            return ToolMessage(
                json.dumps(err, ensure_ascii=False),
                name="run_tool",
                tool_call_id=req.tool_call_id,
                status="error",
            )
        status = "error" if (not req.background and record.get("status") == "error") else "success"
        msg = ToolMessage(
            json.dumps(record, ensure_ascii=False),
            name="run_tool",
            tool_call_id=req.tool_call_id,
            status=status,
        )
        if job is not None:
            return Command(update={"background_jobs": {job["job_id"]: job}, "messages": [msg]})
        return msg

    return StructuredTool.from_function(
        name="run_tool",
        description=description,
        coroutine=_run_tool,
        args_schema=RunToolInput,
    )


def _make_check_run_tool(resolved_ws: Path) -> BaseTool:
    @lc_tool
    async def check_run(
        tool_call_id: Annotated[str, InjectedToolCallId],
        run_id: str | None = None,
    ) -> ToolMessage | Command[Any]:
        """Check status, progress, outputs, and recent log tail of a background run or batch.

        Args:
            run_id: Specific run_id or batch_id to inspect; omit to list recent runs and batches.
        """
        if not run_id:
            items = await asyncio.to_thread(list_recent_runs, resolved_ws)
            payload: dict[str, Any] = {"runs": items}
            if any(isinstance(item, Mapping) and item.get("status") not in TERMINAL_STATUSES for item in items):
                payload["completion_delivery"] = "auto_notify"
                payload["next_step"] = (
                    "Running background jobs notify this thread automatically when finished; "
                    "end your turn instead of polling check_run in a loop."
                )
            return ToolMessage(
                json.dumps(payload, ensure_ascii=False),
                name="check_run",
                tool_call_id=tool_call_id,
            )
        record = await asyncio.to_thread(reconcile_job, resolved_ws, run_id)
        if record is None:
            err = {"ok": False, "error_code": "RUN_NOT_FOUND", "message": f"No run or batch '{run_id}'."}
            return ToolMessage(
                json.dumps(err, ensure_ascii=False),
                name="check_run",
                tool_call_id=tool_call_id,
                status="error",
            )
        if record.get("status") in TERMINAL_STATUSES:
            msg = ToolMessage(json.dumps(record, ensure_ascii=False), name="check_run", tool_call_id=tool_call_id)
            await asyncio.to_thread(mark_notified, resolved_ws / "runs" / run_id)
            return Command(
                update={"background_jobs": {run_id: job_entry_from_record(record, notified=True)}, "messages": [msg]}
            )
        running_payload = {
            **record,
            "completion_delivery": "auto_notify",
            "next_step": (
                "Job is still running in a detached worker; end your turn now and wait for automatic "
                "completion notification instead of polling check_run again."
            ),
        }
        return ToolMessage(
            json.dumps(running_payload, ensure_ascii=False),
            name="check_run",
            tool_call_id=tool_call_id,
        )

    return check_run


def _make_cancel_run_tool(resolved_ws: Path) -> BaseTool:
    @lc_tool
    async def cancel_run(
        run_id: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> ToolMessage | Command[Any]:
        """Cancel a running background tool run or batch.

        Args:
            run_id: The run_id or batch_id to cancel.
        """
        record = await asyncio.to_thread(cancel_job, resolved_ws, run_id)
        if record is None:
            err = {"ok": False, "error_code": "RUN_NOT_FOUND", "message": f"No run or batch '{run_id}'."}
            return ToolMessage(
                json.dumps(err, ensure_ascii=False),
                name="cancel_run",
                tool_call_id=tool_call_id,
                status="error",
            )
        msg = ToolMessage(json.dumps(record, ensure_ascii=False), name="cancel_run", tool_call_id=tool_call_id)
        return Command(
            update={"background_jobs": {run_id: job_entry_from_record(record, notified=True)}, "messages": [msg]}
        )

    return cancel_run


class RunBackgroundCommandInput(BaseModel):
    """Pydantic schema for the run_background_command StructuredTool."""

    command: str = Field(
        description="Long-running shell command (e.g. a Python analysis script) to execute in a detached worker.",
    )
    cwd: str | None = Field(
        default=None,
        description="Optional working directory inside the workspace (virtual or relative path; defaults to workspace root).",
    )
    label: str | None = Field(
        default=None,
        description="Short suffix for the run directory name under /runs/.",
    )
    timeout_s: int = Field(
        default=3600,
        ge=10,
        le=86400,
        description="Maximum execution wall time in seconds before automatic termination (10..86400).",
    )
    tool_call_id: Annotated[str, InjectedToolCallId]


def _resolve_background_cwd(workspace_root: Path, raw_cwd: str | None) -> Path:
    resolved_ws = workspace_root.resolve()
    if raw_cwd is None or not raw_cwd.strip() or raw_cwd.strip() in {"/", "."}:
        return resolved_ws
    cleaned = raw_cwd.strip().replace("\\", "/")
    if cleaned.startswith("/"):
        cleaned = cleaned.lstrip("/")
    candidate = (resolved_ws / cleaned).resolve()
    if not candidate.is_relative_to(resolved_ws) or not candidate.is_dir():
        raise ProtocolError(
            "PATH_OUTSIDE_WORKSPACE",
            f"Background command cwd must be an existing directory inside workspace: {raw_cwd!r}",
            "Provide a relative or '/...' directory path inside the workspace root.",
        )
    return candidate


async def _execute_background_command(
    resolved_ws: Path,
    extra_roots: Mapping[str, Path] | None,
    config: RunnableConfig,
    kwargs: Mapping[str, Any],
) -> ToolMessage | Command[Any]:
    req = RunBackgroundCommandInput.model_validate(kwargs)
    if not req.command.strip():
        err = {
            "ok": False,
            "error_code": "INVALID_COMMAND",
            "message": "command must be a non-empty shell command.",
            "next_step": "Provide a non-empty command string.",
        }
        return ToolMessage(
            json.dumps(err, ensure_ascii=False), name="run_background_command", tool_call_id=req.tool_call_id, status="error"
        )
    if blocked := detect_unscoped_root_scan(req.command):
        err = {
            "ok": False,
            "error_code": "UNSCOPED_ROOT_SCAN",
            "message": blocked,
            "next_step": "Restrict searches to the workspace ('.') or explicit subdirectories.",
        }
        return ToolMessage(
            json.dumps(err, ensure_ascii=False), name="run_background_command", tool_call_id=req.tool_call_id, status="error"
        )
    try:
        resolved_cwd = await asyncio.to_thread(_resolve_background_cwd, resolved_ws, req.cwd)
        argv, env = await asyncio.to_thread(
            build_shell_argv_and_env, req.command, resolved_ws, extra_roots=extra_roots
        )
        shell_cfg = ShellBackgroundConfig(
            workspace_root=resolved_ws,
            command=req.command,
            argv=tuple(argv),
            env=env,
            cwd=resolved_cwd,
            label=req.label,
            thread_id=_thread_id_from_config(config),
            timeout_s=req.timeout_s,
            notify=_notify_target_from_config(config),
        )
        record = await asyncio.to_thread(launch_shell_background_job, shell_cfg)
    except (ProtocolError, OSError) as exc:
        code = exc.code if isinstance(exc, ProtocolError) else "WORKER_LAUNCH_FAILED"
        msg_text = exc.message if isinstance(exc, ProtocolError) else str(exc)
        next_step = exc.next_step if isinstance(exc, ProtocolError) else "Check shell availability and retry."
        err = {"ok": False, "error_code": code, "message": msg_text, "next_step": next_step}
        return ToolMessage(
            json.dumps(err, ensure_ascii=False), name="run_background_command", tool_call_id=req.tool_call_id, status="error"
        )
    job = job_entry_from_record(record, notified=False)
    msg = ToolMessage(
        json.dumps(record, ensure_ascii=False), name="run_background_command", tool_call_id=req.tool_call_id, status="success"
    )
    return Command(update={"background_jobs": {job["job_id"]: job}, "messages": [msg]})


def make_run_background_command_tool(
    workspace: Path,
    *,
    extra_roots: Mapping[str, Path] | None = None,
) -> BaseTool:
    """Create a workspace-confined detached background shell command tool with auto-wake notification."""
    resolved_ws = workspace.resolve()
    description = (
        "Launch a long-running custom shell command or analysis script in a detached background worker "
        "confined to the workspace. Returns a run_id immediately, logs output to /runs/<run_id>/run.log, "
        "and automatically wakes this thread on completion (use check_run/cancel_run to inspect or cancel; "
        "never poll with sleep/ps loops). For registered tools, use run_tool(..., background=True) instead."
    )

    async def _run_background_command(config: RunnableConfig, **kwargs: Any) -> ToolMessage | Command[Any]:
        return await _execute_background_command(resolved_ws, extra_roots, config, kwargs)

    return StructuredTool.from_function(
        name="run_background_command",
        description=description,
        coroutine=_run_background_command,
        args_schema=RunBackgroundCommandInput,
    )


def make_job_tools(workspace: Path) -> list[BaseTool]:
    """Build check_run and cancel_run tools bound to workspace via L2 runtime.jobs."""
    resolved_ws = workspace.resolve()
    return [_make_check_run_tool(resolved_ws), _make_cancel_run_tool(resolved_ws)]
