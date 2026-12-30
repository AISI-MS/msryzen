"""Detached background worker (`python -m msryzen.runtime.worker <spec_path>`) and wake delivery."""
from __future__ import annotations

import json
import logging
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from ..models import NotifyTarget, WorkerBatchSpec, WorkerItemSpec
from ..utils import (
    acquire_notify_lock,
    now_iso,
    process_start_token,
    read_json,
    release_notify_lock,
    write_json_atomic,
)
from ._exec import FG_WAIT_FILENAME, clear_fg_wait, is_fg_wait_active
from .runner import SpawnOptions, finalize_run_record, spawn_and_wait_argv, summarize_batch

logger = logging.getLogger(__name__)

_DELIVERABLE_STATUSES: frozenset[str] = frozenset({"idle", "error"})
_HANDOFF_FIELDS: tuple[str, ...] = ("mode", "completion_delivery", "auto_backgrounded")
_NOTIFY_LOCK_TTL_S = 60.0
_RECORD_LOCK_TIMEOUT_S = 2.0
_RECORD_LOCK_POLL_S = 0.015
_WAKE_STREAM_OPTIONS: dict[str, Any] = {
    "stream_mode": ["values", "updates", "messages-tuple", "custom"],
    "stream_subgraphs": True,
    "stream_resumable": True,
}


def _cancel_requested(cancel_event: threading.Event, run_dir: Path, batch_cancel_marker: Path | None) -> bool:
    if cancel_event.is_set() or (run_dir / ".cancel").exists():
        return True
    return bool(batch_cancel_marker and batch_cancel_marker.exists())


def _spec_stdout(spec: WorkerItemSpec) -> str | None:
    if isinstance(spec.stdout, str) and spec.stdout:
        return spec.stdout
    val = (spec.model_extra or {}).get("stdout")
    return val if isinstance(val, str) and val else None


def _build_worker_spawn_options(
    item_spec: WorkerItemSpec,
    run_dir: Path,
    batch_cancel_marker: Path | None,
) -> SpawnOptions:
    stdout_file = _spec_stdout(item_spec)
    cancel_files = (run_dir / ".cancel", batch_cancel_marker) if batch_cancel_marker else (run_dir / ".cancel",)
    return SpawnOptions(
        argv=list(item_spec.argv),
        cwd=Path(item_spec.cwd) if item_spec.cwd else run_dir,
        env=dict(item_spec.env),
        log_path=run_dir / "run.log",
        stdout_path=(run_dir / stdout_file) if stdout_file else None,
        timeout_s=float(item_spec.timeout_s),
        cancel_files=cancel_files,
    )


def _acquire_notify_lock_retry(job_dir: Path, timeout_s: float = _RECORD_LOCK_TIMEOUT_S) -> str | None:
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        token = acquire_notify_lock(job_dir, ttl_s=_NOTIFY_LOCK_TTL_S)
        if token is not None or time.monotonic() >= deadline:
            return token
        time.sleep(_RECORD_LOCK_POLL_S)


def _merge_handoff_fields(record_path: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Preserve auto-background promotion fields written on disk by a foreground caller."""
    on_disk = read_json(record_path)
    if on_disk is None:
        return record
    if on_disk.get("mode") != "background" and not on_disk.get("auto_backgrounded"):
        return record
    merged = dict(record)
    for field in _HANDOFF_FIELDS:
        if field in on_disk:
            merged[field] = on_disk[field]
    return merged


def _promote_orphaned_foreground(job_dir: Path, record: dict[str, Any]) -> dict[str, Any]:
    """Promote mode to background when the foreground waiter process died mid-grace."""
    if not (job_dir / FG_WAIT_FILENAME).exists() or is_fg_wait_active(job_dir):
        return record
    clear_fg_wait(job_dir)
    return {
        **record,
        "mode": "background",
        "completion_delivery": "auto_notify",
        "auto_backgrounded": True,
    }


def _write_record_serialized(job_dir: Path, record_path: Path, record: dict[str, Any]) -> dict[str, Any]:
    # Serialize against foreground grace handoff via .notify.lock so promotions are never clobbered.
    lock_token = _acquire_notify_lock_retry(job_dir)
    try:
        merged = _promote_orphaned_foreground(job_dir, _merge_handoff_fields(record_path, record))
        write_json_atomic(record_path, merged)
        return merged
    finally:
        if lock_token is not None:
            release_notify_lock(job_dir, lock_token)


def _persist_job_record(
    run_dir: Path,
    run_json: Path,
    record: dict[str, Any],
    *,
    serialize: bool,
) -> dict[str, Any]:
    if serialize:
        return _write_record_serialized(run_dir, run_json, record)
    write_json_atomic(run_json, record)
    return record


def _mark_cancelled_before_start(
    run_dir: Path,
    run_json: Path,
    record: dict[str, Any],
    *,
    serialize: bool,
) -> dict[str, Any]:
    finished = now_iso()
    record.update(
        status="cancelled",
        error_code=None,
        error_message="Cancelled before start.",
        message="Cancelled before start.",
        cancelled_at=finished,
        finished_at=finished,
    )
    return _persist_job_record(run_dir, run_json, record, serialize=serialize)


def run_single_job(
    spec: WorkerItemSpec | Mapping[str, Any],
    cancel_event: threading.Event,
    *,
    batch_cancel_marker: Path | None = None,
) -> dict[str, Any]:
    """Execute one prepared tool run in a detached worker and update run.json atomically."""
    item_spec = spec if isinstance(spec, WorkerItemSpec) else WorkerItemSpec.model_validate(spec)
    run_dir = Path(item_spec.run_dir)
    run_json = run_dir / "run.json"
    serialize = batch_cancel_marker is None
    record = read_json(run_json) or {
        "protocol": 1,
        "kind": "tool_run",
        "run_id": item_spec.run_id or run_dir.name,
        "tool": item_spec.tool,
        "mode": "background",
    }
    if _cancel_requested(cancel_event, run_dir, batch_cancel_marker):
        return _mark_cancelled_before_start(run_dir, run_json, record, serialize=serialize)

    worker_pid = os.getpid()
    worker_token = process_start_token(worker_pid)

    def _on_spawn(pid: int, token: str | None) -> None:
        record.update(
            status="running", pid=pid, start_token=token, pid_start_token=token,
            worker_pid=worker_pid, worker_start_token=worker_token,
            started_at=record.get("started_at") or now_iso(),
        )
        merged = _persist_job_record(run_dir, run_json, record, serialize=serialize)
        record.update(merged)

    options = _build_worker_spawn_options(item_spec, run_dir, batch_cancel_marker)
    try:
        outcome = spawn_and_wait_argv(options, cancel_event=cancel_event, on_spawn=_on_spawn)
        record = finalize_run_record(record, item_spec, outcome)
    except (OSError, ValueError, RuntimeError) as exc:
        msg = f"Worker execution error: {exc}"
        record.update(
            status="error", error_code="EXECUTION_FAILED", error_message=msg, message=msg,
            next_step="Check plugin installation and run.log.", finished_at=now_iso(),
        )
    return _persist_job_record(run_dir, run_json, record, serialize=serialize)


def _load_batch_base(batch_spec: WorkerBatchSpec, batch_json: Path, max_workers: int) -> dict[str, Any]:
    batch_base = read_json(batch_json) or {
        "protocol": 1,
        "kind": "tool_batch",
        "batch_id": batch_spec.batch_id or batch_json.parent.name,
        "tool": batch_spec.tool,
        "thread_id": batch_spec.thread_id,
        "mode": "background",
        "max_concurrency": max_workers,
        "started_at": now_iso(),
    }
    batch_base["worker_pid"] = os.getpid()
    batch_base["worker_start_token"] = process_start_token(os.getpid())
    return batch_base


def _await_batch_future(
    fut: Future[tuple[int, dict[str, Any]]],
    idx: int,
    item_spec: WorkerItemSpec,
    item_records: list[dict[str, Any]],
    lock: threading.Lock,
) -> None:
    try:
        fut.result()
    except Exception as exc:  # isolation point: per batch item so batch.json always finalizes
        logger.exception("Batch item %s raised unexpectedly", idx)
        with lock:
            item_records[idx] = {
                "run_id": item_spec.run_id or Path(item_spec.run_dir).name,
                "status": "error",
                "error_code": "EXECUTION_FAILED",
                "error_message": str(exc),
                "message": str(exc),
                "outputs": [],
            }


def _write_batch_snapshot(
    batch_dir: Path,
    batch_json: Path,
    batch_base: dict[str, Any],
    item_records: list[dict[str, Any]],
    *,
    finished: bool,
) -> dict[str, Any]:
    snap = summarize_batch(batch_base, item_records, finished=finished)
    merged = _write_record_serialized(batch_dir, batch_json, snap)
    for field in _HANDOFF_FIELDS:
        if field in merged:
            batch_base[field] = merged[field]
    return merged


def run_batch_job(
    spec: WorkerBatchSpec | Mapping[str, Any],
    cancel_event: threading.Event,
) -> dict[str, Any]:
    """Execute a prepared batch concurrently in a detached worker and persist batch.json."""
    batch_spec = spec if isinstance(spec, WorkerBatchSpec) else WorkerBatchSpec.model_validate(spec)
    batch_dir = Path(batch_spec.batch_dir)
    batch_json = batch_dir / "batch.json"
    cancel_marker = batch_dir / ".cancel"
    max_workers = max(1, int(batch_spec.max_concurrency))
    batch_base = _load_batch_base(batch_spec, batch_json, max_workers)
    item_records: list[dict[str, Any]] = [
        {"run_id": item.run_id or Path(item.run_dir).name, "status": "pending", "outputs": []}
        for item in batch_spec.items
    ]
    lock = threading.Lock()
    # Skip emitting a running snapshot when cancellation was already requested before startup.
    if not cancel_event.is_set() and not cancel_marker.exists():
        _write_batch_snapshot(batch_dir, batch_json, batch_base, item_records, finished=False)

    def _run_index(idx: int, item_spec: WorkerItemSpec) -> tuple[int, dict[str, Any]]:
        with lock:
            if not cancel_event.is_set() and not cancel_marker.exists():
                item_records[idx]["status"] = "running"
                _write_batch_snapshot(batch_dir, batch_json, batch_base, item_records, finished=False)
        rec = run_single_job(item_spec, cancel_event, batch_cancel_marker=cancel_marker)
        with lock:
            item_records[idx] = rec
            if not cancel_event.is_set() and not cancel_marker.exists():
                _write_batch_snapshot(batch_dir, batch_json, batch_base, item_records, finished=False)
        return idx, rec

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        future_map = {pool.submit(_run_index, idx, item): idx for idx, item in enumerate(batch_spec.items)}
        for fut in as_completed(future_map):
            idx = future_map[fut]
            _await_batch_future(fut, idx, batch_spec.items[idx], item_records, lock)

    return _write_batch_snapshot(batch_dir, batch_json, batch_base, item_records, finished=True)


def format_notification_text(record: Mapping[str, Any]) -> str:
    """Build a concise single-line notification summary for a completed run or batch."""
    if record.get("kind") == "tool_batch":
        completed = record.get("completed", record.get("succeeded", 0))
        batch_id = record.get("batch_id", "unknown")
        tool = record.get("tool", "unknown")
        status = record.get("status", "unknown")
        return (
            f"Background batch `{batch_id}` ({tool}) finished with status "
            f"`{status}`: {completed}/{record.get('total', 0)} completed, "
            f"{record.get('failed', 0)} failed, {record.get('cancelled', 0)} cancelled. "
            f"Call check_run(run_id='{batch_id}') for full details."
        )
    out_paths = [o["path"] for o in record.get("outputs", []) if isinstance(o, Mapping) and "path" in o]
    err_msg = record.get("error_message") or record.get("message")
    detail = (
        f"outputs={out_paths}"
        if record.get("status") == "completed"
        else f"error={record.get('error_code')}: {err_msg}"
    )
    run_id = record.get("run_id", "unknown")
    tool = record.get("tool", "unknown")
    status = record.get("status", "unknown")
    return (
        f"Background run `{run_id}` ({tool}) finished with status "
        f"`{status}` in {record.get('duration_s', '?')}s ({detail})."
    )


def _write_notified_marker(run_dir: Path | None) -> None:
    if run_dir is None:
        return
    try:
        (run_dir / ".notified").write_text(now_iso(), encoding="utf-8")
    except OSError:
        pass


def _build_wake_payload(
    target: NotifyTarget,
    record: Mapping[str, Any],
    thread: Mapping[str, Any],
) -> dict[str, Any]:
    job_id = target.job_id or record.get("batch_id") or record.get("run_id")
    msg = {
        "type": "human",
        "content": format_notification_text(record),
        "additional_kwargs": {
            "lc_source": "background_job",
            "lc_data": {
                "job_id": job_id,
                "kind": record.get("kind", "tool_run"),
                "tool": record.get("tool"),
                "status": record.get("status"),
            },
        },
    }
    payload: dict[str, Any] = {
        "assistant_id": target.assistant_id or "deepagent",
        "input": {"messages": [msg]},
        "metadata": {"source": "background_job_wake", "job_id": job_id},
        "multitask_strategy": "reject",
        **_WAKE_STREAM_OPTIONS,
    }
    # Prefer live thread approval_mode so tightening policy is never downgraded by a stale job spec.
    thread_meta = thread.get("metadata") if isinstance(thread.get("metadata"), Mapping) else {}
    live_mode = thread_meta.get("approval_mode") if thread_meta else None
    effective_mode = live_mode if isinstance(live_mode, str) else target.approval_mode
    # Keep LangGraph step ceiling above ModelCallLimitMiddleware(run_limit=150) * middleware supersteps.
    wake_config: dict[str, Any] = {"recursion_limit": 2500}
    if effective_mode:
        wake_config["configurable"] = {"approval_mode": effective_mode}
    payload["config"] = wake_config
    return payload


def _post_wake_if_deliverable(
    run_dir: Path | None,
    record: Mapping[str, Any],
    target: NotifyTarget,
) -> bool:
    api_url = target.url.rstrip("/")
    job_id = target.job_id or record.get("batch_id") or record.get("run_id")
    try:
        with urllib.request.urlopen(f"{api_url}/threads/{target.thread_id}", timeout=5) as resp:
            thread = json.loads(resp.read().decode("utf-8"))
        if not isinstance(thread, dict) or thread.get("status") not in _DELIVERABLE_STATUSES:
            return False
        payload = _build_wake_payload(target, record, thread)
        req = urllib.request.Request(
            f"{api_url}/threads/{target.thread_id}/runs",
            data=json.dumps(payload).encode("utf-8"),
            headers={"content-type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            status_code = getattr(resp, "status", 200)
        if 200 <= status_code < 300:
            _write_notified_marker(run_dir)
            return True
        return False
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            # Deleted thread is permanent; mark notified so the periodic sweeper stops retrying.
            _write_notified_marker(run_dir)
        logger.debug("Skipped idle wake for background job %s (HTTP %s)", job_id, exc.code)
        return False
    except (OSError, ValueError, urllib.error.URLError):
        logger.debug("Skipped idle wake for background job %s", job_id)
        return False


def _coerce_notify_target(notify: NotifyTarget | Mapping[str, Any] | None) -> NotifyTarget | None:
    if notify is None:
        return None
    if isinstance(notify, NotifyTarget):
        return notify
    try:
        return NotifyTarget.model_validate(notify)
    except ValueError:
        return None


def notify_agent_server(
    run_dir: Path | None,
    record: Mapping[str, Any],
    notify: NotifyTarget | Mapping[str, Any] | None,
) -> bool:
    """Wake parent thread when idle/error and unnotified, guarded by a token-owned .notify.lock."""
    target = _coerce_notify_target(notify)
    if target is None or not target.url.strip() or not target.thread_id.strip():
        return False
    if record.get("status") == "cancelled":
        return False
    if run_dir is not None and (run_dir / ".notified").exists():
        return False
    lock_token = acquire_notify_lock(run_dir, ttl_s=_NOTIFY_LOCK_TTL_S) if run_dir is not None else None
    if run_dir is not None and lock_token is None:
        return False
    try:
        if run_dir is not None and ((run_dir / ".notified").exists() or is_fg_wait_active(run_dir)):
            return False
        return _post_wake_if_deliverable(run_dir, record, target)
    finally:
        if run_dir is not None and lock_token is not None:
            release_notify_lock(run_dir, lock_token)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for detached background job execution."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        return 2
    spec_path = Path(args[0])
    raw_spec = read_json(spec_path)
    if raw_spec is None:
        return 1

    cancel_event = threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        cancel_event.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)

    if raw_spec.get("kind") == "tool_batch":
        batch_spec = WorkerBatchSpec.model_validate(raw_spec)
        record = run_batch_job(batch_spec, cancel_event)
        job_dir = Path(batch_spec.batch_dir)
        notify_target = batch_spec.notify
    else:
        item_spec = WorkerItemSpec.model_validate(raw_spec)
        record = run_single_job(item_spec, cancel_event)
        job_dir = Path(item_spec.run_dir)
        notify_target = item_spec.notify

    notify_agent_server(job_dir, record, notify_target)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
