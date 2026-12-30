"""Regression tests for Harness fixes: validate_user_plugin, run_background_command, RunBudgetNoticeMiddleware."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import stat
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.types import Command

from msryzen.deepagents_ext import (
    AgentFactory,
    BackgroundAwareRubricMiddleware,
    BackgroundJobMiddleware,
    RunBudgetNoticeMiddleware,
    UserPluginInstallerConfig,
    build_chat_model,
    build_interrupt_on,
    make_install_user_plugin_tool,
    make_run_background_command_tool,
    make_run_tool,
    make_validate_user_plugin_tool,
    sanitize_tool_message_media,
)
from msryzen.runtime import (
    UserPluginInstallRequest,
    UserPluginPaths,
    build_lineage,
    install_user_plugin,
    load_model_settings,
    reconcile_job,
    save_model_settings,
    validate_user_plugin,
)


def _make_fake_binary(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        cmd = path.with_suffix(".cmd")
        cmd.write_text("@echo off\r\necho ok\r\n", encoding="utf-8")
        return cmd
    path.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _sample_plugin_yaml(plugin_id: str = "demo-tool", version: str = "1.0.0") -> tuple[str, str, str]:
    suffix = ".cmd" if os.name == "nt" else ""
    plugin_yml = (
        f"protocol: 1\n"
        f"id: {plugin_id}\n"
        f"version: '{version}'\n"
        f"platforms:\n"
        f"  any:\n"
        f"    acquire:\n"
        f"      source: manual\n"
        f"    bin_dir: '.'\n"
        f"    exe_suffix: '{suffix}'\n"
    )
    tool_yml = (
        f"protocol: 1\n"
        f"id: {plugin_id}\n"
        f"program: {plugin_id}\n"
        f"inputs:\n"
        f"  - name: spectrum\n"
        f"    types: [mzml]\n"
        f"    required: true\n"
        f"params:\n"
        f"  threads:\n"
        f"    type: int\n"
        f"    default: 4\n"
        f"    cli:\n"
        f"      flag: -t\n"
        f"      style: attached\n"
        f"command:\n"
        f"  args:\n"
        f"    - '{{params}}'\n"
        f"    - '-I{{input:spectrum}}'\n"
        f"outputs:\n"
        f"  - pattern: '*.tsv'\n"
        f"    type: tsv\n"
        f"    required: false\n"
    )
    skill_md = f"---\nname: {plugin_id}\ndescription: Demo custom tool.\n---\n\nRun {plugin_id}.\n"
    return plugin_yml, tool_yml, skill_md


def _make_plugin_paths(tmp_path: Path) -> UserPluginPaths:
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    (plugins_dir / "filetypes.yml").write_text(
        "protocol: 1\ntypes:\n  mzml: {extensions: [.mzML], label: mzML, preview: none}\n"
        "  tsv: {extensions: [.tsv], label: TSV, preview: table}\n",
        encoding="utf-8",
    )
    return UserPluginPaths(
        root=tmp_path,
        plugins_dir=plugins_dir,
        user_plugins_root=tmp_path / "data" / "user_plugins",
        tools_root=tmp_path / "data" / "tools",
        config_locations_path=tmp_path / "config" / "tool_locations.yml",
        user_locations_path=tmp_path / "data" / "tool_locations.yml",
    )


def test_validate_user_plugin_is_strictly_read_only_and_returns_argv(tmp_path: Path) -> None:
    paths = _make_plugin_paths(tmp_path)
    binary = _make_fake_binary(tmp_path / "bin" / "demo-tool")
    plugin_yml, tool_yml, skill_md = _sample_plugin_yaml("demo-tool")
    req = UserPluginInstallRequest(
        plugin_id="demo-tool",
        plugin_yaml=plugin_yml,
        tool_yaml=tool_yml,
        skill_md=skill_md,
        tool_location=str(binary),
    )

    result = validate_user_plugin(req, paths=paths)
    assert result.valid is True
    assert result.plugin_id == "demo-tool"
    assert result.resolved_executable == str(binary.resolve())
    assert "-t4" in result.dry_run_argv
    assert any(arg.startswith("-I") and arg.endswith(".mzML") for arg in result.dry_run_argv)
    assert not paths.user_plugins_root.exists()
    assert not paths.user_locations_path.exists()


def test_validate_user_plugin_tool_is_read_only_and_skips_hitl(tmp_path: Path) -> None:
    paths = _make_plugin_paths(tmp_path)
    binary = _make_fake_binary(tmp_path / "bin" / "demo-tool")
    plugin_yml, tool_yml, skill_md = _sample_plugin_yaml("demo-tool", version="1.0.0")
    invalidated = 0

    def _on_inv() -> None:
        nonlocal invalidated
        invalidated += 1

    cfg = UserPluginInstallerConfig(paths=paths, on_invalidate=_on_inv)
    val_tool = make_validate_user_plugin_tool(cfg)
    inst_tool = make_install_user_plugin_tool(cfg)

    msg = asyncio.run(
        val_tool.ainvoke(
            {
                "name": "validate_user_plugin",
                "id": "call-val-1",
                "type": "tool_call",
                "args": {
                    "plugin_id": "demo-tool",
                    "plugin_yaml": plugin_yml,
                    "tool_yaml": tool_yml,
                    "skill_md": skill_md,
                    "tool_location": str(binary),
                },
            }
        )
    )
    assert isinstance(msg, ToolMessage)
    assert msg.status == "success"
    payload = json.loads(str(msg.content))
    assert payload["ok"] is True and payload["valid"] is True
    assert invalidated == 0
    assert not (paths.user_plugins_root / "demo-tool").exists()

    rules = build_interrupt_on(workspace=tmp_path)
    assert "validate_user_plugin" not in rules
    assert "install_user_plugin" in rules
    assert inst_tool.name == "install_user_plugin"


def test_validate_user_plugin_tool_checks_replace_existing_without_mutating(tmp_path: Path) -> None:
    paths = _make_plugin_paths(tmp_path)
    binary = _make_fake_binary(tmp_path / "bin" / "demo-tool")
    plugin_yml, tool_yml, skill_md = _sample_plugin_yaml("demo-tool", version="1.0.0")
    val_tool = make_validate_user_plugin_tool(UserPluginInstallerConfig(paths=paths))

    install_user_plugin(
        UserPluginInstallRequest(
            plugin_id="demo-tool",
            plugin_yaml=plugin_yml,
            tool_yaml=tool_yml,
            skill_md=skill_md,
            tool_location=str(binary),
        ),
        paths=paths,
    )
    plugin_v2, _, _ = _sample_plugin_yaml("demo-tool", version="2.0.0")
    base_args = {
        "plugin_id": "demo-tool",
        "plugin_yaml": plugin_v2,
        "tool_yaml": tool_yml,
        "skill_md": skill_md,
        "tool_location": str(binary),
    }
    err_msg = asyncio.run(
        val_tool.ainvoke(
            {"name": "validate_user_plugin", "id": "call-val-2", "type": "tool_call", "args": {**base_args, "replace_existing": False}}
        )
    )
    assert err_msg.status == "error"
    assert json.loads(str(err_msg.content))["error_code"] == "USER_PLUGIN_EXISTS"

    ok_v2 = asyncio.run(
        val_tool.ainvoke(
            {"name": "validate_user_plugin", "id": "call-val-3", "type": "tool_call", "args": {**base_args, "replace_existing": True}}
        )
    )
    assert ok_v2.status == "success"
    assert json.loads(str(ok_v2.content))["version"] == "2.0.0"
    assert "1.0.0" in (paths.user_plugins_root / "demo-tool" / "plugin.yml").read_text(encoding="utf-8")


def test_run_background_command_rejects_escape_empty_and_enforces_hitl(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    bg_tool = make_run_background_command_tool(ws)

    escape_msg = asyncio.run(
        bg_tool.ainvoke(
            {
                "name": "run_background_command",
                "id": "call-bg-escape",
                "type": "tool_call",
                "args": {"command": "echo hi", "cwd": "../outside"},
            }
        )
    )
    assert isinstance(escape_msg, ToolMessage)
    assert escape_msg.status == "error"
    assert json.loads(str(escape_msg.content))["error_code"] == "PATH_OUTSIDE_WORKSPACE"

    empty_msg = asyncio.run(
        bg_tool.ainvoke(
            {
                "name": "run_background_command",
                "id": "call-bg-empty",
                "type": "tool_call",
                "args": {"command": "   "},
            }
        )
    )
    assert empty_msg.status == "error"
    assert json.loads(str(empty_msg.content))["error_code"] == "INVALID_COMMAND"

    rules = build_interrupt_on(workspace=ws)
    assert "run_background_command" in rules
    when_fn = rules["run_background_command"]["when"]
    assert callable(when_fn)
    fake_auto_req = SimpleNamespace(
        tool_call={"name": "run_background_command", "args": {"command": "python3 analysis.py"}},
        runtime=SimpleNamespace(config={"configurable": {"approval_mode": "auto"}}),
    )
    fake_yolo_req = SimpleNamespace(
        tool_call={"name": "run_background_command", "args": {"command": "python3 analysis.py"}},
        runtime=SimpleNamespace(config={"configurable": {"approval_mode": "yolo"}}),
    )
    assert when_fn(fake_auto_req) is True
    assert when_fn(fake_yolo_req) is False

    mw = BackgroundJobMiddleware(ws)
    sleep_req = SimpleNamespace(
        tool_call={"id": "call-sleep", "name": "run_background_command", "args": {"command": "sleep 30"}},
        state={"background_jobs": {"r1": {"status": "running", "notified": False}}},
    )
    blocked = mw.wrap_tool_call(
        sleep_req, lambda _r: ToolMessage("ok", name="run_background_command", tool_call_id="call-sleep")
    )
    assert isinstance(blocked, ToolMessage)
    assert blocked.status == "error"
    assert json.loads(str(blocked.content))["error_code"] == "BACKGROUND_WAIT_BLOCKED"


def test_run_background_command_executes_detached_worker_to_completion(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    bg_tool = make_run_background_command_tool(ws)
    marker = ws / "bg_done.txt"
    py = sys.executable
    cmd_str = f'"{py}" -c "from pathlib import Path; Path(\'bg_done.txt\').write_text(\'ok\'); print(\'BG_OK\')"'
    res = asyncio.run(
        bg_tool.ainvoke(
            {
                "name": "run_background_command",
                "id": "call-bg-ok",
                "type": "tool_call",
                "args": {"command": cmd_str, "label": "unit_bg", "timeout_s": 30},
            }
        )
    )
    assert isinstance(res, Command)
    assert "background_jobs" in res.update
    run_id = next(iter(res.update["background_jobs"]))
    assert res.update["background_jobs"][run_id]["tool"] == "shell"

    final_rec: dict[str, Any] | None = None
    for _ in range(100):
        rec = reconcile_job(ws, run_id, include_log_tail=True)
        if rec and rec.get("status") in {"completed", "error", "cancelled"}:
            final_rec = rec
            break
        asyncio.run(asyncio.sleep(0.05))
    assert final_rec is not None
    assert final_rec["status"] == "completed"
    assert marker.read_text(encoding="utf-8") == "ok"
    assert "BG_OK" in str(final_rec.get("log_tail", ""))


def test_run_budget_notice_middleware_warns_and_preserves_tools_for_provider_safety() -> None:
    mw = RunBudgetNoticeMiddleware(run_limit=150, warn_remaining=15, urgent_remaining=2)
    dummy_tool = {"name": "execute", "description": "run"}

    def _make_req(used: int) -> ModelRequest[Any]:
        return ModelRequest(
            model=SimpleNamespace(),  # type: ignore[arg-type]  # stub model for request-override unit test
            messages=[HumanMessage(content="analyze")],
            system_message=SystemMessage(content="Base system prompt."),
            tools=[dummy_tool],
            tool_choice="auto",
            state={"messages": [], "run_model_call_count": used},
        )

    captured: list[ModelRequest[Any]] = []

    def _handler(req: ModelRequest[Any]) -> ModelResponse[Any]:
        captured.append(req)
        return ModelResponse(result=[AIMessage(content="done")])

    # Far from limit: unchanged.
    mw.wrap_model_call(_make_req(20), _handler)
    assert captured[-1].system_prompt == "Base system prompt."
    assert len(captured[-1].tools) == 1

    # Soft wrap-up window (remaining=10): warning injected, tools kept intact.
    mw.wrap_model_call(_make_req(140), _handler)
    assert "10 model call(s) remaining" in (captured[-1].system_prompt or "")
    assert len(captured[-1].tools) == 1

    # Urgent final window (remaining=1): urgent summary notice injected, tools STILL preserved.
    mw.wrap_model_call(_make_req(149), _handler)
    assert "Urgent run budget notice" in (captured[-1].system_prompt or "")
    assert len(captured[-1].tools) == 1
    assert captured[-1].tool_choice == "auto"

    # Async path matches sync behavior.
    async def _ahandler(req: ModelRequest[Any]) -> ModelResponse[Any]:
        captured.append(req)
        return ModelResponse(result=[AIMessage(content="done")])

    asyncio.run(mw.awrap_model_call(_make_req(149), _ahandler))
    assert "Urgent run budget notice" in (captured[-1].system_prompt or "")
    assert len(captured[-1].tools) == 1

    # Tiny limits (<10) remain untouched so low-budget hard-stop tests are unaffected.
    tiny_mw = RunBudgetNoticeMiddleware(run_limit=3, warn_remaining=2)
    tiny_mw.wrap_model_call(_make_req(2), _handler)
    assert captured[-1].system_prompt == "Base system prompt."
    assert len(captured[-1].tools) == 1
    assert os.name in {"posix", "nt"}


def test_background_aware_rubric_skips_grading_when_run_limit_exhausted() -> None:
    graded = 0

    class _CountingRubric(BackgroundAwareRubricMiddleware):
        def _grade_and_update(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            nonlocal graded
            graded += 1
            return {"jump_to": "model"}

    mw = _CountingRubric(model=SimpleNamespace(), max_iterations=3, run_limit=150)  # type: ignore[arg-type]  # stub model
    exhausted_by_count = {
        "messages": [AIMessage(content="partial work")],
        "rubric": "Deliver complete HTML report.",
        "run_model_call_count": 150,
    }
    exhausted_by_msg = {
        "messages": [AIMessage(content="Model call limits exceeded: run limit (150/150)")],
        "rubric": "Deliver complete HTML report.",
        "run_model_call_count": 0,
    }
    assert mw.after_agent(exhausted_by_count, SimpleNamespace()) is None  # type: ignore[arg-type]  # stub runtime
    assert asyncio.run(mw.aafter_agent(exhausted_by_msg, SimpleNamespace())) is None  # type: ignore[arg-type]  # stub runtime
    assert graded == 0


def test_build_chat_model_supports_colon_model_ids_on_openai_compatible_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(var, raising=False)
    for model_id in ("cn:deepseek-v4.1-flash", "llama3:8b", "deepseek/r1:free"):
        model = build_chat_model(
            env={
                "MSRYZEN_MODEL": model_id,
                "MSRYZEN_BASE_URL": "http://127.0.0.1:7863/v1",
                "MSRYZEN_API_KEY": "test-placeholder-key",
            }
        )
        assert getattr(model, "model_name", None) == model_id


def test_settings_accepts_colon_model_ids_with_base_url_and_recovers_corrupt_schema(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "state"
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(data_dir))
    saved = save_model_settings(
        tmp_path,
        {"model": "cn:deepseek-v4.1-flash", "base_url": "http://127.0.0.1:7864/v1", "api_key": "k-test"},
    )
    assert saved.model == "cn:deepseek-v4.1-flash"
    with pytest.raises(ValueError, match="Unsupported or uninstalled"):
        save_model_settings(tmp_path, {"model": "cn:deepseek-v4.1-flash", "base_url": ""})
    with pytest.raises(ValueError, match="Model name missing"):
        save_model_settings(tmp_path, {"model": "cn:", "base_url": "http://127.0.0.1:7864/v1"})

    # Valid JSON with invalid schema degrades gracefully to defaults instead of HTTP 500.
    (data_dir / "settings.json").write_text('{"max_input_tokens": -5}', encoding="utf-8")
    assert load_model_settings(tmp_path).model == ""


def test_lineage_skips_malformed_run_json_without_crashing_workspace(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    bad_dir = ws / "runs" / "20261222-000001-bad"
    ok_dir = ws / "runs" / "20261222-000002-good"
    bad_dir.mkdir(parents=True)
    ok_dir.mkdir(parents=True)
    (bad_dir / "run.json").write_text('{"status": 123, "outputs": "bad"}', encoding="utf-8")
    (ok_dir / "run.json").write_text(
        json.dumps({"protocol": 1, "kind": "tool_run", "run_id": ok_dir.name, "tool": "sage", "status": "completed"}),
        encoding="utf-8",
    )
    graph = build_lineage(ws)
    assert [n.run_id for n in graph.nodes] == [ok_dir.name]


def test_media_guard_blocks_small_decompression_bomb_and_small_corrupt_png() -> None:
    # Minimal 24-byte PNG IHDR claiming 10,000 x 10,000 = 100M pixels (> 40M limit), < 1 KB on disk.
    bomb_png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 10000, 10000) + b"\x08\x02\x00\x00\x00"
    corrupt_png = b"not-a-valid-png-payload"
    for raw, path in [(bomb_png, "/figs/bomb.png"), (corrupt_png, "/figs/corrupt.png")]:
        msg = ToolMessage(
            content=[{"type": "image", "base64": base64.b64encode(raw).decode("ascii"), "mime_type": "image/png"}],
            name="read_file",
            tool_call_id="c-bomb",
            additional_kwargs={"read_file_path": path},
        )
        sanitized = sanitize_tool_message_media(msg)
        assert isinstance(sanitized.content, list)
        assert all(b.get("type") == "text" for b in sanitized.content)
        assert "omitted" in str(sanitized.content[0]["text"]).lower()


def test_make_run_tool_sees_newly_installed_user_plugin_in_same_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data_dir = tmp_path / "state"
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(data_dir))
    paths = _make_plugin_paths(tmp_path)
    paths = UserPluginPaths(
        root=tmp_path,
        plugins_dir=paths.plugins_dir,
        user_plugins_root=data_dir / "user_plugins",
        tools_root=data_dir / "tools",
        config_locations_path=tmp_path / "config" / "tool_locations.yml",
        user_locations_path=data_dir / "tool_locations.yml",
    )
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "s.mzML").write_text("mzml", encoding="utf-8")

    factory = AgentFactory(
        root=tmp_path,
        plugins_dir=paths.plugins_dir,
        skills_dir=tmp_path / "skills",
        tools_root=paths.tools_root,
        locations_path=paths.config_locations_path,
        user_locations_path=paths.user_locations_path,
    )
    # Build run_tool BEFORE plugin installation (simulating same-run main agent graph).
    run_tool = make_run_tool(lambda: factory._build_runtime_env(ws.resolve()))

    binary = _make_fake_binary(tmp_path / "bin" / "demo-tool")
    plugin_yml, tool_yml, skill_md = _sample_plugin_yaml("demo-tool")
    install_user_plugin(
        UserPluginInstallRequest(
            plugin_id="demo-tool",
            plugin_yaml=plugin_yml,
            tool_yaml=tool_yml,
            skill_md=skill_md,
            tool_location=str(binary),
        ),
        paths=paths,
        on_invalidate=factory.invalidate,
    )
    res = asyncio.run(
        run_tool.ainvoke(
            {
                "name": "run_tool",
                "id": "call-hot-1",
                "type": "tool_call",
                "args": {"tool": "demo-tool", "inputs": {"spectrum": "/data/s.mzML"}},
            }
        )
    )
    assert isinstance(res, ToolMessage)
    assert res.status == "success", res.content


@pytest.mark.parametrize(
    "command",
    [
        "find / -iname '*mini_cli*' 2>/dev/null | head -50",
        "ls -la /tmp/foo; find / -name 'tool.py' 2>/dev/null",
        "find -L / -name '*.py'",
        "timeout 30 find /* -name foo",
        "grep -rn 'secret' /",
        "grep -r -e 'pattern' /",
        "rg 'pattern' /",
        "ls -laR /",
        "tree /",
        "du -sh /",
        "fd foo /",
        "fd --search-path / foo",
    ],
)
def test_unscoped_root_scan_is_blocked_in_execute_and_background(tmp_path: Path, command: str) -> None:
    from deepagents.backends import LocalShellBackend

    from msryzen.deepagents_ext._virtual_paths import detect_unscoped_root_scan
    from msryzen.deepagents_ext.backend import WorkspaceCompositeBackend

    assert detect_unscoped_root_scan(command) is not None
    ws = tmp_path / "ws"
    ws.mkdir()
    backend = WorkspaceCompositeBackend(
        workspace=ws,
        default=LocalShellBackend(root_dir=ws, virtual_mode=True),
        routes={},
    )
    sync_res = backend.execute(command)
    assert sync_res.exit_code == 126
    assert "host root '/'" in sync_res.output
    async_res = asyncio.run(backend.aexecute(command))
    assert async_res.exit_code == 126

    bg_tool = make_run_background_command_tool(ws)
    bg_msg = asyncio.run(
        bg_tool.ainvoke(
            {"name": "run_background_command", "id": "c-root-scan", "type": "tool_call", "args": {"command": command}}
        )
    )
    assert isinstance(bg_msg, ToolMessage)
    assert bg_msg.status == "error"
    assert json.loads(str(bg_msg.content))["error_code"] == "UNSCOPED_ROOT_SCAN"


@pytest.mark.parametrize(
    "command",
    [
        "find . -name '*.tsv'",
        "find /tmp/my_dir -maxdepth 2 -name '*.py'",
        "ls -la /",
        "grep -rn '/' data/sample.tsv",
        "rg '/' src/",
        "echo \"find / -name foo\"",
        "python3 -c \"print('/')\"",
    ],
)
def test_scoped_or_non_recursive_commands_are_not_blocked(command: str) -> None:
    from msryzen.deepagents_ext._virtual_paths import detect_unscoped_root_scan

    assert detect_unscoped_root_scan(command) is None


def test_default_execute_timeout_is_bounded_and_wired_into_factory(tmp_path: Path) -> None:
    from msryzen.deepagents_ext.backend import DEFAULT_EXEC_TIMEOUT

    assert DEFAULT_EXEC_TIMEOUT == 180
    ws = tmp_path / "ws"
    ws.mkdir()
    factory = AgentFactory(root=tmp_path, plugins_dir=tmp_path / "plugins", skills_dir=tmp_path / "skills")
    backend, _, _ = factory._build_backend(ws.resolve())
    assert backend._effective_timeout(None) == 180
    assert backend._effective_timeout(450) == 450


def test_fragpipe_build_cmd_supports_python_path_and_annotation_file(tmp_path: Path) -> None:
    import subprocess

    script = Path(__file__).resolve().parents[2] / "plugins" / "fragpipe" / "skills" / "fragpipe" / "scripts" / "build_cmd.py"
    run_dir = tmp_path / "run_tmt"
    run_dir.mkdir()
    spec = run_dir / "s1.mzML"
    spec.write_text("mzml", encoding="utf-8")
    fasta = run_dir / "db.fasta"
    fasta.write_text(">P1\nACDE\n", encoding="utf-8")
    ann = tmp_path / "channels.tsv"
    ann.write_text("126\tctrl_1\n127N\ttreat_1\n", encoding="utf-8")

    req_json = run_dir / "req.json"
    out_json = run_dir / "out.json"
    req_json.write_text(
        json.dumps(
            {
                "program": ["/usr/bin/fragpipe"],
                "inputs": {"spectra": [str(spec)], "database": [str(fasta)], "annotation_file": [str(ann)]},
                "params": {
                    "workflow_preset": "TMT10",
                    "python_path": "/opt/venv/bin/python",
                    "diann_path": "/opt/diann",
                    "dry_run": True,
                },
            }
        ),
        encoding="utf-8",
    )
    proc = subprocess.run([sys.executable, str(script), str(req_json), str(out_json)], check=True, capture_output=True, text=True)
    assert proc.returncode == 0
    argv = json.loads(out_json.read_text(encoding="utf-8"))["argv"]
    assert "--config-python" in argv and "/opt/venv/bin/python" in argv
    assert "--config-diann" in argv and "/opt/diann" in argv
    assert "--dry-run" in argv
    assert (run_dir / "annotation.txt").read_text(encoding="utf-8") == "126\tctrl_1\n127N\ttreat_1\n"

    # Also verify real bundled plugins/ registry loads fragpipe with annotation_file and python_path cleanly.
    from msryzen.protocol import load_registry

    reg = load_registry(Path(__file__).resolve().parents[2] / "plugins")
    fp_tool = reg.tools["fragpipe"]
    assert any(inp.name == "annotation_file" for inp in fp_tool.spec.inputs)
    assert "python_path" in fp_tool.spec.params


def _seed_running_bg_job(ws: Path, run_id: str) -> dict[str, dict[str, Any]]:
    from datetime import UTC, datetime, timedelta

    from msryzen.utils import write_json_atomic

    run_dir = ws / "runs" / run_id
    run_dir.mkdir(parents=True)
    write_json_atomic(
        run_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "mode": "background",
            "run_id": run_id,
            "tool": "demo",
            "status": "running",
            "worker_pid": os.getpid(),
            "outputs": [],
        },
    )
    old_start = (datetime.now(UTC) - timedelta(seconds=60)).isoformat()
    return {
        run_id: {
            "job_id": run_id,
            "kind": "tool_run",
            "tool": "demo",
            "status": "running",
            "started_at": old_start,
            "notified": False,
        }
    }


def test_background_middleware_blocks_repeated_same_turn_check_run_poll(tmp_path: Path) -> None:
    from langchain.agents.middleware.types import ToolCallRequest

    ws = tmp_path / "ws"
    run_id = "20261222-090000-tool-job1"
    jobs_map = _seed_running_bg_job(ws, run_id)
    mw = BackgroundJobMiddleware(ws)
    called: list[str] = []

    async def fake_handler(req: ToolCallRequest) -> ToolMessage:
        called.append(str(req.tool_call["id"]))
        return ToolMessage(content='{"status": "running"}', name="check_run", tool_call_id=str(req.tool_call["id"]))

    req1 = ToolCallRequest(
        tool_call={"name": "check_run", "args": {"run_id": run_id}, "id": "ck1", "type": "tool_call"},
        tool=None,
        state={"messages": [HumanMessage(content="run job")], "background_jobs": jobs_map},
        runtime=SimpleNamespace(),  # type: ignore[arg-type]  # test runtime stub
    )
    res1 = asyncio.run(mw.awrap_tool_call(req1, fake_handler))
    assert isinstance(res1, ToolMessage) and res1.status != "error" and called == ["ck1"]

    prior_messages = [
        HumanMessage(content="run job"),
        AIMessage(content="", tool_calls=[{"name": "check_run", "args": {"run_id": run_id}, "id": "ck1", "type": "tool_call"}]),
        ToolMessage(content='{"status": "running"}', name="check_run", tool_call_id="ck1"),
    ]
    req2 = ToolCallRequest(
        tool_call={"name": "check_run", "args": {"run_id": run_id}, "id": "ck2", "type": "tool_call"},
        tool=None,
        state={"messages": prior_messages, "background_jobs": jobs_map},
        runtime=SimpleNamespace(),  # type: ignore[arg-type]  # test runtime stub
    )
    res2 = asyncio.run(mw.awrap_tool_call(req2, fake_handler))
    assert isinstance(res2, ToolMessage) and res2.status == "error"
    assert json.loads(str(res2.content))["error_code"] == "BACKGROUND_POLL_BLOCKED"
    assert called == ["ck1"]

    list_prior = [
        HumanMessage(content="run job"),
        AIMessage(content="", tool_calls=[{"name": "check_run", "args": {}, "id": "ck_l1", "type": "tool_call"}]),
        ToolMessage(content='{"runs": []}', name="check_run", tool_call_id="ck_l1"),
    ]
    req_list = ToolCallRequest(
        tool_call={"name": "check_run", "args": {}, "id": "ck_l2", "type": "tool_call"},
        tool=None,
        state={"messages": list_prior, "background_jobs": jobs_map},
        runtime=SimpleNamespace(),  # type: ignore[arg-type]  # test runtime stub
    )
    res_list = asyncio.run(mw.awrap_tool_call(req_list, fake_handler))
    assert isinstance(res_list, ToolMessage) and res_list.status == "error"
    assert json.loads(str(res_list.content))["error_code"] == "BACKGROUND_POLL_BLOCKED"


def test_background_middleware_poll_guard_resets_on_new_turn_and_allows_terminal(tmp_path: Path) -> None:
    from langchain.agents.middleware.types import ToolCallRequest

    from msryzen.utils import write_json_atomic

    ws = tmp_path / "ws"
    run_id = "20261222-090000-tool-job2"
    jobs_map = _seed_running_bg_job(ws, run_id)
    mw = BackgroundJobMiddleware(ws)
    called: list[str] = []

    async def fake_handler(req: ToolCallRequest) -> ToolMessage:
        called.append(str(req.tool_call["id"]))
        return ToolMessage(content='{"status": "running"}', name="check_run", tool_call_id=str(req.tool_call["id"]))

    prior_messages = [
        HumanMessage(content="run job"),
        AIMessage(content="", tool_calls=[{"name": "check_run", "args": {"run_id": run_id}, "id": "ck1", "type": "tool_call"}]),
        ToolMessage(content='{"status": "running"}', name="check_run", tool_call_id="ck1"),
    ]
    req_new_turn = ToolCallRequest(
        tool_call={"name": "check_run", "args": {"run_id": run_id}, "id": "ck3", "type": "tool_call"},
        tool=None,
        state={"messages": [*prior_messages, HumanMessage(content="any progress?")], "background_jobs": jobs_map},
        runtime=SimpleNamespace(),  # type: ignore[arg-type]  # test runtime stub
    )
    res_new_turn = asyncio.run(mw.awrap_tool_call(req_new_turn, fake_handler))
    assert isinstance(res_new_turn, ToolMessage) and res_new_turn.status != "error" and called == ["ck3"]

    write_json_atomic(
        ws / "runs" / run_id / "run.json",
        {"protocol": 1, "kind": "tool_run", "mode": "background", "run_id": run_id, "tool": "demo", "status": "completed", "outputs": []},
    )
    req_terminal = ToolCallRequest(
        tool_call={"name": "check_run", "args": {"run_id": run_id}, "id": "ck4", "type": "tool_call"},
        tool=None,
        state={"messages": prior_messages, "background_jobs": jobs_map},
        runtime=SimpleNamespace(),  # type: ignore[arg-type]  # test runtime stub
    )
    res_terminal = asyncio.run(mw.awrap_tool_call(req_terminal, fake_handler))
    assert isinstance(res_terminal, ToolMessage) and res_terminal.status != "error" and called == ["ck3", "ck4"]


def test_check_run_running_payload_includes_auto_notify_guidance(tmp_path: Path) -> None:
    from msryzen.utils import write_json_atomic

    ws = tmp_path / "ws"
    run_id = "20261222-090100-demo-run"
    run_dir = ws / "runs" / run_id
    run_dir.mkdir(parents=True)
    write_json_atomic(
        run_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "mode": "background",
            "run_id": run_id,
            "tool": "demo",
            "status": "running",
            "worker_pid": os.getpid(),
            "outputs": [],
        },
    )
    mw = BackgroundJobMiddleware(ws)
    check_tool = next(t for t in mw.tools if t.name == "check_run")
    msg = asyncio.run(check_tool.ainvoke({"type": "tool_call", "name": "check_run", "id": "ck_run", "args": {"run_id": run_id}}))
    body = json.loads(str(msg.content))
    assert body["status"] == "running" and body["completion_delivery"] == "auto_notify"
    assert "end your turn" in body["next_step"]


def test_ms_parsers_feature_supports_ms1_and_ms2_tables(tmp_path: Path) -> None:
    import importlib.util

    script = Path(__file__).resolve().parents[2] / "skills" / "ms-parsers" / "scripts" / "feature.py"
    spec = importlib.util.spec_from_file_location("ms_parsers_feature", script)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

    ms1_topfd = tmp_path / "sample_ms1.feature"
    ms1_topfd.write_text(
        "File_name\tFraction_ID\tFeature_ID\tMass\tIntensity\tMin_time\tMax_time\tMin_scan\tMax_scan\tMin_charge\tMax_charge\tApex_time\tApex_scan\tApex_intensity\tRep_charge\tRep_average_mz\tEnvelope_num\tEC_score\n"
        "s.mzML\t0\t0\t13905.8\t700000\t18.2\t19.0\t1340\t1426\t14\t25\t18.5\t1350\t49000\t18\t774.0\t157\t0.99\n"
        "s.mzML\t0\t1\t8551.6\t350000\t17.0\t18.0\t1200\t1300\t6\t14\t17.4\t1250\t22000\t10\t856.2\t88\t0.95\n",
        encoding="utf-8",
    )
    res_topfd = mod.analyze(ms1_topfd)
    assert res_topfd["feature_level"] == "ms1" and res_topfd["source"] == "topfd_ms1"
    assert res_topfd["feature_count"] == 2 and res_topfd["charge_range"]["min"] == 6 and res_topfd["charge_range"]["max"] == 25
    assert res_topfd["rt_span_minutes"] == 2.0 and res_topfd["ec_score_percentiles"]["median"] == 0.97

    ms1_flash = tmp_path / "flash_ms1.feature"
    ms1_flash.write_text(
        "File_name\tFraction_ID\tFeature_ID\tMass\tIntensity\tMin_time\tMax_time\tMin_scan\tMax_scan\tMin_charge\tMax_charge\tApex_time\tApex_scan\tApex_intensity\tRep_charge\tRep_average_mz\tEnvelope_num\tEC_score\n"
        "s.mzML\t0\t1\t11596.7\t1200000\t25.0\t29.5\t1600\t2400\t8\t19\t27.0\t2000\t150000\t14\t828.8\t0\t0\n",
        encoding="utf-8",
    )
    res_flash = mod.analyze(ms1_flash)
    assert res_flash["feature_level"] == "ms1" and res_flash["source"] == "flashdeconv_ms1"
    assert res_flash["ec_score_percentiles"] is None and res_flash["rt_span_minutes"] == 4.5

    ms2_file = tmp_path / "sample_ms2.feature"
    ms2_file.write_text(
        "File_name\tFraction_ID\tSpectrum_ID\tScans\tFraction_feature_intensity\tFraction_feature_score\tFraction_feature_time_apex\n"
        "s.mzML\t0\t1\t1609\t451514\t0.97\t25.1\n",
        encoding="utf-8",
    )
    res_ms2 = mod.analyze(ms2_file, reference_ms2_count=2)
    assert res_ms2["feature_level"] == "ms2" and res_ms2["source"] == "topfd_modern"
    assert res_ms2["feature_linked_ratio"] == 0.5


def test_normalize_host_virtual_path_tolerates_windows_drive_case() -> None:
    from msryzen.deepagents_ext._virtual_paths import normalize_host_virtual_path

    norm, changed = normalize_host_virtual_path(
        "c:\\Users\\Alice\\ws\\data\\Sample.mzML",
        "C:/Users/Alice/ws",
        (),
        allow_extra=False,
    )
    assert changed is True and norm == "/data/Sample.mzML"

    root_norm, root_changed = normalize_host_virtual_path(
        "C:/Users/Alice/ws/",
        "c:/Users/Alice/ws",
        (),
        allow_extra=False,
    )
    assert root_changed is True and root_norm == "/"





