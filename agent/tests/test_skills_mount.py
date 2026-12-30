"""Tests for read-only /skills/ mount, SkillsMiddleware discovery, execute path rewriting, and write-deny protection."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from deepagents.backends import FilesystemBackend, LocalShellBackend
from deepagents.middleware.filesystem import _permission_error
from deepagents.middleware.skills import _list_skills_with_errors

from msryzen.deepagents_ext import (
    DEFAULT_FILESYSTEM_PERMISSIONS,
    AgentFactory,
    WorkspaceCompositeBackend,
    build_interrupt_on,
    is_read_only_shell,
    rewrite_virtual_shell_paths,
)
from msryzen.deepagents_ext.assembly import _skill_virtual_sources, _TopologyPlaceholderModel
from msryzen.protocol import load_registry

ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = ROOT / "skills"
PLUGINS_DIR = ROOT / "plugins"
EXPECTED_SKILLS = {
    "ms-parsers",
    "ms-intake-qc",
    "topdown-proteomics",
    "bottomup-dda",
    "dia-proteomics",
    "web-artifacts-builder",
    "formulating-biological-findings",
    "interpreting-biological-results",
    "uniprot",
    "ptm-dictionary",
    "parameter-search",
}
SOP_SKILLS = ("ms-intake-qc", "topdown-proteomics", "bottomup-dda", "dia-proteomics")


def _make_backend(ws: Path, skills_dir: Path = SKILLS_DIR) -> WorkspaceCompositeBackend:
    shell = LocalShellBackend(root_dir=ws, virtual_mode=True)
    return WorkspaceCompositeBackend(
        workspace=ws,
        default=shell,
        routes={
            "/plugins": FilesystemBackend(root_dir=PLUGINS_DIR, virtual_mode=True),
            "/skills": FilesystemBackend(root_dir=skills_dir, virtual_mode=True),
            "/runs/": FilesystemBackend(root_dir=ws / "runs", virtual_mode=True),
        },
        extra_roots={"/plugins": PLUGINS_DIR, "/skills": skills_dir},
    )


def test_skills_middleware_discovers_all_five_domain_skills_without_errors(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    backend = _make_backend(ws)

    discovered, error = _list_skills_with_errors(backend, "/skills/")
    assert error is None
    names = {item["name"] for item in discovered}
    assert names == EXPECTED_SKILLS
    for item in discovered:
        assert item["path"] == f"/skills/{item['name']}/SKILL.md"
        assert item["description"]

    for sop_name in SOP_SKILLS:
        lines = (SKILLS_DIR / sop_name / "SKILL.md").read_text(encoding="utf-8").splitlines()
        assert 40 <= len(lines) <= 80, f"{sop_name}/SKILL.md has {len(lines)} lines (expected 40-80)"


def test_skills_mount_ls_read_and_write_deny_permissions(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    backend = _make_backend(ws)

    root_entries = [entry["path"] for entry in backend.ls("/").entries or []]
    assert "/skills/" in root_entries

    skill_entries = [entry["path"] for entry in backend.ls("/skills").entries or []]
    for skill_name in EXPECTED_SKILLS:
        assert f"/skills/{skill_name}/" in skill_entries

    read_res = backend.read("/skills/ms-parsers/SKILL.md")
    assert read_res.error is None
    assert read_res.file_data is not None and "mzml.py" in read_res.file_data["content"]

    rules = list(DEFAULT_FILESYSTEM_PERMISSIONS)
    for denied in ("/skills", "/skills/ms-parsers/SKILL.md", "/skills/new-skill/SKILL.md"):
        assert _permission_error(rules, "write", backend, denied) is not None, f"Expected write deny for {denied}"

    assert _permission_error(rules, "read", backend, "/skills/ms-parsers/SKILL.md") is None
    assert _permission_error(rules, "write", backend, "/data/notes.txt") is None


def test_skills_execute_rewrites_virtual_paths_and_runs_parser(tmp_path: Path) -> None:
    ws = tmp_path / "ws with space"
    (ws / "data").mkdir(parents=True)
    sample = ws / "data" / "tiny.mzML"
    sample.write_text(
        '<?xml version="1.0" encoding="utf-8"?>'
        '<mzML xmlns="http://psi.hupo.org/ms/mzml"><run id="r1"><spectrumList count="1">'
        '<spectrum index="0" id="scan=1">'
        '<cvParam accession="MS:1000511" name="ms level" value="1"/>'
        '</spectrum></spectrumList></run></mzML>',
        encoding="utf-8",
    )
    backend = _make_backend(ws)

    cmd = "python3 /skills/ms-parsers/scripts/mzml.py /data/tiny.mzML --json"
    rewritten = rewrite_virtual_shell_paths(cmd, ws, extra_roots={"/skills": SKILLS_DIR})
    assert SKILLS_DIR.resolve().as_posix() in rewritten
    assert ws.resolve().as_posix() in rewritten

    sync_res = backend.execute(cmd)
    assert sync_res.exit_code == 0, sync_res.output
    payload = json.loads(sync_res.output)
    assert payload["ok"] is True and payload["ms1_count"] == 1

    async_res = asyncio.run(backend.aexecute(cmd))
    assert async_res.exit_code == 0, async_res.output
    assert json.loads(async_res.output)["ms1_count"] == 1


def test_skills_read_only_shell_and_interrupt_policy(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    extra_roots = {"/plugins": PLUGINS_DIR, "/skills": SKILLS_DIR}

    assert is_read_only_shell("ls /skills", workspace=ws, extra_roots=extra_roots) is True
    assert is_read_only_shell("cat /skills/ms-parsers/SKILL.md", workspace=ws, extra_roots=extra_roots) is True
    assert is_read_only_shell("cat /skills/../README.md", workspace=ws, extra_roots=extra_roots) is False

    interrupt_cfg = build_interrupt_on(workspace=ws, extra_roots=extra_roots)
    when_execute = interrupt_cfg["execute"]["when"]
    assert callable(when_execute)

    def _req(command: str) -> Any:
        return SimpleNamespace(
            tool_call={"name": "execute", "args": {"command": command}},
            runtime=SimpleNamespace(config={"configurable": {"approval_mode": "auto"}}),
        )

    assert when_execute(_req("ls /skills")) is False
    assert when_execute(_req("cat /skills/ms-parsers/SKILL.md")) is False
    assert when_execute(_req("cat /skills/../README.md")) is True


def test_agent_factory_enforces_write_edit_deny_on_skills_and_handles_missing_dir(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    custom_skills = tmp_path / "skills"
    skill_md = custom_skills / "demo-skill" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    original = "---\nname: demo-skill\ndescription: Demo skill.\n---\n# Demo\n"
    skill_md.write_text(original, encoding="utf-8")

    factory = AgentFactory(root=ROOT, skills_dir=custom_skills)
    graph = factory.build_agent(ws, model=_TopologyPlaceholderModel())
    tools_node = graph.nodes["tools"]
    tools_by_name = getattr(tools_node.bound, "tools_by_name", {})
    assert "write_file" in tools_by_name and "edit_file" in tools_by_name

    # PermissionMiddleware intercepts write_file/edit_file at tool execution or via backend permission check;
    # invoke the compiled middleware-wrapped tool call directly through the tool node when available.
    runtime = SimpleNamespace(state={}, config={}, context=None, store=None, tool_call_id="tc-1")
    write_tool = tools_by_name["write_file"]
    edit_tool = tools_by_name["edit_file"]

    write_out = write_tool.func(file_path="/skills/demo-skill/new.md", content="blocked", runtime=runtime)
    edit_out = edit_tool.func(
        file_path="/skills/demo-skill/SKILL.md",
        old_string="# Demo",
        new_string="# Tampered",
        runtime=runtime,
    )
    assert "permission" in str(write_out).lower() or "denied" in str(write_out).lower()
    assert "permission" in str(edit_out).lower() or "denied" in str(edit_out).lower()
    assert not (custom_skills / "demo-skill" / "new.md").exists()
    assert skill_md.read_text(encoding="utf-8") == original

    # Missing skills_dir degrades cleanly without crashing assembly or adding /skills/.
    missing_dir = tmp_path / "nonexistent_skills"
    registry = load_registry(PLUGINS_DIR)
    assert "/skills/" not in _skill_virtual_sources(registry, PLUGINS_DIR, missing_dir)
    assert "/skills/" in _skill_virtual_sources(registry, PLUGINS_DIR, custom_skills)
    factory_missing = AgentFactory(root=ROOT, skills_dir=missing_dir)
    assert factory_missing.build_agent(ws, model=_TopologyPlaceholderModel()) is not None
