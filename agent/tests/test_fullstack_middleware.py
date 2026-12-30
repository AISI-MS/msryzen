"""L1 full-stack boundary tests for middleware orchestration (FS-01, FS-02, FS-03, FS-07)."""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, add_notification_metadata
from starlette.testclient import TestClient

from msryzen.deepagents_ext import AgentFactory, _virtual_paths, approval, assembly, backend
from msryzen.deepagents_ext.middleware import NOTIFICATION_SOURCE
from msryzen.server import create_app
from tests._fullstack_harness import (
    FakeClient,
    ScriptedToolChatModel,
    ai_tool_call,
    build_png_bomb_bytes,
    build_png_bytes,
    compile_test_graph,
    find_tool_messages,
    make_test_repo,
    make_thread_config,
)


def _setup_workspace_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, AgentFactory]:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    repo = make_test_repo(tmp_path)
    ws = tmp_path / "ws"
    ws.mkdir()
    return repo, ws, AgentFactory(root=repo)


def test_fs01_budget_notice_preserves_tools_and_skips_rubric_at_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-01: RunBudgetNoticeMiddleware emits soft/urgent notices without stripping tools; Rubric skips at limit."""
    repo, ws, factory = _setup_workspace_factory(tmp_path, monkeypatch)
    monkeypatch.setattr(assembly, "_MAIN_MODEL_CALL_LIMIT", 15)
    (ws / "note.txt").write_text("sample\n", encoding="utf-8")

    model = ScriptedToolChatModel.scripted(handler=lambda _call: ai_tool_call("ls", {"path": "/"}))
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs01-budget", approval_mode="yolo")

    result = asyncio.run(
        graph.ainvoke(
            {
                "messages": [HumanMessage(content="Inspect workspace thoroughly")],
                "rubric": "Provide a complete summary citing every verified output file.",
            },
            config=cfg,
        )
    )

    assert len(model.main_calls) == 15
    for idx in range(12):
        assert "budget notice" not in model.main_calls[idx].system_text.lower()

    soft_sys = model.main_calls[12].system_text
    assert "Run budget notice: 3 model call(s) remaining" in soft_sys
    assert "Urgent run budget notice" not in soft_sys

    urgent_2 = model.main_calls[13].system_text
    urgent_1 = model.main_calls[14].system_text
    assert "Urgent run budget notice: only 2 model call(s) remaining" in urgent_2
    assert "Urgent run budget notice: only 1 model call(s) remaining" in urgent_1

    expected_tools = {"ls", "read_file", "execute", "run_tool"}
    for call in model.main_calls:
        assert expected_tools.issubset(call.bound_tools)

    assert len(model.grader_calls) == 0
    limit_msgs = [
        m for m in result["messages"]
        if isinstance(m, AIMessage) and isinstance(m.content, str) and m.content.startswith("Model call limits exceeded:")
    ]
    assert len(limit_msgs) == 1


def _seed_fs02_images(ws: Path) -> list[str]:
    figs = ws / "figs"
    figs.mkdir(parents=True)
    large_png = build_png_bytes(800, 500, noisy=True)
    assert len(large_png) > 1_000_000
    small_png = build_png_bytes(160, 160, noisy=True)
    assert 50_000 < len(small_png) < 512 * 1024
    paths: list[str] = []
    for idx in range(1, 6):
        dest = figs / f"large_{idx}.png"
        dest.write_bytes(large_png)
        paths.append(f"/figs/large_{idx}.png")
    for idx in range(1, 5):
        dest = figs / f"small_{idx}.png"
        dest.write_bytes(small_png)
        paths.append(f"/figs/small_{idx}.png")

    bomb = build_png_bomb_bytes(10_000, 10_000)
    assert len(bomb) < 512 * 1024
    (figs / "bomb.png").write_bytes(bomb)
    paths.append("/figs/bomb.png")

    corrupt = b"NOT_VALID_PNG_STREAM" * 200
    assert len(corrupt) < 512 * 1024
    (figs / "corrupt.png").write_bytes(corrupt)
    paths.append("/figs/corrupt.png")
    return paths


def test_fs02_media_guard_caps_multimodal_payloads_and_degrades_bombs_and_corrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-02: MediaPayloadGuardMiddleware bounds outbound media and degrades <512 KB bombs and corrupt PNGs."""
    _repo, ws, factory = _setup_workspace_factory(tmp_path, monkeypatch)
    image_paths = _seed_fs02_images(ws)

    responses = [ai_tool_call("read_file", {"file_path": path}) for path in image_paths]
    responses.append(AIMessage(content="Finished reviewing all figures."))
    model = ScriptedToolChatModel.scripted(responses)
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs02-media", approval_mode="yolo")

    result = asyncio.run(graph.ainvoke({"messages": [HumanMessage(content="Inspect figures")]}, config=cfg))

    assert len(model.main_calls) == len(image_paths) + 1
    for call in model.main_calls:
        blocks = call.media_blocks
        assert len(blocks) <= 8
        assert sum(b64_len for _, _, b64_len in blocks) <= 2_000_000

    # After 5 downscaled large PNGs + 4 small PNGs, outbound call 9 stays strictly within 8 blocks / 2 MB
    # and prunes excess blocks without baiting the model to re-read them in a loop.
    after_small_call = model.main_calls[9]
    assert 1 <= len(after_small_call.media_blocks) <= 8
    assert sum(b64_len for _, _, b64_len in after_small_call.media_blocks) <= 2_000_000
    pruned_notices = [
        blk["text"]
        for msg in after_small_call.messages
        if isinstance(msg.content, list)
        for blk in msg.content
        if isinstance(blk, dict) and blk.get("type") == "text" and "older or oversized media pruned" in blk.get("text", "")
    ]
    assert len(pruned_notices) >= 1
    assert all("re-read if needed" not in txt for txt in pruned_notices)

    read_msgs = find_tool_messages(result["messages"], name="read_file")
    assert len(read_msgs) == len(image_paths)
    # Oversized >1 MB PNGs are either downscaled (<=512 KB with Pillow) or omitted cleanly.
    for msg in read_msgs[:5]:
        assert isinstance(msg.content, list)
        img_blocks = [b for b in msg.content if isinstance(b, dict) and b.get("type") == "image"]
        if img_blocks:
            assert len(base64.b64decode(img_blocks[0]["base64"])) <= 512 * 1024
        else:
            assert "omitted" in str(msg.content[0]["text"]).lower()

    # Bomb (<512 KB, 10000x10000) and corrupt (<512 KB) PNGs are always degraded to text-only notices.
    for degraded_msg in read_msgs[-2:]:
        assert isinstance(degraded_msg.content, list)
        assert all(isinstance(b, dict) and b.get("type") == "text" for b in degraded_msg.content)
        assert "omitted" in str(degraded_msg.content[0]["text"]).lower()


def _assert_fs03_http_boundaries(repo: Path, ws: Path) -> None:
    fake = FakeClient([{"id": "ws1", "name": "demo", "path": str(ws), "created_at": "2026-01-01T00:00:00+00:00"}])
    app = create_app(client_factory=lambda: fake, root=repo)
    with TestClient(app) as client:
        for url, params in (
            ("/files", {"workspace_id": "ws1", "path": "/../outside/secret.txt", "mode": "preview"}),
            ("/files", {"workspace_id": "ws1", "path": "/escape_file.txt", "mode": "preview"}),
            ("/files/tree", {"workspace_id": "ws1", "path": "/../outside"}),
        ):
            resp = client.get(url, params=params)
            assert resp.status_code == 403, f"Expected 403 for {url} {params}, got {resp.status_code}"
            assert resp.json()["error_code"] == "PATH_OUTSIDE_WORKSPACE"

        html_escape = client.get("/files/html/ws1/escape_file.txt")
        assert html_escape.status_code == 403
        assert html_escape.json()["error_code"] == "PATH_OUTSIDE_WORKSPACE"


def test_fs03_non_fhs_path_collision_and_security_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-03: Non-FHS host paths produce zero twin dirs; protected paths and escapes fail closed."""
    repo, ws, factory = _setup_workspace_factory(tmp_path, monkeypatch)
    top_dir = tmp_path.resolve().parts[1]
    patched_roots = _virtual_paths._HOST_SYSTEM_ROOTS - {top_dir}
    monkeypatch.setattr(_virtual_paths, "_HOST_SYSTEM_ROOTS", patched_roots)
    monkeypatch.setattr(backend, "_HOST_SYSTEM_ROOTS", patched_roots)
    monkeypatch.setattr(approval, "_HOST_SYSTEM_ROOTS", patched_roots)

    (ws / "data").mkdir()
    (ws / "data" / "sample.txt").write_text("hello-data\n", encoding="utf-8")
    (ws / top_dir).mkdir()
    (ws / top_dir / "decoy.txt").write_text("decoy\n", encoding="utf-8")
    (ws / "runs" / "r1").mkdir(parents=True)
    orig_run_json = '{"protocol": 1, "status": "completed"}'
    (ws / "runs" / "r1" / "run.json").write_text(orig_run_json, encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret-data\n", encoding="utf-8")
    (ws / "escape_dir").symlink_to(outside)
    (ws / "escape_file.txt").symlink_to(outside / "secret.txt")

    ws_posix = ws.resolve().as_posix()
    responses = [
        ai_tool_call("execute", {"command": f"cat /data/sample.txt > {ws_posix}/data/from_host.txt"}),
        ai_tool_call("write_file", {"file_path": f"{ws_posix}/data/via_write.txt", "content": "written-ok\n"}),
        ai_tool_call("write_file", {"file_path": "/plugins/evil.yml", "content": "bad"}),
        ai_tool_call("write_file", {"file_path": "/user_plugins/evil.yml", "content": "bad"}),
        ai_tool_call("write_file", {"file_path": "/runs/r1/run.json", "content": '{"status":"hacked"}'}),
        ai_tool_call("write_file", {"file_path": f"{ws_posix}/runs/r1/run.json", "content": '{"status":"hacked"}'}),
        ai_tool_call("run_background_command", {"command": "echo escape", "cwd": "../"}),
        ai_tool_call("run_background_command", {"command": "echo symlink", "cwd": "/escape_dir"}),
        AIMessage(content="Boundary probes complete."),
    ]
    model = ScriptedToolChatModel.scripted(responses)
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs03-paths", approval_mode="yolo")

    result = asyncio.run(graph.ainvoke({"messages": [HumanMessage(content="Run path checks")]}, config=cfg))

    assert (ws / "data" / "from_host.txt").read_text(encoding="utf-8") == "hello-data\n"
    assert (ws / "data" / "via_write.txt").read_text(encoding="utf-8") == "written-ok\n"
    assert [p.name for p in (ws / top_dir).iterdir()] == ["decoy.txt"]
    assert not (repo / "plugins" / "evil.yml").exists()
    assert not (factory.user_plugins_dir / "evil.yml").exists()
    assert (ws / "runs" / "r1" / "run.json").read_text(encoding="utf-8") == orig_run_json

    write_msgs = find_tool_messages(result["messages"], name="write_file")
    assert len(write_msgs) == 5
    for denied_msg in write_msgs[1:]:
        assert "permission denied" in str(denied_msg.content).lower() or "denied" in str(denied_msg.content).lower()

    bg_msgs = find_tool_messages(result["messages"], name="run_background_command")
    assert len(bg_msgs) == 2
    for bg_msg in bg_msgs:
        assert bg_msg.status == "error"
        assert json.loads(str(bg_msg.content))["error_code"] == "PATH_OUTSIDE_WORKSPACE"

    _assert_fs03_http_boundaries(repo, ws)


def _fs07_grader_plan() -> list[dict[str, Any]]:
    return [
        {
            "result": "needs_revision",
            "explanation": "Add the QC table.",
            "criteria": [{"name": "Include QC table", "passed": False, "gap": "Missing QC table"}],
        },
        {
            "result": "satisfied",
            "explanation": "QC table included.",
            "criteria": [{"name": "Include QC table", "passed": True}],
        },
        {
            "result": "satisfied",
            "explanation": "Goal 2 criteria met.",
            "criteria": [{"name": "Verify FDR threshold", "passed": True}],
        },
        {
            "result": "satisfied",
            "explanation": "Goal 3 criteria met.",
            "criteria": [{"name": "Verify FDR threshold", "passed": True}],
        },
    ]


def test_fs07_rubric_checkpointed_multi_turn_lifecycle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FS-07: Checkpointed Rubric transitions across satisfied, normal clear, terminal wake, and new goal."""
    _repo, ws, factory = _setup_workspace_factory(tmp_path, monkeypatch)
    model = ScriptedToolChatModel.scripted(
        [AIMessage(content="Draft 1 without table."), AIMessage(content="Final 1 with QC table.")],
        grader_responses=_fs07_grader_plan(),
    )
    graph, _, _ = compile_test_graph(factory, ws, model)
    cfg = make_thread_config("fs07-rubric", approval_mode="yolo")

    # Turn 1: Goal 1 -> needs_revision -> satisfied.
    asyncio.run(
        graph.ainvoke(
            {"messages": [HumanMessage(content="Summarize QC")], "rubric": "Goal 1: include QC table."},
            config=cfg,
        )
    )
    st1 = graph.get_state(cfg).values
    run_id_1 = st1["_current_grading_run_id"]
    assert st1["_rubric_status"] == "satisfied" and st1["_rubric_iterations"] == 2
    assert isinstance(run_id_1, str) and run_id_1 and len(model.grader_calls) == 2

    # Turn 2: Normal message with rubric="" clears all _rubric_* bookkeeping without grading.
    model.push_main(AIMessage(content="Normal reply without goal."))
    asyncio.run(graph.ainvoke({"messages": [HumanMessage(content="Quick question")], "rubric": ""}, config=cfg))
    st2 = graph.get_state(cfg).values
    assert st2.get("_rubric_status") is None and st2.get("_rubric_iterations") == 0
    assert st2.get("_active_rubric") is None and st2.get("_current_grading_run_id") is None
    assert st2.get("_rubric_criteria") == [] and len(model.grader_calls) == 2

    # Turn 3: Goal 2 mints a fresh _current_grading_run_id and reaches satisfied.
    model.push_main(AIMessage(content="Verified FDR <= 1%."))
    asyncio.run(
        graph.ainvoke(
            {"messages": [HumanMessage(content="Check FDR")], "rubric": "Goal 2: verify FDR <= 1%."},
            config=cfg,
        )
    )
    st3 = graph.get_state(cfg).values
    run_id_2 = st3["_current_grading_run_id"]
    assert st3["_rubric_status"] == "satisfied" and isinstance(run_id_2, str) and run_id_2 != run_id_1
    assert len(model.grader_calls) == 3

    # Turn 4: Background wake arriving after terminal Goal 2 clears rubric and does NOT re-grade.
    wake_msg = add_notification_metadata(
        HumanMessage(content="Background run stale-job completed."),
        source=NOTIFICATION_SOURCE,
        data={"job_id": "stale-job", "kind": "tool_run", "tool": "builtin-demo", "status": "completed"},
    )
    model.push_main(AIMessage(content="Acknowledged background completion."))
    asyncio.run(graph.ainvoke({"messages": [wake_msg]}, config=cfg))
    st4 = graph.get_state(cfg).values
    assert st4.get("rubric") == "" and st4.get("_rubric_status") is None
    assert st4.get("_current_grading_run_id") is None and len(model.grader_calls) == 3

    # Turn 5: Re-entering a goal after wake starts another fresh grading_run_id.
    model.push_main(AIMessage(content="Re-verified FDR <= 1%."))
    asyncio.run(
        graph.ainvoke(
            {"messages": [HumanMessage(content="Re-check FDR")], "rubric": "Goal 2: verify FDR <= 1%."},
            config=cfg,
        )
    )
    st5 = graph.get_state(cfg).values
    run_id_3 = st5["_current_grading_run_id"]
    assert st5["_rubric_status"] == "satisfied" and isinstance(run_id_3, str)
    assert run_id_3 not in {run_id_1, run_id_2} and len(model.grader_calls) == 4
