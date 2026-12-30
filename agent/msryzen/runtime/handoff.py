"""L2 foreground-to-background grace-window handoff over the detached worker runtime."""
from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..utils import (
    acquire_notify_lock,
    is_pid_alive,
    now_iso,
    read_json,
    release_notify_lock,
    write_json_atomic,
)
from ._exec import FG_WAIT_FILENAME, clear_fg_wait, is_fg_wait_active, write_fg_wait
from .jobs import cancel_job, launch_detached_worker, mark_notified, reconcile_record
from .runner import (
    TERMINAL_STATUSES,
    BatchExecutionConfig,
    RunExecutionConfig,
    RuntimeExecutionError,
    prepare_batch_items,
    prepare_item,
)

DEFAULT_AUTO_BACKGROUND_AFTER_S: float = 30.0
_FG_WAIT_FILENAME = FG_WAIT_FILENAME
_POLL_INTERVAL_S = 0.15
_LOCK_WAIT_TIMEOUT_S = 2.0
_LOCK_RETRY_S = 0.02
_NOTIFY_LOCK_TTL_S = 60.0

__all__ = [
    "DEFAULT_AUTO_BACKGROUND_AFTER_S",
    "clear_fg_wait",
    "execute_batch_with_auto_background",
    "execute_single_with_auto_background",
    "is_fg_wait_active",
    "write_fg_wait",
]


@dataclass(frozen=True)
class _PreparedLaunch:
    """Common prepared job metadata shared by single and batch grace-window handoff."""

    workspace: Path
    job_dir: Path
    record_path: Path
    initial_record: dict[str, Any]
    spec_payload: dict[str, Any]


def _mark_launch_failed(launch: _PreparedLaunch, exc: OSError) -> RuntimeExecutionError:
    clear_fg_wait(launch.job_dir)
    msg = f"Failed to launch detached worker: {exc}"
    failed = {
        **launch.initial_record,
        "status": "error",
        "error_code": "WORKER_LAUNCH_FAILED",
        "error_message": msg,
        "message": msg,
        "next_step": "Check permissions and disk space, then retry.",
        "finished_at": now_iso(),
    }
    write_json_atomic(launch.record_path, failed)
    return RuntimeExecutionError("WORKER_LAUNCH_FAILED", msg, failed["next_step"], record=failed)


async def _acquire_notify_lock_async(job_dir: Path, timeout_s: float = _LOCK_WAIT_TIMEOUT_S) -> str | None:
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        token = await asyncio.to_thread(acquire_notify_lock, job_dir, _NOTIFY_LOCK_TTL_S)
        if token is not None or time.monotonic() >= deadline:
            return token
        await asyncio.sleep(_LOCK_RETRY_S)


async def _resolve_terminal_record(launch: _PreparedLaunch) -> dict[str, Any]:
    on_disk = await asyncio.to_thread(read_json, launch.record_path)
    if on_disk is not None and on_disk.get("status") in TERMINAL_STATUSES:
        return on_disk
    reconciled = await asyncio.to_thread(reconcile_record, launch.job_dir, workspace_root=launch.workspace)
    return reconciled or on_disk or dict(launch.initial_record)


async def _finalize_foreground_return(launch: _PreparedLaunch) -> tuple[dict[str, Any], bool]:
    lock_token = await _acquire_notify_lock_async(launch.job_dir)
    try:
        final_record = await _resolve_terminal_record(launch)
        # Mark notified before clearing .fg_wait so neither worker nor sweeper emits a duplicate wake.
        await asyncio.to_thread(mark_notified, launch.job_dir)
        await asyncio.to_thread(clear_fg_wait, launch.job_dir)
        return final_record, False
    finally:
        if lock_token is not None:
            await asyncio.to_thread(release_notify_lock, launch.job_dir, lock_token)


async def _handoff_or_finish(
    launch: _PreparedLaunch,
    worker_pid: int,
    worker_token: str | None,
) -> tuple[dict[str, Any], bool]:
    lock_token = await _acquire_notify_lock_async(launch.job_dir)
    try:
        on_disk = await asyncio.to_thread(read_json, launch.record_path)
        is_terminal = on_disk is not None and on_disk.get("status") in TERMINAL_STATUSES
        if not is_terminal and not await asyncio.to_thread(
            is_pid_alive, worker_pid, expected_start_token=worker_token
        ):
            on_disk = await asyncio.to_thread(
                reconcile_record, launch.job_dir, workspace_root=launch.workspace
            ) or on_disk
            is_terminal = on_disk is not None and on_disk.get("status") in TERMINAL_STATUSES
        if is_terminal:
            assert on_disk is not None
            await asyncio.to_thread(mark_notified, launch.job_dir)
            await asyncio.to_thread(clear_fg_wait, launch.job_dir)
            return on_disk, False
        base = dict(on_disk) if on_disk is not None else dict(launch.initial_record)
        updated = {
            **base,
            "mode": "background",
            "completion_delivery": "auto_notify",
            "auto_backgrounded": True,
            "worker_pid": worker_pid,
            "worker_start_token": worker_token,
        }
        await asyncio.to_thread(write_json_atomic, launch.record_path, updated)
        await asyncio.to_thread(clear_fg_wait, launch.job_dir)
        return updated, True
    finally:
        if lock_token is not None:
            await asyncio.to_thread(release_notify_lock, launch.job_dir, lock_token)


async def _poll_during_grace(
    launch: _PreparedLaunch,
    worker_pid: int,
    worker_token: str | None,
    grace_s: float,
) -> bool:
    deadline = time.monotonic() + max(0.0, grace_s)
    while time.monotonic() < deadline:
        on_disk = await asyncio.to_thread(read_json, launch.record_path)
        if on_disk is not None and on_disk.get("status") in TERMINAL_STATUSES:
            return True
        if not await asyncio.to_thread(is_pid_alive, worker_pid, expected_start_token=worker_token):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        await asyncio.sleep(min(_POLL_INTERVAL_S, remaining))
    return False


def _persist_worker_pid(launch: _PreparedLaunch, worker_pid: int, worker_token: str | None) -> bool:
    deadline = time.monotonic() + 0.5
    lock_token: str | None = None
    while lock_token is None and time.monotonic() < deadline:
        lock_token = acquire_notify_lock(launch.job_dir, ttl_s=_NOTIFY_LOCK_TTL_S)
        if lock_token is None:
            time.sleep(_LOCK_RETRY_S)
    # Never overwrite the record if another writer (worker/cancel) currently holds .notify.lock.
    if lock_token is None:
        return False
    try:
        on_disk = read_json(launch.record_path) or dict(launch.initial_record)
        if on_disk.get("status") in TERMINAL_STATUSES:
            return False
        on_disk["worker_pid"] = worker_pid
        on_disk["worker_start_token"] = worker_token
        write_json_atomic(launch.record_path, on_disk)
        return True
    finally:
        release_notify_lock(launch.job_dir, lock_token)


async def _run_detached_with_grace(
    launch: _PreparedLaunch,
    *,
    auto_background_after_s: float,
    on_started: Callable[[dict[str, Any]], None] | None,
) -> tuple[dict[str, Any], bool]:
    spec_path = launch.job_dir / ".job_spec.json"
    worker_pid: int | None = None
    worker_token: str | None = None
    try:
        await asyncio.to_thread(write_fg_wait, launch.job_dir)
        try:
            await asyncio.to_thread(write_json_atomic, spec_path, launch.spec_payload)
            worker_pid, worker_token = await asyncio.to_thread(
                launch_detached_worker, spec_path, launch.job_dir, launch.workspace
            )
        except OSError as exc:
            raise await asyncio.to_thread(_mark_launch_failed, launch, exc) from None

        await asyncio.to_thread(_persist_worker_pid, launch, worker_pid, worker_token)
        if on_started is not None:
            on_started({**launch.initial_record, "worker_pid": worker_pid, "worker_start_token": worker_token})

        if await _poll_during_grace(launch, worker_pid, worker_token, auto_background_after_s):
            return await _finalize_foreground_return(launch)
        return await _handoff_or_finish(launch, worker_pid, worker_token)
    except asyncio.CancelledError:
        try:
            # Write .cancel immediately so a worker still spawning sees cancellation on startup.
            await asyncio.to_thread((launch.job_dir / ".cancel").write_text, now_iso(), "utf-8")
            if worker_pid is not None:
                await asyncio.to_thread(_persist_worker_pid, launch, worker_pid, worker_token)
            await asyncio.to_thread(cancel_job, launch.workspace, launch.job_dir.name)
        finally:
            await asyncio.to_thread(clear_fg_wait, launch.job_dir)
        raise


async def execute_single_with_auto_background(
    config: RunExecutionConfig,
    *,
    auto_background_after_s: float = DEFAULT_AUTO_BACKGROUND_AFTER_S,
    on_started: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Run a single tool via detached worker, handing off to background after grace window."""
    fg_config = RunExecutionConfig(
        runtime=config.runtime,
        tool_id=config.tool_id,
        inputs=config.inputs,
        params=config.params,
        extra_args=config.extra_args,
        label=config.label,
        thread_id=config.thread_id,
        mode="foreground",
        notify=config.notify,
        allow_hardlink=config.allow_hardlink,
    )
    item = await asyncio.to_thread(prepare_item, fg_config)
    spec = item.worker_spec
    if spec.notify is not None and not spec.notify.job_id:
        spec = spec.model_copy(update={"notify": spec.notify.model_copy(update={"job_id": item.run_dir.name})})
    launch = _PreparedLaunch(
        workspace=config.runtime.workspace_root.resolve(),
        job_dir=item.run_dir,
        record_path=item.run_dir / "run.json",
        initial_record=item.record,
        spec_payload=spec.to_json_dict(),
    )
    return await _run_detached_with_grace(
        launch,
        auto_background_after_s=auto_background_after_s,
        on_started=on_started,
    )


async def execute_batch_with_auto_background(
    config: BatchExecutionConfig,
    *,
    auto_background_after_s: float = DEFAULT_AUTO_BACKGROUND_AFTER_S,
    on_started: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Run a batch via detached worker, handing off to background after grace window."""
    fg_config = BatchExecutionConfig(
        runtime=config.runtime,
        tool_id=config.tool_id,
        batch_inputs=config.batch_inputs,
        params=config.params,
        extra_args=config.extra_args,
        label=config.label,
        thread_id=config.thread_id,
        mode="foreground",
        max_concurrency=config.max_concurrency,
        threads_per_item=config.threads_per_item,
        notify=config.notify,
        allow_hardlink=config.allow_hardlink,
    )
    prepared = await asyncio.to_thread(prepare_batch_items, fg_config)
    spec = prepared.worker_spec
    if spec.notify is not None and not spec.notify.job_id:
        spec = spec.model_copy(update={"notify": spec.notify.model_copy(update={"job_id": prepared.batch_dir.name})})
    launch = _PreparedLaunch(
        workspace=config.runtime.workspace_root.resolve(),
        job_dir=prepared.batch_dir,
        record_path=prepared.batch_dir / "batch.json",
        initial_record=prepared.batch_record,
        spec_payload=spec.to_json_dict(),
    )
    return await _run_detached_with_grace(
        launch,
        auto_background_after_s=auto_background_after_s,
        on_started=on_started,
    )
