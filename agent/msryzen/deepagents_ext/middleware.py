"""L3 BackgroundJobMiddleware: state sync, completion notifications, and sleep/poll guard."""
from __future__ import annotations

import asyncio
import json
import shlex
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, NotRequired, TypedDict, cast

from deepagents.middleware._utils import append_to_system_message
from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ContextT,
    ModelRequest,
    ModelResponse,
    ResponseT,
    ToolCallRequest,
    hook_config,
)
from langchain_core.messages import HumanMessage, ToolMessage, add_notification_metadata, get_notification_metadata
from langgraph.runtime import Runtime
from langgraph.types import Command

from ..runtime import RUNS_DIR, TERMINAL_STATUSES, format_notification_text, mark_notified, reconcile_job
from .approval import split_shell_segments
from .tools import job_entry_from_record, make_job_tools

NOTIFICATION_SOURCE = "background_job"
_IMMEDIATE_POLL_WINDOW_S = 5.0
_LIST_POLL_KEY = "__list__"
_SLEEP_WAIT_COMMANDS: frozenset[str] = frozenset({"sleep", "echo", "true", ":"})

BACKGROUND_JOBS_SYSTEM_PROMPT = (
    "## Background Jobs\n"
    "Long-running jobs launched via `run_tool(..., background=True)` or `run_background_command` execute "
    "in detached worker processes and automatically notify this thread upon completion.\n"
    "- For long-running custom scripts (>1-2 min), use `run_background_command` instead of backgrounding with `&` "
    "and polling via `sleep`/`ps`/`tail`.\n"
    "- After launching a background job, briefly report the run/batch ID to the user and end your turn "
    "so the thread returns to idle.\n"
    "- Do NOT call `check_run` immediately after launch and do NOT run shell `sleep` commands to wait.\n"
    "- Only call `check_run` when the user asks for status or after a completion notification arrives."
)


class BackgroundJob(TypedDict):
    """Tracked background tool run or batch in agent state."""

    job_id: str
    kind: Literal["tool_run", "tool_batch"]
    tool: str
    status: str
    started_at: str
    notified: bool


def _jobs_reducer(
    existing: dict[str, BackgroundJob] | None,
    update: dict[str, BackgroundJob],
) -> dict[str, BackgroundJob]:
    merged = dict(existing or {})
    merged.update(update)
    return merged


class BackgroundJobsState(AgentState[ResponseT]):
    """State channel persisting tracked background jobs across context compaction."""

    background_jobs: Annotated[NotRequired[dict[str, BackgroundJob]], _jobs_reducer]


def is_sleep_wait_command(command: str) -> bool:
    """Return True when command is purely a shell sleep/wait (e.g. `sleep 90; echo done`)."""
    if not isinstance(command, str) or not command.strip():
        return False
    segments = split_shell_segments(command)
    if not segments:
        return False
    has_sleep = False
    for seg in segments:
        try:
            tokens = shlex.split(seg.text, posix=True)
        except ValueError:
            return False
        if not tokens or tokens[0] not in _SLEEP_WAIT_COMMANDS:
            return False
        if tokens[0] == "sleep":
            has_sleep = True
    return has_sleep


def active_background_job_ids(state: Mapping[str, Any] | None) -> list[str]:
    """Return job IDs in agent state that are still running and unnotified."""
    if not isinstance(state, Mapping):
        return []
    jobs = state.get("background_jobs")
    if not isinstance(jobs, Mapping):
        return []
    return [
        str(job_id)
        for job_id, job in jobs.items()
        if isinstance(job, Mapping) and job.get("status") == "running" and not job.get("notified")
    ]


def is_blocked_background_wait(command: str, state: Mapping[str, Any] | None) -> bool:
    """Return True when execute(command) is a pure sleep wait while a background job is active."""
    return bool(active_background_job_ids(state)) and is_sleep_wait_command(command)


def is_blocked_sleep_or_poll(request: ToolCallRequest | Mapping[str, Any]) -> bool:
    """Skip HITL approval for pure sleep waits that BackgroundJobMiddleware rejects without executing."""
    if isinstance(request, Mapping):
        state = request.get("state")
        command = request.get("command")
        if command is None and isinstance(request.get("tool_call"), Mapping):
            args = request["tool_call"].get("args")
            command = args.get("command") if isinstance(args, Mapping) else None
    else:
        args = request.tool_call.get("args")
        command = args.get("command") if isinstance(args, Mapping) else None
        state = request.state
    return isinstance(command, str) and is_blocked_background_wait(command, state)


def _extract_check_run_call_targets(tail: Sequence[Any]) -> dict[str, str]:
    targets: dict[str, str] = {}
    for msg in tail:
        tool_calls = getattr(msg, "tool_calls", None)
        if not isinstance(tool_calls, Sequence):
            continue
        for call in tool_calls:
            if not isinstance(call, Mapping) or call.get("name") != "check_run":
                continue
            call_id = call.get("id")
            args = call.get("args")
            raw_id = args.get("run_id") if isinstance(args, Mapping) else None
            target = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else _LIST_POLL_KEY
            if isinstance(call_id, str) and call_id:
                targets[call_id] = target
    return targets


def _same_turn_check_run_targets(messages: Any) -> set[str]:
    """Return check_run targets already polled since the latest HumanMessage."""
    if not isinstance(messages, Sequence):
        return set()
    tail: list[Any] = []
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            break
        tail.append(msg)
    call_targets = _extract_check_run_call_targets(tail)
    return {
        call_targets.get(str(msg.tool_call_id), _LIST_POLL_KEY)
        for msg in tail
        if isinstance(msg, ToolMessage) and msg.name == "check_run"
    }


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


def _make_notification_message(record: Mapping[str, Any]) -> HumanMessage:
    job_id = str(record.get("batch_id") or record.get("run_id"))
    return add_notification_metadata(
        HumanMessage(content=format_notification_text(record)),
        source=NOTIFICATION_SOURCE,
        data={
            "job_id": job_id,
            "kind": record.get("kind", "tool_run"),
            "tool": record.get("tool"),
            "status": record.get("status"),
        },
    )


def _mark_job_notified(workspace: Path, job_id: str) -> None:
    if not job_id or "/" in job_id or "\\" in job_id or job_id in (".", "..") or "\x00" in job_id:
        return
    runs_root = (workspace / RUNS_DIR).resolve()
    run_dir = (runs_root / job_id).resolve()
    if run_dir.is_relative_to(runs_root) and run_dir != runs_root:
        mark_notified(run_dir)


class BackgroundJobMiddleware(AgentMiddleware[BackgroundJobsState[ResponseT], ContextT, ResponseT]):
    """Poll tracked background runs/batches on turn boundaries and inject completion notifications."""

    state_schema = BackgroundJobsState  # type: ignore[assignment]  # extends AgentState with background_jobs channel

    def __init__(self, workspace: Path) -> None:
        super().__init__()
        self._workspace = workspace.resolve()
        self.tools = make_job_tools(self._workspace)

    def _record_wake_notification(self, state: Mapping[str, Any]) -> dict[str, Any] | None:
        """Mark the job whose notification woke this run as notified so checks do not duplicate it."""
        messages = state.get("messages") or []
        if not messages:
            return None
        meta = get_notification_metadata(messages[-1])
        if not meta or meta.get("source") != NOTIFICATION_SOURCE:
            return None
        data = meta.get("data") or {}
        job_id = data.get("job_id")
        existing = (state.get("background_jobs") or {}).get(job_id) if isinstance(job_id, str) else None
        if not isinstance(job_id, str) or existing is None:
            return None
        _mark_job_notified(self._workspace, job_id)
        updated: BackgroundJob = {
            **existing,
            "status": str(data.get("status") or existing["status"]),
            "notified": True,
        }
        return {"background_jobs": {job_id: updated}}

    async def _apull(self, jobs: Mapping[str, BackgroundJob]) -> dict[str, Any]:
        pending = [job for job in jobs.values() if not job.get("notified")]
        if not pending:
            return {}
        observed = await asyncio.gather(
            *(asyncio.to_thread(reconcile_job, self._workspace, j["job_id"], include_log_tail=False) for j in pending)
        )
        updates: dict[str, BackgroundJob] = {}
        messages: list[HumanMessage] = []
        for job, record in zip(pending, observed, strict=True):
            if record is None:
                continue
            status = str(record.get("status", job["status"]))
            if status in TERMINAL_STATUSES:
                await asyncio.to_thread(_mark_job_notified, self._workspace, job["job_id"])
                updates[job["job_id"]] = cast("BackgroundJob", job_entry_from_record(record, notified=True))
                messages.append(_make_notification_message(record))
        result: dict[str, Any] = {}
        if updates:
            result["background_jobs"] = updates
        if messages:
            result["messages"] = messages
        return result

    def before_agent(self, state: BackgroundJobsState[ResponseT], runtime: Runtime[ContextT]) -> dict[str, Any] | None:
        return self._record_wake_notification(state)

    async def abefore_agent(
        self,
        state: BackgroundJobsState[ResponseT],
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        recorded = await asyncio.to_thread(self._record_wake_notification, state) or {}
        merged = {**(state.get("background_jobs") or {}), **recorded.get("background_jobs", {})}
        pulled = await self._apull(merged)
        combined_jobs = {**recorded.get("background_jobs", {}), **pulled.get("background_jobs", {})}
        out: dict[str, Any] = {}
        if combined_jobs:
            out["background_jobs"] = combined_jobs
        if pulled.get("messages"):
            out["messages"] = pulled["messages"]
        return out or None

    def before_model(self, state: BackgroundJobsState[ResponseT], runtime: Runtime[ContextT]) -> dict[str, Any] | None:
        return None

    async def abefore_model(
        self,
        state: BackgroundJobsState[ResponseT],
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        return await self._apull(state.get("background_jobs") or {}) or None

    def after_model(self, state: BackgroundJobsState[ResponseT], runtime: Runtime[ContextT]) -> dict[str, Any] | None:
        return None

    @hook_config(can_jump_to=["model"])
    async def aafter_model(
        self,
        state: BackgroundJobsState[ResponseT],
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        messages = state.get("messages") or []
        if not messages or getattr(messages[-1], "tool_calls", None):
            return None
        pulled = await self._apull(state.get("background_jobs") or {})
        if not pulled.get("messages"):
            return pulled or None
        return {**pulled, "jump_to": "model"}

    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT]:
        updated = append_to_system_message(request.system_message, BACKGROUND_JOBS_SYSTEM_PROMPT)
        return handler(request.override(system_message=updated))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        updated = append_to_system_message(request.system_message, BACKGROUND_JOBS_SYSTEM_PROMPT)
        return await handler(request.override(system_message=updated))

    def _guard_sleep_execute(
        self,
        args: Mapping[str, Any],
        state: Mapping[str, Any],
        call_id: str,
    ) -> ToolMessage | None:
        command = args.get("command")
        if not (isinstance(command, str) and is_blocked_background_wait(command, state)):
            return None
        payload = {
            "ok": False,
            "error_code": "BACKGROUND_WAIT_BLOCKED",
            "active_jobs": active_background_job_ids(state),
            "completion_delivery": "auto_notify",
            "message": (
                "Do not sleep to wait for running background jobs; blocking keeps the thread busy "
                "and delays automatic completion wake."
            ),
            "next_step": "Reply briefly to the user and end your turn so the thread returns to idle.",
        }
        return ToolMessage(
            json.dumps(payload, ensure_ascii=False),
            name="execute",
            tool_call_id=call_id,
            status="error",
        )

    def _guard_immediate_poll(
        self,
        args: Mapping[str, Any],
        state: Mapping[str, Any],
        call_id: str,
    ) -> ToolMessage | None:
        run_id = args.get("run_id")
        jobs = state.get("background_jobs") if isinstance(state, Mapping) else None
        job = jobs.get(run_id) if isinstance(run_id, str) and isinstance(jobs, Mapping) else None
        if not (isinstance(job, Mapping) and job.get("status") == "running" and not job.get("notified")):
            return None
        elapsed = _elapsed_seconds(job.get("started_at"))
        if elapsed is None or elapsed >= _IMMEDIATE_POLL_WINDOW_S:
            return None
        record = reconcile_job(self._workspace, run_id, include_log_tail=False)
        if record is None or record.get("status") != "running":
            return None
        payload = {
            "run_id": run_id,
            "status": "running",
            "elapsed_s": elapsed,
            "completion_delivery": "auto_notify",
            "next_step": (
                "Job was just launched and runs in a detached worker; end your turn now and wait "
                "for automatic completion notification."
            ),
        }
        return ToolMessage(json.dumps(payload, ensure_ascii=False), name="check_run", tool_call_id=call_id)

    def _is_poll_target_running(self, target: str, active_ids: Sequence[str]) -> bool:
        if target != _LIST_POLL_KEY:
            record = reconcile_job(self._workspace, target, include_log_tail=False)
            return record is not None and record.get("status") not in TERMINAL_STATUSES
        for job_id in active_ids:
            record = reconcile_job(self._workspace, job_id, include_log_tail=False)
            if record is not None and record.get("status") not in TERMINAL_STATUSES:
                return True
        return False

    def _guard_repeated_poll(
        self,
        args: Mapping[str, Any],
        state: Mapping[str, Any],
        call_id: str,
    ) -> ToolMessage | None:
        active_ids = active_background_job_ids(state)
        if not active_ids:
            return None
        raw_id = args.get("run_id")
        target = raw_id.strip() if isinstance(raw_id, str) and raw_id.strip() else _LIST_POLL_KEY
        if target not in _same_turn_check_run_targets(state.get("messages")):
            return None
        if not self._is_poll_target_running(target, active_ids):
            return None
        payload = {
            "ok": False,
            "error_code": "BACKGROUND_POLL_BLOCKED",
            "run_id": None if target == _LIST_POLL_KEY else target,
            "active_jobs": active_ids,
            "completion_delivery": "auto_notify",
            "message": (
                "Repeated check_run polling in the same turn is blocked while background job(s) are still running; "
                "completed jobs are delivered automatically."
            ),
            "next_step": "Stop calling check_run, reply briefly to the user, and end your turn so the thread returns to idle.",
        }
        return ToolMessage(
            json.dumps(payload, ensure_ascii=False),
            name="check_run",
            tool_call_id=call_id,
            status="error",
        )

    def _guard_tool_call(self, request: ToolCallRequest) -> ToolMessage | None:
        name = request.tool_call.get("name")
        args = request.tool_call.get("args")
        if not isinstance(args, Mapping):
            return None
        call_id = str(request.tool_call.get("id") or "")
        if name in {"execute", "run_background_command"}:
            return self._guard_sleep_execute(args, request.state, call_id)
        if name == "check_run":
            return self._guard_repeated_poll(args, request.state, call_id) or self._guard_immediate_poll(
                args, request.state, call_id
            )
        return None

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        blocked = self._guard_tool_call(request)
        if blocked is not None:
            return blocked
        return handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        blocked = await asyncio.to_thread(self._guard_tool_call, request)
        if blocked is not None:
            return blocked
        return await handler(request)
