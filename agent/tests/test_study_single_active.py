"""Tests enforcing single active optimization study per conversation thread."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from msryzen.deepagents_ext.study_tools import make_study_tools
from msryzen.runtime.search import StudyError, cancel_study, init_study, list_studies
from msryzen.utils import read_json, write_json_atomic


def _sample_init_request(thread_id: str | None = "thread-1") -> dict[str, Any]:
    req: dict[str, Any] = {
        "goal": "Maximize target identifications",
        "tools": ["mock_tool"],
        "outcome_kind": "scalar",
        "objective_spec": [
            {
                "key": "hits",
                "label": "Hits",
                "kind": "scalar",
                "source": "output_count",
                "direction": "max",
            }
        ],
        "budget_trials": 4,
    }
    if thread_id is not None:
        req["thread_id"] = thread_id
    return req


def test_init_study_rejects_second_active_study_in_same_thread(tmp_path: Path) -> None:
    ws, root = tmp_path / "ws", tmp_path / "root"
    ws.mkdir()
    root.mkdir()

    first = init_study(ws, root, _sample_init_request("th-alpha"))
    first_id = first["study"]["study_id"]

    with pytest.raises(StudyError) as exc_info:
        init_study(ws, root, _sample_init_request("th-alpha"))

    assert exc_info.value.code == "ACTIVE_STUDY_EXISTS"
    assert first_id in exc_info.value.message
    assert len(list_studies(ws, thread_id="th-alpha")) == 1


def test_init_study_allows_new_study_after_previous_cancelled(tmp_path: Path) -> None:
    ws, root = tmp_path / "ws", tmp_path / "root"
    ws.mkdir()
    root.mkdir()

    first_id = init_study(ws, root, _sample_init_request("th-beta"))["study"]["study_id"]
    cancelled = cancel_study(ws, first_id)
    assert cancelled is not None and cancelled["phase"] == "cancelled"

    second = init_study(ws, root, _sample_init_request("th-beta"))
    assert second["study"]["study_id"] != first_id
    assert len(list_studies(ws, thread_id="th-beta")) == 2


def test_init_study_allows_new_study_after_previous_done(tmp_path: Path) -> None:
    ws, root = tmp_path / "ws", tmp_path / "root"
    ws.mkdir()
    root.mkdir()

    first_id = init_study(ws, root, _sample_init_request("th-gamma"))["study"]["study_id"]
    study_path = ws / "studies" / first_id / "study.json"
    doc = read_json(study_path)
    assert isinstance(doc, dict)
    doc["phase"] = "done"
    write_json_atomic(study_path, doc)

    second = init_study(ws, root, _sample_init_request("th-gamma"))
    assert second["study"]["study_id"] != first_id
    assert len(list_studies(ws, thread_id="th-gamma")) == 2


def test_init_study_allows_concurrent_active_studies_across_different_threads(tmp_path: Path) -> None:
    ws, root = tmp_path / "ws", tmp_path / "root"
    ws.mkdir()
    root.mkdir()

    first = init_study(ws, root, _sample_init_request("th-1"))
    second = init_study(ws, root, _sample_init_request("th-2"))
    assert first["study"]["study_id"] != second["study"]["study_id"]
    assert len(list_studies(ws)) == 2


def test_init_study_without_thread_id_remains_unblocked(tmp_path: Path) -> None:
    ws, root = tmp_path / "ws", tmp_path / "root"
    ws.mkdir()
    root.mkdir()

    first = init_study(ws, root, _sample_init_request(None))
    second = init_study(ws, root, _sample_init_request(None))
    assert first["study"]["study_id"] != second["study"]["study_id"]


def test_study_init_tool_returns_active_study_exists_error_envelope(tmp_path: Path) -> None:
    ws, root = tmp_path / "ws", tmp_path / "root"
    ws.mkdir()
    root.mkdir()

    tools = {t.name: t for t in make_study_tools(ws, root)}
    init_tool = tools["study_init"]
    payload = _sample_init_request(None)
    config = {"configurable": {"thread_id": "th-tool"}}

    first_msg = asyncio.run(
        init_tool.coroutine(tool_call_id="call_1", config=config, **payload)  # type: ignore[misc]  # StructuredTool coroutine
    )
    first_data = json.loads(str(first_msg.content))
    assert first_data["ok"] is True

    second_msg = asyncio.run(
        init_tool.coroutine(tool_call_id="call_2", config=config, **payload)  # type: ignore[misc]  # StructuredTool coroutine
    )
    second_data = json.loads(str(second_msg.content))
    assert second_data["ok"] is False
    assert second_data["error_code"] == "ACTIVE_STUDY_EXISTS"
    assert first_data["study"]["study_id"] in second_data["message"]
