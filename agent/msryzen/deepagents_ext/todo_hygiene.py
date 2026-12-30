"""Todo list middleware with context re-injection and turn-end plan hygiene."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, cast

from langchain.agents.middleware.todo import (
    WRITE_TODOS_SYSTEM_PROMPT,
    WRITE_TODOS_TOOL_DESCRIPTION,
    PlanningState,
    Todo,
    TodoListMiddleware,
)
from langchain.agents.middleware.types import ContextT, ModelRequest, ModelResponse, ResponseT
from langchain_core.messages import AIMessage, SystemMessage
from typing_extensions import override

_PLAN_HYGIENE_ADDENDUM = (
    "\n\n## Plan Hygiene\n\n"
    "- Track only concrete execution steps; do not add a separate todo solely for "
    "writing your final response.\n"
    "- Before sending your final answer, reconcile every item created via `write_todos` "
    "(mark finished steps `completed` and remove obsolete ones, or pass an empty list `[]` "
    "once all steps are done) so no stale `in_progress` or `pending` items remain after the turn."
)

_MAX_INJECTED_TODOS = 30
_MAX_TODO_CONTENT_CHARS = 160


def _format_current_todos_block(raw_todos: Any) -> str:
    """Format persisted state todos for lightweight system-prompt re-injection."""
    if not isinstance(raw_todos, list) or not raw_todos:
        return ""
    lines: list[str] = []
    for idx, item in enumerate(raw_todos[:_MAX_INJECTED_TODOS], start=1):
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", "pending")).strip() or "pending"
        content = " ".join(str(item.get("content", "")).split())
        if not content:
            continue
        if len(content) > _MAX_TODO_CONTENT_CHARS:
            content = f"{content[: _MAX_TODO_CONTENT_CHARS - 1]}…"
        lines.append(f"{idx}. [{status}] {content}")
    if not lines:
        return ""
    if len(raw_todos) > _MAX_INJECTED_TODOS:
        lines.append(f"... ({len(raw_todos) - _MAX_INJECTED_TODOS} more)")
    return "\n\n<current_todos>\n" + "\n".join(lines) + "\n</current_todos>"


def _inject_todos_into_request(
    request: ModelRequest[ContextT],
    system_prompt: str,
) -> ModelRequest[ContextT]:
    """Append the todo instructions plus live state todos so summarization never drops them."""
    state_todos = request.state.get("todos") if isinstance(request.state, dict) else None
    current_block = _format_current_todos_block(state_todos)
    combined_prompt = f"{system_prompt}{current_block}"
    if request.system_message is not None:
        new_system_content = [
            *request.system_message.content_blocks,
            {"type": "text", "text": f"\n\n{combined_prompt}"},
        ]
    else:
        new_system_content = [{"type": "text", "text": combined_prompt}]
    return request.override(
        system_message=SystemMessage(
            content=cast("list[str | dict[str, str]]", new_system_content)
        )
    )


class TodoHygieneMiddleware(TodoListMiddleware[ContextT, ResponseT]):
    """Extends official TodoListMiddleware with live todo re-injection and closure hygiene."""

    def __init__(
        self,
        *,
        system_prompt: str = f"{WRITE_TODOS_SYSTEM_PROMPT}{_PLAN_HYGIENE_ADDENDUM}",
        tool_description: str = WRITE_TODOS_TOOL_DESCRIPTION,
    ) -> None:
        super().__init__(system_prompt=system_prompt, tool_description=tool_description)

    @override
    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT] | AIMessage:
        return handler(_inject_todos_into_request(request, self.system_prompt))

    @override
    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT] | AIMessage:
        return await handler(_inject_todos_into_request(request, self.system_prompt))


__all__ = ["PlanningState", "Todo", "TodoHygieneMiddleware"]
