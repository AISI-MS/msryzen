"""Tests for preference-only /memories/AGENTS.md scoping, HITL gating, and settings routes."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from deepagents.backends.utils import create_file_data
from starlette.applications import Starlette
from starlette.testclient import TestClient

from msryzen.deepagents_ext.approval import build_interrupt_on, should_interrupt_memory_write
from msryzen.deepagents_ext.memory_policy import (
    MAX_PREFERENCES_MEMORY_BYTES,
    PREFERENCES_MEMORY_SYSTEM_PROMPT,
    build_memory_middleware,
    is_memory_write_path,
)
from msryzen.server.routes import build_routes


def _make_request(name: str, args: dict[str, Any], mode: str = "auto") -> Any:
    return SimpleNamespace(
        tool_call={"name": name, "args": args, "id": "call_mem"},
        runtime=SimpleNamespace(config={"configurable": {"approval_mode": mode}}),
    )


@pytest.mark.parametrize(
    ("raw_path", "expected"),
    [
        ("/memories/AGENTS.md", True),
        ("memories/AGENTS.md", True),
        ("/memories", True),
        ("\\memories\\AGENTS.md", True),
        ("/memories/nested/prefs.md", True),
        ("/data/memories.txt", False),
        ("/workspace/AGENTS.md", False),
        ("", False),
        (None, False),
    ],
)
def test_is_memory_write_path_matches_only_memories_mount(raw_path: object, expected: bool) -> None:
    assert is_memory_write_path(raw_path) is expected


@pytest.mark.parametrize(
    ("tool_name", "file_path", "mode", "expect_interrupt"),
    [
        ("edit_file", "/memories/AGENTS.md", "auto", True),
        ("write_file", "/memories/AGENTS.md", "ask", True),
        ("edit_file", "/memories/AGENTS.md", "yolo", False),
        ("edit_file", "/scripts/diag.py", "auto", False),
        ("write_file", "/reports/summary.md", "ask", False),
    ],
)
def test_should_interrupt_memory_write_gates_only_memories_in_non_yolo(
    tool_name: str,
    file_path: str,
    mode: str,
    expect_interrupt: bool,
) -> None:
    req = _make_request(tool_name, {"file_path": file_path}, mode=mode)
    assert should_interrupt_memory_write(req) is expect_interrupt
    rules = build_interrupt_on()
    assert tool_name in rules
    assert rules[tool_name]["when"](req) is expect_interrupt  # type: ignore[index]: InterruptOnConfig typed dict


def test_preferences_memory_middleware_overrides_default_prompt() -> None:
    mw = build_memory_middleware(SimpleNamespace(), ["/memories/AGENTS.md"])  # type: ignore[arg-type]: lightweight backend stub
    assert mw.name == "MemoryMiddleware"
    assert "{agent_memory}" in (mw.system_prompt or "")
    assert mw.system_prompt == PREFERENCES_MEMORY_SYSTEM_PROMPT
    assert "study_conclude" in PREFERENCES_MEMORY_SYSTEM_PROMPT
    assert "propose_user_skill" in PREFERENCES_MEMORY_SYSTEM_PROMPT


class _FakeStore:
    def __init__(self) -> None:
        self.items: dict[tuple[tuple[str, ...], str], dict[str, Any]] = {}

    async def get_item(self, namespace: list[str], key: str) -> dict[str, Any] | None:
        val = self.items.get((tuple(namespace), key))
        return {"value": val} if val is not None else None

    async def put_item(self, namespace: list[str], key: str, value: dict[str, Any]) -> None:
        self.items[(tuple(namespace), key)] = value


def test_preferences_memory_routes_roundtrip_and_size_limit(tmp_path: Path) -> None:
    store = _FakeStore()
    store.items[(("memories",), "/AGENTS.md")] = create_file_data("- threads=4\n")
    fake_client = SimpleNamespace(store=store)
    routes, _ = build_routes(lambda: fake_client, root=tmp_path)  # type: ignore[arg-type]: fake client factory stub
    client = TestClient(Starlette(routes=routes))

    res_get = client.get("/memory/preferences")
    assert res_get.status_code == 200
    assert res_get.json()["exists"] is True
    assert "threads=4" in res_get.json()["content"]

    res_put = client.put("/memory/preferences", json={"content": "- threads=4\n- 中文简洁列表\n"})
    assert res_put.status_code == 200
    assert "中文简洁列表" in client.get("/memory/preferences").json()["content"]

    oversized = "x" * (MAX_PREFERENCES_MEMORY_BYTES + 1)
    res_big = client.put("/memory/preferences", json={"content": oversized})
    assert res_big.status_code == 400
    assert res_big.json()["error_code"] == "MEMORY_TOO_LARGE"
