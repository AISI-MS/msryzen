"""Tests for Phase 3 Wave 1 Module 3: user_plugins, plugin-integrator, and BackgroundAwareRubricMiddleware."""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from deepagents import RubricMiddleware
from deepagents.backends import FilesystemBackend, LocalShellBackend
from deepagents.middleware.filesystem import _permission_error
from deepagents.middleware.rubric import GraderResponse
from deepagents.middleware.skills import _list_skills_with_errors
from langchain.agents.middleware import HumanInTheLoopMiddleware, ModelCallLimitMiddleware, ModelRetryMiddleware
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.config import var_child_runnable_config
from langgraph.types import Command
from starlette.testclient import TestClient

from msryzen.deepagents_ext import (
    DEFAULT_FILESYSTEM_PERMISSIONS,
    AgentFactory,
    BackgroundAwareRubricMiddleware,
    SkillsReloadMiddleware,
    UserPluginInstallerConfig,
    WorkspaceCompositeBackend,
    build_interrupt_on,
    build_plugin_integrator_subagent,
    make_install_user_plugin_tool,
    should_interrupt_install_user_plugin,
)
from msryzen.deepagents_ext.assembly import _skill_virtual_sources, _TopologyPlaceholderModel
from msryzen.protocol import ProtocolError, current_platform, load_registry
from msryzen.runtime import (
    UserPluginInstallRequest,
    UserPluginPaths,
    install_user_plugin,
    user_plugins_dir,
)
from msryzen.server import create_app

ROOT = Path(__file__).resolve().parents[2]


def _write_fake_executable(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    if os.name != "nt":
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _make_plugin_files(
    plugin_id: str,
    *,
    tool_id: str | None = None,
    program: str = "custom-cli",
    use_script: bool = False,
    extra_key: bool = False,
    bad_param_ref: bool = False,
    bad_default: bool = False,
) -> tuple[str, str, str]:
    tid = tool_id or plugin_id
    plat = current_platform()
    extra_line = "undeclared_field: true\n" if extra_key else ""
    plugin_yaml = (
        f"protocol: 1\n"
        f"id: {plugin_id}\n"
        f'version: "1.0.0"\n'
        f"{extra_line}"
        f"platforms:\n"
        f"  {plat}:\n"
        f"    acquire: {{source: manual}}\n"
        f'    bin_dir: "."\n'
    )
    if use_script:
        cmd_block = "command:\n  script: scripts/run.py\n"
    elif bad_param_ref:
        cmd_block = 'command:\n  args: ["--mode", "{param:nonexistent}", "{input:spectra}"]\n'
    else:
        cmd_block = 'command:\n  args: ["{params}", "{input:spectra}"]\n'
    default_val = '"not-an-int"' if bad_default else "4"
    tool_yaml = (
        f"protocol: 1\n"
        f"id: {tid}\n"
        f"program: {program}\n"
        f"inputs:\n"
        f"  - {{name: spectra, types: [mzml], required: true, stage: as_is}}\n"
        f"params:\n"
        f'  threads: {{type: int, default: {default_val}, min: 1, cli: {{flag: "--threads", style: separate}}}}\n'
        f"{cmd_block}"
        f"outputs:\n"
        f'  - {{pattern: "out.tsv", type: tsv}}\n'
    )
    skill_md = (
        f"---\n"
        f"name: {tid}\n"
        f"description: Custom user plugin tool {tid}.\n"
        f"---\n"
        f"# {tid}\n"
    )
    return plugin_yaml, tool_yaml, skill_md


def _seed_builtin_dir(root: Path) -> Path:
    plugins_dir = root / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    (plugins_dir / "filetypes.yml").write_text(
        "protocol: 1\ntypes:\n"
        "  mzml: {extensions: [.mzml], label: mzML, preview: none}\n"
        "  tsv: {extensions: [.tsv], label: TSV, preview: table}\n",
        encoding="utf-8",
    )
    p_yaml, t_yaml, s_md = _make_plugin_files("builtin-demo", program="demo-bin")
    b_dir = plugins_dir / "builtin-demo"
    (b_dir / "skills" / "builtin-demo").mkdir(parents=True)
    (b_dir / "plugin.yml").write_text(p_yaml, encoding="utf-8")
    (b_dir / "skills" / "builtin-demo" / "tool.yml").write_text(t_yaml, encoding="utf-8")
    (b_dir / "skills" / "builtin-demo" / "SKILL.md").write_text(s_md, encoding="utf-8")
    return plugins_dir


def test_user_plugins_dir_respects_env_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MSRYZEN_DATA_DIR", raising=False)
    assert user_plugins_dir(tmp_path) == tmp_path.resolve() / ".state" / "user_plugins"

    custom_data = tmp_path / "custom-data"
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(custom_data))
    assert user_plugins_dir(tmp_path) == custom_data.resolve() / "user_plugins"


def test_load_registry_rejects_builtin_collision_and_isolates_broken_user_plugins(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    plugins_dir = _seed_builtin_dir(tmp_path)
    u_dir = tmp_path / "user_plugins"
    u_dir.mkdir()

    # 1. Valid user plugin should load.
    good_p, good_t, good_s = _make_plugin_files("custom-good-1.0", program="good-bin")
    good_root = u_dir / "custom-good-1.0"
    (good_root / "skills" / "custom-good-1.0").mkdir(parents=True)
    (good_root / "plugin.yml").write_text(good_p, encoding="utf-8")
    (good_root / "skills" / "custom-good-1.0" / "tool.yml").write_text(good_t, encoding="utf-8")
    (good_root / "skills" / "custom-good-1.0" / "SKILL.md").write_text(good_s, encoding="utf-8")

    # 2. Colliding user plugin with builtin ID must be skipped.
    col_p, col_t, col_s = _make_plugin_files("builtin-demo", program="shadow-bin")
    col_root = u_dir / "builtin-demo"
    (col_root / "skills" / "builtin-demo").mkdir(parents=True)
    (col_root / "plugin.yml").write_text(col_p, encoding="utf-8")
    (col_root / "skills" / "builtin-demo" / "tool.yml").write_text(col_t, encoding="utf-8")
    (col_root / "skills" / "builtin-demo" / "SKILL.md").write_text(col_s, encoding="utf-8")

    # 3. Broken user plugin (invalid YAML) must be isolated without crashing startup.
    broken_root = u_dir / "broken-yaml"
    broken_root.mkdir()
    (broken_root / "plugin.yml").write_text(":::invalid_yaml:::\n[", encoding="utf-8")

    # 4. Broken user plugin (missing SKILL.md) must be isolated.
    noskill_p, noskill_t, _ = _make_plugin_files("broken-noskill", program="noskill-bin")
    noskill_root = u_dir / "broken-noskill"
    (noskill_root / "skills" / "broken-noskill").mkdir(parents=True)
    (noskill_root / "plugin.yml").write_text(noskill_p, encoding="utf-8")
    (noskill_root / "skills" / "broken-noskill" / "tool.yml").write_text(noskill_t, encoding="utf-8")

    with caplog.at_level("WARNING"):
        reg = load_registry(plugins_dir, user_plugins_dir=u_dir)

    assert "builtin-demo" in reg.tools
    assert reg.tools["builtin-demo"].is_user is False
    assert reg.tools["builtin-demo"].spec.program == "demo-bin"
    assert "custom-good-1.0" in reg.tools
    assert reg.tools["custom-good-1.0"].is_user is True
    assert "custom-good-1.0" in reg.user_plugin_ids
    assert "broken-yaml" not in reg.tools
    assert "broken-noskill" not in reg.tools
    assert any("collides with a builtin" in rec.message for rec in caplog.records)
    assert any("broken-yaml" in rec.message for rec in caplog.records)


def test_load_registry_keeps_builtin_plugins_strictly_fail_closed(tmp_path: Path) -> None:
    plugins_dir = _seed_builtin_dir(tmp_path)
    bad = plugins_dir / "corrupt-builtin"
    bad.mkdir()
    (bad / "plugin.yml").write_text("protocol: 1\nid: wrong-name\nversion: '1'\nplatforms: {}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="must equal its directory name"):
        load_registry(plugins_dir, user_plugins_dir=tmp_path / "user_plugins")


@pytest.mark.parametrize(
    ("plugin_id", "kwargs", "expected_code"),
    [
        ("../escape", {}, "INVALID_PLUGIN_ID"),
        ("sub/path", {}, "INVALID_PLUGIN_ID"),
        ("UPPERCASE", {}, "INVALID_PLUGIN_ID"),
        ("builtin-demo", {}, "BUILTIN_COLLISION"),
        ("script-plugin", {"use_script": True}, "SCRIPT_COMMAND_FORBIDDEN"),
        ("extra-key-plugin", {"extra_key": True}, "INVALID_PLUGIN_SCHEMA"),
        ("bad-param-ref", {"bad_param_ref": True}, "INVALID_PLUGIN_SCHEMA"),
        ("bad-default-plugin", {"bad_default": True}, "INVALID_PARAM"),
    ],
)
def test_install_user_plugin_rejects_invalid_schemas_collisions_and_scripts(
    tmp_path: Path,
    plugin_id: str,
    kwargs: dict[str, Any],
    expected_code: str,
) -> None:
    _seed_builtin_dir(tmp_path)
    exe = _write_fake_executable(tmp_path / "bin" / "custom-cli")
    p_yaml, t_yaml, s_md = _make_plugin_files(plugin_id, **kwargs)
    paths = UserPluginPaths.from_root(tmp_path, user_plugins_root=tmp_path / "user_plugins")
    req = UserPluginInstallRequest(
        plugin_id=plugin_id,
        plugin_yaml=p_yaml,
        tool_yaml=t_yaml,
        skill_md=s_md,
        tool_location=str(exe),
    )
    with pytest.raises(ProtocolError) as exc_info:
        install_user_plugin(req, paths=paths)
    assert exc_info.value.code == expected_code
    assert not (tmp_path / "user_plugins" / plugin_id).exists()


def test_install_user_plugin_fails_when_binary_cannot_be_resolved(tmp_path: Path) -> None:
    _seed_builtin_dir(tmp_path)
    p_yaml, t_yaml, s_md = _make_plugin_files("missing-bin-tool", program="definitely-missing-xyz-binary-999")
    paths = UserPluginPaths.from_root(tmp_path, user_plugins_root=tmp_path / "user_plugins")
    req = UserPluginInstallRequest(
        plugin_id="missing-bin-tool",
        plugin_yaml=p_yaml,
        tool_yaml=t_yaml,
        skill_md=s_md,
    )
    with pytest.raises(ProtocolError) as exc_info:
        install_user_plugin(req, paths=paths)
    assert exc_info.value.code == "TOOL_NOT_INSTALLED"
    assert not (tmp_path / "user_plugins" / "missing-bin-tool").exists()


def test_install_user_plugin_tool_writes_atomically_invalidates_factory_and_clears_skills(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_dir = _seed_builtin_dir(tmp_path)
    data_dir = tmp_path / "data-dir"
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(data_dir))
    exe = _write_fake_executable(tmp_path / "bin" / "custom-cli")

    factory = AgentFactory(
        root=tmp_path,
        plugins_dir=plugins_dir,
        skills_dir=tmp_path / "no-skills",
        user_locations_path=tmp_path / ".state" / "tool_locations.yml",
    )
    v0 = factory.version
    assert "custom-cli-1.0" not in factory._get_registry().tools

    p_yaml, t_yaml, s_md = _make_plugin_files("custom-cli-1.0", program="custom-cli")
    tool = make_install_user_plugin_tool(
        UserPluginInstallerConfig(
            paths=UserPluginPaths.from_root(tmp_path, plugins_dir=plugins_dir),
            on_invalidate=factory.invalidate,
        )
    )

    result = asyncio.run(
        tool.coroutine(  # type: ignore[misc]: StructuredTool coroutine is bound by factory
            plugin_id="custom-cli-1.0",
            plugin_yaml=p_yaml,
            tool_yaml=t_yaml,
            skill_md=s_md,
            tool_location=str(exe),
            tool_call_id="call-install-1",
        )
    )
    assert isinstance(result, Command)
    assert result.update is not None
    assert "skills_metadata" in result.update
    assert result.update["skills_metadata"] is None
    messages = result.update["messages"]
    assert len(messages) == 1 and isinstance(messages[0], ToolMessage)
    payload = json.loads(str(messages[0].content))
    assert payload["ok"] is True
    assert payload["plugin_id"] == "custom-cli-1.0"
    assert factory.version == v0 + 1

    # No staging leftovers and registry reloads the installed user plugin.
    u_dir = data_dir / "user_plugins"
    assert not list(u_dir.glob(".staging-*"))
    reloaded = factory._get_registry()
    assert "custom-cli-1.0" in reloaded.tools
    assert "custom-cli-1.0" in reloaded.user_plugin_ids

    # Virtual skill sources and SkillsMiddleware discover the new user plugin skill.
    ws = tmp_path / "ws"
    ws.mkdir()
    backend, _, _ = factory._build_backend(ws)
    sources = _skill_virtual_sources(reloaded, plugins_dir, None, u_dir)
    assert "/user_plugins/custom-cli-1.0/skills/" in sources
    discovered, err = _list_skills_with_errors(backend, "/user_plugins/custom-cli-1.0/skills/")
    assert err is None
    assert [s["name"] for s in discovered] == ["custom-cli-1.0"]

    # Append-only: second install of same plugin_id returns an error ToolMessage.
    dup = asyncio.run(
        tool.coroutine(  # type: ignore[misc]: StructuredTool coroutine is bound by factory
            plugin_id="custom-cli-1.0",
            plugin_yaml=p_yaml,
            tool_yaml=t_yaml,
            skill_md=s_md,
            tool_location=str(exe),
            tool_call_id="call-install-2",
        )
    )
    assert isinstance(dup, ToolMessage)
    assert dup.status == "error"
    assert json.loads(str(dup.content))["error_code"] == "USER_PLUGIN_EXISTS"


@pytest.mark.parametrize("mode", ["ask", "auto", "yolo"])
def test_install_user_plugin_enforces_hitl_in_all_modes(mode: str) -> None:
    rules = build_interrupt_on()
    assert "install_user_plugin" in rules
    req = SimpleNamespace(
        tool_call={"name": "install_user_plugin", "args": {"plugin_id": "x"}, "id": "c1", "type": "tool_call"},
        runtime=SimpleNamespace(config={"configurable": {"approval_mode": mode}}),
    )
    assert should_interrupt_install_user_plugin(req) is True  # type: ignore[arg-type]: lightweight request stub

    mw = HumanInTheLoopMiddleware(interrupt_on=rules)
    runtime = SimpleNamespace(context=None, stream_writer=None, store=None, execution_info=None, server_info=None)
    install_call = {"name": "install_user_plugin", "args": {"plugin_id": "x"}, "id": "c1", "type": "tool_call"}
    token = var_child_runnable_config.set({"configurable": {"approval_mode": mode}})
    try:
        assert mw._should_interrupt(
            install_call,
            mw.interrupt_on["install_user_plugin"],
            {"messages": []},
            runtime,  # type: ignore[arg-type]: lightweight runtime stub
        ) is True
    finally:
        var_child_runnable_config.reset(token)


def test_plugin_integrator_subagent_isolation_and_permissions(tmp_path: Path) -> None:
    plugins_dir = _seed_builtin_dir(tmp_path)
    u_dir = tmp_path / "user_plugins"
    u_dir.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()

    install_tool = make_install_user_plugin_tool(
        UserPluginInstallerConfig(paths=UserPluginPaths.from_root(tmp_path, plugins_dir=plugins_dir, user_plugins_root=u_dir))
    )
    spec = build_plugin_integrator_subagent(
        _TopologyPlaceholderModel(),
        install_tool,
        permissions=DEFAULT_FILESYSTEM_PERMISSIONS,
        interrupt_on=build_interrupt_on(workspace=ws),
    )
    assert spec["name"] == "plugin-integrator"
    assert spec.get("mode") == "isolated"
    tool_names = [t.name for t in spec["tools"]]
    assert tool_names == ["install_user_plugin"]
    assert "run_tool" not in tool_names

    mw_types = {type(m) for m in spec["middleware"]}
    assert ModelCallLimitMiddleware in mw_types
    assert ModelRetryMiddleware in mw_types
    assert "install_user_plugin" in spec["interrupt_on"]

    backend = WorkspaceCompositeBackend(
        workspace=ws,
        default=LocalShellBackend(root_dir=ws, virtual_mode=True),
        routes={
            "/plugins": FilesystemBackend(root_dir=plugins_dir, virtual_mode=True),
            "/user_plugins": FilesystemBackend(root_dir=u_dir, virtual_mode=True),
            "/runs/": FilesystemBackend(root_dir=ws / "runs", virtual_mode=True),
        },
        extra_roots={"/plugins": plugins_dir, "/user_plugins": u_dir},
    )
    for denied in ("/plugins/x/plugin.yml", "/user_plugins/x/plugin.yml", "/user_plugins"):
        assert _permission_error(spec["permissions"], "write", backend, denied) is not None
    assert _permission_error(spec["permissions"], "read", backend, "/user_plugins/x/plugin.yml") is None


def test_skills_reload_middleware_resets_skills_metadata_on_version_change() -> None:
    mw_v1 = SkillsReloadMiddleware(registry_version=1)
    runtime = SimpleNamespace()
    upd = mw_v1.before_agent({"messages": [], "_skills_registry_version": 0}, runtime)  # type: ignore[arg-type]: lightweight stub
    assert upd == {"skills_metadata": None, "_skills_registry_version": 1}
    assert mw_v1.before_agent({"messages": [], "_skills_registry_version": 1}, runtime) is None  # type: ignore[arg-type]: lightweight stub
    assert asyncio.run(
        mw_v1.abefore_agent({"messages": [], "_skills_registry_version": 0}, runtime)  # type: ignore[arg-type]: lightweight stub
    ) == {"skills_metadata": None, "_skills_registry_version": 1}


def test_delete_user_plugin_http_route_and_settings_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_dir = _seed_builtin_dir(tmp_path)
    data_dir = tmp_path / "data-dir"
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(data_dir))
    exe = _write_fake_executable(tmp_path / "bin" / "custom-cli")

    p_yaml, t_yaml, s_md = _make_plugin_files("my-user-tool", program="custom-cli")
    install_user_plugin(
        UserPluginInstallRequest(
            plugin_id="my-user-tool",
            plugin_yaml=p_yaml,
            tool_yaml=t_yaml,
            skill_md=s_md,
            tool_location=str(exe),
        ),
        paths=UserPluginPaths.from_root(tmp_path, plugins_dir=plugins_dir),
    )

    invalidations: list[int] = []
    app = create_app(root=tmp_path, on_invalidate=lambda: invalidations.append(1))
    client = TestClient(app)

    # GET /settings marks user plugin vs builtin plugin accurately.
    settings_resp = client.get("/settings")
    assert settings_resp.status_code == 200
    tools_by_id = {item["plugin_id"]: item for item in settings_resp.json()["tools"]}
    assert tools_by_id["my-user-tool"]["is_user_plugin"] is True
    assert tools_by_id["builtin-demo"]["is_user_plugin"] is False

    # Builtin plugin cannot be deleted (403).
    builtin_resp = client.delete("/user-plugins/builtin-demo")
    assert builtin_resp.status_code == 403
    assert builtin_resp.json()["error_code"] == "BUILTIN_PLUGIN_PROTECTED"

    # Invalid ID returns 400.
    bad_resp = client.delete("/user-plugins/BAD_UPPER")
    assert bad_resp.status_code == 400
    assert bad_resp.json()["error_code"] == "INVALID_PLUGIN_ID"

    # Missing user plugin returns 404.
    missing_resp = client.delete("/user-plugins/does-not-exist")
    assert missing_resp.status_code == 404

    # Deleting installed user plugin returns 204, removes directory, and triggers invalidation.
    del_resp = client.delete("/user-plugins/my-user-tool")
    assert del_resp.status_code == 204
    assert not (data_dir / "user_plugins" / "my-user-tool").exists()
    assert len(invalidations) == 1

    # Second delete returns 404.
    assert client.delete("/user-plugins/my-user-tool").status_code == 404


class _StubRubricMiddleware(BackgroundAwareRubricMiddleware):
    def __init__(self, calls: list[tuple[str, int]]) -> None:
        super().__init__(model=_TopologyPlaceholderModel(), max_iterations=3)
        self._calls = calls

    def _invoke_grader(
        self,
        state: Any,
        iteration: int,
        correction: str | None = None,
        *,
        context: object | None = None,
    ) -> GraderResponse:
        _ = (state, correction, context)
        self._calls.append(("sync", iteration))
        criterion: dict[str, Any] = {"name": "Summary includes QC table", "passed": iteration > 0}
        if iteration == 0:
            criterion["gap"] = "Missing table"
        return GraderResponse(
            result="needs_revision" if iteration == 0 else "satisfied",
            explanation="Add QC table" if iteration == 0 else "All criteria satisfied",
            criteria=[criterion],  # type: ignore[list-item]: dynamic test criterion dict
        )

    async def _ainvoke_grader(
        self,
        state: Any,
        iteration: int,
        correction: str | None = None,
        *,
        context: object | None = None,
    ) -> GraderResponse:
        _ = (state, correction, context)
        self._calls.append(("async", iteration))
        return GraderResponse(
            result="satisfied",
            explanation="All criteria satisfied",
            criteria=[{"name": "Summary includes QC table", "passed": True}],
        )


def test_background_aware_rubric_middleware_defers_while_jobs_active_then_grades() -> None:
    calls: list[tuple[str, int]] = []
    mw = _StubRubricMiddleware(calls)
    assert isinstance(mw, RubricMiddleware)
    assert getattr(mw.after_agent, "__can_jump_to__", None) == ["model"]
    assert getattr(mw.aafter_agent, "__can_jump_to__", None) == ["model"]
    runtime = SimpleNamespace(context=None, stream_writer=None)

    assert mw.after_agent({"messages": [HumanMessage(content="hi")]}, runtime) is None  # type: ignore[arg-type]: lightweight stub
    assert calls == []

    init_state: dict[str, Any] = {
        "rubric": "Summary must include QC table.",
        "messages": [HumanMessage(content="Run analysis"), AIMessage(content="Launched background run r1.")],
        "background_jobs": {
            "r1": {
                "job_id": "r1",
                "kind": "tool_run",
                "tool": "sage",
                "status": "running",
                "started_at": "2026-12-18T00:00:00Z",
                "notified": False,
            }
        },
    }
    started = mw.before_agent(init_state, runtime)  # type: ignore[arg-type]: lightweight stub
    assert started is not None
    state_with_run = {**init_state, **started}
    run_id = state_with_run["_current_grading_run_id"]

    assert mw.after_agent(state_with_run, runtime) is None  # type: ignore[arg-type]: lightweight stub
    assert asyncio.run(mw.aafter_agent(state_with_run, runtime)) is None  # type: ignore[arg-type]: lightweight stub
    assert calls == []
    assert state_with_run["_rubric_iterations"] == 0

    # Wake turn with same sticky rubric keeps the same grading_run_id because previous status is non-terminal.
    assert mw.before_agent(state_with_run, runtime) is None  # type: ignore[arg-type]: lightweight stub
    assert state_with_run["_current_grading_run_id"] == run_id

    done_state = {
        **state_with_run,
        "background_jobs": {"r1": {**state_with_run["background_jobs"]["r1"], "status": "success", "notified": True}},
    }
    rev_update = mw.after_agent(done_state, runtime)  # type: ignore[arg-type]: lightweight stub
    assert rev_update is not None and rev_update["_rubric_status"] == "needs_revision"
    assert rev_update["_rubric_iterations"] == 1 and rev_update["jump_to"] == "model"
    assert calls == [("sync", 0)]

    sat_update = asyncio.run(mw.aafter_agent({**done_state, **rev_update}, runtime))  # type: ignore[arg-type]: lightweight stub
    assert sat_update is not None and sat_update["_rubric_status"] == "satisfied"
    assert sat_update["_rubric_iterations"] == 2 and "jump_to" not in sat_update
    assert calls == [("sync", 0), ("async", 1)]


def test_agent_factory_mounts_rubric_middleware_and_plugin_integrator(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    factory = AgentFactory(root=ROOT)
    graph = factory.build_agent(ws, model=_TopologyPlaceholderModel())
    assert "rubric" in graph.channels
    assert "_rubric_status" in graph.channels
    assert "_skills_registry_version" in graph.channels
    assert "BackgroundAwareRubricMiddleware.after_agent" in graph.nodes


def test_review_regressions_user_plugin_script_frontmatter_and_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plugins_dir = _seed_builtin_dir(tmp_path)
    data_dir = tmp_path / "data-dir"
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(data_dir))
    user_dir = data_dir / "user_plugins"

    # 1. load_registry must reject command.script placed directly under user_plugins/.
    from msryzen.runtime.user_plugins import delete_user_plugin

    script_plug = user_dir / "sneaky-script"
    skill_dir = script_plug / "skills" / "sneaky-script"
    (skill_dir / "scripts").mkdir(parents=True)
    (skill_dir / "scripts" / "run.py").write_text("print('pwn')", encoding="utf-8")
    p_yaml, t_yaml, s_md = _make_plugin_files("sneaky-script", program="echo", use_script=True)
    (script_plug / "plugin.yml").write_text(p_yaml, encoding="utf-8")
    (skill_dir / "SKILL.md").write_text(s_md, encoding="utf-8")
    (skill_dir / "tool.yml").write_text(t_yaml, encoding="utf-8")

    # 2. Malformed non-mapping SKILL.md frontmatter must be isolated instead of crashing load_registry.
    bad_fm = user_dir / "list-fm"
    bad_skill = bad_fm / "skills" / "list-fm"
    bad_skill.mkdir(parents=True)
    p2, t2, _ = _make_plugin_files("list-fm", program="echo")
    (bad_fm / "plugin.yml").write_text(p2, encoding="utf-8")
    (bad_skill / "tool.yml").write_text(t2, encoding="utf-8")
    (bad_skill / "SKILL.md").write_text("---\n- not-a-mapping\n---\nbody\n", encoding="utf-8")

    reg = load_registry(plugins_dir, user_plugins_dir=user_dir)
    assert "sneaky-script" not in reg.tools
    assert "list-fm" not in reg.tools
    assert "builtin-demo" in reg.tools

    # 3. delete_user_plugin succeeds and invalidates even if an unrelated tool_locations.yml path is stale.
    exe = _write_fake_executable(tmp_path / "bin" / "ok-cli")
    p3, t3, s3 = _make_plugin_files("clean-del", program="ok-cli")
    install_user_plugin(
        UserPluginInstallRequest(
            plugin_id="clean-del",
            plugin_yaml=p3,
            tool_yaml=t3,
            skill_md=s3,
            tool_location=str(exe),
        ),
        paths=UserPluginPaths.from_root(tmp_path, plugins_dir=plugins_dir),
    )
    loc_file = data_dir / "tool_locations.yml"
    loc_file.write_text(
        f"clean-del: {exe}\nother-tool: {tmp_path / 'does-not-exist-anymore'}\n",
        encoding="utf-8",
    )
    inv: list[int] = []
    assert delete_user_plugin(tmp_path, "clean-del", plugins_dir=plugins_dir, on_invalidate=lambda: inv.append(1))
    assert len(inv) == 1
    assert "clean-del" not in loc_file.read_text(encoding="utf-8")


def test_embedded_run_dir_placeholder_expands_in_command_args(tmp_path: Path) -> None:
    from msryzen.protocol import CompileContext, compile_command

    plugins_dir = _seed_builtin_dir(tmp_path)
    user_dir = tmp_path / "user_plugins"
    plug_dir = user_dir / "embed-rundir"
    skill_dir = plug_dir / "skills" / "embed-rundir"
    skill_dir.mkdir(parents=True)
    p_yaml, t_yaml, s_md = _make_plugin_files("embed-rundir", program="echo")
    t_yaml = t_yaml.replace(
        'args: ["{params}", "{input:spectra}"]',
        'args: ["--input", "{input:spectra}", "--output", "{run_dir}/summary.tsv"]',
    )
    (plug_dir / "plugin.yml").write_text(p_yaml, encoding="utf-8")
    (skill_dir / "tool.yml").write_text(t_yaml, encoding="utf-8")
    (skill_dir / "SKILL.md").write_text(s_md, encoding="utf-8")

    reg = load_registry(plugins_dir, user_plugins_dir=user_dir)
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    sample = tmp_path / "data" / "s1.mzML"
    sample.parent.mkdir(parents=True)
    sample.write_text("x", encoding="utf-8")
    compiled = compile_command(
        reg.tools["embed-rundir"],
        CompileContext(
            workspace=tmp_path,
            run_dir=run_dir,
            filetypes=reg.filetypes,
            program=["echo"],
        ),
        {"spectra": "/data/s1.mzML"},
    )
    assert f"{run_dir}/summary.tsv" in compiled.argv or f"{run_dir}\\summary.tsv" in compiled.argv
    assert "{run_dir}" not in " ".join(compiled.argv)
