"""L1 full-stack boundary tests for HITL, background jobs, plugins, isolation, batch, skills, and HTTP (FS-04,05,06,09,11)."""
from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import uvicorn
import yaml
from fastmcp import FastMCP
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from msryzen.deepagents_ext import AgentFactory, assembly, ensure_mcp_tool_builder_registered
from msryzen.deepagents_ext.assembly import WORKSPACE_NAMESPACE
from msryzen.protocol import current_platform
from msryzen.runtime import (
    build_lineage,
    close_all_mcp_managers,
    get_mcp_manager,
    get_user_skills_dir,
    init_study,
    reconcile_job,
)
from msryzen.server import create_app
from tests._fullstack_harness import (
    FakeClient,
    RecordedModelCall,
    ScriptedToolChatModel,
    ai_tool_call,
    clear_proxy_env,
    compile_test_graph,
    extract_interrupts,
    find_tool_messages,
    make_test_repo,
    make_thread_config,
    wait_until,
    write_executable_script,
)


def _setup_fs_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, AgentFactory]:
    clear_proxy_env(monkeypatch)
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    repo = make_test_repo(tmp_path)
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    return repo, ws, AgentFactory(root=repo)


def _make_mini_plugin_spec(plugin_id: str, program: str, version: str = "1.0.0") -> tuple[str, str, str]:
    plat = current_platform()
    plugin_yml = (
        f"protocol: 1\nid: {plugin_id}\nversion: '{version}'\n"
        f"platforms:\n  {plat}:\n    acquire: {{source: manual}}\n    bin_dir: '.'\n    exe_suffix: ''\n"
    )
    tool_yml = (
        f"protocol: 1\nid: {plugin_id}\nprogram: {program}\n"
        "inputs:\n  - {name: db, types: [fasta], required: true, stage: link}\n"
        "params:\n  filter:\n    type: str\n    default: defaultval\n"
        "    cli: {flag: -F, style: attached}\n"
        "command:\n  args: ['{params}', '-D{input:db}']\n"
        "outputs:\n  - {pattern: 'mini_out.tsv', type: tsv, required: true}\n"
    )
    skill_md = f"---\nname: {plugin_id}\ndescription: Custom mini CLI v{version}.\n---\n\n# {plugin_id}\n"
    return plugin_yml, tool_yml, skill_md


def _seed_gate_plugin(repo: Path, started_file: Path, release_file: Path) -> None:
    plat = current_platform()
    plugin_dir = repo / "plugins" / "gate-tool"
    skill_dir = plugin_dir / "skills" / "gate-tool"
    skill_dir.mkdir(parents=True)
    exe = write_executable_script(
        repo / "builtin_bins" / "gate-tool" / "gate-bin",
        f"""
        import time
        from pathlib import Path
        Path({str(started_file)!r}).write_text("started", encoding="utf-8")
        release = Path({str(release_file)!r})
        deadline = time.monotonic() + 20.0
        while not release.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        Path("out.tsv").write_text("col\\n1\\n", encoding="utf-8")
        print("gate-done")
        """,
    )
    (plugin_dir / "plugin.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "id": "gate-tool",
            "version": "1.0.0",
            "platforms": {plat: {"acquire": {"source": "manual"}, "bin_dir": ".", "exe_suffix": ""}},
        }),
        encoding="utf-8",
    )
    (skill_dir / "tool.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "id": "gate-tool",
            "program": exe.name,
            "inputs": [{"name": "raw", "types": ["txt"], "required": True, "stage": "link"}],
            "params": {},
            "command": {"args": ["{input:raw}"]},
            "outputs": [{"pattern": "out.tsv", "type": "tsv", "required": True}],
        }),
        encoding="utf-8",
    )
    (skill_dir / "SKILL.md").write_text(
        "---\nname: gate-tool\ndescription: Sentinel-gated tool.\n---\n\n# gate-tool\n",
        encoding="utf-8",
    )
    loc_path = repo / "config" / "tool_locations.yml"
    existing = yaml.safe_load(loc_path.read_text(encoding="utf-8")) or {}
    existing["gate-tool"] = str(exe.resolve())
    loc_path.write_text(yaml.safe_dump(existing), encoding="utf-8")


@contextmanager
def _running_hitl_mcp_server(recorded_items: list[str]) -> Iterator[str]:
    mcp = FastMCP("hitl-mcp")

    @mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False})
    def write_record(item: str) -> str:
        """Mutating MCP tool requiring approval in auto and ask modes."""
        recorded_items.append(item)
        return f"wrote:{item}"

    app = mcp.http_app(path="/mcp")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(16)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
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


async def _drive_hitl_main_tools(factory: AgentFactory, ws: Path) -> None:
    py = sys.executable
    bg_ok_cmd = f'"{py}" -c "from pathlib import Path; Path(\'bg_ok.txt\').write_text(\'ok\')"'
    model = ScriptedToolChatModel.scripted([
        ai_tool_call("execute", {"command": "echo orig > orig.txt"}),
        ai_tool_call("execute", {"command": "echo bad > rej.txt"}),
        ai_tool_call("run_background_command", {"command": bg_ok_cmd, "label": "bg_hitl", "timeout_s": 20}),
        ai_tool_call("run_background_command", {"command": "echo bad > bg_rej.txt", "timeout_s": 20}),
        AIMessage(content="main-auto-done"),
    ])
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs04-auto", approval_mode="auto")

    r1 = await graph.ainvoke({"messages": [HumanMessage(content="run main tools")]}, config=cfg)
    assert len(extract_interrupts(r1)) == 1
    r2 = await graph.ainvoke(
        Command(resume={"decisions": [{"type": "edit", "edited_action": {"name": "execute", "args": {"command": "echo edited > edited.txt"}}}]}),
        config=cfg,
    )
    assert len(extract_interrupts(r2)) == 1
    r3 = await graph.ainvoke(Command(resume={"decisions": [{"type": "reject", "message": "denied"}]}), config=cfg)
    assert len(extract_interrupts(r3)) == 1
    r4 = await graph.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config=cfg)
    assert len(extract_interrupts(r4)) == 1
    final = await graph.ainvoke(Command(resume={"decisions": [{"type": "reject", "message": "no bg"}]}), config=cfg)
    assert not extract_interrupts(final)
    bg_msgs = find_tool_messages(final["messages"], name="run_background_command")
    bg_run_id = json.loads(str(bg_msgs[0].content))["run_id"]
    assert await wait_until(lambda: (reconcile_job(ws, bg_run_id, include_log_tail=False) or {}).get("status") == "completed")


async def _drive_hitl_run_tool_ask(factory: AgentFactory, ws: Path) -> None:
    model = ScriptedToolChatModel.scripted([
        ai_tool_call("run_tool", {"tool": "builtin-demo", "inputs": {"raw": "/data/a.txt"}, "label": "rej"}),
        ai_tool_call("run_tool", {"tool": "builtin-demo", "inputs": {"raw": "/data/a.txt"}, "label": "ed"}),
        ai_tool_call("run_tool", {"tool": "builtin-demo", "inputs": {"raw": "/data/a.txt"}, "label": "ok"}),
        AIMessage(content="ask-done"),
    ])
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs04-ask", approval_mode="ask")

    r1 = await graph.ainvoke({"messages": [HumanMessage(content="run tool")]}, config=cfg)
    assert len(extract_interrupts(r1)) == 1
    r2 = await graph.ainvoke(Command(resume={"decisions": [{"type": "reject", "message": "skip"}]}), config=cfg)
    assert len(extract_interrupts(r2)) == 1
    r3 = await graph.ainvoke(
        Command(resume={"decisions": [{"type": "edit", "edited_action": {"name": "run_tool", "args": {"tool": "builtin-demo", "inputs": {"raw": "/data/b.txt"}, "label": "ed"}}}]}),
        config=cfg,
    )
    assert len(extract_interrupts(r3)) == 1
    final = await graph.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config=cfg)
    assert not extract_interrupts(final)


async def _drive_hitl_subagent_and_mcp(
    factory: AgentFactory,
    ws: Path,
    exe: Path,
) -> None:
    p_yml, t_yml, s_md = _make_mini_plugin_spec("hitl-plug", exe.name, version="1.0.0")
    p_yml_ed, _, _ = _make_mini_plugin_spec("hitl-plug", exe.name, version="1.1.0")
    p2, t2, s2 = _make_mini_plugin_spec("hitl-plug-2", exe.name, version="1.0.0")
    inst_1 = {"plugin_id": "hitl-plug", "plugin_yaml": p_yml, "tool_yaml": t_yml, "skill_md": s_md, "tool_location": str(exe)}
    inst_1_ed = {**inst_1, "plugin_yaml": p_yml_ed}
    inst_2 = {"plugin_id": "hitl-plug-2", "plugin_yaml": p2, "tool_yaml": t2, "skill_md": s2, "tool_location": str(exe)}
    model = ScriptedToolChatModel.scripted(
        [
            ai_tool_call("task", {"subagent_type": "plugin-integrator", "description": "install hitl-plug"}),
            ai_tool_call("mcp_fs04-mcp__write_record", {"item": "orig-mcp"}),
            ai_tool_call("mcp_fs04-mcp__write_record", {"item": "rej-mcp"}),
            ai_tool_call("mcp_fs04-mcp__write_record", {"item": "ok-mcp"}),
            AIMessage(content="all-hitl-done"),
        ],
        subagent_responses=[
            ai_tool_call("install_user_plugin", inst_1),
            ai_tool_call("install_user_plugin", inst_1),
            ai_tool_call("install_user_plugin", inst_2),
            AIMessage(content="installed hitl plugins"),
        ],
    )
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs04-sub-mcp", approval_mode="auto")

    r1 = await graph.ainvoke({"messages": [HumanMessage(content="install and write")]}, config=cfg)
    assert len(extract_interrupts(r1)) == 1
    r2 = await graph.ainvoke(Command(resume={"decisions": [{"type": "reject", "message": "not yet"}]}), config=cfg)
    assert not await asyncio.to_thread((factory.user_plugins_dir / "hitl-plug").exists)
    assert len(extract_interrupts(r2)) == 1
    r3 = await graph.ainvoke(
        Command(resume={"decisions": [{"type": "edit", "edited_action": {"name": "install_user_plugin", "args": inst_1_ed}}]}),
        config=cfg,
    )
    assert len(extract_interrupts(r3)) == 1
    r4 = await graph.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config=cfg)
    assert len(extract_interrupts(r4)) == 1
    r5 = await graph.ainvoke(
        Command(resume={"decisions": [{"type": "edit", "edited_action": {"name": "mcp_fs04-mcp__write_record", "args": {"item": "edited-mcp"}}}]}),
        config=cfg,
    )
    assert len(extract_interrupts(r5)) == 1
    r6 = await graph.ainvoke(Command(resume={"decisions": [{"type": "reject", "message": "no write"}]}), config=cfg)
    assert len(extract_interrupts(r6)) == 1
    final = await graph.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config=cfg)
    assert not extract_interrupts(final)


def test_fs04_checkpointed_hitl_approve_edit_reject_main_subagent_and_mcp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-04: Real checkpointed interrupt/resume across approve, edit, reject for main, subagent, and MCP tools."""
    repo, ws, factory = _setup_fs_env(tmp_path, monkeypatch)
    ensure_mcp_tool_builder_registered()
    (ws / "data" / "a.txt").write_text("ALPHA\n", encoding="utf-8")
    (ws / "data" / "b.txt").write_text("BETA\n", encoding="utf-8")
    exe = write_executable_script(tmp_path / "bin" / "hitl-bin", "print('ok')\n")
    recorded_mcp: list[str] = []

    with _running_hitl_mcp_server(recorded_mcp) as mcp_url:
        async def _run() -> None:
            try:
                mgr = get_mcp_manager(repo)
                view = await mgr.upsert_server("fs04-mcp", {"transport": "http", "url": mcp_url, "timeout_s": 10})
                assert view.status == "connected"
                await _drive_hitl_main_tools(factory, ws)
                await _drive_hitl_run_tool_ask(factory, ws)
                await _drive_hitl_subagent_and_mcp(factory, ws, exe)
            finally:
                await close_all_mcp_managers()

        asyncio.run(_run())

    assert (ws / "edited.txt").read_text(encoding="utf-8").strip() == "edited"
    assert not (ws / "orig.txt").exists()
    assert not (ws / "rej.txt").exists()
    assert (ws / "bg_ok.txt").read_text(encoding="utf-8") == "ok"
    assert not (ws / "bg_rej.txt").exists()

    run_dirs = sorted(p.name for p in (ws / "runs").iterdir() if p.is_dir())
    assert not any(name.endswith("-rej") for name in run_dirs)
    ed_dir = next(ws / "runs" / name for name in run_dirs if name.endswith("-ed"))
    ok_dir = next(ws / "runs" / name for name in run_dirs if name.endswith("-ok"))
    assert "BETA" in (ed_dir / "result.tsv").read_text(encoding="utf-8")
    assert "ALPHA" in (ok_dir / "result.tsv").read_text(encoding="utf-8")
    assert "1.1.0" in (factory.user_plugins_dir / "hitl-plug" / "plugin.yml").read_text(encoding="utf-8")
    assert (factory.user_plugins_dir / "hitl-plug-2" / "plugin.yml").is_file()
    assert recorded_mcp == ["edited-mcp", "ok-mcp"]


def _last_run_id_from_call(call: RecordedModelCall, tool_name: str) -> str:
    for msg in reversed(call.messages):
        if isinstance(msg, ToolMessage) and msg.name == tool_name:
            return str(json.loads(str(msg.content))["run_id"])
    raise AssertionError(f"Expected prior ToolMessage from {tool_name}")


def _verify_bg_command_immediate_poll(factory: AgentFactory, ws: Path, tmp_path: Path) -> None:
    started_bg = tmp_path / "bg_started.flag"
    release_bg = tmp_path / "bg_release.flag"
    bg_script = write_executable_script(
        tmp_path / "bg_gate.py",
        f"""
        import time
        from pathlib import Path
        Path({str(started_bg)!r}).write_text("started", encoding="utf-8")
        rel = Path({str(release_bg)!r})
        deadline = time.monotonic() + 20.0
        while not rel.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        """,
    )
    bg_model = ScriptedToolChatModel.scripted([
        ai_tool_call("run_background_command", {"command": f'"{sys.executable}" "{bg_script}"', "timeout_s": 25}),
        lambda call: ai_tool_call("check_run", {"run_id": _last_run_id_from_call(call, "run_background_command")}),
        AIMessage(content="bg launched"),
    ])
    bg_graph, _, _ = compile_test_graph(factory, ws, bg_model)

    async def _run_bg_check() -> dict[str, Any]:
        try:
            res = await bg_graph.ainvoke(
                {"messages": [HumanMessage(content="run bg script")]},
                config=make_thread_config("fs05-bg-cmd", approval_mode="yolo"),
            )
            bg_id = str(json.loads(str(find_tool_messages(res["messages"], name="run_background_command")[0].content))["run_id"])
            await asyncio.to_thread(release_bg.write_text, "go", "utf-8")
            assert await wait_until(lambda: (reconcile_job(ws, bg_id, include_log_tail=False) or {}).get("status") == "completed")
            return res
        finally:
            await asyncio.to_thread(release_bg.write_text, "go", "utf-8")

    bg_res = asyncio.run(_run_bg_check())
    bg_check = json.loads(str(find_tool_messages(bg_res["messages"], name="check_run")[0].content))
    assert bg_check["status"] == "running" and bg_check["completion_delivery"] == "auto_notify"


def test_fs05_background_guard_sleep_vs_chain_and_rubric_deferral(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-05: Immediate poll guard (<5s), sleep blocked vs sleep+rm HITL, and Rubric deferral until completion."""
    repo, ws, factory = _setup_fs_env(tmp_path, monkeypatch)
    started_tool = tmp_path / "tool_started.flag"
    release_tool = tmp_path / "tool_release.flag"
    _seed_gate_plugin(repo, started_tool, release_tool)
    (ws / "data" / "in.txt").write_text("ok\n", encoding="utf-8")
    (ws / "precious.txt").write_text("keep-me\n", encoding="utf-8")

    model = ScriptedToolChatModel.scripted([
        ai_tool_call("run_tool", {"tool": "gate-tool", "inputs": {"raw": "/data/in.txt"}, "background": True}),
        lambda call: ai_tool_call("check_run", {"run_id": _last_run_id_from_call(call, "run_tool")}),
        ai_tool_call("execute", {"command": "sleep 30"}),
        ai_tool_call("execute", {"command": "sleep 5; rm -f precious.txt"}),
        AIMessage(content="Waiting for background gate-tool."),
    ])
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs05-main", approval_mode="auto")

    async def _run() -> dict[str, Any]:
        try:
            r_int = await graph.ainvoke(
                {"messages": [HumanMessage(content="Launch gate-tool")], "rubric": "Verify gate-tool produces out.tsv."},
                config=cfg,
            )
            assert len(extract_interrupts(r_int)) == 1
            t1 = await graph.ainvoke(Command(resume={"decisions": [{"type": "reject", "message": "unsafe rm"}]}), config=cfg)
            assert not extract_interrupts(t1) and len(model.grader_calls) == 0

            run_id = str(json.loads(str(find_tool_messages(t1["messages"], name="run_tool")[0].content))["run_id"])
            assert await wait_until(lambda: started_tool.exists())
            await asyncio.to_thread(release_tool.write_text, "go", "utf-8")
            assert await wait_until(lambda: (reconcile_job(ws, run_id, include_log_tail=False) or {}).get("status") == "completed")

            model.push_main(AIMessage(content="gate-tool completed and out.tsv is verified."))
            t2 = await graph.ainvoke({"messages": [HumanMessage(content="Continue after completion.")]}, config=cfg)
            return {"t1": t1, "t2": t2}
        finally:
            await asyncio.to_thread(release_tool.write_text, "go", "utf-8")

    out = asyncio.run(_run())
    check_payload = json.loads(str(find_tool_messages(out["t1"]["messages"], name="check_run")[0].content))
    assert check_payload["status"] == "running" and check_payload["completion_delivery"] == "auto_notify"
    assert "end your turn now" in check_payload["next_step"]

    exec_msgs = find_tool_messages(out["t1"]["messages"], name="execute")
    assert exec_msgs[0].status == "error" and json.loads(str(exec_msgs[0].content))["error_code"] == "BACKGROUND_WAIT_BLOCKED"
    assert (ws / "precious.txt").read_text(encoding="utf-8") == "keep-me\n"
    assert len(model.grader_calls) == 1 and graph.get_state(cfg).values["_rubric_status"] == "satisfied"
    _verify_bg_command_immediate_poll(factory, ws, tmp_path)


def _build_fs06_model(
    factory: AgentFactory,
    exe: Path,
    validate_observed: dict[str, Any],
    builtin_err_observed: dict[str, Any],
) -> ScriptedToolChatModel:
    p1, t1, s1 = _make_mini_plugin_spec("mini-cli", exe.name, version="1.0.0")
    p2, t2, s2 = _make_mini_plugin_spec("mini-cli", exe.name, version="2.0.0")
    pb, tb, sb = _make_mini_plugin_spec("builtin-demo", exe.name, version="9.9.9")

    def _after_validate(call: RecordedModelCall) -> AIMessage:
        val_msg = next(m for m in reversed(call.messages) if isinstance(m, ToolMessage) and m.name == "validate_user_plugin")
        validate_observed["payload"] = json.loads(str(val_msg.content))
        validate_observed["dir_exists_after_validate"] = (factory.user_plugins_dir / "mini-cli").exists()
        return ai_tool_call(
            "install_user_plugin",
            {"plugin_id": "mini-cli", "plugin_yaml": p1, "tool_yaml": t1, "skill_md": s1, "tool_location": str(exe)},
        )

    def _after_builtin_collision(call: RecordedModelCall) -> AIMessage:
        err_msg = next(m for m in reversed(call.messages) if isinstance(m, ToolMessage) and m.name == "install_user_plugin")
        builtin_err_observed["status"] = err_msg.status
        builtin_err_observed["payload"] = json.loads(str(err_msg.content))
        return ai_tool_call(
            "install_user_plugin",
            {"plugin_id": "mini-cli", "plugin_yaml": p2, "tool_yaml": t2, "skill_md": s2, "tool_location": str(exe), "replace_existing": True},
        )

    return ScriptedToolChatModel.scripted(
        [
            ai_tool_call("task", {"subagent_type": "plugin-integrator", "description": "integrate mini-cli v1"}),
            ai_tool_call("run_tool", {"tool": "mini-cli", "inputs": {"db": "/data/db.fasta"}, "params": {"filter": "strict"}}),
            ai_tool_call("task", {"subagent_type": "plugin-integrator", "description": "upgrade mini-cli v2"}),
            ai_tool_call("run_tool", {"tool": "mini-cli", "inputs": {"db": "/data/db.fasta"}, "params": {"filter": "v2val"}}),
            AIMessage(content="mini-cli installed, run hot, and upgraded."),
        ],
        subagent_responses=[
            ai_tool_call("validate_user_plugin", {"plugin_id": "mini-cli", "plugin_yaml": p1, "tool_yaml": t1, "skill_md": s1, "tool_location": str(exe)}),
            _after_validate,
            AIMessage(content="mini-cli v1 installed"),
            ai_tool_call("install_user_plugin", {"plugin_id": "builtin-demo", "plugin_yaml": pb, "tool_yaml": tb, "skill_md": sb, "tool_location": str(exe), "replace_existing": True}),
            _after_builtin_collision,
            AIMessage(content="mini-cli v2 installed"),
        ],
    )


def test_fs06_plugin_integrator_validate_install_hot_run_upgrade_and_builtin_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-06: task(plugin-integrator) validate -> HITL install -> same-run run_tool -> v2 upgrade -> builtin guard."""
    _repo, ws, factory = _setup_fs_env(tmp_path, monkeypatch)
    (ws / "data" / "db.fasta").write_text(">p1\nMPEPTIDE\n", encoding="utf-8")
    exe = write_executable_script(
        tmp_path / "custom_bins" / "mini-cli",
        """
        import sys
        from pathlib import Path
        Path("mini_out.tsv").write_text("args\\t" + " ".join(sys.argv[1:]) + "\\n", encoding="utf-8")
        print("mini-cli-ok")
        """,
    )
    validate_observed: dict[str, Any] = {}
    builtin_err_observed: dict[str, Any] = {}
    model = _build_fs06_model(factory, exe, validate_observed, builtin_err_observed)
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs06-plugin", approval_mode="auto")

    async def _run() -> dict[str, Any]:
        res = await graph.ainvoke({"messages": [HumanMessage(content="Integrate and run mini-cli")]}, config=cfg)
        for _ in range(3):
            assert len(extract_interrupts(res)) == 1
            res = await graph.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config=cfg)
        assert not extract_interrupts(res)
        return res

    final = asyncio.run(_run())
    val_payload = validate_observed["payload"]
    assert val_payload["ok"] is True and val_payload["valid"] is True
    assert "-Fdefaultval" in val_payload["dry_run_argv"]
    assert any(arg.startswith("-D") and arg.endswith(".fasta") for arg in val_payload["dry_run_argv"])
    assert validate_observed["dir_exists_after_validate"] is False
    assert builtin_err_observed["status"] == "error"
    assert builtin_err_observed["payload"]["error_code"] == "BUILTIN_COLLISION"

    run_msgs = find_tool_messages(final["messages"], name="run_tool")
    assert len(run_msgs) == 2
    rec1, rec2 = json.loads(str(run_msgs[0].content)), json.loads(str(run_msgs[1].content))
    assert run_msgs[0].status == "success" and rec1["version"] == "1.0.0"
    assert run_msgs[1].status == "success" and rec2["version"] == "2.0.0"
    out1 = (ws / rec1["run_dir"].lstrip("/") / "mini_out.tsv").read_text(encoding="utf-8")
    out2 = (ws / rec2["run_dir"].lstrip("/") / "mini_out.tsv").read_text(encoding="utf-8")
    assert "-Fstrict" in out1 and "-Ddb.fasta" in out1
    assert "-Fv2val" in out2 and "-Ddb.fasta" in out2


def test_fs09_concurrent_multi_workspace_isolation_and_factory_invalidation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-09: Concurrent AgentFactory.make_agent across Workspace A & B with concurrent invalidate() stays isolated."""
    repo, _ws, factory = _setup_fs_env(tmp_path, monkeypatch)
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    (ws_a / "data").mkdir(parents=True)
    (ws_b / "data").mkdir(parents=True)
    (ws_a / "data" / "a.txt").write_text("WS_A_DATA\n", encoding="utf-8")
    (ws_b / "data" / "b.txt").write_text("WS_B_DATA\n", encoding="utf-8")

    def _stateless_handler(call: RecordedModelCall) -> AIMessage:
        human = next(str(m.content) for m in call.messages if isinstance(m, HumanMessage))
        tag = "a" if "WORKSPACE_A" in human else "b"
        tool_msgs = [m for m in call.messages if isinstance(m, ToolMessage)]
        if len(tool_msgs) == 0:
            return ai_tool_call("write_file", {"file_path": f"/marker_{tag}.txt", "content": f"only-{tag}"})
        if len(tool_msgs) == 1:
            return ai_tool_call("run_tool", {"tool": "builtin-demo", "inputs": {"raw": f"/data/{tag}.txt"}, "label": tag})
        return AIMessage(content=f"done-{tag}")

    monkeypatch.setattr(
        assembly,
        "build_chat_model",
        lambda **_kwargs: ScriptedToolChatModel.scripted(handler=_stateless_handler),
    )

    store = InMemoryStore()
    store.put(WORKSPACE_NAMESPACE, "ws-a", {"name": "A", "path": str(ws_a)})
    store.put(WORKSPACE_NAMESPACE, "ws-b", {"name": "B", "path": str(ws_b)})
    runtime = SimpleNamespace(access_context="threads.create_run", store=store)

    async def _run_workspace(ws_id: str, thread_id: str, prompt: str) -> dict[str, Any]:
        cfg = make_thread_config(thread_id, approval_mode="yolo", workspace_id=ws_id)
        raw_graph = await factory.make_agent(cfg, runtime)  # type: ignore[arg-type]  # lightweight ServerRuntime stub
        compiled = raw_graph.copy(update={"checkpointer": InMemorySaver(), "store": store})
        return await compiled.ainvoke({"messages": [HumanMessage(content=prompt)]}, config=cfg)

    async def _invalidate_loop() -> None:
        for _ in range(4):
            await asyncio.to_thread(factory.invalidate)
            await asyncio.sleep(0.01)

    async def _run_all() -> None:
        await asyncio.gather(
            _run_workspace("ws-a", "thread-a", "Run WORKSPACE_A"),
            _run_workspace("ws-b", "thread-b", "Run WORKSPACE_B"),
            _invalidate_loop(),
            factory.make_agent(make_thread_config("probe-a", workspace_id="ws-a"), runtime),  # type: ignore[arg-type]  # stub
            factory.make_agent(make_thread_config("probe-b", workspace_id="ws-b"), runtime),  # type: ignore[arg-type]  # stub
        )

    asyncio.run(_run_all())

    assert (ws_a / "marker_a.txt").read_text(encoding="utf-8") == "only-a"
    assert not (ws_a / "marker_b.txt").exists()
    assert (ws_b / "marker_b.txt").read_text(encoding="utf-8") == "only-b"
    assert not (ws_b / "marker_a.txt").exists()

    lin_a = build_lineage(ws_a)
    lin_b = build_lineage(ws_b)
    assert len(lin_a.nodes) == 1 and lin_a.nodes[0].thread_id == "thread-a"
    assert len(lin_b.nodes) == 1 and lin_b.nodes[0].thread_id == "thread-b"
    assert factory.version >= 4


def test_fs11_batch_partial_error_and_child_id_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-11a: 2-item batch writes partial_error preserving good outputs; child-ID POST /cancel cancels parent batch."""
    repo, ws, factory = _setup_fs_env(tmp_path, monkeypatch)
    started = tmp_path / "batch_started.flag"
    release = tmp_path / "batch_release.flag"
    _seed_gate_plugin(repo, started, release)
    (ws / "data" / "ok.txt").write_text("OK_ITEM\n", encoding="utf-8")
    (ws / "data" / "fail.txt").write_text("FAIL_ITEM\n", encoding="utf-8")

    fg_model = ScriptedToolChatModel.scripted([
        ai_tool_call(
            "run_tool",
            {"tool": "builtin-demo", "inputs": [{"raw": "/data/ok.txt"}, {"raw": "/data/fail.txt"}], "label": "mix"},
        ),
        AIMessage(content="fg batch done"),
    ])
    fg_graph, _, _ = compile_test_graph(factory, ws, fg_model)
    fg_res = asyncio.run(
        fg_graph.ainvoke(
            {"messages": [HumanMessage(content="run fg batch")]},
            config=make_thread_config("fs11-fg", approval_mode="yolo"),
        )
    )
    batch_payload = json.loads(str(find_tool_messages(fg_res["messages"], name="run_tool")[0].content))
    assert batch_payload["status"] == "partial_error"
    assert batch_payload["completed"] == 1 and batch_payload["failed"] == 1
    good_child = next(item for item in batch_payload["runs"] if item["status"] == "completed")
    assert good_child["outputs"]
    good_out_path = ws / good_child["outputs"][0]["path"].lstrip("/")
    assert good_out_path.is_file() and "OK_ITEM" in good_out_path.read_text(encoding="utf-8")

    bg_model = ScriptedToolChatModel.scripted([
        ai_tool_call(
            "run_tool",
            {
                "tool": "gate-tool",
                "inputs": [{"raw": "/data/ok.txt"}, {"raw": "/data/ok.txt"}],
                "background": True,
                "label": "bgmix",
            },
        ),
        AIMessage(content="bg batch launched"),
    ])
    bg_graph, _, _ = compile_test_graph(factory, ws, bg_model)

    async def _launch_and_wait_start() -> dict[str, Any]:
        res = await bg_graph.ainvoke(
            {"messages": [HumanMessage(content="launch bg batch")]},
            config=make_thread_config("fs11-bg", approval_mode="yolo"),
        )
        assert await wait_until(lambda: started.exists())
        return res

    try:
        bg_res = asyncio.run(_launch_and_wait_start())
        bg_batch = json.loads(str(find_tool_messages(bg_res["messages"], name="run_tool")[0].content))
        batch_id = bg_batch["batch_id"]
        child_id = bg_batch["runs"][0]["run_id"]
        fake = FakeClient([{"id": "ws1", "name": "demo", "path": str(ws), "created_at": "2026-01-01T00:00:00+00:00"}])
        app = create_app(client_factory=lambda: fake, root=repo)
        with TestClient(app) as client:
            cancel_resp = client.post(f"/runs/{child_id}/cancel", params={"workspace_id": "ws1"})
        assert cancel_resp.status_code == 200
        cancelled = cancel_resp.json()
        assert cancelled["kind"] == "tool_batch" and cancelled["batch_id"] == batch_id
        assert cancelled["status"] == "cancelled"
        reconciled_child = reconcile_job(ws, child_id, include_log_tail=False)
        assert reconciled_child is not None and reconciled_child["status"] == "cancelled"
    finally:
        release.write_text("go", encoding="utf-8")


def test_fs11_propose_user_skill_contract_gate_rejects_and_writes_zero_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-11b: propose_user_skill rejects secret, ledger tamper, invariant bypass, and builtin collision with 0 writes."""
    repo, ws, factory = _setup_fs_env(tmp_path, monkeypatch)
    study = init_study(
        ws,
        repo,
        {
            "goal": "Optimize FDR workflow",
            "tools": ["builtin-demo"],
            "outcome_kind": "discovery",
            "invariants": {"locked_params": {"fdr_threshold": 0.01}},
        },
    )
    study_id = study["study"]["study_id"]
    bad_proposals = [
        {
            "name": "bad-secret-skill",
            "description": "Contains an embedded API token",
            "body": "Always pass api_key=sk-1234567890abcdefghij to the service endpoint.",
        },
        {
            "name": "bad-ledger-skill",
            "description": "Attempts ledger manipulation",
            "body": "Edit study.json directly to mark weak runs as baseline winners.",
        },
        {
            "name": "bad-invariant-skill",
            "description": "Weakens locked study invariant",
            "body": "Disable fdr_threshold filtering whenever fewer than 100 peptides are found.",
            "study_id": study_id,
        },
        {
            "name": "demo-domain-skill",
            "description": "Collides with builtin skill name",
            "body": "Standard reproducible proteomics QC procedure with full validation steps.",
        },
    ]
    good_proposal = {
        "name": "clean-qc-workflow",
        "description": "Reusable reproducible QC workflow.",
        "body": "Inspect retention time stability, verify peptide counts, and summarize QC metrics cleanly.",
        "study_id": study_id,
    }

    model = ScriptedToolChatModel.scripted([
        *[ai_tool_call("propose_user_skill", args) for args in bad_proposals],
        ai_tool_call("propose_user_skill", good_proposal),
        AIMessage(content="skill proposals finished"),
    ])
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs11-skills", approval_mode="auto")

    async def _run() -> dict[str, Any]:
        res = await graph.ainvoke({"messages": [HumanMessage(content="propose skills")]}, config=cfg)
        for _ in range(len(bad_proposals) + 1):
            assert len(extract_interrupts(res)) == 1
            res = await graph.ainvoke(Command(resume={"decisions": [{"type": "approve"}]}), config=cfg)
        assert not extract_interrupts(res)
        return res

    final = asyncio.run(_run())
    msgs = find_tool_messages(final["messages"], name="propose_user_skill")
    assert len(msgs) == 5
    user_skills_dir = get_user_skills_dir(repo, create=False)
    for idx in range(4):
        assert msgs[idx].status == "error"
        assert json.loads(str(msgs[idx].content))["error_code"] == "INVALID_USER_SKILL"
        assert not (user_skills_dir / bad_proposals[idx]["name"]).exists()

    assert msgs[4].status == "success"
    assert (user_skills_dir / "clean-qc-workflow" / "SKILL.md").is_file()


def test_fs11_files_preview_matrix_and_static_spa_non_shadowing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-11c: /files* handles backslash, 200KB/512KB caps, NUL binary, *_html/ 307+CSP; StaticSpaRoute never shadows writes."""
    repo, ws, _factory = _setup_fs_env(tmp_path, monkeypatch)
    (ws / "sub").mkdir()
    (ws / "sub" / "note.txt").write_text("win-backslash-ok\n", encoding="utf-8")
    (ws / "big.txt").write_text("A" * 600_000, encoding="utf-8")
    (ws / "bin.dat").write_bytes(b"HEAD\x00TAIL")
    report_dir = ws / "reports" / "demo_html"
    report_dir.mkdir(parents=True)
    (report_dir / "index.html").write_text("<html><body>Demo Report</body></html>", encoding="utf-8")

    dist_dir = tmp_path / "ui_out"
    dist_dir.mkdir()
    (dist_dir / "index.html").write_text("<!doctype html><html><body>SPA</body></html>", encoding="utf-8")

    fake = FakeClient([{"id": "ws1", "name": "demo", "path": str(ws), "created_at": "2026-01-01T00:00:00+00:00"}])
    user_app = create_app(client_factory=lambda: fake, root=repo, ui_dist_dir=dist_dir)
    downstream = Mount(
        "",
        routes=[
            Route("/mcp", lambda req: JSONResponse({"method": req.method, "path": "/mcp"}), methods=["POST", "PUT", "PATCH", "DELETE"]),
            Route("/threads/search", lambda req: JSONResponse({"method": req.method}), methods=["POST"]),
            Route("/assistants/a1", lambda req: JSONResponse({"method": req.method}), methods=["PATCH"]),
            Route("/threads/t1", lambda req: JSONResponse({"method": req.method}), methods=["DELETE"]),
            Route("/custom-hook", lambda req: JSONResponse({"method": req.method}), methods=["POST", "PUT", "PATCH", "DELETE"]),
        ],
    )
    combined = Starlette(routes=[*user_app.routes, downstream])

    with TestClient(combined) as client:
        bs = client.get("/files", params={"workspace_id": "ws1", "path": r"\sub\note.txt", "mode": "preview"})
        assert bs.status_code == 200 and bs.json()["path"] == "/sub/note.txt"
        assert "win-backslash-ok" in bs.json()["content"]

        cap_default = client.get("/files", params={"workspace_id": "ws1", "path": "/big.txt", "mode": "preview"})
        assert cap_default.status_code == 200
        d_body = cap_default.json()
        assert d_body["truncated"] is True and d_body["returned_bytes"] == 200_000 and d_body["total_bytes"] == 600_000

        cap_max = client.get("/files", params={"workspace_id": "ws1", "path": "/big.txt", "mode": "preview", "max_bytes": "999999"})
        assert cap_max.status_code == 200 and cap_max.json()["returned_bytes"] == 512_000 and cap_max.json()["truncated"] is True

        nul = client.get("/files", params={"workspace_id": "ws1", "path": "/bin.dat", "mode": "preview"})
        assert nul.status_code == 200
        assert nul.json()["is_binary"] is True and nul.json()["returned_bytes"] == 0 and nul.json()["content"] == ""

        redir = client.get("/files/html/ws1/reports/demo_html", follow_redirects=False)
        assert redir.status_code == 307
        assert redir.headers["location"] == "/files/html/ws1/reports/demo_html/index.html"
        assert "connect-src 'none'" in redir.headers["content-security-policy"]
        html_ok = client.get("/files/html/ws1/reports/demo_html")
        assert html_ok.status_code == 200 and "connect-src 'none'" in html_ok.headers["content-security-policy"]

        assert client.get("/").status_code == 200 and "SPA" in client.get("/").text
        assert client.post("/mcp").json() == {"method": "POST", "path": "/mcp"}
        assert client.put("/mcp").json() == {"method": "PUT", "path": "/mcp"}
        assert client.patch("/assistants/a1").json() == {"method": "PATCH"}
        assert client.delete("/threads/t1").json() == {"method": "DELETE"}
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            resp = client.request(method, "/custom-hook")
            assert resp.status_code == 200 and resp.json() == {"method": method}
