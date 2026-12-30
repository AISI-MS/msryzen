"""Wave 3 tests: L0/L2 settings, L3 model profile & /memories/ StoreBackend, and L4 routes."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from deepagents.backends import LocalShellBackend, StoreBackend
from langchain_openai import ChatOpenAI
from langgraph.store.memory import InMemoryStore
from pydantic import ValidationError
from starlette.testclient import TestClient

from msryzen.deepagents_ext import AgentFactory, WorkspaceCompositeBackend, build_chat_model
from msryzen.deepagents_ext.assembly import MEMORY_NAMESPACE, _TopologyPlaceholderModel
from msryzen.models import DirectoryTreeNode, ModelSettings
from msryzen.protocol import current_platform, invalidate_probe_cache
from msryzen.runtime import (
    WorkspaceError,
    list_workspace_tree,
    load_model_settings,
    load_user_tool_locations,
    mask_api_key,
    register_invalidation_hook,
    resolve_html_preview_file,
    save_model_settings,
    save_user_tool_locations,
    settings_path,
    unregister_invalidation_hook,
    user_locations_path,
)
from msryzen.server import create_app
from msryzen.utils import process_start_token

_EXPECTED_CSP = (
    "default-src 'self' 'unsafe-inline' data: blob:; "
    "connect-src 'none'; "
    "form-action 'none'"
)


class _FakeStore:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self._items = {item["id"]: {k: v for k, v in item.items() if k != "id"} for item in items}

    async def search_items(self, _namespace: list[str], *, limit: int = 1000) -> dict[str, Any]:
        return {"items": [{"key": k, "value": v} for k, v in list(self._items.items())[:limit]]}


class _FakeClient:
    def __init__(self, items: list[dict[str, Any]]) -> None:
        self.store = _FakeStore(items)


def _clear_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(var, raising=False)


def _make_fake_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    plat = current_platform()
    plugin_dir = root / "plugins" / "demo-suite"
    skill_dir = plugin_dir / "skills" / "demo-tool"
    skill_dir.mkdir(parents=True)
    (root / "plugins" / "filetypes.yml").write_text(
        yaml.safe_dump({"protocol": 1, "types": {"txt": {"extensions": [".txt"], "label": "Text"}}}),
        encoding="utf-8",
    )
    (plugin_dir / "plugin.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "id": "demo-suite",
            "version": "1.0.0",
            "platforms": {plat: {"bin_dir": "bin", "exe_suffix": ".exe" if plat == "win-64" else "", "acquire": {"source": "manual"}}},
        }),
        encoding="utf-8",
    )
    (skill_dir / "tool.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "id": "demo-tool",
            "program": "demo_bin",
            "inputs": [{"name": "raw", "types": ["txt"], "required": True}],
            "params": {},
            "command": {"args": ["{input:raw}"]},
        }),
        encoding="utf-8",
    )
    (skill_dir / "SKILL.md").write_text("---\nname: demo-tool\ndescription: Demo.\n---\n# Demo\n", encoding="utf-8")
    return root


def _make_exec_dir(base: Path, name: str = "demo_install") -> Path:
    bin_dir = base / name / "bin"
    bin_dir.mkdir(parents=True)
    exe = bin_dir / ("demo_bin.exe" if current_platform() == "win-64" else "demo_bin")
    exe.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    exe.chmod(0o755)
    return base / name


def _make_client(
    ws: Path,
    *,
    root: Path,
    on_invalidate: Any = None,
) -> TestClient:
    fake = _FakeClient([{"id": "ws1", "name": "demo", "path": str(ws), "created_at": "2026-01-01T00:00:00+00:00"}])
    app = create_app(client_factory=lambda: fake, root=root, on_invalidate=on_invalidate)
    return TestClient(app)


@pytest.fixture(autouse=True)
def _clean_probe_cache() -> Any:
    invalidate_probe_cache()
    yield
    invalidate_probe_cache()


def test_model_settings_load_save_preserve_clear_and_masking(tmp_path: Path) -> None:
    assert load_model_settings(tmp_path) == ModelSettings()
    assert mask_api_key(None) is None
    assert mask_api_key("   ") is None
    assert mask_api_key("short") == "*****"
    assert mask_api_key("sk-1234567890abcd") == "sk-...abcd"

    saved = save_model_settings(
        tmp_path,
        {
            "model": "openai:gpt-4o-mini",
            "base_url": "https://api.example.com/v1",
            "api_key": "sk-secret-key-9999",
            "max_input_tokens": 128000,
        },
    )
    assert settings_path(tmp_path).is_file()
    assert saved.api_key == "sk-secret-key-9999"
    assert load_model_settings(tmp_path) == saved

    # Omitting api_key or sending "" preserves the stored key.
    kept_empty = save_model_settings(tmp_path, {"model": "openai:gpt-4.1", "api_key": ""})
    assert kept_empty.api_key == "sk-secret-key-9999"
    kept_omitted = save_model_settings(tmp_path, {"max_input_tokens": 64000})
    assert kept_omitted.api_key == "sk-secret-key-9999"
    assert kept_omitted.max_input_tokens == 64000

    # Explicit clear_api_key wipes the stored secret.
    cleared = save_model_settings(tmp_path, {"clear_api_key": True})
    assert cleared.api_key is None
    assert load_model_settings(tmp_path).api_key is None

    # Unknown extra keys from older settings.json files are ignored cleanly on load.
    settings_path(tmp_path).write_text(
        json.dumps({"model": "openai:gpt-4.1", "deprecated_setting": "http://127.0.0.1:7000"}),
        encoding="utf-8",
    )
    loaded = load_model_settings(tmp_path)
    assert loaded.model == "openai:gpt-4.1"
    assert "deprecated_setting" not in loaded.to_json_dict()


@pytest.mark.parametrize("bad_tokens", [0, -100, True, False, "128000"])
def test_model_settings_rejects_invalid_max_input_tokens(bad_tokens: Any) -> None:
    with pytest.raises(ValidationError):
        ModelSettings(max_input_tokens=bad_tokens)


def test_save_user_tool_locations_validates_existence_fail_closed(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    tool_dir = tmp_path / "my-tool"
    tool_dir.mkdir()
    tool_file = tmp_path / "single.bin"
    tool_file.write_text("bin", encoding="utf-8")

    saved = save_user_tool_locations(root, {"tool-a": str(tool_dir), "tool-b": str(tool_file), "empty": ""})
    assert saved == {"tool-a": str(tool_dir.resolve()), "tool-b": str(tool_file.resolve())}
    assert user_locations_path(root).is_file()
    assert load_user_tool_locations(root) == saved

    # Missing path fails closed and leaves previous file intact.
    with pytest.raises(ValueError, match="does not exist"):
        save_user_tool_locations(root, {"tool-a": str(tmp_path / "missing-dir")})
    assert load_user_tool_locations(root) == saved


def test_build_chat_model_uses_settings_json_and_max_input_tokens_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_proxy_env(monkeypatch)
    save_model_settings(
        tmp_path,
        {
            "model": "openai:custom-ms-model",
            "base_url": "http://127.0.0.1:19999/v1",
            "api_key": "sk-from-settings-1234",
            "max_input_tokens": 96000,
        },
    )
    model = build_chat_model(
        env={
            "MSRYZEN_MODEL": "openai:env-model",
            "MSRYZEN_API_KEY": "sk-from-env",
            "MSRYZEN_MAX_INPUT_TOKENS": "32000",
        },
        root=tmp_path,
    )
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "custom-ms-model"
    assert model.max_retries == 0
    assert isinstance(model.profile, dict)
    assert model.profile["max_input_tokens"] == 96000

    # Without settings.json, MSRYZEN_MAX_INPUT_TOKENS still populates profile on env fallback.
    empty_root = tmp_path / "empty"
    env_model = build_chat_model(
        env={"DSPROXY_API_KEY": "sk-ds", "MSRYZEN_MAX_INPUT_TOKENS": "48000"},
        root=empty_root,
    )
    assert env_model.max_retries == 0
    assert isinstance(env_model.profile, dict)
    assert env_model.profile["max_input_tokens"] == 48000


def test_agent_factory_mounts_global_memories_store_and_memory_middleware(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_proxy_env(monkeypatch)
    root = _make_fake_root(tmp_path)
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()

    factory = AgentFactory(root=root)
    backend_a, _, _ = factory._build_backend(ws_a)
    assert "/memories/" in backend_a.routes
    assert isinstance(backend_a.routes["/memories/"], StoreBackend)

    graph = factory.build_agent(ws_a, model=_TopologyPlaceholderModel())
    assert any("MemoryMiddleware" in node_name for node_name in graph.nodes)

    # Global ("memories",) StoreBackend shares /memories/AGENTS.md across separate workspaces.
    shared_store = InMemoryStore()
    comp_a = WorkspaceCompositeBackend(
        workspace=ws_a,
        default=LocalShellBackend(root_dir=ws_a, virtual_mode=True),
        routes={"/memories/": StoreBackend(namespace=lambda _rt: MEMORY_NAMESPACE, store=shared_store)},
    )
    comp_b = WorkspaceCompositeBackend(
        workspace=ws_b,
        default=LocalShellBackend(root_dir=ws_b, virtual_mode=True),
        routes={"/memories/": StoreBackend(namespace=lambda _rt: MEMORY_NAMESPACE, store=shared_store)},
    )
    assert comp_a.write("/memories/AGENTS.md", "# Prefs\nPrefer 1% FDR.\n").error is None
    loaded = comp_b.download_files(["/memories/AGENTS.md"])
    assert loaded[0].error is None
    assert loaded[0].content == b"# Prefs\nPrefer 1% FDR.\n"


def test_settings_routes_get_put_refresh_and_invalidation(tmp_path: Path) -> None:
    root = _make_fake_root(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    install_dir = _make_exec_dir(tmp_path)
    factory = AgentFactory(root=root)
    invalidated_calls: list[int] = []
    register_invalidation_hook(factory.invalidate)
    try:
        with _make_client(ws, root=root, on_invalidate=lambda: invalidated_calls.append(1)) as client:
            initial = client.get("/settings")
            assert initial.status_code == 200
            data = initial.json()
            assert data["has_api_key"] is False
            assert data["api_key_masked"] is None
            assert data["tools"][0]["plugin_id"] == "demo-suite"
            assert data["tools"][0]["status"] == "missing"

            v_before = factory.version
            updated = client.put(
                "/settings",
                json={
                    "model": "openai:gpt-4o-mini",
                    "base_url": "https://api.example.com/v1",
                    "api_key": "sk-live-secret-5678",
                    "max_input_tokens": 128000,
                    "tool_locations": {"demo-suite": str(install_dir)},
                },
            )
            assert updated.status_code == 200
            up_data = updated.json()
            assert up_data["has_api_key"] is True
            assert up_data["api_key_masked"] == "sk-...5678"
            assert "sk-live-secret-5678" not in updated.text
            assert up_data["tools"][0]["status"] == "ready"
            assert up_data["tools"][0]["installed_via"] == "user_location"
            assert factory.version == v_before + 1
            assert len(invalidated_calls) == 1

            # Invalid tool location fails closed (400) without wiping saved settings.
            bad = client.put(
                "/settings",
                json={"model": "openai:changed", "tool_locations": {"demo-suite": str(tmp_path / "no-such-dir")}},
            )
            assert bad.status_code == 400
            assert load_model_settings(root).model == "openai:gpt-4o-mini"

            # POST /settings/refresh-tools clears cache, re-probes, and fires invalidation.
            refreshed = client.post("/settings/refresh-tools")
            assert refreshed.status_code == 200
            assert refreshed.json()["tools"][0]["status"] == "ready"
            assert factory.version == v_before + 2
            assert len(invalidated_calls) == 2
    finally:
        unregister_invalidation_hook(factory.invalidate)


def test_file_tree_lists_sorted_entries_skips_hidden_tmp_and_blocks_escape(tmp_path: Path) -> None:
    root = _make_fake_root(tmp_path)
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "runs" / "r1").mkdir(parents=True)
    (ws / "runs" / "r1" / "run.log").write_text("log line\n", encoding="utf-8")
    (ws / "runs" / "r1" / ".worker.json").write_text("{}", encoding="utf-8")
    (ws / "runs" / "r1" / "scratch.tmp").write_text("tmp", encoding="utf-8")
    (ws / "README.md").write_bytes(b"# ws\n")
    outside = tmp_path / "secret.txt"
    outside.write_text("top-secret", encoding="utf-8")
    (ws / "escape_link").symlink_to(outside)

    top_nodes = list_workspace_tree(ws, "/")
    assert [n.name for n in top_nodes] == ["data", "runs", "README.md"]
    assert all(isinstance(n, DirectoryTreeNode) for n in top_nodes)
    assert top_nodes[0].is_dir is True and top_nodes[0].size is None
    assert top_nodes[2].is_dir is False and top_nodes[2].size == 5

    run_nodes = list_workspace_tree(ws, "/runs/r1")
    assert [n.name for n in run_nodes] == ["run.log"]

    with pytest.raises(WorkspaceError) as esc:
        list_workspace_tree(ws, "/../")
    assert esc.value.code == "PATH_OUTSIDE_WORKSPACE"

    with _make_client(ws, root=root) as client:
        ok = client.get("/files/tree", params={"workspace_id": "ws1", "path": "/runs/r1"})
        assert ok.status_code == 200
        assert ok.json()["path"] == "/runs/r1"
        assert [e["name"] for e in ok.json()["entries"]] == ["run.log"]

        bad = client.get("/files/tree", params={"workspace_id": "ws1", "path": "/../../etc"})
        assert bad.status_code == 403


def test_html_preview_route_resolves_dirs_sets_csp_and_blocks_traversal_and_disallowed_types(tmp_path: Path) -> None:
    root = _make_fake_root(tmp_path)
    ws = tmp_path / "ws"
    report_dir = ws / "runs" / "r1" / "sample_html"
    report_dir.mkdir(parents=True)
    (report_dir / "index.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
    (report_dir / "chart.js").write_text("console.log('hi');", encoding="utf-8")
    alt_dir = ws / "runs" / "r1" / "alt_html" / "topmsv"
    alt_dir.mkdir(parents=True)
    (alt_dir / "report.html").write_text("<html><body>nested</body></html>", encoding="utf-8")
    (ws / "runs" / "r1" / "tool.exe").write_bytes(b"MZ")
    (ws / "runs" / "r1" / "script.py").write_text("print(1)\n", encoding="utf-8")
    outside = tmp_path / "outside.html"
    outside.write_text("<html>secret</html>", encoding="utf-8")
    (ws / "runs" / "r1" / "leak.html").symlink_to(outside)

    # Direct helper checks.
    resolved_dir, mime = resolve_html_preview_file(ws, "runs/r1/sample_html")
    assert resolved_dir == (report_dir / "index.html").resolve()
    assert mime.startswith("text/html")
    resolved_nested, _ = resolve_html_preview_file(ws, "runs/r1/alt_html")
    assert resolved_nested == (alt_dir / "report.html").resolve()

    with pytest.raises(WorkspaceError) as err:
        resolve_html_preview_file(ws, "../outside.html")
    assert err.value.code == "PATH_OUTSIDE_WORKSPACE"

    with _make_client(ws, root=root) as client:
        redir = client.get("/files/html/ws1/runs/r1/sample_html", follow_redirects=False)
        assert redir.status_code == 307
        assert redir.headers["location"] == "/files/html/ws1/runs/r1/sample_html/index.html"
        res_dir = client.get("/files/html/ws1/runs/r1/sample_html")
        assert res_dir.status_code == 200
        assert "<html><body>ok</body></html>" in res_dir.text
        assert res_dir.headers["x-content-type-options"] == "nosniff"
        assert res_dir.headers["content-security-policy"] == _EXPECTED_CSP

        res_js = client.get("/files/html/ws1/runs/r1/sample_html/chart.js")
        assert res_js.status_code == 200
        assert "javascript" in res_js.headers["content-type"]

        assert client.get("/files/html/ws1/runs/r1/tool.exe").status_code == 403
        assert client.get("/files/html/ws1/runs/r1/script.py").status_code == 403
        assert client.get("/files/html/ws1/runs/r1/leak.html").status_code == 403


def _spawn_sleeper() -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


def test_cancel_run_route_cancels_single_run_and_parent_batch(tmp_path: Path) -> None:
    root = _make_fake_root(tmp_path)
    ws = tmp_path / "ws"
    single_dir = ws / "runs" / "20261218-000001-single"
    batch_dir = ws / "runs" / "20261218-000002-batch"
    child_dir = ws / "runs" / "20261218-000002-child"
    for d in (single_dir, batch_dir, child_dir):
        d.mkdir(parents=True)

    proc_single = _spawn_sleeper()
    proc_batch = _spawn_sleeper()
    try:
        (single_dir / "run.json").write_text(
            json.dumps({
                "protocol": 1,
                "kind": "tool_run",
                "tool": "demo",
                "run_id": single_dir.name,
                "status": "running",
                "pid": proc_single.pid,
                "start_token": process_start_token(proc_single.pid),
            }),
            encoding="utf-8",
        )
        (child_dir / "run.json").write_text(
            json.dumps({
                "protocol": 1,
                "kind": "tool_run",
                "tool": "demo",
                "run_id": child_dir.name,
                "batch_id": batch_dir.name,
                "status": "running",
            }),
            encoding="utf-8",
        )
        (batch_dir / "batch.json").write_text(
            json.dumps({
                "protocol": 1,
                "kind": "tool_batch",
                "tool": "demo",
                "batch_id": batch_dir.name,
                "status": "running",
                "worker_pid": proc_batch.pid,
                "worker_start_token": process_start_token(proc_batch.pid),
                "runs": [{"run_id": child_dir.name, "status": "running", "outputs": []}],
            }),
            encoding="utf-8",
        )

        with _make_client(ws, root=root) as client:
            r1 = client.post(f"/runs/{single_dir.name}/cancel", params={"workspace_id": "ws1"})
            assert r1.status_code == 200
            assert r1.json()["status"] == "cancelled"

            # Cancelling via child run_id resolves batch_id and cancels the whole batch.
            r2 = client.post(f"/runs/{child_dir.name}/cancel", json={"workspace_id": "ws1"})
            assert r2.status_code == 200
            assert r2.json()["kind"] == "tool_batch"
            assert r2.json()["status"] == "cancelled"
            assert json.loads((child_dir / "run.json").read_text(encoding="utf-8"))["status"] == "cancelled"

            assert client.post(f"/runs/{single_dir.name}/cancel").status_code == 400
            assert client.post("/runs/nonexistent/cancel", params={"workspace_id": "ws1"}).status_code == 404
    finally:
        for proc in (proc_single, proc_batch):
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
