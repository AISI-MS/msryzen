"""L3 BackgroundAwareRubricMiddleware deferring grading while detached background jobs run."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from deepagents import RubricMiddleware
from deepagents.middleware.rubric import RubricState
from langchain.agents.middleware.types import ContextT, hook_config
from langchain_core.messages import get_notification_metadata
from langgraph.runtime import Runtime

from .middleware import NOTIFICATION_SOURCE, active_background_job_ids

logger = logging.getLogger(__name__)

_TERMINAL_RUBRIC_STATUSES: frozenset[str] = frozenset({
    "satisfied",
    "max_iterations_reached",
    "failed",
    "grader_error",
})


def _has_stale_rubric_bookkeeping(state: RubricState) -> bool:
    return bool(
        state.get("_rubric_status") is not None
        or state.get("_rubric_iterations")
        or state.get("_active_rubric") is not None
        or state.get("_current_grading_run_id") is not None
        or state.get("_rubric_criteria")
    )


def _cleared_rubric_update(*, clear_rubric: bool = False) -> dict[str, Any]:
    update: dict[str, Any] = {
        "_rubric_status": None,
        "_rubric_iterations": 0,
        "_active_rubric": None,
        "_current_grading_run_id": None,
        "_rubric_criteria": [],
    }
    if clear_rubric:
        update["rubric"] = ""
    return update


def _is_background_wake_turn(state: RubricState) -> bool:
    messages = state.get("messages") or []
    if not messages:
        return False
    latest = messages[-1]
    if isinstance(latest, Mapping):
        extra = latest.get("additional_kwargs")
        return isinstance(extra, Mapping) and extra.get("lc_source") == NOTIFICATION_SOURCE
    meta = get_notification_metadata(latest)
    if meta and meta.get("source") == NOTIFICATION_SOURCE:
        return True
    extra = getattr(latest, "additional_kwargs", None)
    return isinstance(extra, Mapping) and extra.get("lc_source") == NOTIFICATION_SOURCE


_LIMIT_EXCEEDED_PREFIX = "Model call limits exceeded:"


def _latest_message_text(state: RubricState) -> str:
    messages = state.get("messages") or []
    if not messages:
        return ""
    latest = messages[-1]
    content = latest.get("content", "") if isinstance(latest, Mapping) else getattr(latest, "content", "")
    return content if isinstance(content, str) else ""


def _is_run_limit_exhausted(state: RubricState, run_limit: int | None) -> bool:
    if run_limit is not None and run_limit > 0:
        raw_count = state.get("run_model_call_count", 0)
        if isinstance(raw_count, int) and not isinstance(raw_count, bool) and raw_count >= run_limit:
            return True
    return _latest_message_text(state).strip().startswith(_LIMIT_EXCEEDED_PREFIX)


class BackgroundAwareRubricMiddleware(RubricMiddleware):
    """Wrap official deepagents.RubricMiddleware to defer grading during active background runs."""

    def __init__(self, *args: Any, run_limit: int | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._run_limit = run_limit

    def _normalize_rubric_entry(self, state: RubricState) -> dict[str, Any] | None:
        rubric = state.get("rubric")
        if not rubric:
            return _cleared_rubric_update() if _has_stale_rubric_bookkeeping(state) else None
        same_as_terminal = state.get("_active_rubric") == rubric
        if same_as_terminal and state.get("_rubric_status") in _TERMINAL_RUBRIC_STATUSES and _is_background_wake_turn(state):
            logger.debug("Clearing terminal rubric before background wake to avoid re-grading.")
            return _cleared_rubric_update(clear_rubric=True)
        return None

    def before_agent(
        self,
        state: RubricState,
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        """Clear stale rubric bookkeeping and prevent background wakes from restarting terminal goals."""
        normalized = self._normalize_rubric_entry(state)
        if normalized is not None:
            return normalized
        return super().before_agent(state, runtime)

    async def abefore_agent(
        self,
        state: RubricState,
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        """Async variant normalizing stale or terminal rubric state before agent execution."""
        normalized = self._normalize_rubric_entry(state)
        if normalized is not None:
            return normalized
        return await super().abefore_agent(state, runtime)

    @hook_config(can_jump_to=["model"])
    def after_agent(
        self,
        state: RubricState,
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        """Defer rubric grading while background jobs run or after the run model-call limit is exhausted."""
        active_ids = active_background_job_ids(state)
        if active_ids:
            logger.debug("Deferring rubric grading while background jobs are active: %s", active_ids)
            return None
        if _is_run_limit_exhausted(state, self._run_limit):
            logger.debug("Skipping rubric grading because run model-call limit is already exhausted.")
            return None
        return super().after_agent(state, runtime)

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(
        self,
        state: RubricState,
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        """Async variant deferring rubric grading while background jobs run or after run-limit exhaustion."""
        active_ids = active_background_job_ids(state)
        if active_ids:
            logger.debug("Deferring rubric grading while background jobs are active: %s", active_ids)
            return None
        if _is_run_limit_exhausted(state, self._run_limit):
            logger.debug("Skipping rubric grading because run model-call limit is already exhausted.")
            return None
        return await super().aafter_agent(state, runtime)
