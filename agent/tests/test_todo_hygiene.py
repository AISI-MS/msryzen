"""Tests for TodoHygieneMiddleware live todo re-injection and plan hygiene."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from langchain_core.messages import AIMessage, SystemMessage

from msryzen.deepagents_ext.todo_hygiene import TodoHygieneMiddleware


class _FakeRequest:
    """Minimal ModelRequest double capturing override calls."""

    def __init__(self, state: dict[str, Any], system_message: SystemMessage | None) -> None:
        self.state = state
        self.system_message = system_message

    def override(self, *, system_message: SystemMessage) -> _FakeRequest:
        return _FakeRequest(self.state, system_message)


def _extract_system_text(message: SystemMessage | None) -> str:
    assert message is not None
    parts: list[str] = []
    for block in message.content_blocks:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
        elif isinstance(block, str):
            parts.append(block)
    return "\n".join(parts)


def test_wrap_model_call_reinjects_live_todos_and_plan_hygiene() -> None:
    mw = TodoHygieneMiddleware()
    captured: list[_FakeRequest] = []
    req = _FakeRequest(
        state={
            "todos": [
                {"content": "Inspect mzML files", "status": "completed"},
                {"content": "Run TopFD + TopPIC baseline", "status": "in_progress"},
            ]
        },
        system_message=SystemMessage(content="Base system prompt"),
    )

    def handler(modified: Any) -> AIMessage:
        captured.append(modified)
        return AIMessage(content="ok")

    mw.wrap_model_call(req, handler)  # type: ignore[arg-type]  # test double
    assert len(captured) == 1
    text = _extract_system_text(captured[0].system_message)
    assert "Plan Hygiene" in text
    assert "<current_todos>" in text
    assert "1. [completed] Inspect mzML files" in text
    assert "2. [in_progress] Run TopFD + TopPIC baseline" in text


def test_awrap_model_call_omits_current_todos_when_empty() -> None:
    mw = TodoHygieneMiddleware()
    captured: list[_FakeRequest] = []
    req = _FakeRequest(state={"todos": []}, system_message=None)

    async def handler(modified: Any) -> AIMessage:
        captured.append(modified)
        return AIMessage(content="ok")

    asyncio.run(mw.awrap_model_call(req, handler))  # type: ignore[arg-type]  # test double
    assert len(captured) == 1
    text = _extract_system_text(captured[0].system_message)
    assert "Plan Hygiene" in text
    assert "<current_todos>" not in text


def test_parallel_write_todos_guard_inherited_from_official_middleware() -> None:
    mw = TodoHygieneMiddleware()
    ai_msg = AIMessage(
        content="",
        tool_calls=[
            {"name": "write_todos", "args": {"todos": []}, "id": "call_1"},
            {"name": "write_todos", "args": {"todos": []}, "id": "call_2"},
        ],
    )
    result = mw.after_model({"messages": [ai_msg]}, SimpleNamespace())  # type: ignore[arg-type]  # test double
    assert result is not None
    assert len(result["messages"]) == 2
    assert all(msg.status == "error" for msg in result["messages"])
