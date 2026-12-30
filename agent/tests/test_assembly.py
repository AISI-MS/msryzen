"""Tests for L3 lazy assembly, retry policy, permissions, Windows Git Bash execute, and L3/L4 isolation."""
from __future__ import annotations

import ast
import asyncio
import importlib
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from deepagents.backends import FilesystemBackend, LocalShellBackend
from deepagents.middleware.filesystem import _permission_error
from langchain.agents.middleware import ModelCallLimitMiddleware, ModelRetryMiddleware
from langchain_openai import ChatOpenAI

import msryzen.deepagents_ext.backend as backend_mod
from msryzen.deepagents_ext import (
    DEFAULT_FILESYSTEM_PERMISSIONS,
    AgentFactory,
    WorkspaceCompositeBackend,
    build_chat_model,
    build_isolated_gp_subagent,
    is_retryable_model_error,
    resolve_git_bash,
)

ROOT = Path(__file__).resolve().parents[2]
L3_DIR = ROOT / "agent" / "msryzen" / "deepagents_ext"
L4_DIR = ROOT / "agent" / "msryzen" / "server"


class _StatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code


class _ResponseStatusError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP {status_code}")
        self.response = SimpleNamespace(status_code=status_code)


def test_import_agent_and_topology_without_api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("DSPROXY_API_KEY", "OPENAI_API_KEY", "MSRYZEN_MODEL", "MSRYZEN_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    agent_mod = importlib.import_module("agent")
    assert callable(agent_mod.make_agent)
    topology = agent_mod.factory.get_topology()
    assert topology is not None
    # Topology is cached and read-only; make_agent returns it for non-run contexts without API keys.
    runtime = SimpleNamespace(access_context="threads.read", store=None)
    got = asyncio.run(agent_mod.make_agent({}, runtime))  # type: ignore[arg-type]  # lightweight stub
    assert got is topology


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (_StatusError(429), True),
        (_StatusError(500), True),
        (_StatusError(502), True),
        (_StatusError(503), True),
        (_ResponseStatusError(504), True),
        (TimeoutError("timed out"), True),
        (ConnectionError("reset"), True),
        (httpx.ConnectTimeout("connect timeout"), True),
        (httpx.ConnectError("connect refused"), True),
        (_StatusError(400), False),
        (_StatusError(401), False),
        (_StatusError(403), False),
        (_StatusError(404), False),
        (_StatusError(422), False),
        (_ResponseStatusError(401), False),
        (ValueError("bad input"), False),
    ],
)
def test_is_retryable_model_error_filters_transient_vs_client_errors(exc: Exception, expected: bool) -> None:
    assert is_retryable_model_error(exc) is expected


def _clear_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(var, raising=False)


def test_build_chat_model_disables_sdk_retries_and_requires_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_proxy_env(monkeypatch)
    with pytest.raises(ValueError, match="API key"):
        build_chat_model(env={})

    model = build_chat_model(
        env={
            "DSPROXY_API_KEY": "test-key",
            "DSPROXY_BASE_URL": "http://127.0.0.1:9999/v1",
            "DA_MODEL": "demo-model",
        }
    )
    assert isinstance(model, ChatOpenAI)
    assert model.max_retries == 0
    assert model.model_name == "demo-model"


def test_filesystem_permissions_deny_plugins_and_run_metadata_allow_data(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "runs" / "r1").mkdir(parents=True)
    plugins = tmp_path / "plugins"
    plugins.mkdir()

    shell = LocalShellBackend(root_dir=ws, virtual_mode=True)
    backend = WorkspaceCompositeBackend(
        workspace=ws,
        default=shell,
        routes={
            "/plugins": FilesystemBackend(root_dir=plugins, virtual_mode=True),
            "/runs/": FilesystemBackend(root_dir=ws / "runs", virtual_mode=True),
        },
        extra_roots={"/plugins": plugins},
    )
    rules = list(DEFAULT_FILESYSTEM_PERMISSIONS)

    for denied in ("/plugins", "/plugins/foo.py", "/runs/r1/run.json", "/runs/r1/batch.json"):
        assert _permission_error(rules, "write", backend, denied) is not None, f"Expected deny for {denied}"

    assert _permission_error(rules, "write", backend, "/data/out.txt") is None
    assert _permission_error(rules, "read", backend, "/plugins/foo.py") is None
    assert _permission_error(rules, "read", backend, "/runs/r1/run.json") is None
    # Root ls deduplicates /runs/ and normalizes /plugins/ trailing slash.
    root_entries = [entry["path"] for entry in backend.ls("/").entries or []]
    assert root_entries.count("/runs/") == 1
    assert "/plugins/" in root_entries


def test_isolated_gp_subagent_enforces_limits_and_excludes_run_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_proxy_env(monkeypatch)
    fake_model = build_chat_model(env={"DSPROXY_API_KEY": "test-key"})
    spec = build_isolated_gp_subagent(fake_model)
    assert spec["name"] == "general-purpose"
    assert spec["tools"] == []
    mw_types = {type(m) for m in spec["middleware"]}
    assert ModelCallLimitMiddleware in mw_types
    assert ModelRetryMiddleware in mw_types


def test_agent_factory_versioned_cache_invalidation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_proxy_env(monkeypatch)
    monkeypatch.setenv("DSPROXY_API_KEY", "test-key")
    ws = tmp_path / "ws"
    ws.mkdir()
    factory = AgentFactory(root=ROOT)
    v0 = factory.version
    g1 = factory.get_agent(ws)
    g2 = factory.get_agent(ws)
    assert g1 is g2

    v1 = factory.invalidate()
    assert v1 == v0 + 1
    g3 = factory.get_agent(ws)
    assert g3 is not g1


def test_resolve_git_bash_prefers_env_then_standard_paths_and_ignores_wsl(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_bash = tmp_path / "bash.exe"
    fake_bash.write_text("", encoding="utf-8")

    monkeypatch.setenv("MSRYZEN_BASH", str(fake_bash))
    assert resolve_git_bash() == str(fake_bash)

    monkeypatch.delenv("MSRYZEN_BASH", raising=False)
    monkeypatch.setattr(
        os.path,
        "isfile",
        lambda p: str(p) == r"C:\Program Files\Git\usr\bin\bash.exe",
    )
    monkeypatch.setattr(shutil, "which", lambda _name: r"C:\Windows\System32\bash.exe")
    assert resolve_git_bash() == r"C:\Program Files\Git\usr\bin\bash.exe"

    # When only WSL System32\bash.exe is on PATH and standard Git Bash paths are absent, ignore WSL.
    monkeypatch.setattr(os.path, "isfile", lambda _p: False)
    monkeypatch.setattr(shutil, "which", lambda _name: r"C:\Windows\System32\bash.exe")
    assert resolve_git_bash() is None

    # Non-WSL bash on PATH (e.g. custom Git install) is accepted.
    monkeypatch.setattr(shutil, "which", lambda _name: r"D:\Tools\Git\usr\bin\bash.exe")
    assert resolve_git_bash() == r"D:\Tools\Git\usr\bin\bash.exe"


def test_workspace_composite_backend_windows_git_bash_dispatch_with_spaces_and_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "my workspace"
    (ws / "data").mkdir(parents=True)
    plugins = tmp_path / "my plugins"
    (plugins / "demo" / "scripts").mkdir(parents=True)

    shell = LocalShellBackend(root_dir=ws, virtual_mode=True)
    backend = WorkspaceCompositeBackend(
        workspace=ws,
        default=shell,
        routes={},
        extra_roots={"/plugins": plugins},
    )

    recorded_calls: list[tuple[list[str], dict[str, Any]]] = []

    import io

    class _FakeProc:
        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            recorded_calls.append((argv, kwargs))
            self.pid = 42424
            self.returncode = 0
            self.stdout = io.StringIO("ok\n")
            self.stderr = io.StringIO("")

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            return self.returncode

    fake_git = tmp_path / "Git" / "usr" / "bin"
    fake_git.mkdir(parents=True)
    fake_bash = fake_git / "bash.exe"
    fake_bash.write_text("", encoding="utf-8")

    monkeypatch.setattr(backend_mod, "_is_windows", lambda: True)
    monkeypatch.setattr(backend_mod, "resolve_git_bash", lambda: str(fake_bash))
    monkeypatch.setattr(backend_mod.subprocess, "Popen", _FakeProc)

    res = backend.execute("python3 /plugins/demo/scripts/summarize.py /data/in.tsv")
    assert res.exit_code == 0 and res.output.strip() == "ok"
    assert len(recorded_calls) == 1
    argv, kwargs = recorded_calls[0]
    assert argv[0] == str(fake_bash)
    assert argv[1] == "-c"
    assert f"'{plugins.resolve().as_posix()}'/demo/scripts/summarize.py" in argv[2]
    assert f"'{ws.resolve().as_posix()}'/data/in.tsv" in argv[2]
    assert kwargs["shell"] is False
    assert kwargs["cwd"] == str(ws.resolve())
    assert kwargs["env"]["PYTHONUTF8"] == "1"
    assert str(fake_git) in kwargs["env"]["PATH"]

    # Async path delegates via asyncio.to_thread as well.
    async_res = asyncio.run(backend.aexecute("ls /data"))
    assert async_res.exit_code == 0
    assert len(recorded_calls) == 2


def test_workspace_composite_backend_windows_git_bash_timeout_kills_tree(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io

    from deepagents.backends import LocalShellBackend

    ws = tmp_path / "ws"
    ws.mkdir()
    backend = backend_mod.WorkspaceCompositeBackend(
        workspace=ws,
        default=LocalShellBackend(root_dir=ws, virtual_mode=True),
        routes={},
    )
    killed_pids: list[int] = []

    class _TimeoutProc:
        def __init__(self, _argv: list[str], **_kwargs: Any) -> None:
            self.pid = 51515
            self.returncode: int | None = None
            self.stdout = io.StringIO("partial")
            self.stderr = io.StringIO("")

        def poll(self) -> int | None:
            return self.returncode

        def wait(self, timeout: float | None = None) -> int:
            self.returncode = -9
            return -9

    monkeypatch.setattr(backend_mod, "_is_windows", lambda: True)
    monkeypatch.setattr(backend_mod, "resolve_git_bash", lambda: r"C:\Program Files\Git\usr\bin\bash.exe")
    monkeypatch.setattr(backend_mod.subprocess, "Popen", _TimeoutProc)
    monkeypatch.setattr(backend_mod, "kill_process_tree", lambda pid: killed_pids.append(pid))
    timed = backend.execute("sleep 99", timeout=1)
    assert timed.exit_code == 124
    assert "timed out" in timed.output.lower()
    assert killed_pids == [51515]


def test_workspace_composite_backend_dedupes_runs_glob_grep_and_missing_runs(tmp_path: Path) -> None:
    from deepagents.backends import FilesystemBackend, LocalShellBackend

    ws = tmp_path / "ws"
    ws.mkdir()
    backend = backend_mod.WorkspaceCompositeBackend(
        workspace=ws,
        default=LocalShellBackend(root_dir=ws, virtual_mode=True),
        routes={"/runs/": FilesystemBackend(root_dir=ws / "runs", virtual_mode=True)},
    )
    # Fresh workspace without runs/ returns empty list instead of route path_not_found error.
    empty_runs = backend.ls("/runs")
    assert empty_runs.error is None and empty_runs.entries == []

    (ws / "runs" / "r1").mkdir(parents=True)
    (ws / "runs" / "r1" / "summary.md").write_text("unique_token_xyz\n", encoding="utf-8")
    glob_res = backend.glob("**/*.md", "/")
    assert glob_res.matches is not None
    assert [m["path"] for m in glob_res.matches].count("/runs/r1/summary.md") == 1

    grep_res = backend.grep("unique_token_xyz", "/")
    assert grep_res.matches is not None
    assert len(grep_res.matches) == 1


def _collect_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


@pytest.mark.parametrize("py_file", sorted(L3_DIR.glob("*.py")), ids=lambda p: f"L3/{p.name}")
def test_l3_import_boundaries(py_file: Path) -> None:
    forbidden = ("starlette", "msryzen.server", "server")
    for mod in _collect_imports(py_file):
        assert not any(mod == p or mod.startswith(f"{p}.") for p in forbidden), f"Forbidden L3 import {mod} in {py_file}"


@pytest.mark.parametrize("py_file", sorted(L4_DIR.glob("*.py")), ids=lambda p: f"L4/{p.name}")
def test_l4_import_boundaries(py_file: Path) -> None:
    forbidden = (
        "deepagents",
        "langchain",
        "langchain_core",
        "langchain_openai",
        "langgraph",
        "langgraph_api",
        "langgraph_sdk",
        "msryzen.protocol",
        "msryzen.deepagents_ext",
        "protocol",
        "deepagents_ext",
    )
    for mod in _collect_imports(py_file):
        assert not any(mod == p or mod.startswith(f"{p}.") for p in forbidden), f"Forbidden L4 import {mod} in {py_file}"
