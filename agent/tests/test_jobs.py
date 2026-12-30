"""Tests for batch concurrency, detached background jobs, cancellation, wake, and middleware."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    add_notification_metadata,
    get_notification_metadata,
)
from langgraph.types import Command

from msryzen.deepagents_ext import BackgroundJobMiddleware, make_run_tool
from msryzen.models import NotifyTarget
from msryzen.protocol import ProtocolError, load_registry
from msryzen.protocol.compiler import _matches_extensions, _workspace_file
from msryzen.runtime import (
    RuntimeEnvironment,
    build_lineage,
    cancel_job,
    list_recent_runs,
    notify_agent_server,
    reconcile_job,
    resolve_concurrency,
    sweep_unnotified_jobs,
)
from msryzen.runtime._exec import _copy_entry
from msryzen.utils import (
    _is_protected_pgid,
    acquire_notify_lock,
    is_pid_alive,
    process_start_token,
    release_notify_lock,
    write_json_atomic,
)

FAKE = Path(__file__).parent / "fake_plugins"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    (tmp_path / "a.txt").write_text("a", encoding="utf-8")
    (tmp_path / "b.txt").write_text("b", encoding="utf-8")
    (tmp_path / "c.txt").write_text("c", encoding="utf-8")
    (tmp_path / "bad.csv").write_text("bad", encoding="utf-8")
    return tmp_path


def _make_tool(ws: Path):
    registry = load_registry(FAKE)
    runtime_env = RuntimeEnvironment(
        registry=registry,
        workspace_root=ws,
        locations={"fake-suite": str(FAKE / "fake-suite")},
        tools_root=ws / ".tools",
    )
    return make_run_tool(runtime_env), registry


def _wait_terminal(ws: Path, job_id: str, timeout_s: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = reconcile_job(ws, job_id)
        if last and last.get("status") in {"completed", "partial_error", "error", "cancelled"}:
            return last
        time.sleep(0.1)
    raise AssertionError(f"Job {job_id} did not reach terminal state within {timeout_s}s; last={last}")


def test_protocol_hardening_stdout_frontmatter_and_extensions(tmp_path: Path) -> None:
    shutil.copytree(FAKE, tmp_path / "p")
    tool_yml = tmp_path / "p" / "fake-suite" / "skills" / "fake" / "tool.yml"
    data = yaml.safe_load(tool_yml.read_text(encoding="utf-8"))

    for bad_stdout in ("/tmp/escape.txt", "../escape.txt", "", "   ", ".", "run.json", "run.log", "C:out.txt"):
        tool_yml.write_text(yaml.safe_dump(data | {"stdout": bad_stdout}), encoding="utf-8")
        with pytest.raises(ValueError):
            load_registry(tmp_path / "p", platform="linux-64")

    for bad_pattern in ("/etc/*", "../escape/*.txt", ""):
        tool_yml.write_text(yaml.safe_dump(data | {"outputs": [{"pattern": bad_pattern, "type": "dat"}]}), encoding="utf-8")
        with pytest.raises(ValueError):
            load_registry(tmp_path / "p", platform="linux-64")

    tool_yml.write_text(yaml.safe_dump(data), encoding="utf-8")
    skill_md = tmp_path / "p" / "fake-suite" / "skills" / "fake" / "SKILL.md"
    skill_md.write_text("# No frontmatter here\n", encoding="utf-8")
    with pytest.raises(ValueError, match="frontmatter"):
        load_registry(tmp_path / "p", platform="linux-64")

    assert _matches_extensions(Path("sample.mzML.gz"), {".mzml.gz"}) is True
    assert _matches_extensions(Path("sample.pep.xml"), {".pep.xml"}) is True
    assert _matches_extensions(Path("sample.xml"), {".pep.xml"}) is False
    assert _matches_extensions(Path("run1.d"), {".d"}) is True

    for bad_path in ("a\x00b.txt", "   ", "/", "."):
        with pytest.raises(ProtocolError) as exc_info:
            _workspace_file(bad_path, tmp_path, "Input")
        assert exc_info.value.code == "INVALID_INPUT"

    src_dir = tmp_path / "raw.d"
    src_dir.mkdir()
    (src_dir / "meta.bin").write_text("ok", encoding="utf-8")
    dst_dir = tmp_path / "copied.d"
    _copy_entry(src_dir, dst_dir)
    assert (dst_dir / "meta.bin").read_text(encoding="utf-8") == "ok"


def test_foreground_batch_concurrent_execution_and_lineage(ws: Path) -> None:
    tool, _ = _make_tool(ws)
    msg = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "b1",
                "args": {
                    "tool": "fake",
                    "inputs": [{"main": "a.txt"}, {"main": "b.txt"}, {"main": "c.txt"}],
                    "max_concurrency": 2,
                    "label": "demo",
                },
            },
            config={"configurable": {"thread_id": "t_batch"}},
        )
    )
    assert msg.status == "success"
    rec = json.loads(msg.content)
    assert rec["kind"] == "tool_batch" and rec["status"] == "completed"
    assert rec["total"] == 3 and rec["completed"] == 3 and rec["failed"] == 0
    assert rec["max_concurrency"] == 2 and len(rec["runs"]) == 3

    graph = build_lineage(ws, thread_id="t_batch").to_json_dict()
    assert len(graph["nodes"]) == 3
    assert all(n["batch_id"] == rec["batch_id"] for n in graph["nodes"])
    listed = list_recent_runs(ws)
    assert len(listed) == 1 and listed[0]["batch_id"] == rec["batch_id"]


def test_batch_validation_is_fail_closed_and_thread_division_works(ws: Path) -> None:
    tool, registry = _make_tool(ws)

    msg = asyncio.run(
        tool.ainvoke(
            {"type": "tool_call", "name": "run_tool", "id": "b0", "args": {"tool": "fake", "inputs": []}},
            config={"configurable": {"thread_id": "t1"}},
        )
    )
    assert msg.status == "error" and json.loads(msg.content)["error_code"] == "INVALID_INPUT"

    msg2 = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "b2",
                "args": {"tool": "fake", "inputs": [{"main": "a.txt"}, {"main": "bad.csv"}]},
            },
            config={"configurable": {"thread_id": "t1"}},
        )
    )
    assert msg2.status == "error" and json.loads(msg2.content)["error_code"] == "INVALID_INPUT"
    assert not (ws / "runs").exists()

    msg3 = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "b3",
                "args": {"tool": "fake", "inputs": [{"main": "a.txt"}], "max_concurrency": 0},
            },
            config={"configurable": {"thread_id": "t1"}},
        )
    )
    assert msg3.status == "error" and json.loads(msg3.content)["error_code"] == "INVALID_PARAM"

    conc, threads_auto = resolve_concurrency(registry.tools["fake"], 4, max_concurrency=2)
    assert conc == 2 and threads_auto == max(1, (os.cpu_count() or 2) // 2)
    conc2, threads_explicit = resolve_concurrency(registry.tools["fake"], 4, max_concurrency=2, threads_per_item=1)
    assert conc2 == 2 and threads_explicit == 1


def test_background_single_run_check_run_and_middleware_notification(ws: Path) -> None:
    tool, _ = _make_tool(ws)
    res = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "bg1",
                "args": {"tool": "fake", "inputs": {"main": "a.txt"}, "background": True, "label": "bg"},
            },
            config={"configurable": {"thread_id": "t_bg"}},
        )
    )
    assert isinstance(res, Command) and res.update is not None
    jobs_map = res.update["background_jobs"]
    run_id = next(iter(jobs_map))
    assert jobs_map[run_id]["status"] == "running" and jobs_map[run_id]["notified"] is False
    assert res.update["messages"][0].name == "run_tool"
    rec_body = json.loads(res.update["messages"][0].content)
    assert rec_body["completion_delivery"] == "auto_notify"

    mw = BackgroundJobMiddleware(ws)
    called: list[str] = []

    async def fake_handler(req: ToolCallRequest) -> ToolMessage:
        called.append(req.tool_call["name"])
        return ToolMessage(content="ran", name=req.tool_call["name"], tool_call_id="c")

    sleep_req = ToolCallRequest(
        tool_call={"name": "execute", "args": {"command": "sleep 90; echo done"}, "id": "s1", "type": "tool_call"},
        tool=None,
        state={"messages": [], "background_jobs": jobs_map},
        runtime=SimpleNamespace(),  # type: ignore[arg-type]  # test runtime stub
    )
    blocked = asyncio.run(mw.awrap_tool_call(sleep_req, fake_handler))
    assert isinstance(blocked, ToolMessage) and blocked.status == "error" and blocked.name == "execute"
    assert json.loads(blocked.content)["error_code"] == "BACKGROUND_WAIT_BLOCKED"
    assert called == []

    ls_req = ToolCallRequest(
        tool_call={"name": "execute", "args": {"command": "ls -la"}, "id": "s2", "type": "tool_call"},
        tool=None,
        state={"messages": [], "background_jobs": jobs_map},
        runtime=SimpleNamespace(),  # type: ignore[arg-type]  # test runtime stub
    )
    allowed = asyncio.run(mw.awrap_tool_call(ls_req, fake_handler))
    assert isinstance(allowed, ToolMessage) and allowed.content == "ran" and called == ["execute"]

    final = _wait_terminal(ws, run_id)
    assert final["status"] == "completed" and any(o["type"] == "dat" for o in final["outputs"])

    runtime = SimpleNamespace()
    update = asyncio.run(mw.abefore_model({"messages": [], "background_jobs": jobs_map}, runtime))  # type: ignore[arg-type]  # test runtime stub
    assert update is not None and len(update["messages"]) == 1
    meta = get_notification_metadata(update["messages"][0])
    assert meta is not None and meta["source"] == "background_job" and meta["data"]["job_id"] == run_id
    assert update["background_jobs"][run_id]["notified"] is True

    second = asyncio.run(mw.abefore_model({"messages": [], "background_jobs": update["background_jobs"]}, runtime))  # type: ignore[arg-type]  # test runtime stub
    assert second is None

    wake_msg = add_notification_metadata(
        HumanMessage(content="done"),
        source="background_job",
        data={"job_id": run_id, "status": "completed"},
    )
    dedup = asyncio.run(mw.abefore_agent({"messages": [wake_msg], "background_jobs": jobs_map}, runtime))  # type: ignore[arg-type]  # test runtime stub
    assert dedup is not None and dedup["background_jobs"][run_id]["notified"] is True and "messages" not in dedup

    after = asyncio.run(
        mw.aafter_model({"messages": [AIMessage(content="Working on it.")], "background_jobs": jobs_map}, runtime)  # type: ignore[arg-type]  # test runtime stub
    )
    assert after is not None and after["jump_to"] == "model" and len(after["messages"]) == 1


def test_background_batch_runs_detached_and_completes(ws: Path) -> None:
    tool, _ = _make_tool(ws)
    res = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "bgb1",
                "args": {
                    "tool": "fake",
                    "inputs": [{"main": "a.txt"}, {"main": "b.txt"}, {"main": "c.txt"}],
                    "background": True,
                    "max_concurrency": 2,
                },
            },
            config={"configurable": {"thread_id": "t_bgb"}},
        )
    )
    assert isinstance(res, Command) and res.update is not None
    batch_id = next(iter(res.update["background_jobs"]))
    final = _wait_terminal(ws, batch_id)
    assert final["kind"] == "tool_batch" and final["status"] == "completed" and final["completed"] == 3

    mw = BackgroundJobMiddleware(ws)
    check_tool = next(t for t in mw.tools if t.name == "check_run")
    check_res = asyncio.run(
        check_tool.ainvoke({"type": "tool_call", "name": "check_run", "id": "ck1", "args": {"run_id": batch_id}})
    )
    assert isinstance(check_res, Command) and check_res.update is not None
    assert check_res.update["background_jobs"][batch_id]["notified"] is True


def test_cancel_running_detached_job_and_worker_lost_reconciliation(ws: Path) -> None:
    tool, _ = _make_tool(ws)
    res = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "bg_cancel",
                "args": {"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"sleep": 10}, "background": True},
            },
            config={"configurable": {"thread_id": "t_cancel"}},
        )
    )
    assert isinstance(res, Command) and res.update is not None
    run_id = next(iter(res.update["background_jobs"]))

    child_pid = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        rec = reconcile_job(ws, run_id)
        if rec and rec.get("pid"):
            child_pid = int(rec["pid"])
            break
        time.sleep(0.05)

    assert child_pid is not None, "Expected detached worker to record child pid"
    cancelled = cancel_job(ws, run_id)
    assert cancelled is not None and cancelled["status"] == "cancelled"
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and is_pid_alive(child_pid):
        time.sleep(0.05)
    assert not is_pid_alive(child_pid)

    assert is_pid_alive(os.getpid(), expected_start_token="wrong-start-token") is False
    assert reconcile_job(ws, "../outside") is None
    assert cancel_job(ws, "../outside") is None

    dead_dir = ws / "runs" / "20260101-000000-lost"
    dead_dir.mkdir(parents=True)
    write_json_atomic(
        dead_dir / "run.json",
        {"protocol": 1, "kind": "tool_run", "run_id": dead_dir.name, "tool": "fake", "status": "running", "worker_pid": 999_999_999},
    )
    reconciled = reconcile_job(ws, dead_dir.name)
    assert reconciled is not None and reconciled["status"] == "error" and reconciled["error_code"] == "WORKER_LOST"

    if os.name != "nt":
        assert _is_protected_pgid(os.getpgrp()) is True
        assert _is_protected_pgid(1) is True


def test_foreground_all_failed_batch_returns_error_status_and_batch_cancel_cleans_up(ws: Path) -> None:
    tool, _ = _make_tool(ws)
    msg = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "bf1",
                "args": {"tool": "fake", "inputs": [{"main": "a.txt"}, {"main": "b.txt"}], "params": {"fail": True}},
            },
            config={"configurable": {"thread_id": "t_bf"}},
        )
    )
    assert msg.status == "error"
    rec = json.loads(msg.content)
    assert rec["kind"] == "tool_batch" and rec["status"] == "error" and rec["failed"] == 2

    res = asyncio.run(
        tool.ainvoke(
            {
                "type": "tool_call",
                "name": "run_tool",
                "id": "bg_bc",
                "args": {
                    "tool": "fake",
                    "inputs": [{"main": "a.txt"}, {"main": "b.txt"}, {"main": "c.txt"}],
                    "params": {"sleep": 10},
                    "background": True,
                    "max_concurrency": 2,
                },
            },
            config={"configurable": {"thread_id": "t_bg_bc"}},
        )
    )
    assert isinstance(res, Command) and res.update is not None
    batch_id = next(iter(res.update["background_jobs"]))
    time.sleep(0.3)
    cancelled = cancel_job(ws, batch_id)
    assert cancelled is not None and cancelled["status"] == "cancelled"
    assert cancelled["running"] == 0 and cancelled["pending"] == 0


def _start_mock_wake_server(
    get_status: list[int],
    post_status: list[int],
    posted: list[dict[str, Any]],
    thread_state: dict[str, Any],
) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # BaseHTTPRequestHandler signature
            return

        def do_GET(self) -> None:
            code = get_status[0]
            self.send_response(code)
            self.send_header("content-type", "application/json")
            self.end_headers()
            body = json.dumps({"thread_id": "t_wake", **thread_state}).encode() if code == 200 else b"{}"
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            raw = self.rfile.read(length)
            if raw:
                posted.append(json.loads(raw))
            self.send_response(post_status[0])
            self.end_headers()
            self.wfile.write(b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def test_idle_wake_respects_live_approval_mode_and_deduplicates(tmp_path: Path) -> None:
    posted: list[dict[str, Any]] = []
    thread_state = {"status": "idle", "metadata": {"approval_mode": "ask"}}
    server, api_url = _start_mock_wake_server([200], [200], posted, thread_state)
    try:
        job_dir = tmp_path / "r1"
        job_dir.mkdir()
        target = NotifyTarget(url=api_url, thread_id="t1", assistant_id="deepagent", approval_mode="yolo", job_id="r1")
        record = {"kind": "tool_run", "run_id": "r1", "tool": "fake", "status": "completed", "duration_s": 1.2, "outputs": []}

        notify_agent_server(job_dir, record, target)
        assert len(posted) == 1
        assert posted[0]["multitask_strategy"] == "reject"
        assert posted[0]["stream_resumable"] is True
        assert posted[0]["config"]["configurable"]["approval_mode"] == "ask"
        assert (job_dir / ".notified").exists()
        msg = posted[0]["input"]["messages"][0]
        assert msg["additional_kwargs"]["lc_source"] == "background_job"

        notify_agent_server(job_dir, record, target)
        assert len(posted) == 1

        (job_dir / ".notified").unlink()
        notify_agent_server(job_dir, {**record, "status": "cancelled"}, target)
        assert len(posted) == 1

        thread_state["status"] = "interrupted"
        notify_agent_server(job_dir, record, target)
        assert len(posted) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_sweep_unnotified_jobs_delivers_once_when_thread_becomes_idle(tmp_path: Path) -> None:
    posted: list[dict[str, Any]] = []
    thread_state = {"status": "interrupted", "metadata": {"approval_mode": "auto"}}
    server, api_url = _start_mock_wake_server([200], [200], posted, thread_state)

    ws = tmp_path / "ws"
    bg_dir = ws / "runs" / "20261217-120000-fake-bg"
    bg_dir.mkdir(parents=True)
    write_json_atomic(
        bg_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "mode": "background",
            "run_id": bg_dir.name,
            "tool": "fake",
            "thread_id": "t_sweep",
            "status": "completed",
            "duration_s": 5.0,
            "outputs": [],
        },
    )
    fg_dir = ws / "runs" / "20261217-120001-fake-fg"
    fg_dir.mkdir(parents=True)
    write_json_atomic(
        fg_dir / "run.json",
        {"protocol": 1, "kind": "tool_run", "run_id": fg_dir.name, "tool": "fake", "thread_id": "t_sweep", "status": "completed"},
    )
    child_dir = ws / "runs" / "20261217-120002-fake-child"
    child_dir.mkdir(parents=True)
    write_json_atomic(
        child_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "mode": "background",
            "batch_id": "b1",
            "run_id": child_dir.name,
            "tool": "fake",
            "thread_id": "t_sweep",
            "status": "completed",
        },
    )

    try:
        assert sweep_unnotified_jobs([ws], api_url=api_url) == 0
        assert not (bg_dir / ".notified").exists()

        thread_state["status"] = "idle"
        assert sweep_unnotified_jobs([ws], api_url=api_url) == 1
        assert len(posted) == 1 and (bg_dir / ".notified").exists()

        assert sweep_unnotified_jobs([ws], api_url=api_url) == 0
        assert len(posted) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_sweep_unnotified_jobs_not_starved_by_large_batch_children(tmp_path: Path) -> None:
    posted: list[dict[str, Any]] = []
    server, api_url = _start_mock_wake_server([200], [200], posted, {"status": "idle", "metadata": {}})
    ws = tmp_path / "ws"
    early_dir = ws / "runs" / "20261217-100000-fake-early"
    early_dir.mkdir(parents=True)
    write_json_atomic(
        early_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "mode": "background",
            "run_id": early_dir.name,
            "tool": "fake",
            "thread_id": "t_wake",
            "status": "completed",
            "duration_s": 1.0,
            "outputs": [],
        },
    )
    batch_id = "20261217-120000-fake-batch"
    batch_dir = ws / "runs" / batch_id
    batch_dir.mkdir(parents=True)
    write_json_atomic(
        batch_dir / "batch.json",
        {"protocol": 1, "kind": "tool_batch", "mode": "background", "batch_id": batch_id, "tool": "fake", "thread_id": "t_wake", "status": "completed"},
    )
    (batch_dir / ".notified").write_text("2026-12-17T12:00:01+00:00", encoding="utf-8")
    for idx in range(35):
        child = ws / "runs" / f"20261217-120001-fake-item{idx:02d}"
        child.mkdir(parents=True)
        write_json_atomic(
            child / "run.json",
            {"protocol": 1, "kind": "tool_run", "mode": "background", "batch_id": batch_id, "run_id": child.name, "tool": "fake", "thread_id": "t_wake", "status": "completed"},
        )
    try:
        assert sweep_unnotified_jobs([ws], api_url=api_url, limit_per_workspace=30) == 1
        assert len(posted) == 1
        assert posted[0]["metadata"] == {"source": "background_job_wake", "job_id": early_dir.name}
        assert (early_dir / ".notified").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_notify_lock_stale_reclaim_metadata_and_http_error_handling(tmp_path: Path) -> None:
    posted: list[dict[str, Any]] = []
    get_status = [200]
    post_status = [200]
    server, api_url = _start_mock_wake_server(get_status, post_status, posted, {"status": "idle", "metadata": {}})
    target = NotifyTarget(url=api_url, thread_id="t_wake", assistant_id="deepagent", job_id="r_lock")
    record = {"kind": "tool_run", "run_id": "r_lock", "tool": "fake", "status": "completed", "duration_s": 1.0, "outputs": []}
    try:
        d1 = tmp_path / "d1"
        d1.mkdir()
        (d1 / ".notify.lock").write_text("999", encoding="utf-8")
        assert notify_agent_server(d1, record, target) is False
        assert len(posted) == 0 and (d1 / ".notify.lock").exists() and not (d1 / ".notified").exists()

        stale_ts = time.time() - 120.0
        os.utime(d1 / ".notify.lock", (stale_ts, stale_ts))
        assert notify_agent_server(d1, record, target) is True
        assert len(posted) == 1
        assert posted[0]["metadata"] == {"source": "background_job_wake", "job_id": "r_lock"}
        assert (d1 / ".notified").exists() and not (d1 / ".notify.lock").exists()

        d2 = tmp_path / "d2"
        d2.mkdir()
        post_status[0] = 500
        assert notify_agent_server(d2, record, target) is False
        assert not (d2 / ".notified").exists() and not (d2 / ".notify.lock").exists()

        d3 = tmp_path / "d3"
        d3.mkdir()
        get_status[0] = 404
        assert notify_agent_server(d3, record, target) is False
        assert (d3 / ".notified").exists() and not (d3 / ".notify.lock").exists()

        d4 = tmp_path / "d4"
        d4.mkdir()
        get_status[0] = 200
        post_status[0] = 404
        assert notify_agent_server(d4, record, target) is False
        assert (d4 / ".notified").exists() and not (d4 / ".notify.lock").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_write_json_atomic_fsyncs_and_retries_permission_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "state.json"
    fsync_calls: list[int] = []
    replace_calls = 0
    real_fsync = os.fsync
    real_replace = os.replace

    def fake_fsync(fd: int) -> None:
        fsync_calls.append(fd)
        real_fsync(fd)

    def flaky_replace(src: Any, dst: Any) -> None:
        nonlocal replace_calls
        replace_calls += 1
        if replace_calls < 3:
            raise PermissionError("transient lock")
        real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", fake_fsync)
    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(time, "sleep", lambda _s: None)

    write_json_atomic(target, {"ok": True})
    assert len(fsync_calls) == 1
    assert replace_calls == 3
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": True}


def test_reconcile_dead_foreground_owner_and_dead_batch_children(ws: Path) -> None:
    fg_dir = ws / "runs" / "20260101-000001-fg-lost"
    fg_dir.mkdir(parents=True)
    write_json_atomic(
        fg_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "run_id": fg_dir.name,
            "tool": "fake",
            "status": "running",
            "owner_pid": 999_999_999,
            "owner_start_token": "dead",
        },
    )
    fg_rec = reconcile_job(ws, fg_dir.name)
    assert fg_rec is not None and fg_rec["status"] == "error" and fg_rec["error_code"] == "WORKER_LOST"

    live_dir = ws / "runs" / "20260101-000002-fg-live"
    live_dir.mkdir(parents=True)
    write_json_atomic(
        live_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "run_id": live_dir.name,
            "tool": "fake",
            "status": "running",
            "owner_pid": os.getpid(),
            "owner_start_token": process_start_token(os.getpid()),
        },
    )
    live_rec = reconcile_job(ws, live_dir.name)
    assert live_rec is not None and live_rec["status"] == "running"

    batch_id = "20260101-000003-fake-batch"
    batch_dir = ws / "runs" / batch_id
    c_done = ws / "runs" / "20260101-000003-fake-item1"
    c_run = ws / "runs" / "20260101-000003-fake-item2"
    c_pend = ws / "runs" / "20260101-000003-fake-item3"
    for d in (batch_dir, c_done, c_run, c_pend):
        d.mkdir(parents=True)
    write_json_atomic(c_done / "run.json", {"protocol": 1, "kind": "tool_run", "run_id": c_done.name, "batch_id": batch_id, "tool": "fake", "status": "completed", "outputs": []})
    write_json_atomic(c_run / "run.json", {"protocol": 1, "kind": "tool_run", "run_id": c_run.name, "batch_id": batch_id, "tool": "fake", "status": "running", "outputs": []})
    write_json_atomic(c_pend / "run.json", {"protocol": 1, "kind": "tool_run", "run_id": c_pend.name, "batch_id": batch_id, "tool": "fake", "status": "pending", "outputs": []})
    write_json_atomic(
        batch_dir / "batch.json",
        {
            "protocol": 1,
            "kind": "tool_batch",
            "batch_id": batch_id,
            "tool": "fake",
            "status": "running",
            "worker_pid": 999_999_999,
            "total": 3,
            "completed": 1,
            "failed": 0,
            "cancelled": 0,
            "running": 1,
            "pending": 1,
            "runs": [
                {"run_id": c_done.name, "status": "completed", "outputs": []},
                {"run_id": c_run.name, "status": "running", "outputs": []},
                {"run_id": c_pend.name, "status": "pending", "outputs": []},
            ],
        },
    )
    reconciled = reconcile_job(ws, batch_id)
    assert reconciled is not None and reconciled["status"] == "error" and reconciled["error_code"] == "WORKER_LOST"
    assert reconciled["completed"] == 1 and reconciled["failed"] == 2 and reconciled["running"] == 0 and reconciled["pending"] == 0
    assert [r["status"] for r in reconciled["runs"]] == ["completed", "error", "error"]
    assert json.loads((c_done / "run.json").read_text(encoding="utf-8"))["status"] == "completed"
    for child in (c_run, c_pend):
        saved = json.loads((child / "run.json").read_text(encoding="utf-8"))
        assert saved["status"] == "error" and saved["error_code"] == "WORKER_LOST" and saved.get("finished_at")


def test_foreground_batch_writes_initial_batch_json_and_tracks_cancellation(ws: Path) -> None:
    tool, _ = _make_tool(ws)
    seen_initial: list[dict[str, Any]] = []

    async def _run_and_cancel() -> None:
        task = asyncio.create_task(
            tool.ainvoke(
                {
                    "type": "tool_call",
                    "name": "run_tool",
                    "id": "fg_cancel",
                    "args": {
                        "tool": "fake",
                        "inputs": [{"main": "a.txt"}, {"main": "b.txt"}],
                        "params": {"sleep": 5},
                        "max_concurrency": 1,
                    },
                },
                config={"configurable": {"thread_id": "t_fg_cancel"}},
            )
        )
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            batches = list((ws / "runs").glob("*/batch.json")) if (ws / "runs").is_dir() else []
            if batches:
                data = json.loads(batches[0].read_text(encoding="utf-8"))
                if data.get("status") == "running":
                    seen_initial.append(data)
                    break
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run_and_cancel())
    assert len(seen_initial) == 1
    assert seen_initial[0]["owner_pid"] == os.getpid()
    batch_file = next((ws / "runs").glob("*/batch.json"))
    final = json.loads(batch_file.read_text(encoding="utf-8"))
    assert final["status"] == "cancelled" and final["cancelled"] == 2 and final["running"] == 0 and final["pending"] == 0


def test_cancel_job_never_kills_foreground_owner_pid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = tmp_path / "runs" / "fg-live"
    run_dir.mkdir(parents=True)
    write_json_atomic(
        run_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "run_id": "fg-live",
            "tool": "fake",
            "status": "running",
            "owner_pid": os.getpid(),
        },
    )
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr("msryzen.runtime.jobs.os.kill", lambda pid, sig: killed.append((pid, sig)) if sig != 0 else None)
    monkeypatch.setattr("msryzen.runtime.jobs.kill_process_tree", lambda pid, *a, **kw: killed.append((pid, -1)))
    rec = cancel_job(tmp_path, "fg-live")
    assert rec is not None and rec["status"] == "cancelled"
    assert not killed


def test_notify_lock_release_checks_owner_token(tmp_path: Path) -> None:
    lock_path = tmp_path / ".notify.lock"
    tok_a = acquire_notify_lock(tmp_path, ttl_s=60.0)
    assert tok_a is not None
    os.utime(lock_path, (time.time() - 120, time.time() - 120))
    tok_b = acquire_notify_lock(tmp_path, ttl_s=60.0)
    assert tok_b is not None and tok_b != tok_a
    release_notify_lock(tmp_path, tok_a)
    assert lock_path.exists() and lock_path.read_text(encoding="utf-8").strip() == tok_b
    release_notify_lock(tmp_path, tok_b)
    assert not lock_path.exists()
