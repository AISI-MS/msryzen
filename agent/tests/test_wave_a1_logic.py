"""Tests for Wave A1-Logic: virtual read-only roots, rubric state machine, and no-bytecode subprocesses."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from deepagents.middleware.rubric import GraderResponse
from langchain_core.messages import AIMessage, HumanMessage, add_notification_metadata
from starlette.testclient import TestClient

from msryzen import utils
from msryzen.deepagents_ext.rubric import BackgroundAwareRubricMiddleware
from msryzen.protocol import CompiledCommand
from msryzen.runtime import _exec, jobs
from msryzen.server import create_app


class _MemoryAwareStore:
    def __init__(self, workspaces: list[dict[str, Any]], memories: dict[str, dict[str, Any]] | None = None) -> None:
        self._ws = {item["id"]: {k: v for k, v in item.items() if k != "id"} for item in workspaces}
        self._memories = dict(memories or {})

    async def search_items(self, _namespace: list[str], *, limit: int = 1000) -> dict[str, Any]:
        return {"items": [{"key": k, "value": v} for k, v in list(self._ws.items())[:limit]]}

    async def get_item(self, namespace: list[str], key: str) -> dict[str, Any] | None:
        if tuple(namespace) != ("memories",):
            return None
        val = self._memories.get(key)
        return None if val is None else {"namespace": namespace, "key": key, "value": val}


class _FakeClient:
    def __init__(self, workspaces: list[dict[str, Any]], memories: dict[str, dict[str, Any]] | None = None) -> None:
        self.store = _MemoryAwareStore(workspaces, memories)


def _build_client(
    ws: Path,
    *,
    root: Path,
    memories: dict[str, dict[str, Any]] | None = None,
) -> TestClient:
    fake = _FakeClient(
        [{"id": "ws1", "name": "demo", "path": str(ws), "created_at": "2026-01-01T00:00:00+00:00"}],
        memories=memories,
    )
    app = create_app(client_factory=lambda: fake, root=root)
    return TestClient(app)


def test_memories_preview_truncation_download_and_traversal_block(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    root = tmp_path / "repo"
    root.mkdir()
    long_text = "# Global Memory\n" + ("prefer 1% FDR\n" * 40)
    memories = {
        "/AGENTS.md": {"content": long_text, "encoding": "utf-8"},
        "/legacy.md": {"content": ["line 1", "line 2"], "encoding": "utf-8"},
    }

    with _build_client(ws, root=root, memories=memories) as client:
        full = client.get("/files", params={"workspace_id": "ws1", "path": "/memories/AGENTS.md", "mode": "preview"})
        assert full.status_code == 200
        assert full.json()["path"] == "/memories/AGENTS.md"
        assert full.json()["content"] == long_text
        assert full.json()["truncated"] is False
        assert full.json()["is_binary"] is False

        trunc = client.get(
            "/files",
            params={"workspace_id": "ws1", "path": "memories/AGENTS.md", "mode": "preview", "max_bytes": "20"},
        )
        assert trunc.status_code == 200
        payload = trunc.json()
        assert payload["truncated"] is True
        assert payload["returned_bytes"] == 20
        assert payload["total_bytes"] == len(long_text.encode("utf-8"))
        assert payload["content"] == long_text[:20]

        legacy = client.get("/files", params={"workspace_id": "ws1", "path": "/memories/legacy.md", "mode": "preview"})
        assert legacy.status_code == 200
        assert legacy.json()["content"] == "line 1\nline 2"

        dl = client.get("/files", params={"workspace_id": "ws1", "path": "/memories/AGENTS.md", "mode": "download"})
        assert dl.status_code == 200
        assert dl.text == long_text
        assert dl.headers["x-content-type-options"] == "nosniff"
        assert dl.headers["content-disposition"] == 'attachment; filename="AGENTS.md"'

        missing = client.get("/files", params={"workspace_id": "ws1", "path": "/memories/none.md", "mode": "preview"})
        assert missing.status_code == 404
        assert missing.json()["error_code"] == "FILE_NOT_FOUND"

        escape = client.get("/files", params={"workspace_id": "ws1", "path": "/memories/../settings.json", "mode": "preview"})
        assert escape.status_code == 403
        assert escape.json()["error_code"] == "PATH_OUTSIDE_WORKSPACE"


def test_mounted_skills_and_plugins_serve_text_images_and_html(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    root = tmp_path / "repo"
    skill_dir = root / "skills" / "qc-helper"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: qc-helper\n---\n# QC\n", encoding="utf-8")
    png_bytes = b"\x89PNG\r\n\x1a\nfake-png"
    (skill_dir / "diagram.png").write_bytes(png_bytes)
    (skill_dir / "guide.html").write_text("<html><body>skill-html</body></html>", encoding="utf-8")

    plugin_report = root / "plugins" / "demo" / "report_html"
    plugin_report.mkdir(parents=True)
    (plugin_report / "index.html").write_text("<html><body>plugin-html</body></html>", encoding="utf-8")
    (root / "plugins" / "demo" / "plugin.yml").write_text("id: demo\n", encoding="utf-8", newline="\n")

    with _build_client(ws, root=root) as client:
        skill_txt = client.get("/files", params={"workspace_id": "ws1", "path": "/skills/qc-helper/SKILL.md", "mode": "preview"})
        assert skill_txt.status_code == 200
        assert skill_txt.json()["path"] == "/skills/qc-helper/SKILL.md"
        assert "# QC" in skill_txt.json()["content"]

        plug_txt = client.get("/files", params={"workspace_id": "ws1", "path": "plugins/demo/plugin.yml", "mode": "preview"})
        assert plug_txt.status_code == 200
        assert plug_txt.json()["content"] == "id: demo\n"

        img = client.get("/files", params={"workspace_id": "ws1", "path": "/skills/qc-helper/diagram.png", "mode": "download"})
        assert img.status_code == 200
        assert img.content == png_bytes

        skill_html = client.get("/files/html/ws1/skills/qc-helper/guide.html")
        assert skill_html.status_code == 200
        assert "skill-html" in skill_html.text
        assert "connect-src 'none'" in skill_html.headers["content-security-policy"]

        plug_redir = client.get("/files/html/ws1/plugins/demo/report_html", follow_redirects=False)
        assert plug_redir.status_code == 307
        assert plug_redir.headers["location"] == "/files/html/ws1/plugins/demo/report_html/index.html"
        plug_html = client.get("/files/html/ws1/plugins/demo/report_html")
        assert plug_html.status_code == 200
        assert "plugin-html" in plug_html.text


def test_mounted_roots_and_workspace_fail_closed_on_escape_and_split_404_vs_403(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    root = tmp_path / "repo"
    (root / "skills").mkdir(parents=True)
    data_dir = tmp_path / "data-dir"
    user_plug = data_dir / "user_plugins" / "my-plug"
    user_plug.mkdir(parents=True)
    (user_plug / "plugin.yml").write_text("id: my-plug\n", encoding="utf-8", newline="\n")
    secret_settings = data_dir / "settings.json"
    secret_settings.write_text('{"api_key":"sk-secret"}', encoding="utf-8")
    secret_mcp = data_dir / "mcp_servers.json"
    secret_mcp.write_text('{"token":"top-secret"}', encoding="utf-8")
    (user_plug / "escape_settings.json").symlink_to(secret_settings)
    outside_html = tmp_path / "outside.html"
    outside_html.write_text("<html>leak</html>", encoding="utf-8")
    (root / "skills" / "leak.html").symlink_to(outside_html)
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(data_dir))

    with _build_client(ws, root=root) as client:
        ok = client.get("/files", params={"workspace_id": "ws1", "path": "/user_plugins/my-plug/plugin.yml", "mode": "preview"})
        assert ok.status_code == 200
        assert ok.json()["content"] == "id: my-plug\n"

        for bad_path in (
            "/user_plugins/../settings.json",
            "/user_plugins/../mcp_servers.json",
            "/user_plugins/my-plug/../../settings.json",
            "/user_plugins/my-plug/escape_settings.json",
            "/skills/leak.html",
            "../etc/passwd",
        ):
            res = client.get("/files", params={"workspace_id": "ws1", "path": bad_path, "mode": "preview"})
            assert res.status_code == 403, f"expected 403 for {bad_path}, got {res.status_code}"
            assert res.json()["error_code"] == "PATH_OUTSIDE_WORKSPACE"

        html_escape = client.get("/files/html/ws1/skills/leak.html")
        assert html_escape.status_code == 403
        assert html_escape.json()["error_code"] == "PATH_OUTSIDE_WORKSPACE"

        missing = client.get("/files", params={"workspace_id": "ws1", "path": "/runs/missing/results.json", "mode": "preview"})
        assert missing.status_code == 404
        assert missing.json()["error_code"] == "FILE_NOT_FOUND"


class _StubRubric(BackgroundAwareRubricMiddleware):
    def __init__(self, calls: list[tuple[str, int]]) -> None:
        super().__init__(model="openai:gpt-4o-mini", max_iterations=3)
        self._calls = calls

    def _grade(self, state: Any, iteration: int, *, context: Any = None) -> GraderResponse:
        del state, context
        self._calls.append(("sync", iteration))
        return GraderResponse(result="satisfied", explanation="ok", criteria=[{"name": "c", "passed": True}])

    async def _agrade(self, state: Any, iteration: int, *, context: Any = None) -> GraderResponse:
        del state, context
        self._calls.append(("async", iteration))
        return GraderResponse(result="satisfied", explanation="ok", criteria=[{"name": "c", "passed": True}])


def test_rubric_empty_clears_stale_bookkeeping() -> None:
    calls: list[tuple[str, int]] = []
    mw = _StubRubric(calls)
    runtime = SimpleNamespace(context=None, stream_writer=None)
    stale_state: dict[str, Any] = {
        "rubric": "",
        "messages": [HumanMessage(content="Follow-up question")],
        "_rubric_status": "satisfied",
        "_rubric_iterations": 2,
        "_active_rubric": "Old goal",
        "_current_grading_run_id": "run-old",
        "_rubric_criteria": [{"name": "c", "passed": True}],
    }
    expected_clear = {
        "_rubric_status": None,
        "_rubric_iterations": 0,
        "_active_rubric": None,
        "_current_grading_run_id": None,
        "_rubric_criteria": [],
    }
    assert mw.before_agent(stale_state, runtime) == expected_clear  # type: ignore[arg-type]: lightweight stub
    assert asyncio.run(mw.abefore_agent(stale_state, runtime)) == expected_clear  # type: ignore[arg-type]: lightweight stub
    assert mw.before_agent({**stale_state, **expected_clear}, runtime) is None  # type: ignore[arg-type]: lightweight stub


@pytest.mark.parametrize("terminal_status", ["satisfied", "failed", "max_iterations_reached", "grader_error"])
def test_rubric_background_wake_after_terminal_clears_and_skips_grading(terminal_status: str) -> None:
    calls: list[tuple[str, int]] = []
    mw = _StubRubric(calls)
    runtime = SimpleNamespace(context=None, stream_writer=None)
    wake_msg = add_notification_metadata(
        HumanMessage(content="Background run finished"),
        source="background_job",
        data={"job_id": "r1", "status": "completed"},
    )
    state: dict[str, Any] = {
        "rubric": "Old completed goal",
        "messages": [AIMessage(content="Done."), wake_msg],
        "_rubric_status": terminal_status,
        "_rubric_iterations": 2,
        "_active_rubric": "Old completed goal",
        "_current_grading_run_id": "run-1",
        "_rubric_criteria": [{"name": "c", "passed": True}],
    }
    sync_update = mw.before_agent(state, runtime)  # type: ignore[arg-type]: lightweight stub
    async_update = asyncio.run(mw.abefore_agent(state, runtime))  # type: ignore[arg-type]: lightweight stub
    for update in (sync_update, async_update):
        assert update is not None
        assert update["rubric"] == ""
        assert update["_rubric_status"] is None
        assert update["_rubric_iterations"] == 0
        assert update["_active_rubric"] is None
        assert update["_current_grading_run_id"] is None
        assert update["_rubric_criteria"] == []

    assert sync_update is not None
    post_state = {**state, **sync_update}
    assert mw.after_agent(post_state, runtime) is None  # type: ignore[arg-type]: lightweight stub
    assert asyncio.run(mw.aafter_agent(post_state, runtime)) is None  # type: ignore[arg-type]: lightweight stub
    assert calls == []


def test_rubric_new_goal_b_preserved_when_pulled_background_wake_arrives_same_turn() -> None:
    calls: list[tuple[str, int]] = []
    mw = _StubRubric(calls)
    runtime = SimpleNamespace(context=None, stream_writer=None)
    wake_msg = add_notification_metadata(
        HumanMessage(content="Previous background job finished"),
        source="background_job",
        data={"job_id": "r-prev", "status": "completed"},
    )
    state: dict[str, Any] = {
        "rubric": "Brand new Goal B",
        "messages": [HumanMessage(content="Run Goal B"), wake_msg],
        "_rubric_status": "satisfied",
        "_rubric_iterations": 2,
        "_active_rubric": "Old Goal A",
        "_current_grading_run_id": "run-old",
        "_rubric_criteria": [{"name": "old", "passed": True}],
    }
    update = mw.before_agent(state, runtime)  # type: ignore[arg-type]: lightweight stub
    assert update is not None
    assert "rubric" not in update
    assert update["_active_rubric"] == "Brand new Goal B"
    assert update["_rubric_iterations"] == 0
    assert update["_rubric_status"] is None


def test_rubric_background_wake_while_active_preserves_and_consecutive_goal_resets() -> None:
    calls: list[tuple[str, int]] = []
    mw = _StubRubric(calls)
    runtime = SimpleNamespace(context=None, stream_writer=None)
    wake_msg = HumanMessage(content="Job done", additional_kwargs={"lc_source": "background_job"})

    active_state: dict[str, Any] = {
        "rubric": "Goal A",
        "messages": [AIMessage(content="Running..."), wake_msg],
        "_rubric_status": None,
        "_rubric_iterations": 0,
        "_active_rubric": "Goal A",
        "_current_grading_run_id": "run-a",
        "background_jobs": {"r1": {"job_id": "r1", "status": "completed", "notified": True}},
    }
    assert mw.before_agent(active_state, runtime) is None  # type: ignore[arg-type]: lightweight stub
    graded = mw.after_agent(active_state, runtime)  # type: ignore[arg-type]: lightweight stub
    assert graded is not None and graded["_rubric_status"] == "satisfied"
    assert calls == [("sync", 0)]

    # Consecutive new rubric B starts fresh at iteration 0 with a new grading_run_id.
    next_goal_state: dict[str, Any] = {
        **active_state,
        **graded,
        "rubric": "Goal B",
        "messages": [HumanMessage(content="Now do Goal B")],
    }
    reset = mw.before_agent(next_goal_state, runtime)  # type: ignore[arg-type]: lightweight stub
    assert reset is not None
    assert reset["_rubric_iterations"] == 0
    assert reset["_rubric_status"] is None
    assert reset["_active_rubric"] == "Goal B"
    assert reset["_current_grading_run_id"] != "run-a"


@pytest.mark.parametrize(("dont_write", "env_val", "expected"), [(True, None, True), (False, "1", True), (False, None, False)])
def test_no_bytecode_propagation_in_clean_env_jobs_and_command_script(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    dont_write: bool,
    env_val: str | None,
    expected: bool,
) -> None:
    monkeypatch.setattr(sys, "dont_write_bytecode", dont_write)
    if env_val is None:
        monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    else:
        monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", env_val)

    for is_win in (False, True):
        env = utils.clean_shell_env(tmp_path, is_windows=is_win)
        assert ("PYTHONDONTWRITEBYTECODE" in env) is expected
        if expected:
            assert env["PYTHONDONTWRITEBYTECODE"] == "1"

    # Check jobs.launch_detached_worker argv and env.
    captured_popen: dict[str, Any] = {}

    class _FakeProc:
        pid = 12345

        def wait(self) -> int:
            return 0

    def _fake_popen(argv: list[str], **kwargs: Any) -> _FakeProc:
        captured_popen["argv"] = argv
        captured_popen["env"] = kwargs["env"]
        return _FakeProc()

    monkeypatch.setattr(jobs.subprocess, "Popen", _fake_popen)
    monkeypatch.setattr(jobs, "process_start_token", lambda _pid: "1.000")
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    spec_path = run_dir / ".job_spec.json"
    spec_path.write_text("{}", encoding="utf-8")
    jobs.launch_detached_worker(spec_path, run_dir, tmp_path)
    assert ("-B" in captured_popen["argv"]) is expected
    assert ("PYTHONDONTWRITEBYTECODE" in captured_popen["env"]) is expected

    # Check _exec.run_command_script argv and env.
    captured_run: dict[str, Any] = {}
    script_path = tmp_path / "build.py"
    script_path.write_text("pass\n", encoding="utf-8")

    def _fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        captured_run["argv"] = argv
        captured_run["env"] = kwargs["env"]
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"argv": ["echo", "ok"]}).encode("utf-8"), stderr=b"")

    monkeypatch.setattr(_exec.subprocess, "run", _fake_run)
    compiled = CompiledCommand(
        argv=[],
        cwd=run_dir,
        stage_ops=[],
        resolved_inputs={},
        resolved_params={},
        command_script=script_path,
        command_script_payload={"inputs": {}},
    )
    out_argv, _ = _exec.run_command_script(compiled, run_dir, tmp_path, {})
    assert out_argv == ["echo", "ok"]
    assert ("-B" in captured_run["argv"]) is expected
    assert ("PYTHONDONTWRITEBYTECODE" in captured_run["env"]) is expected
