"""L3 single-entry LangChain tools for HDSA v2.2 search studies and contrast reflection."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from deepagents.middleware.permissions import FilesystemPermission
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..protocol import ProtocolError
from ..runtime import (
    apply_study_reflection_ops,
    conclude_study,
    init_study,
    record_trial,
    suggest_next_study_candidates,
)
from ..runtime.search.ledger import SuggestOptions
from ..utils import parse_json_container

logger = logging.getLogger(__name__)
_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)

# Single-source constants referenced by assembly.py and mcp_tools.py.
STUDY_TOOL_NAMES: frozenset[str] = frozenset({"study_init", "study_record", "study_suggest", "study_conclude"})
STUDY_FS_PERMISSIONS: tuple[FilesystemPermission, ...] = (
    FilesystemPermission(operations=["write"], paths=["/studies/*/study.json", "/runs/*/run.json"], mode="deny"),
)

_REFLECTION_SYSTEM_PROMPT = (
    "You are a concise scientific search reflector. Compare the baseline, winning, and failed trials "
    "from the completed study together with belief_cards, winning_card_checks, and existing_tool_rules, "
    "and propose 0 to 2 general reusable rule operations as strict JSON: "
    '{"ops": [{"op": "ADD|EDIT", "id": "<existing_rule_id_for_EDIT>", "artifact_type": "rule", '
    '"kind": "prior|pitfall|strategy", "scope_tools": ["<tool>"], '
    '"when": {"scale_bucket": "...", "outcome_kind": "..."}, '
    '"card_id": "<optional_confirmed_card_id>", "observable_status": "confirmed|not_tested", '
    '"cause": "<concise causal mechanism>", '
    '"param_priors": {"<param>": {"direction": "higher|lower|interior|categorical", "observed_range": [lo, hi]}}, '
    '"content": "1-2 sentences explaining the general mechanism and working regime, not a brittle single point", '
    '"evidence_run_ids": ["<failed_run_id_if_pitfall>"]}]}. '
    "Never propose rules for cards whose observable was refuted. Prefer EDIT over ADD when an existing rule covers "
    "the same mechanism so observed_range widens by union. Only output JSON. Never propose subagents, never mention "
    "secrets, never weaken locked invariants."
)


class ObjectiveSpecInput(BaseModel):
    """Strict deterministic metric extractor descriptor for study_init.objective_spec."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(description="Short unique metric identifier (e.g. 'hits', 'median_score', 'log_ok').")
    label: str = Field(description="Human-readable metric display label.")
    kind: Literal["scalar", "boolean", "discovery"] = Field(
        description="Metric value type: 'scalar' (numeric), 'boolean' (pass/fail), or 'discovery'."
    )
    source: Literal[
        "table_row_count",
        "table_agg",
        "json_path",
        "text_match",
        "output_count",
        "run_duration_s",
        "exit_ok",
    ] = Field(
        description=(
            "Deterministic extractor source: 'table_row_count', 'table_agg', 'json_path', "
            "'text_match', 'output_count', 'run_duration_s', or 'exit_ok'. "
            "'table_row_count' and 'table_agg' automatically skip leading comment/banner preambles."
        )
    )
    direction: Literal["max", "min"] | None = Field(
        default=None,
        description="Optimization direction for scalar metrics: strictly 'max' or 'min'.",
    )
    unit: str | None = Field(default=None, description="Optional display unit (e.g. 'rows', 's', '%').")
    file_glob: str | None = Field(
        default=None,
        description="Relative glob inside run_dir (e.g. '*.tsv', 'out/*.tsv', '*.json', '*.log').",
    )
    distinct_column: str | None = Field(
        default=None,
        description="Optional column name to count distinct non-empty values for source='table_row_count'.",
    )
    value_column: str | None = Field(
        default=None,
        description="Numeric column name to aggregate (required for source='table_agg').",
    )
    agg: Literal["mean", "median", "cv_pct", "sum", "min", "max"] | None = Field(
        default=None,
        description="Aggregation function for source='table_agg': 'mean', 'median', 'cv_pct', 'sum', 'min', or 'max'.",
    )
    filter_column: str | None = Field(default=None, description="Optional column name to filter table rows before counting/aggregating.")
    filter_op: Literal["<=", ">=", "<", ">", "==", "!=", "contains", "regex"] | None = Field(
        default=None,
        description="Optional row filter operator: '<=', '>=', '<', '>', '==', '!=', 'contains', or 'regex'.",
    )
    filter_value: str | float | int | None = Field(default=None, description="Optional comparison threshold or pattern for filter_column.")
    json_path: str | None = Field(default=None, description="Dot-separated JSON field path (required for source='json_path').")
    pattern: str | None = Field(default=None, description="Regex or substring pattern to search in matched files (required for source='text_match').")


class DiagnosticSpecInput(BaseModel):
    """Strict bounded reservoir quantile diagnostic descriptor for study_init.diagnostic_spec."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(description="Short diagnostic identifier.")
    file_glob: str = Field(description="Relative glob inside run_dir targeting delimited tables.")
    value_column: str = Field(description="Numeric column name to summarize with bounded reservoir sampling.")
    stats: list[Literal["p50", "p90", "p95", "p99", "abs_p95", "mean", "std", "min", "max", "count"]] | None = Field(
        default=None,
        description="Optional list of summary statistics (defaults to p50, p95, abs_p95, mean, std).",
    )
    filter_column: str | None = Field(default=None, description="Optional column name to filter rows before sampling.")
    filter_op: Literal["<=", ">=", "<", ">", "==", "!=", "contains", "regex"] | None = Field(default=None)
    filter_value: str | float | int | None = Field(default=None)


class StudyInitInput(BaseModel):
    """Strict input schema for study_init."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(description="Scientific objective of this study.")
    tools: list[str] = Field(description="Non-empty list of target tool IDs.")
    outcome_kind: Literal["scalar", "multi", "boolean", "discovery"] = Field(
        description="Outcome schema shape: 'scalar', 'multi', 'boolean', or 'discovery'."
    )
    objective_spec: list[ObjectiveSpecInput] = Field(
        default_factory=list,
        description="Deterministic metric extractors. Required for scalar/multi/boolean studies.",
    )
    diagnostic_spec: list[DiagnosticSpecInput] = Field(
        default_factory=list,
        max_length=3,
        description="Optional bounded reservoir quantile diagnostics (at most 3 items).",
    )
    invariants: dict[str, Any] | None = Field(
        default=None,
        description="Optional frozen constraints: locked_params, input_fingerprints, max_duration_s.",
    )
    frozen_search_space: dict[str, dict[str, Any]] | None = Field(
        default=None,
        description="Optional fail-closed parameter space lock: {param: {type: float|int|categorical, low, high, choices, log, step}}.",
    )
    train_inputs: list[str] = Field(default_factory=list, description="Optional training input paths.")
    holdout_inputs: list[str] = Field(default_factory=list, description="Optional holdout validation input paths.")
    budget_trials: int = Field(default=12, ge=1, le=100, description="Maximum planned trial budget (1..100).")
    min_search_trials: int = Field(
        default=0,
        ge=0,
        le=100,
        description="Optional minimum valid search trials required before study_conclude for scalar/multi studies (0..budget_trials).",
    )
    when_context: dict[str, Any] | None = Field(default=None, description="Optional context tags for recall matching.")
    tool_versions: dict[str, str] | None = Field(default=None, description="Optional current tool version mapping.")
    tool_call_id: Annotated[str, InjectedToolCallId]

    @field_validator(
        "tools",
        "objective_spec",
        "diagnostic_spec",
        "invariants",
        "frozen_search_space",
        "train_inputs",
        "holdout_inputs",
        "when_context",
        "tool_versions",
        mode="before",
    )
    @classmethod
    def _decode_json_container_fields(cls, value: Any) -> Any:
        return parse_json_container(value)


class StudyRecordInput(BaseModel):
    """Strict narrative-only input schema for study_record (outcomes/badge are strictly backend-computed)."""

    model_config = ConfigDict(extra="forbid")

    study_id: str = Field(description="Study identifier returned by study_init.")
    run_id: str = Field(description="Completed run_id or batch_id inside this workspace.")
    role: Literal["baseline", "search", "holdout_baseline", "holdout_best"] = Field(default="search")
    parent_trial_id: str | None = Field(default=None, description="Optional parent trial_id for branch tracking.")
    source_trial_id: str | None = Field(
        default=None,
        description="Optional training search trial_id bound to a holdout_best run for verified credit assignment.",
    )
    change_summary: str = Field(default="", description="Concise diff of parameters or workflow changes.")
    hypothesis: str = Field(default="", description="Scientific rationale for this trial.")
    cited_ids: list[str] = Field(default_factory=list, description="Recalled experience rule IDs used in this trial.")
    evidence_note: str | None = Field(default=None, description="Artifact-backed finding note (required for discovery).")
    tool_call_id: Annotated[str, InjectedToolCallId]

    @field_validator("cited_ids", mode="before")
    @classmethod
    def _decode_json_container_fields(cls, value: Any) -> Any:
        return parse_json_container(value)


class StudySuggestInput(BaseModel):
    """Strict input schema for Belief-Card ModelA_Cal + Soft BMA suggestion."""

    model_config = ConfigDict(extra="forbid")

    study_id: str = Field(description="Study identifier whose valid training trials are modeled.")
    search_space: dict[str, dict[str, Any]] | None = Field(
        default=None,
        description="Optional parameter specs {param: {type: float|int|categorical, low, high, choices, log, step}}; omit to reuse frozen_search_space.",
    )
    belief_cards: list[dict[str, Any]] | None = Field(
        default=None,
        description=(
            "Optional new or revised Belief Cards (max 8 active, 1-3 params/card). Each card: "
            "{id, region: {<param>: [lo, hi] | [val, ...]}, "
            "effects: {<objective_key>: {direction: 'up'|'down', magnitude: 'small'|'medium'|'large', confidence: 'low'|'medium'|'high'}}, "
            "source: 'measured'|'documentation'|'experience'|'general_knowledge', cause, evidence, "
            "optional observable: {key, op, target|min_rel_delta}}. "
            "IMPORTANT: 'effects' MUST be keyed by an objective_spec key from study_init (NEVER a parameter name)."
        ),
    )
    retire_card_ids: list[str] | None = Field(
        default=None,
        description="Optional active Belief Card IDs to retire before fitting.",
    )
    proposed_candidates: list[dict[str, Any]] | None = Field(
        default=None,
        description="Optional explicit candidate parameter dicts added to the unified candidate pool.",
    )
    seed: int = Field(default=42, description="Deterministic surrogate seed.")
    tool_call_id: Annotated[str, InjectedToolCallId]

    @field_validator("search_space", "belief_cards", "retire_card_ids", "proposed_candidates", mode="before")
    @classmethod
    def _decode_json_container_fields(cls, value: Any) -> Any:
        return parse_json_container(value)


class StudyConcludeInput(BaseModel):
    """Strict input schema for study_conclude."""

    model_config = ConfigDict(extra="forbid")

    study_id: str = Field(description="Study identifier to conclude.")
    key_file_glob: str | None = Field(default=None, description="Optional table glob override for paired McNemar holdout test.")
    key_columns: list[str] | None = Field(default=None, description="Optional explicit key column names for pairing.")
    tool_call_id: Annotated[str, InjectedToolCallId]

    @field_validator("key_columns", mode="before")
    @classmethod
    def _decode_json_container_fields(cls, value: Any) -> Any:
        return parse_json_container(value)


def _thread_id_from_config(config: RunnableConfig) -> str | None:
    configurable = config.get("configurable") if isinstance(config, Mapping) else None
    raw = configurable.get("thread_id") if isinstance(configurable, Mapping) else None
    return raw if isinstance(raw, str) and raw else None


def _tool_error(name: str, tool_call_id: str, code: str, message: str, next_step: str) -> ToolMessage:
    payload = {"ok": False, "error_code": code, "message": message, "next_step": next_step}
    return ToolMessage(json.dumps(payload, ensure_ascii=False), name=name, tool_call_id=tool_call_id, status="error")


def _tool_ok(name: str, tool_call_id: str, payload: Mapping[str, Any]) -> ToolMessage:
    return ToolMessage(
        json.dumps({"ok": True, **payload}, ensure_ascii=False),
        name=name,
        tool_call_id=tool_call_id,
        status="success",
    )


def _extract_reflection_ops(raw_text: str) -> list[dict[str, Any]]:
    match = _JSON_BLOCK_RE.search(raw_text)
    if match is None:
        return []
    try:
        parsed = json.loads(match.group(0))
    except ValueError:
        return []
    raw_ops = parsed.get("ops") if isinstance(parsed, Mapping) else None
    if not isinstance(raw_ops, list):
        return []
    return [dict(item) for item in raw_ops if isinstance(item, Mapping)]


async def _run_contrast_reflection(model: BaseChatModel, context: Mapping[str, Any]) -> list[dict[str, Any]]:
    prompt_body = json.dumps(context, ensure_ascii=False, default=str)[:6000]
    messages = [
        SystemMessage(content=_REFLECTION_SYSTEM_PROMPT),
        HumanMessage(content=f"Study contrast summary:\n{prompt_body}"),
    ]
    response = await model.ainvoke(messages)
    content = response.content if isinstance(response.content, str) else json.dumps(response.content, ensure_ascii=False)
    return _extract_reflection_ops(content)


def _compact_study_summary(study: Mapping[str, Any]) -> dict[str, Any]:
    """Strip full historical trials from ToolMessage replies to keep LLM context bounded."""
    trials = study.get("trials") or []
    budget = max(1, int(study.get("budget_trials") or 12))
    search_used = sum(1 for t in trials if t.get("role") == "search")
    active_cards = sum(
        1 for c in (study.get("belief_cards") or []) if isinstance(c, Mapping) and c.get("status", "active") == "active"
    )
    return {
        "study_id": study.get("study_id"),
        "phase": study.get("phase"),
        "budget_trials": budget,
        "trial_count": len(trials),
        "search_trials_used": search_used,
        "search_trials_remaining": max(0, budget - search_used),
        "active_card_count": active_cards,
        "declared_incumbent_trial_id": study.get("declared_incumbent_trial_id"),
        "archive_branch_heads": list(study.get("archive_branch_heads") or []),
        "conclusion": study.get("conclusion"),
    }


def _make_study_init_tool(workspace_root: Path, root: Path) -> BaseTool:
    async def _study_init(config: RunnableConfig, **kwargs: Any) -> ToolMessage:
        call_id = str(kwargs.get("tool_call_id") or "")
        try:
            parsed = StudyInitInput.model_validate(kwargs)
            req = parsed.model_dump(exclude={"tool_call_id"})
            req["thread_id"] = _thread_id_from_config(config)
            result = await asyncio.to_thread(init_study, workspace_root, root, req)
        except ProtocolError as exc:
            return _tool_error("study_init", call_id, exc.code, exc.message, exc.next_step)
        except ValidationError as exc:
            return _tool_error("study_init", call_id, "INVALID_STUDY_ARGS", str(exc), "Fix study_init arguments.")
        return _tool_ok("study_init", parsed.tool_call_id, result)

    return StructuredTool.from_function(
        name="study_init",
        description=(
            "Initialize a structured search study ledger with frozen invariants, optional frozen_search_space, "
            "outcome_kind (scalar|multi|boolean|discovery), objective_spec, optional diagnostic_spec and "
            "train/holdout split, and recall relevant past experiences."
        ),
        coroutine=_study_init,
        args_schema=StudyInitInput,
    )


def _make_study_record_tool(workspace_root: Path, root: Path) -> BaseTool:
    async def _study_record(**kwargs: Any) -> ToolMessage:
        call_id = str(kwargs.get("tool_call_id") or "")
        try:
            parsed = StudyRecordInput.model_validate(kwargs)
            req = parsed.model_dump(exclude={"tool_call_id", "study_id"})
            result = await asyncio.to_thread(record_trial, workspace_root, parsed.study_id, req, root=root)
        except ProtocolError as exc:
            return _tool_error("study_record", call_id, exc.code, exc.message, exc.next_step)
        except ValidationError as exc:
            return _tool_error(
                "study_record",
                call_id,
                "INVALID_TRIAL_ARGS",
                str(exc),
                "Provide only narrative fields and a completed run_id; outcomes are computed by the backend.",
            )
        compact = {k: v for k, v in result.items() if k != "study"}
        compact["study"] = _compact_study_summary(result["study"])
        return _tool_ok("study_record", parsed.tool_call_id, compact)

    return StructuredTool.from_function(
        name="study_record",
        description=(
            "Record a completed workspace run_id (or batch_id) as a trial in the study ledger. "
            "Enforces search budget fail-closed, verifies invariants, computes outcomes/diagnostics, grades frozen "
            "belief card observables (card_checks), tracks followed_suggestion, reports changed_axes_vs_x0 and "
            "changed_axes_vs_prev_incumbent, and returns declared_incumbent_trial_id."
        ),
        coroutine=_study_record,
        args_schema=StudyRecordInput,
    )


def _make_study_suggest_tool(workspace_root: Path) -> BaseTool:
    async def _study_suggest(**kwargs: Any) -> ToolMessage:
        call_id = str(kwargs.get("tool_call_id") or "")
        try:
            parsed = StudySuggestInput.model_validate(kwargs)
            opts = SuggestOptions(
                belief_cards=parsed.belief_cards,
                retire_card_ids=parsed.retire_card_ids,
                proposed_candidates=parsed.proposed_candidates,
            )
            result = await asyncio.to_thread(
                suggest_next_study_candidates,
                workspace_root,
                parsed.study_id,
                parsed.search_space,
                options=opts,
                seed=parsed.seed,
            )
        except ProtocolError as exc:
            return _tool_error("study_suggest", call_id, exc.code, exc.message, exc.next_step)
        except ValidationError as exc:
            return _tool_error("study_suggest", call_id, "INVALID_SUGGEST_ARGS", str(exc), "Fix study_suggest arguments.")
        return _tool_ok("study_suggest", parsed.tool_call_id, result)

    return StructuredTool.from_function(
        name="study_suggest",
        description=(
            "Freeze belief cards (with optional retire_card_ids and proposed_candidates), fit calibrated ModelA_Cal "
            "with Soft BMA, and return the round's idempotent authoritative selected_params, top3_audit, gate_weight, "
            "card_posteriors, and advisory stop_recommended signal."
        ),
        coroutine=_study_suggest,
        args_schema=StudySuggestInput,
    )


def _make_study_conclude_tool(workspace_root: Path, root: Path, model: BaseChatModel | None) -> BaseTool:
    async def _study_conclude(**kwargs: Any) -> ToolMessage:
        call_id = str(kwargs.get("tool_call_id") or "")
        try:
            parsed = StudyConcludeInput.model_validate(kwargs)
            result = await asyncio.to_thread(
                conclude_study,
                workspace_root,
                root,
                parsed.study_id,
                key_file_glob=parsed.key_file_glob,
                key_columns=parsed.key_columns,
            )
        except ProtocolError as exc:
            return _tool_error("study_conclude", call_id, exc.code, exc.message, exc.next_step)
        except ValidationError as exc:
            return _tool_error("study_conclude", call_id, "INVALID_CONCLUDE_ARGS", str(exc), "Fix study_conclude arguments.")
        can_reflect = (
            bool(result.get("trigger_reflection"))
            and model is not None
            and getattr(model, "_llm_type", "") != "msryzen-topology-placeholder"
        )
        if can_reflect and model is not None:
            try:
                ops = await _run_contrast_reflection(model, result["reflection_context"])
                if ops:
                    updated = await asyncio.to_thread(
                        apply_study_reflection_ops, workspace_root, root, parsed.study_id, ops
                    )
                    result["study"] = updated["study"]
            except Exception:  # isolation point: reflection LLM failure must not drop conclusion or Q updates
                logger.exception("Contrast reflection failed for study %s", parsed.study_id)
        compact = {
            "study": _compact_study_summary(result["study"]),
            "trigger_reflection": result.get("trigger_reflection"),
            "surprise_p": result.get("surprise_p"),
            "expected_utility": result.get("expected_utility"),
        }
        return _tool_ok("study_conclude", parsed.tool_call_id, compact)

    return StructuredTool.from_function(
        name="study_conclude",
        description=(
            "Conclude a study: verify single or Top-K holdout challengers with filtered McNemar + Holm-Bonferroni FWER, "
            "attribute credit to the verified holdout winner, update rule utilities, and conditionally distill rules."
        ),
        coroutine=_study_conclude,
        args_schema=StudyConcludeInput,
    )


def make_study_tools(
    workspace_root: Path,
    root: Path,
    *,
    model: BaseChatModel | None = None,
) -> list[BaseTool]:
    """Create the 4 study ledger and HDSA surrogate tools without eagerly reading search_library.json."""
    resolved_ws = workspace_root.resolve()
    resolved_root = root.resolve()
    return [
        _make_study_init_tool(resolved_ws, resolved_root),
        _make_study_record_tool(resolved_ws, resolved_root),
        _make_study_suggest_tool(resolved_ws),
        _make_study_conclude_tool(resolved_ws, resolved_root, model),
    ]
