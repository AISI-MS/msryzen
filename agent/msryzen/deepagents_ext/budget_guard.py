"""L3 RunBudgetNoticeMiddleware: transient wrap-up guidance before hard ModelCallLimitMiddleware."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from deepagents.middleware._utils import append_to_system_message
from langchain.agents.middleware.types import (
    AgentMiddleware,
    AgentState,
    ContextT,
    ModelRequest,
    ModelResponse,
    ResponseT,
)

_MIN_RUN_LIMIT_FOR_NOTICE = 10


def _read_run_call_count(state: Any) -> int:
    if not isinstance(state, dict):
        return 0
    raw = state.get("run_model_call_count", 0)
    return int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else 0


class RunBudgetNoticeMiddleware(AgentMiddleware[AgentState[ResponseT], ContextT, ResponseT]):
    """Inject staged transient wrap-up guidance near run_limit without stripping bound tools.

    Reads the official `run_model_call_count` counter populated by LangChain's
    `ModelCallLimitMiddleware` and modifies only the outbound `system_message`,
    leaving persisted thread checkpoints and provider tool schemas intact.
    """

    def __init__(
        self,
        *,
        run_limit: int,
        warn_remaining: int = 15,
        urgent_remaining: int = 2,
    ) -> None:
        super().__init__()
        if run_limit <= 0:
            raise ValueError(f"run_limit must be positive, got {run_limit}")
        self._run_limit = run_limit
        self._warn_remaining = max(1, warn_remaining)
        self._urgent_remaining = max(1, min(urgent_remaining, self._warn_remaining))

    def _effective_warn_remaining(self) -> int:
        if self._run_limit < _MIN_RUN_LIMIT_FOR_NOTICE:
            return 0
        return min(self._warn_remaining, max(1, self._run_limit // 5))

    def _apply_budget_guidance(self, request: ModelRequest[ContextT]) -> ModelRequest[ContextT]:
        warn_window = self._effective_warn_remaining()
        if warn_window <= 0:
            return request
        used = _read_run_call_count(request.state)
        remaining = self._run_limit - used
        if remaining <= 0 or remaining > warn_window:
            return request
        # Never strip request.tools when tool history exists: some OpenAI-compatible backends
        # (e.g. DeepSeek) emit raw markup if tools are dropped mid-conversation.
        if remaining <= self._urgent_remaining:
            notice = (
                f"Urgent run budget notice: only {remaining} model call(s) remaining ({used}/{self._run_limit} used). "
                "Do NOT start new exploratory tool calls; reply directly now with a concise, complete final summary "
                "citing all generated output file paths (e.g., HTML reports or tables) and noting any unfinished items."
            )
            return request.override(system_message=append_to_system_message(request.system_message, notice))
        notice = (
            f"Run budget notice: {remaining} model call(s) remaining in this run ({used}/{self._run_limit} used). "
            "Stop exploratory checks, finish writing any pending primary deliverables, and conclude with a concise "
            "final summary referencing your generated output file paths."
        )
        return request.override(system_message=append_to_system_message(request.system_message, notice))

    def wrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], ModelResponse[ResponseT]],
    ) -> ModelResponse[ResponseT]:
        """Inject wrap-up guidance on sync model calls."""
        return handler(self._apply_budget_guidance(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[ContextT],
        handler: Callable[[ModelRequest[ContextT]], Awaitable[ModelResponse[ResponseT]]],
    ) -> ModelResponse[ResponseT]:
        """Inject wrap-up guidance on async model calls."""
        return await handler(self._apply_budget_guidance(request))
