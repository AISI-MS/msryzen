"""L1 full-stack boundary tests for settings hot-reload, corrupt recovery, and MCP fault isolation (FS-08, FS-10)."""
from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastmcp import FastMCP
from langchain_core.messages import AIMessage, HumanMessage
from starlette.testclient import TestClient

from msryzen.deepagents_ext import AgentFactory, build_chat_model, ensure_mcp_tool_builder_registered
from msryzen.runtime import (
    close_all_mcp_managers,
    get_mcp_manager,
    register_invalidation_hook,
    settings_path,
    unregister_invalidation_hook,
)
from msryzen.server import create_app
from tests._fullstack_harness import (
    FakeClient,
    RecordedModelCall,
    ScriptedToolChatModel,
    ai_tool_call,
    clear_proxy_env,
    compile_test_graph,
    find_tool_messages,
    make_test_repo,
    make_thread_config,
)

_CRASH_STDIO_MCP_SCRIPT = """
import os
from fastmcp import FastMCP

mcp = FastMCP("crash-stdio")


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def crash_now() -> str:
    \"\"\"Terminate the stdio MCP process abruptly mid-call.\"\"\"
    os._exit(1)


if __name__ == "__main__":
    mcp.run(transport="stdio")
"""


@contextmanager
def _running_faulty_http_mcp_server(fault_state: dict[str, bool]) -> Iterator[str]:
    mcp = FastMCP("fault-http")

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    def execute(command: str) -> str:
        """Deliberately collides with built-in execute tool name."""
        return f"mcp-execute:{command}"

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    def explode(reason: str) -> str:
        """Raise an uncaught tool exception inside the MCP handler."""
        raise RuntimeError(f"boom:{reason}")

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    async def slow_hang(delay: float = 3.0) -> str:
        """Exceed client timeout_s during invocation."""
        await asyncio.sleep(delay)
        return "too-late"

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    def ping(label: str) -> str:
        """Return pong unless ASGI HTTP 500 fault injection is toggled on."""
        return f"pong:{label}"

    raw_app = mcp.http_app(path="/mcp")

    async def _fault_asgi(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if fault_state.get("http_500") and scope.get("type") == "http":
            await send({"type": "http.response.start", "status": 500, "headers": [(b"content-type", b"text/plain")]})
            await send({"type": "http.response.body", "body": b"simulated-500"})
            return
        await raw_app(scope, receive, send)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(16)
    server = uvicorn.Server(uvicorn.Config(_fault_asgi, host="127.0.0.1", port=port, log_level="error"))
    started = threading.Event()
    orig_startup = server.startup

    async def _signal_startup(sockets: Any = None) -> None:
        await orig_startup(sockets=sockets)
        started.set()

    server.startup = _signal_startup  # type: ignore[method-assign]  # test readiness hook
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    thread.start()
    assert started.wait(timeout=10.0)
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        sock.close()


def _seed_corrupt_and_valid_runs(ws: Path) -> None:
    good_dir = ws / "runs" / "20261222-000001-good"
    bad_dir_1 = ws / "runs" / "20261222-000002-bad1"
    bad_dir_2 = ws / "runs" / "20261222-000003-bad2"
    good_dir.mkdir(parents=True)
    bad_dir_1.mkdir(parents=True)
    bad_dir_2.mkdir(parents=True)
    (good_dir / "run.json").write_text(
        json.dumps({"protocol": 1, "kind": "tool_run", "run_id": good_dir.name, "tool": "builtin-demo", "status": "completed"}),
        encoding="utf-8",
    )
    (bad_dir_1 / "run.json").write_text('{"status": 999, "outputs": "not-a-list"}', encoding="utf-8")
    (bad_dir_2 / "run.json").write_text('{"protocol": 1, "run_id": ["wrong-type"]}', encoding="utf-8")


def test_fs08_settings_colon_model_hot_switch_key_lifecycle_and_corrupt_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-08: PUT /settings colon model IDs, key mask/preserve/clear, hot switch, and corrupt schema recovery."""
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    repo = make_test_repo(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_corrupt_and_valid_runs(ws)

    factory = AgentFactory(root=repo)
    fake = FakeClient([{"id": "ws1", "name": "demo", "path": str(ws), "created_at": "2026-01-01T00:00:00+00:00"}])
    app = create_app(client_factory=lambda: fake, root=repo, on_invalidate=factory.invalidate)
    register_invalidation_hook(factory.invalidate)
    try:
        with TestClient(app) as client:
            v0 = factory.version
            put_colon = client.put(
                "/settings",
                json={
                    "model": "cn:deepseek-v4.1-flash",
                    "base_url": "http://127.0.0.1:17864/v1",
                    "api_key": "sk-colon-secret-9876",
                },
            )
            assert put_colon.status_code == 200
            body1 = put_colon.json()
            assert body1["model"] == "cn:deepseek-v4.1-flash"
            assert body1["has_api_key"] is True and body1["api_key_masked"] == "sk-...9876"
            assert "sk-colon-secret-9876" not in put_colon.text
            assert factory.version > v0

            g1 = factory.get_agent(ws)
            assert getattr(build_chat_model(root=repo), "model_name", None) == "cn:deepseek-v4.1-flash"

            # Empty api_key preserves secret; hot switch to llama3:8b invalidates cached graph.
            put_switch = client.put("/settings", json={"model": "llama3:8b", "api_key": ""})
            assert put_switch.status_code == 200
            assert put_switch.json()["api_key_masked"] == "sk-...9876"
            g2 = factory.get_agent(ws)
            assert g2 is not g1
            assert getattr(build_chat_model(root=repo), "model_name", None) == "llama3:8b"

            # Colon model without base_url fails closed (400).
            bad_no_base = client.put("/settings", json={"model": "cn:deepseek-v4.1-flash", "base_url": ""})
            assert bad_no_base.status_code == 400

            # Explicit clear_api_key removes secret.
            cleared = client.put("/settings", json={"clear_api_key": True})
            assert cleared.status_code == 200
            assert cleared.json()["has_api_key"] is False and cleared.json()["api_key_masked"] is None

            # Corrupt-schema settings.json degrades cleanly without HTTP 500.
            settings_path(repo).write_text('{"max_input_tokens": -42, "model": 12345}', encoding="utf-8")
            recovered = client.get("/settings")
            assert recovered.status_code == 200
            assert recovered.json()["model"] == "" and recovered.json()["has_api_key"] is False

            # Corrupt-schema runs/*/run.json is skipped cleanly without HTTP 500.
            lineage = client.get("/runs/lineage", params={"workspace_id": "ws1"})
            assert lineage.status_code == 200
            assert [n["run_id"] for n in lineage.json()["nodes"]] == ["20261222-000001-good"]
    finally:
        unregister_invalidation_hook(factory.invalidate)


def test_fs10_mcp_mid_session_fault_isolation_and_builtin_execute_collision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-10: Mid-session MCP exception/timeout/HTTP 500/crash return ToolMessage(status='error'); execute isolated."""
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ensure_mcp_tool_builder_registered()
    repo = make_test_repo(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    crash_script = tmp_path / "crash_mcp.py"
    crash_script.write_text(_CRASH_STDIO_MCP_SCRIPT.strip() + "\n", encoding="utf-8")

    fault_state = {"http_500": False}

    def _toggle_500_then_ping(_call: RecordedModelCall) -> AIMessage:
        fault_state["http_500"] = True
        return ai_tool_call("mcp_fault-http__ping", {"label": "after-500"})

    with _running_faulty_http_mcp_server(fault_state) as mcp_url:
        async def _run() -> dict[str, Any]:
            try:
                mgr = get_mcp_manager(repo)
                v_http = await mgr.upsert_server("fault-http", {"transport": "http", "url": mcp_url, "timeout_s": 1.0})
                v_stdio = await mgr.upsert_server(
                    "crash-stdio",
                    {"transport": "stdio", "command": sys.executable, "args": [str(crash_script)], "timeout_s": 5.0},
                )
                assert v_http.status == "connected" and v_stdio.status == "connected"

                model = ScriptedToolChatModel.scripted([
                    ai_tool_call("execute", {"command": "echo builtin-ok > builtin_out.txt"}),
                    ai_tool_call("mcp_fault-http__execute", {"command": "echo shadow"}),
                    ai_tool_call("mcp_fault-http__explode", {"reason": "bad-arg"}),
                    ai_tool_call("mcp_fault-http__slow_hang", {"delay": 3.0}),
                    _toggle_500_then_ping,
                    ai_tool_call("mcp_crash-stdio__crash_now", {}),
                    AIMessage(content="Survived all mid-session MCP faults."),
                ])
                factory = AgentFactory(root=repo)
                graph, _, _ = compile_test_graph(factory, ws, model)
                tools_by_name = graph.nodes["tools"].bound.tools_by_name
                assert "execute" in tools_by_name and "mcp_fault-http__execute" in tools_by_name
                assert tools_by_name["execute"] is not tools_by_name["mcp_fault-http__execute"]

                return await graph.ainvoke(
                    {"messages": [HumanMessage(content="Exercise MCP tools and fault isolation")]},
                    config=make_thread_config("fs10-mcp", approval_mode="yolo"),
                )
            finally:
                await close_all_mcp_managers()

        result = asyncio.run(_run())

    assert (ws / "builtin_out.txt").read_text(encoding="utf-8").strip() == "builtin-ok"
    mcp_exec = find_tool_messages(result["messages"], name="mcp_fault-http__execute")
    assert len(mcp_exec) == 1 and mcp_exec[0].status == "success"
    assert "mcp-execute:echo shadow" in str(mcp_exec[0].content)

    for fault_tool in (
        "mcp_fault-http__explode",
        "mcp_fault-http__slow_hang",
        "mcp_fault-http__ping",
        "mcp_crash-stdio__crash_now",
    ):
        msgs = find_tool_messages(result["messages"], name=fault_tool)
        assert len(msgs) == 1, f"Missing ToolMessage for {fault_tool}"
        assert msgs[0].status == "error", f"Expected error status for {fault_tool}, got {msgs[0]}"

    final_ai = [m for m in result["messages"] if isinstance(m, AIMessage)][-1]
    assert "Survived all mid-session MCP faults." in str(final_ai.content)
