"""Unit and integration tests for grace-window auto-background handoff."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from langchain_core.messages import ToolMessage
from langgraph.types import Command

import msryzen.deepagents_ext.tools as tools_mod
import msryzen.runtime.handoff as handoff_mod
from msryzen.deepagents_ext import make_run_tool
from msryzen.models import NotifyTarget
from msryzen.protocol import current_platform, load_registry
from msryzen.runtime import (
    BatchExecutionConfig,
    RunExecutionConfig,
    RuntimeEnvironment,
    execute_batch_with_auto_background,
    execute_single_with_auto_background,
    reconcile_record,
)
from msryzen.runtime.handoff import (
    clear_fg_wait,
    is_fg_wait_active,
    write_fg_wait,
)
from msryzen.utils import is_pid_alive, process_start_token, read_json, write_json_atomic

FAKE_PLUGINS = Path(__file__).parent / "fake_plugins"


def _make_runtime_env(tmp_path: Path, *, timeout_s: int = 30) -> tuple[Path, RuntimeEnvironment]:
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    plugins_copy = tmp_path / "plugins_copy"
    if not plugins_copy.exists():
        shutil.copytree(FAKE_PLUGINS, plugins_copy)
        tool_yml = plugins_copy / "fake-suite" / "skills" / "fake" / "tool.yml"
        spec_data = yaml.safe_load(tool_yml.read_text(encoding="utf-8"))
        spec_data["resources"] = {"timeout_s": timeout_s}
        tool_yml.write_text(yaml.safe_dump(spec_data), encoding="utf-8")
    registry = load_registry(plugins_copy, platform=current_platform())
    env = RuntimeEnvironment(
        registry=registry,
        workspace_root=ws,
        locations={"fake-suite": str(plugins_copy / "fake-suite")},
        tools_root=ws / ".tools",
    )
    return ws, env


def _start_fake_wake_server() -> tuple[ThreadingHTTPServer, dict[str, Any]]:
    state: dict[str, Any] = {"posted": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            body = {"status": "idle", "metadata": {"approval_mode": "auto"}}
            self.wfile.write(json.dumps(body).encode("utf-8"))

        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            state["posted"].append(json.loads(raw.decode("utf-8")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"run_id": "wake-1"}')

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


async def _wait_until(predicate: Callable[[], bool], timeout_s: float = 10.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"Condition was not met within {timeout_s}s")


def test_fast_single_run_completes_within_grace_without_wake(tmp_path: Path) -> None:
    ws, env = _make_runtime_env(tmp_path)
    (ws / "a.txt").write_text("fast", encoding="utf-8")
    server, state = _start_fake_wake_server()
    started_events: list[dict[str, Any]] = []
    try:
        api_url = f"http://127.0.0.1:{server.server_port}"
        notify = NotifyTarget(url=api_url, thread_id="th-fast", assistant_id="deepagent", approval_mode="auto")
        record, auto_bg = asyncio.run(
            execute_single_with_auto_background(
                RunExecutionConfig(
                    runtime=env,
                    tool_id="fake",
                    inputs={"main": "a.txt"},
                    label="fast",
                    thread_id="th-fast",
                    notify=notify,
                ),
                auto_background_after_s=5.0,
                on_started=started_events.append,
            )
        )
        run_dir = ws / "runs" / record["run_id"]
        assert auto_bg is False
        assert record["mode"] == "foreground"
        assert record["status"] == "completed"
        assert not (run_dir / ".fg_wait").exists()
        assert len(started_events) == 1
        assert started_events[0]["run_id"] == record["run_id"]
        assert started_events[0]["started_at"]

        async def _settle() -> None:
            worker_pid = started_events[0].get("worker_pid")
            worker_token = started_events[0].get("worker_start_token")
            await _wait_until(lambda: not is_pid_alive(worker_pid, expected_start_token=worker_token), timeout_s=5.0)

        asyncio.run(_settle())
        assert len(state["posted"]) == 0
    finally:
        server.shutdown()
        server.server_close()


def test_slow_single_run_auto_backgrounds_preserves_mode_and_wakes_once(tmp_path: Path) -> None:
    ws, env = _make_runtime_env(tmp_path)
    (ws / "slow.txt").write_text("slow", encoding="utf-8")
    server, state = _start_fake_wake_server()
    try:
        api_url = f"http://127.0.0.1:{server.server_port}"
        notify = NotifyTarget(url=api_url, thread_id="th-slow", assistant_id="deepagent", approval_mode="auto")

        async def _run() -> dict[str, Any]:
            rec, auto_bg = await execute_single_with_auto_background(
                RunExecutionConfig(
                    runtime=env,
                    tool_id="fake",
                    inputs={"main": "slow.txt"},
                    params={"sleep": 0.9},
                    label="slow1",
                    thread_id="th-slow",
                    notify=notify,
                ),
                auto_background_after_s=0.2,
            )
            assert auto_bg is True
            assert rec["status"] == "running"
            assert rec["mode"] == "background"
            assert rec["completion_delivery"] == "auto_notify"
            assert rec["auto_backgrounded"] is True

            run_dir = ws / "runs" / rec["run_id"]
            assert not (run_dir / ".fg_wait").exists()
            await _wait_until(
                lambda: (read_json(run_dir / "run.json") or {}).get("status") == "completed"
                and len(state["posted"]) >= 1,
                timeout_s=10.0,
            )
            # Wait for worker exit so any duplicate wake attempt would have completed.
            await _wait_until(
                lambda: not is_pid_alive(rec.get("worker_pid"), expected_start_token=rec.get("worker_start_token")),
                timeout_s=5.0,
            )
            return read_json(run_dir / "run.json") or {}

        final_on_disk = asyncio.run(_run())
        assert final_on_disk["status"] == "completed"
        assert final_on_disk["mode"] == "background"
        assert final_on_disk["auto_backgrounded"] is True
        assert final_on_disk["completion_delivery"] == "auto_notify"
        assert len(state["posted"]) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_slow_batch_run_auto_backgrounds_and_wakes_once(tmp_path: Path) -> None:
    ws, env = _make_runtime_env(tmp_path)
    (ws / "a.txt").write_text("a", encoding="utf-8")
    (ws / "b.txt").write_text("b", encoding="utf-8")
    server, state = _start_fake_wake_server()
    try:
        api_url = f"http://127.0.0.1:{server.server_port}"
        notify = NotifyTarget(url=api_url, thread_id="th-batch", assistant_id="deepagent", approval_mode="auto")

        async def _run() -> dict[str, Any]:
            rec, auto_bg = await execute_batch_with_auto_background(
                BatchExecutionConfig(
                    runtime=env,
                    tool_id="fake",
                    batch_inputs=[{"main": "a.txt"}, {"main": "b.txt"}],
                    params={"sleep": 0.6},
                    max_concurrency=1,
                    label="slowb",
                    thread_id="th-batch",
                    notify=notify,
                ),
                auto_background_after_s=0.2,
            )
            assert auto_bg is True
            assert rec["kind"] == "tool_batch"
            assert rec["status"] == "running"
            assert rec["mode"] == "background"
            assert rec["auto_backgrounded"] is True

            batch_dir = ws / "runs" / rec["batch_id"]
            assert not (batch_dir / ".fg_wait").exists()
            await _wait_until(
                lambda: (read_json(batch_dir / "batch.json") or {}).get("status") == "completed"
                and len(state["posted"]) >= 1,
                timeout_s=12.0,
            )
            await _wait_until(
                lambda: not is_pid_alive(rec.get("worker_pid"), expected_start_token=rec.get("worker_start_token")),
                timeout_s=5.0,
            )
            return read_json(batch_dir / "batch.json") or {}

        final_batch = asyncio.run(_run())
        assert final_batch["status"] == "completed"
        assert final_batch["mode"] == "background"
        assert final_batch["auto_backgrounded"] is True
        assert final_batch["completed"] == 2
        assert len(state["posted"]) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_cancel_during_grace_window_kills_worker_and_child_without_wake(tmp_path: Path) -> None:
    ws, env = _make_runtime_env(tmp_path)
    (ws / "cancel.txt").write_text("cancel", encoding="utf-8")
    server, state = _start_fake_wake_server()
    started_events: list[dict[str, Any]] = []
    try:
        api_url = f"http://127.0.0.1:{server.server_port}"
        notify = NotifyTarget(url=api_url, thread_id="th-cancel", assistant_id="deepagent", approval_mode="auto")

        async def _run_and_cancel() -> tuple[Path, int | None, str | None, int | None, str | None]:
            task = asyncio.create_task(
                execute_single_with_auto_background(
                    RunExecutionConfig(
                        runtime=env,
                        tool_id="fake",
                        inputs={"main": "cancel.txt"},
                        params={"sleep": 20.0},
                        label="cancelg",
                        thread_id="th-cancel",
                        notify=notify,
                    ),
                    auto_background_after_s=10.0,
                    on_started=started_events.append,
                )
            )
            await _wait_until(lambda: len(started_events) == 1, timeout_s=5.0)
            run_dir = ws / "runs" / started_events[0]["run_id"]
            await _wait_until(
                lambda: isinstance((read_json(run_dir / "run.json") or {}).get("pid"), int),
                timeout_s=5.0,
            )
            running_rec = read_json(run_dir / "run.json") or {}
            child_pid = running_rec.get("pid")
            child_token = running_rec.get("start_token")
            worker_pid = started_events[0].get("worker_pid")
            worker_token = started_events[0].get("worker_start_token")
            assert is_pid_alive(child_pid, expected_start_token=child_token)

            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            return run_dir, worker_pid, worker_token, child_pid, child_token

        run_dir, worker_pid, worker_token, child_pid, child_token = asyncio.run(_run_and_cancel())
        assert not is_pid_alive(worker_pid, expected_start_token=worker_token)
        assert not is_pid_alive(child_pid, expected_start_token=child_token)
        assert not (run_dir / ".fg_wait").exists()
        saved = reconcile_record(run_dir, workspace_root=ws)
        assert saved is not None and saved["status"] == "cancelled"
        assert len(state["posted"]) == 0
    finally:
        server.shutdown()
        server.server_close()


def test_fg_wait_helpers_handle_live_and_dead_pids(tmp_path: Path) -> None:
    assert is_fg_wait_active(tmp_path) is False
    write_fg_wait(tmp_path)
    assert is_fg_wait_active(tmp_path) is True
    clear_fg_wait(tmp_path)
    assert is_fg_wait_active(tmp_path) is False

    # Spawn a short-lived process, wait for exit, then write its dead PID into .fg_wait.
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_token = process_start_token(proc.pid)
    proc.wait(timeout=5)
    write_json_atomic(tmp_path / ".fg_wait", {"pid": proc.pid, "start_token": dead_token})
    assert is_fg_wait_active(tmp_path) is False

    # Mismatched start token on a live PID must also fail closed as inactive.
    write_json_atomic(tmp_path / ".fg_wait", {"pid": os.getpid(), "start_token": "0.000"})
    assert is_fg_wait_active(tmp_path) is False


def test_make_run_tool_returns_tool_message_or_command_and_emits_started_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws, env = _make_runtime_env(tmp_path)
    (ws / "a.txt").write_text("ok", encoding="utf-8")
    emitted: list[dict[str, Any]] = []
    monkeypatch.setattr(tools_mod, "get_stream_writer", lambda: emitted.append)

    run_tool = make_run_tool(env)
    fast_result = asyncio.run(
        run_tool.ainvoke(
            {"type": "tool_call", "name": "run_tool", "id": "tc-fast", "args": {"tool": "fake", "inputs": {"main": "a.txt"}}},
            config={"configurable": {"thread_id": "t-l3"}},
        )
    )
    assert isinstance(fast_result, ToolMessage)
    assert fast_result.status == "success"
    fast_payload = json.loads(str(fast_result.content))
    assert fast_payload["status"] == "completed"
    assert len(emitted) == 1
    assert emitted[0]["type"] == "tool_run_started"
    assert emitted[0]["tool_call_id"] == "tc-fast"
    assert emitted[0]["run_id"] == fast_payload["run_id"]
    assert emitted[0]["started_at"]

    # Force a short grace window so the slow foreground call auto-backgrounds into a Command update.
    orig_exec = handoff_mod.execute_single_with_auto_background

    async def _short_grace(cfg: RunExecutionConfig, **kwargs: Any) -> tuple[dict[str, Any], bool]:
        return await orig_exec(cfg, auto_background_after_s=0.15, on_started=kwargs.get("on_started"))

    monkeypatch.setattr(tools_mod, "execute_single_with_auto_background", _short_grace)
    slow_result = asyncio.run(
        run_tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "tc-slow",
                "args": {"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"sleep": 0.8}},
            },
            config={"configurable": {"thread_id": "t-l3"}},
        )
    )
    assert isinstance(slow_result, Command)
    update = slow_result.update
    assert isinstance(update, dict)
    assert len(update["messages"]) == 1
    msg = update["messages"][0]
    assert isinstance(msg, ToolMessage) and msg.status == "success"
    slow_payload = json.loads(str(msg.content))
    run_id = slow_payload["run_id"]
    assert slow_payload["auto_backgrounded"] is True
    assert slow_payload["mode"] == "background"
    assert run_id in update["background_jobs"]
    assert update["background_jobs"][run_id]["notified"] is False
    assert len(emitted) == 2 and emitted[1]["tool_call_id"] == "tc-slow" and emitted[1]["run_id"] == run_id

    # Wait for background worker to finish cleanly before tmp_path cleanup.
    run_dir = ws / "runs" / run_id
    asyncio.run(
        _wait_until(
            lambda: not is_pid_alive(
                slow_payload.get("worker_pid"),
                expected_start_token=slow_payload.get("worker_start_token"),
            ),
            timeout_s=10.0,
        )
    )
    assert (read_json(run_dir / "run.json") or {}).get("status") == "completed"


def test_orphaned_foreground_waiter_promotes_to_background_for_sweep(tmp_path: Path) -> None:
    """If the foreground server dies mid-grace, worker promotes run.json so sweeper can wake."""
    from msryzen.runtime.jobs import sweep_unnotified_jobs
    from msryzen.runtime.runner import prepare_item
    from msryzen.runtime.worker import run_single_job

    ws, env = _make_runtime_env(tmp_path)
    (ws / "a.txt").write_text("ok", encoding="utf-8")
    server, state = _start_fake_wake_server()
    try:
        base_url = f"http://127.0.0.1:{server.server_port}"
        cfg = RunExecutionConfig(
            runtime=env,
            tool_id="fake",
            inputs={"main": "a.txt"},
            params={"sleep": 0.05},
            thread_id="t-orphan",
            mode="foreground",
            notify=NotifyTarget(url=base_url, thread_id="t-orphan", assistant_id="deepagent"),
        )
        item = prepare_item(cfg)
        assert item.worker_spec.notify is not None
        spec = item.worker_spec.model_copy(
            update={"notify": item.worker_spec.notify.model_copy(update={"job_id": item.run_dir.name})}
        )
        write_json_atomic(item.run_dir / ".job_spec.json", spec.to_json_dict())
        # Simulate a dead foreground server leaving a stale .fg_wait marker.
        write_json_atomic(item.run_dir / ".fg_wait", {"pid": 99999999, "start_token": "dead"})

        rec = run_single_job(spec, threading.Event())
        assert rec["status"] == "completed"
        assert rec["mode"] == "background"
        assert rec["auto_backgrounded"] is True
        assert not (item.run_dir / ".fg_wait").exists()
        assert sweep_unnotified_jobs([ws], api_url=base_url) == 1
        assert len(state["posted"]) == 1
    finally:
        server.shutdown()
        server.server_close()

    # Legacy foreground run whose runner died gets an accurate foreground-specific message.
    dead_dir = ws / "runs" / "20261229-000000-fake-dead-fg"
    dead_dir.mkdir(parents=True)
    write_json_atomic(
        dead_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "run_id": dead_dir.name,
            "tool": "fake",
            "mode": "foreground",
            "status": "running",
            "pid": 99999999,
            "started_at": "2026-12-29T00:00:00+00:00",
        },
    )
    reconciled = reconcile_record(dead_dir, workspace_root=ws, include_log_tail=False)
    assert reconciled is not None
    assert reconciled["status"] == "error"
    assert reconciled["error_code"] == "WORKER_LOST"
    assert "Foreground runner" in reconciled["error_message"]


def test_pre_cancelled_batch_never_emits_running_and_persist_pid_respects_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from msryzen.runtime.handoff import _persist_worker_pid, _PreparedLaunch
    from msryzen.runtime.runner import prepare_batch_items
    from msryzen.runtime.worker import run_batch_job
    from msryzen.utils import acquire_notify_lock, release_notify_lock

    ws, env = _make_runtime_env(tmp_path)
    (ws / "a.txt").write_text("a", encoding="utf-8")
    (ws / "b.txt").write_text("b", encoding="utf-8")
    prepared = prepare_batch_items(
        BatchExecutionConfig(
            runtime=env,
            tool_id="fake",
            batch_inputs=[{"main": "a.txt"}, {"main": "b.txt"}],
            params={},
            max_concurrency=1,
            label="precancel",
            thread_id="th-precancel",
            mode="foreground",
        )
    )
    batch_dir = prepared.batch_dir
    batch_json = batch_dir / "batch.json"
    (batch_dir / ".cancel").write_text("now", encoding="utf-8")

    observed_statuses: list[str] = []
    real_write = write_json_atomic

    def _spy_write(path: Path, payload: Any) -> None:
        if path == batch_json and isinstance(payload, dict):
            observed_statuses.append(str(payload.get("status")))
        real_write(path, payload)

    monkeypatch.setattr("msryzen.runtime.worker.write_json_atomic", _spy_write)
    final = run_batch_job(prepared.worker_spec, threading.Event())
    assert final["status"] == "cancelled" and final["cancelled"] == 2
    assert "running" not in observed_statuses

    # Holding .notify.lock must prevent _persist_worker_pid from clobbering the record.
    lock_tok = acquire_notify_lock(batch_dir, ttl_s=30.0)
    assert lock_tok is not None
    try:
        launch = _PreparedLaunch(
            workspace=ws,
            job_dir=batch_dir,
            record_path=batch_json,
            initial_record={"status": "running"},
            spec_payload={},
        )
        assert _persist_worker_pid(launch, 424242, "tok") is False
        assert (read_json(batch_json) or {}).get("worker_pid") != 424242
    finally:
        release_notify_lock(batch_dir, lock_tok)
