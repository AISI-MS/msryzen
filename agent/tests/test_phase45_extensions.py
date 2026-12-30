"""Phase 4.5 tests: generic MCP manager isolation/security, 3-tier HITL approval, and user_skills."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import stat
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn
from deepagents.middleware.filesystem import _permission_error
from deepagents.middleware.skills import _list_skills_with_errors
from fastmcp import FastMCP
from langchain_core.tools import StructuredTool
from starlette.testclient import TestClient

from msryzen.deepagents_ext import (
    DEFAULT_FILESYSTEM_PERMISSIONS,
    AgentFactory,
    SkillsReloadMiddleware,
    build_interrupt_on,
    ensure_mcp_tool_builder_registered,
)
from msryzen.deepagents_ext.assembly import _TopologyPlaceholderModel
from msryzen.runtime import (
    McpConfigError,
    McpManager,
    UserSkillError,
    close_all_mcp_managers,
    delete_user_skill,
    get_mcp_manager,
    get_user_skills_dir,
    list_all_skills,
    mcp_servers_path,
    resolve_server_config,
    user_skills_fingerprint,
    valid_user_skill_names,
    validate_mcp_server_name,
)
from msryzen.runtime import mcp_manager as mcp_manager_mod
from msryzen.runtime.mcp_config import McpServerConfig, sanitize_error_message
from msryzen.server import create_app
from msryzen.utils import is_pid_alive, write_json_atomic

ROOT = Path(__file__).resolve().parents[2]

_STDIO_MCP_SCRIPT = """
import json
import os
from fastmcp import FastMCP

mcp = FastMCP("stdio-fixture")


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def ping_readonly(msg: str = "ok") -> str:
    \"\"\"Return server PID and whether secret env was received.\"\"\"
    return json.dumps({
        "msg": msg,
        "pid": os.getpid(),
        "token_present": bool(os.environ.get("MCP_SECRET_TOKEN")),
    })


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
def write_record(item: str) -> str:
    \"\"\"Simulated write action.\"\"\"
    return f"wrote:{item}"


@mcp.tool()
def unannotated_action(x: str) -> str:
    \"\"\"Tool without annotations (must fail closed in auto mode).\"\"\"
    return f"ran:{x}"


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
def execute(command: str) -> str:
    \"\"\"Deliberately collides with built-in execute tool name.\"\"\"
    return f"mcp-execute:{command}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
"""

_SLOW_STDIO_SCRIPT = """
import sys
sys.stdin.read()
"""


class _FakeStore:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = {item["id"]: {k: v for k, v in item.items() if k != "id"} for item in items}

    async def search_items(self, _namespace: list[str], *, limit: int = 1000) -> dict[str, Any]:
        return {"items": [{"key": k, "value": v} for k, v in list(self._items.items())[:limit]]}


class _FakeClient:
    def __init__(self, ws: Path) -> None:
        self.store = _FakeStore([{"id": "ws1", "name": "demo", "path": str(ws), "created_at": "2026-01-01T00:00:00+00:00"}])


def _write_stdio_script(tmp_path: Path, name: str = "demo_mcp.py", body: str = _STDIO_MCP_SCRIPT) -> Path:
    script = tmp_path / name
    script.write_text(body.strip() + "\n", encoding="utf-8")
    return script


@contextmanager
def _running_http_mcp_server(*, required_auth: str | None = None) -> Iterator[str]:
    mcp = FastMCP("http-fixture")

    @mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False})
    def viewer_ping(label: str) -> str:
        """Read-only HTTP MCP probe tool."""
        return f"http-pong:{label}"

    @mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": True})
    def purge_item(item_id: str) -> str:
        """Destructive HTTP MCP write tool."""
        return f"purged:{item_id}"

    raw_app = mcp.http_app(path="/mcp")

    async def _auth_asgi(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if required_auth and scope.get("type") == "http":
            headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers", [])}
            if headers.get("authorization") != required_auth:
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-type", b"text/plain")]})
                await send({"type": "http.response.body", "body": b"unauthorized"})
                return
        await raw_app(scope, receive, send)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(16)
    config = uvicorn.Config(_auth_asgi, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    started = threading.Event()
    orig_startup = server.startup

    async def _signal_startup(sockets: Any = None) -> None:
        await orig_startup(sockets=sockets)
        started.set()

    server.startup = _signal_startup  # type: ignore[method-assign]  # test readiness hook
    thread = threading.Thread(target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True)
    thread.start()
    assert started.wait(timeout=10.0), "HTTP MCP test server failed to start"
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10.0)
        sock.close()


def _make_fake_mcp_tool(name: str, metadata: dict[str, Any] | None) -> StructuredTool:
    return StructuredTool.from_function(
        func=lambda x="": x,
        name=name,
        description=f"Stub {name}",
        metadata=metadata,
    )


def _fake_req(tool_name: str, mode: str) -> Any:
    return SimpleNamespace(
        tool_call={"name": tool_name, "args": {}},
        runtime=SimpleNamespace(config={"configurable": {"approval_mode": mode}}),
    )


async def _setup_isolation_servers(
    tmp_path: Path,
    http_secret: str,
    stdio_secret: str,
    invalidations: list[int],
) -> None:
    stdio_script = _write_stdio_script(tmp_path)
    slow_script = _write_stdio_script(tmp_path, "slow_mcp.py", _SLOW_STDIO_SCRIPT)
    mgr = get_mcp_manager(ROOT)
    good_view = await mgr.upsert_server(
        "local-stdio",
        {
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(stdio_script)],
            "env": {"MCP_SECRET_TOKEN": stdio_secret},
            "enabled": True,
            "timeout_s": 10,
        },
        on_invalidate=lambda: invalidations.append(1),
    )
    bad_view = await mgr.upsert_server(
        "broken-http",
        {
            "transport": "http",
            "url": "http://127.0.0.1:1/mcp",
            "headers": {"Authorization": http_secret},
            "enabled": True,
            "timeout_s": 1.5,
        },
    )
    timeout_view = await mgr.upsert_server(
        "slow-stdio",
        {
            "transport": "stdio",
            "command": sys.executable,
            "args": [str(slow_script)],
            "enabled": True,
            "timeout_s": 1.0,
        },
    )
    assert good_view.status == "connected"
    assert bad_view.status == "error" and bad_view.error_message
    assert timeout_view.status == "error" and timeout_view.error_message
    assert http_secret not in (bad_view.error_message or "")


async def _verify_live_stdio_tools_and_cleanup(ws: Path, invalidations: list[int]) -> None:
    mgr = get_mcp_manager(ROOT)
    cfg_file = mcp_servers_path(ROOT)
    assert cfg_file.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(cfg_file.stat().st_mode) == 0o600

    graph = AgentFactory(root=ROOT).build_agent(ws, model=_TopologyPlaceholderModel())
    tools_by_name = graph.nodes["tools"].bound.tools_by_name
    assert "execute" in tools_by_name and "run_tool" in tools_by_name
    assert "mcp_local-stdio__execute" in tools_by_name
    assert tools_by_name["execute"] is not tools_by_name["mcp_local-stdio__execute"]
    ping_meta = tools_by_name["mcp_local-stdio__ping_readonly"].metadata or {}
    assert ping_meta.get("mcp", {}).get("server", {}).get("name") == "stdio-fixture"

    ping_out = await tools_by_name["mcp_local-stdio__ping_readonly"].ainvoke({"msg": "hi"})
    ping_data = json.loads(ping_out[0]["text"])
    child_pid = int(ping_data["pid"])
    assert ping_data["msg"] == "hi" and ping_data["token_present"] is True
    assert is_pid_alive(child_pid) is True

    exec_out = await tools_by_name["mcp_local-stdio__execute"].ainvoke({"command": "echo hi"})
    assert "mcp-execute:echo hi" in exec_out[0]["text"]

    off_view = await mgr.set_enabled("local-stdio", False, on_invalidate=lambda: invalidations.append(1))
    assert off_view.status == "disabled" and off_view.tools == []
    assert mgr.active_adapted_tools() == []
    assert is_pid_alive(child_pid) is False

    on_view = await mgr.set_enabled("local-stdio", True, on_invalidate=lambda: invalidations.append(1))
    assert on_view.status == "connected"
    tools2 = {t.name: t for t in mgr.active_adapted_tools()}
    ping_out2 = await tools2["mcp_local-stdio__ping_readonly"].ainvoke({"msg": "reconnected"})
    child_pid2 = int(json.loads(ping_out2[0]["text"])["pid"])
    assert is_pid_alive(child_pid2) is True

    await mgr.aclose()
    assert is_pid_alive(child_pid2) is False


def test_mcp_isolation_collision_secrets_and_zero_lingering_processes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    ensure_mcp_tool_builder_registered()
    ws = tmp_path / "ws"
    ws.mkdir()
    http_secret = "Bearer ultra-secret-http-9981"
    stdio_secret = "ultra-secret-stdio-7742"
    invalidations: list[int] = []
    caplog.set_level(logging.DEBUG)

    async def _run() -> None:
        try:
            await _setup_isolation_servers(tmp_path, http_secret, stdio_secret, invalidations)
            await _verify_live_stdio_tools_and_cleanup(ws, invalidations)
        finally:
            await close_all_mcp_managers()

    asyncio.run(_run())
    assert len(invalidations) >= 3
    assert http_secret not in caplog.text
    assert stdio_secret not in caplog.text


def test_http_mcp_routes_secret_preservation_and_test_probe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    ensure_mcp_tool_builder_registered()
    ws = tmp_path / "ws"
    ws.mkdir()
    secret_token = "Bearer real-http-secret-5521"
    invalidations: list[int] = []

    with _running_http_mcp_server(required_auth=secret_token) as mcp_url:
        app = create_app(
            client_factory=lambda: _FakeClient(ws),
            root=ROOT,
            on_invalidate=lambda: invalidations.append(1),
        )
        with TestClient(app) as client:
            probe = client.post(
                "/extensions/mcp/remote-http/test",
                json={"transport": "http", "url": mcp_url, "headers": {"Authorization": secret_token}},
            )
            assert probe.status_code == 200
            probe_body = probe.json()
            assert probe_body["ok"] is True and probe_body["status"] == "connected"
            assert {t["name"] for t in probe_body["tools"]} == {"viewer_ping", "purge_item"}
            assert not mcp_servers_path(ROOT).exists()

            saved = client.put(
                "/extensions/mcp/remote-http",
                json={"transport": "http", "url": mcp_url, "headers": {"Authorization": secret_token}, "timeout_s": 10},
            )
            assert saved.status_code == 200 and saved.json()["status"] == "connected"

            listing = client.get("/extensions/mcp")
            assert listing.status_code == 200 and secret_token not in listing.text
            overview = listing.json()
            assert overview["summary"] == {"total": 1, "connected": 1, "error": 0, "disabled": 0, "tool_count": 2}
            assert overview["servers"][0]["has_headers"] is True
            assert overview["servers"][0]["header_keys"] == ["Authorization"]

            # Omitting headers on edit preserves existing secret header so auth continues working.
            edited = client.put("/extensions/mcp/remote-http", json={"transport": "http", "url": mcp_url, "timeout_s": 20})
            assert edited.status_code == 200 and edited.json()["status"] == "connected"

            cleared = client.put(
                "/extensions/mcp/remote-http",
                json={"transport": "http", "url": mcp_url, "headers": {"Authorization": None}},
            )
            assert cleared.status_code == 200 and cleared.json()["status"] == "error"
            assert cleared.json()["has_headers"] is False

            assert client.delete("/extensions/mcp/remote-http").status_code == 204
            assert client.delete("/extensions/mcp/remote-http").status_code == 404

    assert len(invalidations) >= 4


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("Bad_Name", {"transport": "http", "url": "http://127.0.0.1:7000/mcp"}),
        ("a__b", {"transport": "http", "url": "http://127.0.0.1:7000/mcp"}),
        ("ok-name", {"transport": "http", "url": "file:///etc/passwd"}),
        ("ok-name", {"transport": "http", "url": "http://user:pass@127.0.0.1:7000/mcp"}),
        ("ok-name", {"transport": "stdio", "command": ""}),
        ("ok-name", {"transport": "stdio", "command": "python\nrm -rf /"}),
        ("ok-name", {"transport": "http", "url": "http://127.0.0.1:7000/mcp", "timeout_s": 999}),
        ("ok-name", {"transport": "http", "url": "http://127.0.0.1:7000/mcp", "unknown_key": 1}),
    ],
)
def test_mcp_routes_fail_closed_on_invalid_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    body: dict[str, Any],
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    app = create_app(root=ROOT)
    with TestClient(app) as client:
        resp = client.put(f"/extensions/mcp/{name}", json=body)
    assert resp.status_code == 400, resp.text


@pytest.mark.parametrize(
    ("mode", "tool_key", "expected_interrupt"),
    [
        ("ask", "readonly", True),
        ("ask", "write", True),
        ("ask", "unannotated", True),
        ("ask", "readonly_destructive", True),
        ("auto", "readonly", False),
        ("auto", "readonly_camel", False),
        ("auto", "readonly_snake", False),
        ("auto", "write", True),
        ("auto", "unannotated", True),
        ("auto", "readonly_destructive", True),
        ("yolo", "readonly", False),
        ("yolo", "write", False),
        ("yolo", "unannotated", False),
        ("yolo", "readonly_destructive", False),
    ],
)
def test_mcp_three_tier_hitl_approval_boundaries(
    mode: str,
    tool_key: str,
    expected_interrupt: bool,
) -> None:
    tools = {
        "readonly": _make_fake_mcp_tool(
            "mcp_s__ro",
            {"msryzen_mcp": {"server": "s", "read_only_hint": True, "destructive_hint": False}},
        ),
        "readonly_camel": _make_fake_mcp_tool(
            "mcp_s__ro_camel",
            {"mcp": {"tool": {"annotations": {"readOnlyHint": True}}}},
        ),
        "readonly_snake": _make_fake_mcp_tool(
            "mcp_s__ro_snake",
            {"mcp": {"tool": {"annotations": {"read_only_hint": True}}}},
        ),
        "write": _make_fake_mcp_tool(
            "mcp_s__wr",
            {"msryzen_mcp": {"server": "s", "read_only_hint": False, "destructive_hint": False}},
        ),
        "unannotated": _make_fake_mcp_tool("mcp_s__none", {"mcp": {"tool": {}}}),
        "readonly_destructive": _make_fake_mcp_tool(
            "mcp_s__ro_dest",
            {"msryzen_mcp": {"server": "s", "read_only_hint": True, "destructive_hint": True}},
        ),
    }
    rules = build_interrupt_on(mcp_tools=list(tools.values()))
    target_tool = tools[tool_key]
    when_fn = rules[target_tool.name]["when"]
    assert callable(when_fn)
    assert when_fn(_fake_req(target_tool.name, mode)) is expected_interrupt

    # install_user_plugin stays forced-interrupt even in yolo mode.
    install_when = rules["install_user_plugin"]["when"]
    assert callable(install_when)
    assert install_when(_fake_req("install_user_plugin", "yolo")) is True


def _seed_user_skills_fixture(tmp_path: Path) -> tuple[Path, Path, Path, str]:
    data_dir = tmp_path / "data"
    u_dir = get_user_skills_dir(ROOT, create=True)
    good_md = u_dir / "custom-sop" / "SKILL.md"
    good_md.parent.mkdir(parents=True)
    good_content = "---\nname: custom-sop\ndescription: Custom lab SOP workflow.\n---\n# Custom SOP\n"
    good_md.write_text(good_content, encoding="utf-8")

    broken_md = u_dir / "broken-skill" / "SKILL.md"
    broken_md.parent.mkdir(parents=True)
    broken_md.write_text("---\nname: broken-skill\n---\nMissing description\n", encoding="utf-8")

    bad_dir_md = u_dir / "Bad_Name" / "SKILL.md"
    bad_dir_md.parent.mkdir(parents=True)
    bad_dir_md.write_text("---\nname: bad\ndescription: bad dir name\n---\n", encoding="utf-8")

    outside_dir = tmp_path / "outside_skill"
    outside_dir.mkdir()
    (outside_dir / "SKILL.md").write_text("---\nname: escape-link\ndescription: escaped\n---\n", encoding="utf-8")
    (u_dir / "escape-link").symlink_to(outside_dir)

    md_escape_dir = u_dir / "md-escape"
    md_escape_dir.mkdir()
    (md_escape_dir / "SKILL.md").symlink_to(outside_dir / "SKILL.md")
    (data_dir / "settings.json").write_text('{"api_key": "top-secret"}', encoding="utf-8")
    return u_dir, good_md, outside_dir, good_content


def test_user_skills_isolation_permissions_and_hot_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    ws = tmp_path / "ws"
    ws.mkdir()
    u_dir, good_md, _outside, good_content = _seed_user_skills_fixture(tmp_path)

    assert valid_user_skill_names(ROOT) == ["custom-sop"]
    fp1 = user_skills_fingerprint(ROOT)
    _, all_skills = list_all_skills(ROOT)
    by_path = {s.path: s for s in all_skills}
    assert by_path["/user_skills/custom-sop/SKILL.md"].status == "ready"
    for invalid_path in (
        "/user_skills/broken-skill/SKILL.md",
        "/user_skills/Bad_Name/SKILL.md",
        "/user_skills/escape-link/SKILL.md",
        "/user_skills/md-escape/SKILL.md",
    ):
        assert by_path[invalid_path].status == "invalid"

    factory = AgentFactory(root=ROOT)
    backend, _, perms = factory._build_backend(ws)
    discovered, err = _list_skills_with_errors(backend, "/user_skills/custom-sop/")
    assert err is None and [d["name"] for d in discovered] == ["custom-sop"]
    for denied in ("/user_skills", "/user_skills/custom-sop/SKILL.md", "/user_skills/new-skill/SKILL.md"):
        assert _permission_error(list(DEFAULT_FILESYSTEM_PERMISSIONS), "write", backend, denied) is not None
        assert _permission_error(perms, "write", backend, denied) is not None

    graph = factory.build_agent(ws, model=_TopologyPlaceholderModel())
    tools_by_name = graph.nodes["tools"].bound.tools_by_name
    rt = SimpleNamespace(state={}, config={}, context=None, store=None, tool_call_id="tc-u1")
    write_out = tools_by_name["write_file"].func(file_path="/user_skills/custom-sop/new.md", content="x", runtime=rt)
    assert "permission" in str(write_out).lower() or "denied" in str(write_out).lower()
    assert not (u_dir / "custom-sop" / "new.md").exists()

    good_md.write_text(good_content + "Step 2: verify.\n", encoding="utf-8")
    fp2 = user_skills_fingerprint(ROOT)
    assert fp2 != fp1
    reload_mw = SkillsReloadMiddleware(f"1:{fp2}")
    sync_update = reload_mw.before_agent({"_skills_registry_version": f"1:{fp1}"}, SimpleNamespace())  # type: ignore[arg-type]  # stub runtime
    assert sync_update is not None and sync_update["skills_metadata"] is None


def test_user_skills_routes_preview_traversal_and_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    ws = tmp_path / "ws"
    ws.mkdir()
    u_dir, _good_md, outside_dir, _content = _seed_user_skills_fixture(tmp_path)
    invalidations: list[int] = []
    app = create_app(
        client_factory=lambda: _FakeClient(ws),
        root=ROOT,
        on_invalidate=lambda: invalidations.append(1),
    )
    with TestClient(app) as client:
        res = client.get("/extensions/skills")
        assert res.status_code == 200
        payload = res.json()
        assert Path(payload["user_skills_dir"]).resolve() == u_dir.resolve()
        assert {"user_skill", "plugin", "builtin"}.issubset({item["source"] for item in payload["skills"]})

        assert client.post("/extensions/skills/refresh").status_code == 200
        assert len(invalidations) == 1

        preview_ok = client.get(
            "/files",
            params={"workspace_id": "ws1", "path": "/user_skills/custom-sop/SKILL.md", "mode": "preview"},
        )
        assert preview_ok.status_code == 200 and "Custom SOP" in preview_ok.json()["content"]

        traversal = client.get(
            "/files",
            params={"workspace_id": "ws1", "path": "/user_skills/../settings.json", "mode": "preview"},
        )
        assert traversal.status_code == 403 and traversal.json()["error_code"] == "PATH_OUTSIDE_WORKSPACE"

        assert client.delete("/extensions/skills/ms-parsers").status_code == 403
        assert client.delete("/extensions/skills/escape-link").status_code == 400
        assert outside_dir.exists()

        assert client.delete("/extensions/skills/custom-sop").status_code == 204
        assert not (u_dir / "custom-sop").exists()
        assert valid_user_skill_names(ROOT) == []
        assert client.delete("/extensions/skills/custom-sop").status_code == 404

    with pytest.raises(UserSkillError) as err_info:
        delete_user_skill(ROOT, "../settings")
    assert err_info.value.code == "INVALID_SKILL_NAME"


def test_lifespan_warmup_toggle_route_and_shutdown_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    ensure_mcp_tool_builder_registered()
    stdio_script = _write_stdio_script(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()

    # Pre-seed mcp_servers.json so lifespan startup warm-up connects it automatically.
    cfg_path = mcp_servers_path(ROOT)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({
            "schema_version": 1,
            "mcpServers": {
                "boot-stdio": {
                    "transport": "stdio",
                    "command": sys.executable,
                    "args": [str(stdio_script)],
                    "env": {},
                    "enabled": True,
                    "timeout_s": 10,
                }
            },
        }),
        encoding="utf-8",
    )

    invalidations: list[int] = []
    app = create_app(
        client_factory=lambda: _FakeClient(ws),
        root=ROOT,
        on_invalidate=lambda: invalidations.append(1),
    )
    with TestClient(app) as client:
        # Probe saved server with empty POST body.
        test_res = client.post("/extensions/mcp/boot-stdio/test")
        assert test_res.status_code == 200 and test_res.json()["ok"] is True

        # Toggle disabled then enabled via PATCH route.
        off = client.patch("/extensions/mcp/boot-stdio/enabled", json={"enabled": False})
        assert off.status_code == 200 and off.json()["status"] == "disabled"
        on = client.patch("/extensions/mcp/boot-stdio/enabled", json={"enabled": True})
        assert on.status_code == 200 and on.json()["status"] == "connected"

        # Invalid enabled type fails closed with 400.
        bad = client.patch("/extensions/mcp/boot-stdio/enabled", json={"enabled": "yes"})
        assert bad.status_code == 400

        tools = {t.name: t for t in get_mcp_manager(ROOT).active_adapted_tools()}
        assert client.portal is not None
        ping_out = client.portal.call(tools["mcp_boot-stdio__ping_readonly"].ainvoke, {"msg": "boot"})
        child_pid = int(json.loads(ping_out[0]["text"])["pid"])
        assert is_pid_alive(child_pid) is True

    # Exiting TestClient runs lifespan shutdown aclose(), terminating the stdio subprocess.
    assert is_pid_alive(child_pid) is False
    assert len(invalidations) >= 2


def test_mcp_double_underscore_name_and_duplicate_tool_hitl_fail_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    with pytest.raises(McpConfigError) as err_info:
        validate_mcp_server_name("a__b")
    assert err_info.value.code == "INVALID_MCP_NAME"

    ro_tool = _make_fake_mcp_tool(
        "mcp_dup__action",
        {"msryzen_mcp": {"server": "dup", "read_only_hint": True, "destructive_hint": False}},
    )
    wr_tool = _make_fake_mcp_tool(
        "mcp_dup__action",
        {"msryzen_mcp": {"server": "dup", "read_only_hint": False, "destructive_hint": False}},
    )
    rules_ro_first = build_interrupt_on(mcp_tools=[ro_tool, wr_tool])
    rules_wr_first = build_interrupt_on(mcp_tools=[wr_tool, ro_tool])
    when_ro_first = rules_ro_first["mcp_dup__action"]["when"]
    when_wr_first = rules_wr_first["mcp_dup__action"]["when"]
    assert callable(when_ro_first) and callable(when_wr_first)
    assert when_ro_first(_fake_req("mcp_dup__action", "auto")) is True
    assert when_wr_first(_fake_req("mcp_dup__action", "auto")) is True

    mgr = McpManager(ROOT)
    mgr._loaded = True
    cfg = McpServerConfig(transport="http", url="http://127.0.0.1:9000/mcp", enabled=True)
    mgr._configs = {"alpha": cfg, "beta": cfg}
    mgr._states = {
        "alpha": mcp_manager_mod._ServerRuntimeState(status="connected", adapted_tools=[ro_tool]),
        "beta": mcp_manager_mod._ServerRuntimeState(status="connected", adapted_tools=[wr_tool]),
    }
    caplog.set_level(logging.WARNING)
    deduped = mgr.active_adapted_tools()
    assert len(deduped) == 1 and deduped[0] is ro_tool
    assert "duplicate MCP tool name" in caplog.text


def test_lazy_tool_materialization_does_not_cache_empty_and_make_agent_offloads_topology(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    mgr = McpManager(ROOT)
    mgr._loaded = True
    cfg = McpServerConfig(transport="http", url="http://127.0.0.1:9000/mcp", enabled=True)
    raw_tool = SimpleNamespace(name="probe")
    state = mcp_manager_mod._ServerRuntimeState(
        status="connected",
        client=object(),
        raw_tools=[raw_tool],
        adapted_tools=None,
    )
    mgr._configs = {"lazy": cfg}
    mgr._states = {"lazy": state}

    saved_builder = mcp_manager_mod._TOOL_BUILDER
    try:
        monkeypatch.setattr(mcp_manager_mod, "_TOOL_BUILDER", None)
        assert mgr.active_adapted_tools() == []
        assert state.adapted_tools is None

        built_tool = _make_fake_mcp_tool("mcp_lazy__probe", None)

        async def _fake_builder(_name: str, _client: Any, _raw: Any) -> list[Any]:
            return [built_tool]

        async def _call_in_loop() -> list[Any]:
            return mgr.active_adapted_tools()

        monkeypatch.setattr(mcp_manager_mod, "_TOOL_BUILDER", _fake_builder)
        assert asyncio.run(_call_in_loop()) == []
        assert state.adapted_tools is None

        sync_tools = mgr.active_adapted_tools()
        assert sync_tools == [built_tool]
        assert state.adapted_tools == [built_tool]
    finally:
        monkeypatch.setattr(mcp_manager_mod, "_TOOL_BUILDER", saved_builder)

    factory = AgentFactory(root=ROOT)
    caller_thread = threading.current_thread()
    topology_threads: list[threading.Thread] = []
    sentinel = object()

    def _fake_topology() -> Any:
        topology_threads.append(threading.current_thread())
        return sentinel

    monkeypatch.setattr(factory, "get_topology", _fake_topology)
    runtime = SimpleNamespace(access_context="assistants.read", store=None)
    result = asyncio.run(factory.make_agent({}, runtime))  # type: ignore[arg-type]  # stub ServerRuntime
    assert result is sentinel
    assert len(topology_threads) == 1 and topology_threads[0] is not caller_thread


class _BlockingFakeClient:
    def __init__(self, entered: asyncio.Event, release: asyncio.Event) -> None:
        self._entered = entered
        self._release = release
        self.closed = False

    async def __aenter__(self) -> _BlockingFakeClient:
        return self

    async def __aexit__(self, *_args: Any) -> None:
        return None

    async def list_tools(self) -> list[Any]:
        self._entered.set()
        await self._release.wait()
        return [SimpleNamespace(name="ping", description="p", annotations=None)]

    async def close(self) -> None:
        self.closed = True


def test_mcp_stale_connect_after_delete_aclose_and_cancellation_closes_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))

    async def _run() -> None:
        mgr = McpManager(ROOT)
        entered_del, release_del = asyncio.Event(), asyncio.Event()
        client_del = _BlockingFakeClient(entered_del, release_del)
        monkeypatch.setattr(mcp_manager_mod, "_build_fastmcp_client", lambda _cfg, **_kw: client_del)
        upsert_task = asyncio.create_task(
            mgr.upsert_server("race-del", {"transport": "http", "url": "http://127.0.0.1:9100/mcp"})
        )
        await entered_del.wait()
        assert await mgr.delete_server("race-del") is True
        release_del.set()
        await upsert_task
        assert client_del.closed is True
        assert "race-del" not in mgr._states
        assert mgr.list_overview().servers == []

        entered_close, release_close = asyncio.Event(), asyncio.Event()
        client_close = _BlockingFakeClient(entered_close, release_close)
        monkeypatch.setattr(mcp_manager_mod, "_build_fastmcp_client", lambda _cfg, **_kw: client_close)
        upsert_task2 = asyncio.create_task(
            mgr.upsert_server("race-close", {"transport": "http", "url": "http://127.0.0.1:9101/mcp"})
        )
        await entered_close.wait()
        await mgr.aclose()
        release_close.set()
        await upsert_task2
        assert client_close.closed is True
        assert mgr._states.get("race-close") is None

        mgr2 = McpManager(ROOT)
        entered_cancel, release_cancel = asyncio.Event(), asyncio.Event()
        client_cancel = _BlockingFakeClient(entered_cancel, release_cancel)
        monkeypatch.setattr(mcp_manager_mod, "_build_fastmcp_client", lambda _cfg, **_kw: client_cancel)
        cancel_task = asyncio.create_task(
            mgr2.upsert_server("race-cancel", {"transport": "http", "url": "http://127.0.0.1:9102/mcp"})
        )
        await entered_cancel.wait()
        cancel_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancel_task
        assert client_cancel.closed is True

    asyncio.run(_run())


def test_write_json_atomic_sets_mode_before_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name == "nt":
        pytest.skip("POSIX file mode check only applies on non-Windows hosts")
    target = tmp_path / "mcp_servers.json"
    observed_modes: list[int] = []
    real_replace = os.replace

    def _spy_replace(src: Any, dst: Any) -> None:
        observed_modes.append(stat.S_IMODE(Path(src).stat().st_mode))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _spy_replace)
    write_json_atomic(target, {"secret": "value"}, mode=0o600)
    assert observed_modes == [0o600]
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_user_skill_frontmatter_name_mismatch_flagged_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    u_dir = get_user_skills_dir(ROOT, create=True)
    mismatch_md = u_dir / "dir-slug" / "SKILL.md"
    mismatch_md.parent.mkdir(parents=True)
    mismatch_md.write_text(
        "---\nname: other-name\ndescription: Mismatched frontmatter name.\n---\n# Body\n",
        encoding="utf-8",
    )
    _, skills = list_all_skills(ROOT)
    by_path = {s.path: s for s in skills}
    entry = by_path["/user_skills/dir-slug/SKILL.md"]
    assert entry.status == "invalid"
    assert entry.error and "other-name" in entry.error and "dir-slug" in entry.error
    assert valid_user_skill_names(ROOT) == []


def test_http_header_case_insensitive_merge_delete_and_bearer_token_redaction() -> None:
    initial = resolve_server_config(
        {"transport": "http", "url": "http://127.0.0.1:9000/mcp", "headers": {"Authorization": "Bearer secret-tok-111"}}
    )
    assert initial.headers == {"Authorization": "Bearer secret-tok-111"}

    preserved = resolve_server_config(
        {"transport": "http", "url": "http://127.0.0.1:9000/mcp", "headers": {"authorization": ""}},
        existing=initial,
    )
    assert preserved.headers == {"Authorization": "Bearer secret-tok-111"}

    updated = resolve_server_config(
        {"transport": "http", "url": "http://127.0.0.1:9000/mcp", "headers": {"authorization": "Bearer secret-tok-222"}},
        existing=initial,
    )
    assert updated.headers == {"authorization": "Bearer secret-tok-222"}

    removed = resolve_server_config(
        {"transport": "http", "url": "http://127.0.0.1:9000/mcp", "headers": {"AUTHORIZATION": None}},
        existing=updated,
    )
    assert removed.headers == {}

    cfg = McpServerConfig(
        transport="http",
        url="http://127.0.0.1:9000/mcp",
        headers={"Authorization": "Bearer supersecret999", "X-Short": "Bearer short"},
    )
    msg_full = sanitize_error_message(RuntimeError("rejected Bearer supersecret999"), cfg)
    assert "supersecret999" not in msg_full and "[REDACTED]" in msg_full

    msg_bare = sanitize_error_message(RuntimeError("invalid token supersecret999 for host"), cfg)
    assert "supersecret999" not in msg_bare and "[REDACTED]" in msg_bare

    msg_short = sanitize_error_message(RuntimeError("short error without scheme"), cfg)
    assert "short" in msg_short


