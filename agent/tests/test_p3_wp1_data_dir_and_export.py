"""Phase 3 Wave 1 Module 1 tests: MSRYZEN_DATA_DIR isolation, thin langgraph.json, dynamic CORS, and SPA hosting."""
from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from langgraph_api.config._parse import parse_schema
from langgraph_api.config.schemas import HttpConfig
from langgraph_cli.config import validate_config_file
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from msryzen.deepagents_ext import AgentFactory
from msryzen.runtime import (
    build_thin_langgraph_config,
    get_data_dir,
    load_model_settings,
    load_user_tool_locations,
    managed_tools_dir,
    parse_cors_origins,
    resolve_api_url,
    resolve_cors_origins,
    save_model_settings,
    save_user_tool_locations,
    settings_path,
    update_settings,
    user_locations_path,
    user_plugins_dir,
    warmup_plugin_probes,
    write_thin_langgraph_config,
)
from msryzen.runtime import launch as launch_mod
from msryzen.server import create_app, resolve_ui_dist_dir

ROOT = Path(__file__).resolve().parents[2]


@contextmanager
def _readonly_tree(root: Path) -> Iterator[None]:
    """Make root and its subdirectories read-only (best-effort restore on exit)."""
    dirs = [root, *[p for p in root.rglob("*") if p.is_dir()]]
    original_modes = {d: d.stat().st_mode for d in dirs}
    try:
        for d in reversed(dirs):
            d.chmod(stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
        yield
    finally:
        for d in dirs:
            d.chmod(original_modes[d])


def _make_minimal_repo(base: Path) -> Path:
    repo = base / "install_dir"
    (repo / "agent").mkdir(parents=True)
    (repo / "agent" / "agent.py").write_text("make_agent = None\n", encoding="utf-8")
    (repo / "agent" / "webapp.py").write_text("app = None\n", encoding="utf-8")
    (repo / "plugins").mkdir()
    (repo / "plugins" / "filetypes.yml").write_text("protocol: 1\ntypes: {}\n", encoding="utf-8")
    (repo / "config").mkdir()
    (repo / "config" / "tool_locations.yml").write_text("{}\n", encoding="utf-8")
    return repo


def _make_ui_dist(dist_dir: Path) -> Path:
    dist_dir.mkdir(parents=True, exist_ok=True)
    (dist_dir / "index.html").write_text("<!doctype html><html><body>MSRyzen SPA</body></html>", encoding="utf-8")
    chunks = dist_dir / "_next" / "static" / "chunks"
    chunks.mkdir(parents=True, exist_ok=True)
    (chunks / "main.js").write_text("console.log('msryzen');", encoding="utf-8")
    (dist_dir / "favicon.ico").write_bytes(b"\x00\x00\x01\x00")
    return dist_dir


class _FakeStore:
    def __init__(self) -> None:
        self._items: list[dict[str, Any]] = []

    async def search_items(self, _ns: list[str], limit: int = 1000) -> dict[str, Any]:
        return {"items": self._items[:limit]}


class _FakeClient:
    def __init__(self) -> None:
        self.store = _FakeStore()


def test_get_data_dir_fallback_and_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MSRYZEN_DATA_DIR", raising=False)
    assert get_data_dir(tmp_path) == (tmp_path / ".state").resolve()
    assert settings_path(tmp_path) == (tmp_path / ".state" / "settings.json").resolve()
    assert user_locations_path(tmp_path) == (tmp_path / ".state" / "tool_locations.yml").resolve()
    assert managed_tools_dir(tmp_path) == (tmp_path / ".state" / "tools").resolve()
    assert user_plugins_dir(tmp_path) == (tmp_path / ".state" / "user_plugins").resolve()

    custom = tmp_path / "external_data"
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(custom))
    assert get_data_dir(tmp_path) == custom.resolve()
    assert settings_path(tmp_path) == (custom / "settings.json").resolve()
    assert user_locations_path(tmp_path) == (custom / "tool_locations.yml").resolve()
    assert managed_tools_dir(tmp_path) == (custom / "tools").resolve()
    assert user_plugins_dir(tmp_path) == (custom / "user_plugins").resolve()


def test_get_data_dir_rejects_control_chars(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="control characters"):
        get_data_dir(tmp_path, env={"MSRYZEN_DATA_DIR": "/tmp/bad\npath"})


def test_data_dir_isolation_with_readonly_install_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_minimal_repo(tmp_path)
    data_dir = tmp_path / "user_data"
    fake_bin = tmp_path / "fake_tool_bin"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(data_dir))

    before_tree = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))

    with _readonly_tree(repo):
        save_model_settings(repo, {"model": "openai:gpt-4.1-mini", "api_key": "sk-test-12345678"})
        assert load_model_settings(repo).model == "openai:gpt-4.1-mini"

        saved_locs = save_user_tool_locations(repo, {"sage": str(fake_bin)})
        assert saved_locs == {"sage": str(fake_bin.resolve())}
        assert load_user_tool_locations(repo) == saved_locs

        view = update_settings(repo, {"max_input_tokens": 64000})
        assert view.max_input_tokens == 64000
        assert warmup_plugin_probes(repo) == []

        factory = AgentFactory(root=repo)
        assert factory._tools_root == (data_dir / "tools").resolve()
        assert factory._user_locations_path == (data_dir / "tool_locations.yml").resolve()
        assert factory.user_plugins_dir == (data_dir / "user_plugins").resolve()
        topology = factory.get_topology()
        assert topology is not None

        thin_cfg_path = write_thin_langgraph_config(repo, port=18991)
        assert thin_cfg_path == (data_dir / "langgraph.json").resolve()
        assert thin_cfg_path.is_file()

    after_tree = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*"))
    assert after_tree == before_tree
    assert not (repo / ".state").exists()
    assert not (repo / ".langgraph_api").exists()
    assert (data_dir / "settings.json").is_file()
    assert (data_dir / "tool_locations.yml").is_file()
    assert (data_dir / "langgraph.json").is_file()


def test_thin_langgraph_config_validates_and_uses_absolute_posix_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "data"
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(data_dir))
    monkeypatch.setenv("MSRYZEN_CORS_ORIGINS", "http://127.0.0.1:19010, http://localhost:19010")

    cfg_path = write_thin_langgraph_config(ROOT)
    assert cfg_path == (data_dir / "langgraph.json").resolve()

    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    validated = validate_config_file(cfg_path)
    http_cfg = parse_schema(HttpConfig)(json.dumps(raw["http"]))

    assert http_cfg is not None
    assert validated["http"] == raw["http"]
    assert raw["dependencies"] == [(ROOT / "agent").resolve().as_posix()]
    assert raw["graphs"] == {"deepagent": f"{(ROOT / 'agent' / 'agent.py').resolve().as_posix()}:make_agent"}
    assert raw["http"]["app"] == f"{(ROOT / 'agent' / 'webapp.py').resolve().as_posix()}:app"
    assert raw["http"]["cors"]["allow_origins"] == ["http://127.0.0.1:19010", "http://localhost:19010"]
    assert "*" not in raw["http"]["cors"]["allow_origins"]


def test_thin_langgraph_config_missing_entrypoint_fails_closed(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Agent entrypoint"):
        build_thin_langgraph_config(tmp_path)


def test_launch_cli_writes_thin_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data_dir = tmp_path / "cli_data"
    rc = launch_mod.main(
        [
            "--root",
            str(ROOT),
            "--data-dir",
            str(data_dir),
            "--port",
            "18995",
        ]
    )
    assert rc == 0
    written = Path(capsys.readouterr().out.strip())
    assert written == (data_dir / "langgraph.json").resolve()
    payload = json.loads(written.read_text(encoding="utf-8"))
    assert payload["http"]["cors"]["allow_origins"] == ["http://127.0.0.1:18995", "http://localhost:18995"]


@pytest.mark.parametrize(
    ("raw_origins", "expected"),
    [
        ("http://127.0.0.1:18980", ["http://127.0.0.1:18980"]),
        (
            "http://127.0.0.1:18980, http://localhost:18980, http://127.0.0.1:18980",
            ["http://127.0.0.1:18980", "http://localhost:18980"],
        ),
        ("https://[::1]:8443", ["https://[::1]:8443"]),
    ],
)
def test_parse_cors_origins_valid_localhost_origins(raw_origins: str, expected: list[str]) -> None:
    assert parse_cors_origins(raw_origins) == expected


@pytest.mark.parametrize(
    "bad_origins",
    [
        "",
        "   ",
        "*",
        "http://127.0.0.1:18980,*",
        "https://evil.example",
        "http://0.0.0.0:18980",
        "http://192.168.1.5:18980",
        "http://localhost:18980/",
        "http://localhost:18980/api",
        "http://user@localhost:18980",
        "ftp://localhost:18980",
        "http://127.0.0.1:18980,",
    ],
)
def test_parse_cors_origins_rejects_wildcard_and_non_localhost(bad_origins: str) -> None:
    with pytest.raises(ValueError):
        parse_cors_origins(bad_origins)


def test_resolve_cors_origins_and_api_url_precedence() -> None:
    assert resolve_cors_origins(port=19100, env={}) == ["http://127.0.0.1:19100", "http://localhost:19100"]
    assert resolve_cors_origins(env={"MSRYZEN_PORT": "19200"}) == ["http://127.0.0.1:19200", "http://localhost:19200"]
    assert resolve_cors_origins(env={"MSRYZEN_CORS_ORIGINS": "http://localhost:19300"}) == ["http://localhost:19300"]

    assert resolve_api_url(env={}) == "http://127.0.0.1:18980"
    assert resolve_api_url(env={"MSRYZEN_PORT": "19400"}) == "http://127.0.0.1:19400"
    assert resolve_api_url(env={"MSRYZEN_HOST": "0.0.0.0", "MSRYZEN_PORT": "19400"}) == "http://127.0.0.1:19400"
    assert resolve_api_url(env={"LANGGRAPH_API_URL": "http://127.0.0.1:19500/"}) == "http://127.0.0.1:19500"
    assert (
        resolve_api_url(
            env={
                "LANGGRAPH_API_URL": "http://127.0.0.1:19500",
                "MSRYZEN_API_URL": "http://127.0.0.1:19600/",
            }
        )
        == "http://127.0.0.1:19600"
    )
    with pytest.raises(ValueError, match="http:// or https://"):
        resolve_api_url(env={"MSRYZEN_API_URL": "file:///etc/passwd"})


def test_create_app_enforces_dynamic_cors_and_fails_closed_on_wildcard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_minimal_repo(tmp_path)
    monkeypatch.delenv("LANGGRAPH_HTTP", raising=False)
    monkeypatch.setenv("MSRYZEN_CORS_ORIGINS", "http://127.0.0.1:19001,http://localhost:19001")

    app = create_app(client_factory=_FakeClient, root=repo)
    client = TestClient(app)

    ok_preflight = client.options(
        "/workspaces",
        headers={
            "Origin": "http://127.0.0.1:19001",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert ok_preflight.status_code == 200
    assert ok_preflight.headers.get("access-control-allow-origin") == "http://127.0.0.1:19001"

    bad_preflight = client.options(
        "/workspaces",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert bad_preflight.status_code == 400
    assert bad_preflight.headers.get("access-control-allow-origin") is None

    monkeypatch.setenv("MSRYZEN_CORS_ORIGINS", "*")
    with pytest.raises(ValueError, match="wildcard"):
        create_app(client_factory=_FakeClient, root=repo)


def test_static_ui_hosting_serves_export_and_never_shadows_api_routes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_minimal_repo(tmp_path)
    monkeypatch.delenv("MSRYZEN_UI_DIST_DIR", raising=False)
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))

    # Without ui/out, no SPA route is mounted.
    assert resolve_ui_dist_dir(repo) is None
    app_no_ui = create_app(client_factory=_FakeClient, root=repo)
    assert TestClient(app_no_ui).get("/").status_code == 404

    dist_dir = _make_ui_dist(repo / "ui" / "out")
    secret = tmp_path / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")
    escaped_link = dist_dir / "leak.txt"
    escaped_link.symlink_to(secret)

    user_app = create_app(client_factory=_FakeClient, root=repo)

    # Mirror langgraph_api.server route ordering: user_app BEFORE shadowable meta and protected_mount.
    downstream_meta = [
        Route("/ok", lambda _req: JSONResponse({"ok": True}), methods=["GET"]),
        Route("/info", lambda _req: JSONResponse({"version": "test"}), methods=["GET"]),
    ]
    downstream_protected = Mount(
        "",
        routes=[
            Route("/threads", lambda _req: JSONResponse({"threads": []}), methods=["GET", "POST"]),
            Route("/threads/{thread_id}", lambda req: JSONResponse({"id": req.path_params["thread_id"]}), methods=["GET"]),
            Route("/assistants/search", lambda _req: JSONResponse({"assistants": []}), methods=["POST"]),
            Route("/assistants/{aid}", lambda req: JSONResponse({"assistant": req.path_params["aid"]}), methods=["GET"]),
            Route("/runs", lambda _req: JSONResponse({"runs": []}), methods=["GET"]),
            Route("/store/items", lambda _req: JSONResponse({"items": []}), methods=["GET"]),
        ],
    )
    combined = Starlette(routes=[*user_app.routes, *downstream_meta, downstream_protected])
    client = TestClient(combined)

    # Static SPA & asset serving.
    root_resp = client.get("/")
    assert root_resp.status_code == 200
    assert "MSRyzen SPA" in root_resp.text
    assert root_resp.headers["cache-control"] == "no-cache"
    assert root_resp.headers["x-content-type-options"] == "nosniff"

    js_resp = client.get("/_next/static/chunks/main.js")
    assert js_resp.status_code == 200
    assert "msryzen" in js_resp.text
    assert "immutable" in js_resp.headers["cache-control"]

    spa_fallback = client.get("/workspace/session-view")
    assert spa_fallback.status_code == 200
    assert "MSRyzen SPA" in spa_fallback.text

    # Missing assets and symlink escape fail closed (404, not index.html).
    assert client.get("/_next/static/chunks/missing.js").status_code == 404
    assert client.get("/missing.css").status_code == 404
    assert client.get("/leak.txt").status_code == 404

    # L4 API routes & downstream LangGraph API routes are never shadowed.
    assert client.get("/workspaces").json() == []
    assert client.get("/settings").status_code == 200
    assert client.get("/ok").json() == {"ok": True}
    assert client.get("/info").json() == {"version": "test"}
    assert client.get("/threads").json() == {"threads": []}
    assert client.get("/threads/t-1").json() == {"id": "t-1"}
    assert client.post("/assistants/search").json() == {"assistants": []}
    assert client.get("/assistants/deepagent").json() == {"assistant": "deepagent"}
    assert client.get("/runs").json() == {"runs": []}
    assert client.get("/store/items").json() == {"items": []}


def test_ui_dist_dir_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_minimal_repo(tmp_path)
    custom_dist = _make_ui_dist(tmp_path / "custom_out")
    monkeypatch.setenv("MSRYZEN_UI_DIST_DIR", str(custom_dist))
    assert resolve_ui_dist_dir(repo) == custom_dist.resolve()

    app = create_app(client_factory=_FakeClient, root=repo)
    resp = TestClient(app).get("/")
    assert resp.status_code == 200
    assert "MSRyzen SPA" in resp.text


def test_start_prod_script_contract() -> None:
    script = ROOT / "start-prod.sh"
    assert script.is_file()
    assert os.access(script, os.X_OK)
    text = script.read_text(encoding="utf-8")

    assert "0.0.0.0" not in text
    assert "unset http_proxy" not in text
    assert 'MSRYZEN_HOST="${MSRYZEN_HOST:-127.0.0.1}"' in text
    assert 'MSRYZEN_PORT="${MSRYZEN_PORT:-18980}"' in text
    assert "--no-reload" in text
    assert "--n-jobs-per-worker 4" in text
    assert "LANGGRAPH_NO_VERSION_CHECK=1" in text
    assert "PYTHONUTF8=1" in text
    assert "PYTHONIOENCODING=utf-8" in text
    assert "MSRYZEN_DATA_DIR" in text
    assert "NEXT_EXPORT=1" in text
    assert "msryzen.runtime.launch" in text


def test_review_regressions_cors_port_ipv6_and_user_plugins_spa_prefix(tmp_path: Path) -> None:
    from msryzen.runtime.launch import validate_cors_origin
    from msryzen.server.static import StaticSpaRoute

    for bad_origin in ("http://127.0.0.1:0", "http://127.0.0.1:"):
        with pytest.raises(ValueError):
            validate_cors_origin(bad_origin)

    assert resolve_api_url(env={"MSRYZEN_HOST": "::1", "MSRYZEN_PORT": "18999"}) == "http://[::1]:18999"
    assert resolve_api_url(env={"MSRYZEN_HOST": "0.0.0.0", "MSRYZEN_PORT": "18999"}) == "http://127.0.0.1:18999"

    dist = _make_ui_dist(tmp_path / "ui_out")
    route = StaticSpaRoute(dist)
    match, _ = route.matches({"type": "http", "method": "GET", "path": "/user-plugins/demo"})
    assert match.name == "NONE"

    secret = tmp_path / "secret.html"
    secret.write_text("SECRET", encoding="utf-8")
    (dist / "index.html").unlink()
    (dist / "index.html").symlink_to(secret)
    assert route._resolve_asset("/") is None
