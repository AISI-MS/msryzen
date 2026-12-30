"""Unit tests for L0 typed contracts and L0 import isolation."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest
from pydantic import ValidationError

from msryzen.models import (
    BatchRecord,
    BatchRunItem,
    FilePreviewResponse,
    FolderEntry,
    FolderListing,
    LineageEdge,
    LineageGraph,
    LineageNode,
    NotifyTarget,
    OutputEntry,
    RunRecord,
    ToolError,
    WorkerBatchSpec,
    WorkerItemSpec,
    WorkspaceRegistration,
)

MSRYZEN_DIR = Path(__file__).resolve().parents[1] / "msryzen"

BANNED_L0_PREFIXES = (
    "msryzen.protocol",
    "msryzen.runtime",
    "msryzen.deepagents_ext",
    "msryzen.server",
    "protocol",
    "runtime",
    "deepagents_ext",
    "server",
    "langchain",
    "langgraph",
    "deepagents",
    "starlette",
)

BANNED_OS_MODULES = frozenset({
    "ctypes",
    "fcntl",
    "msvcrt",
    "winreg",
    "resource",
    "pty",
    "termios",
    "pwd",
    "grp",
})


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


@pytest.mark.parametrize("filename", ["models.py", "utils.py"])
def test_l0_modules_have_no_forbidden_imports_or_os_patterns(filename: str) -> None:
    src_path = MSRYZEN_DIR / filename
    text = src_path.read_text(encoding="utf-8")
    assert "taskkill" not in text.lower()
    assert "/proc/" not in text

    for mod in _imported_modules(src_path):
        root_mod = mod.split(".")[0]
        assert root_mod not in BANNED_OS_MODULES, f"Banned OS import {mod} in {filename}"
        assert not any(mod == p or mod.startswith(f"{p}.") for p in BANNED_L0_PREFIXES), (
            f"Forbidden L0 dependency {mod} in {filename}"
        )


def test_tool_error_to_dict_and_immutability() -> None:
    err = ToolError("INVALID_INPUT", "Missing file.")
    assert err.to_dict() == {"error_code": "INVALID_INPUT", "message": "Missing file."}

    with_hint = ToolError(error_code="TIMEOUT", message="Timed out.", next_step="Increase timeout.")
    assert with_hint.to_dict() == {
        "error_code": "TIMEOUT",
        "message": "Timed out.",
        "next_step": "Increase timeout.",
    }

    with pytest.raises(AttributeError):
        err.error_code = "OTHER"  # type: ignore[misc]: verify frozen dataclass immutability


def test_output_entry_accepts_kind_and_legacy_type_alias() -> None:
    modern = OutputEntry(path="/runs/r1/out.tsv", kind="tsv", bytes=128, role="primary")
    assert modern.kind == "tsv"
    assert modern.bytes == 128

    legacy = OutputEntry.model_validate({"path": "/runs/r1/run.stdout", "type": "stdout"})
    assert legacy.kind == "stdout"


def test_run_record_round_trip_and_extra_fields() -> None:
    legacy_payload = {
        "protocol": 1,
        "kind": "tool_run",
        "tool": "align",
        "thread_id": "t-1",
        "run_id": "20261217-120000-align",
        "mode": "background",
        "status": "completed",
        "outputs": [{"path": "/runs/r1/out.tsv", "type": "tsv"}],
        "command": ["prog", "--threads", "4"],
        "message": "Finished cleanly.",
        "pgid": 4321,
    }
    rec = RunRecord.model_validate(legacy_payload)
    assert rec.outputs[0].kind == "tsv"
    dumped = rec.to_json_dict()
    assert dumped["message"] == "Finished cleanly."
    assert dumped["pgid"] == 4321

    restored = RunRecord.model_validate(dumped)
    assert restored.run_id == rec.run_id
    assert restored.status == "completed"


def test_run_record_rejects_unknown_status() -> None:
    with pytest.raises(ValidationError):
        RunRecord(tool="align", run_id="r1", status="unknown")  # type: ignore[arg-type]: test invalid literal rejection


def test_batch_record_and_items_round_trip() -> None:
    batch = BatchRecord.model_validate({
        "tool": "deconv",
        "batch_id": "b1",
        "status": "partial_error",
        "total": 2,
        "completed": 1,
        "failed": 1,
        "max_concurrency": 2,
        "runs": [
            {"run_id": "r1", "status": "success", "duration_s": 1.5, "outputs": []},
            {"run_id": "r2", "status": "error", "error_code": "TIMEOUT"},
        ],
        "batch_dir": "/runs/b1",
    })
    assert batch.succeeded == 1
    assert isinstance(batch.runs[0], BatchRunItem)
    dumped = batch.to_json_dict()
    assert dumped["batch_dir"] == "/runs/b1"
    assert dumped["runs"][1]["error_code"] == "TIMEOUT"


def test_worker_specs_and_notify_target() -> None:
    notify = NotifyTarget.model_validate({
        "api_url": "http://127.0.0.1:18980",
        "thread_id": "th-1",
    })
    assert notify.url == "http://127.0.0.1:18980"
    assert notify.assistant_id == "deepagent"

    item = WorkerItemSpec.model_validate({
        "run_id": "r1",
        "run_dir": "/ws/runs/r1",
        "workspace": "/ws",
        "argv": ["echo", "ok"],
        "cwd": "/ws/runs/r1",
        "env": {"PATH": "/usr/bin"},
        "tool": "echo",
        "outputs": [{"pattern": "*.txt", "type": "text", "required": True}],
        "timeout_s": 60,
        "notify": notify.to_json_dict(),
    })
    assert item.workspace_root == "/ws"
    assert len(item.declared_outputs) == 1

    batch = WorkerBatchSpec(
        batch_id="b1",
        batch_dir="/ws/runs/b1",
        workspace_root="/ws",
        tool="echo",
        max_concurrency=2,
        threads_per_item=2,
        items=[item],
        notify=notify,
    )
    dumped = batch.to_json_dict()
    assert dumped["items"][0]["run_id"] == "r1"


def test_workspace_lineage_folder_and_preview_models() -> None:
    ws = WorkspaceRegistration(id="w1", name="proj", path="/data/proj", created_at="2026-12-17T00:00:00+00:00")
    assert ws.to_json_dict()["id"] == "w1"

    graph = LineageGraph(
        nodes=[LineageNode(run_id="r1", tool="step1", status="completed")],
        edges=[LineageEdge(source="r0", target="r1", input="raw")],
    )
    assert graph.to_json_dict()["edges"][0]["source"] == "r0"

    listing = FolderListing(
        path="",
        parent=None,
        folders=[FolderEntry(name="C:\\", path="C:\\")],
        is_virtual_root=True,
    )
    listing_dict = listing.to_json_dict()
    assert "parent" in listing_dict
    assert listing_dict["parent"] is None
    assert listing_dict["is_virtual_root"] is True

    preview = FilePreviewResponse(
        path="/runs/r1/out.txt",
        content="hello",
        truncated=False,
        total_bytes=5,
        returned_bytes=5,
        is_binary=False,
    )
    assert preview.to_json_dict()["returned_bytes"] == 5
