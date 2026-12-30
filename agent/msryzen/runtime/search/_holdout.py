"""L2 holdout anti-spoofing, Top-K Holm-Bonferroni evaluation, and verified source_trial_id binding."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .metrics import (
    StudyError,
    extract_effective_params,
    extract_input_paths,
    normalize_param_value,
)
from .paired_stats import ALPHA, compare_run_table_dirs, holm_bonferroni_adjust, significantly_worse


@dataclass(frozen=True)
class HoldoutEvalResult:
    """Structured result of single-candidate or Top-K holdout verification."""

    validation_mode: str
    reward_r: float
    paired: dict[str, Any] | None
    winning_holdout_trial_id: str | None = None
    winning_source_trial_id: str | None = None
    holdout_candidates: tuple[dict[str, Any], ...] = ()


def _input_matches_holdout(raw_path: str, holdout_specs: Sequence[tuple[str, str, bool]]) -> bool:
    norm = raw_path.strip().replace("\\", "/").lstrip("/")
    base = norm.rsplit("/", 1)[-1]
    for h_norm, h_base, has_dir in holdout_specs:
        if norm == h_norm or (has_dir and norm.endswith(f"/{h_norm}")):
            return True
        if h_base and base == h_base and (not has_dir or "/" not in norm):
            return True
    return False


def _verify_source_trial_binding(
    doc: Mapping[str, Any],
    source_trial_id: str,
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
    merged_params: Mapping[str, Any] | None = None,
) -> None:
    src = next((t for t in (doc.get("trials") or []) if t.get("trial_id") == source_trial_id), None)
    if src is None or src.get("role") != "search" or not src.get("constraints_ok"):
        raise StudyError(
            "INVALID_SOURCE_TRIAL",
            f"source_trial_id '{source_trial_id}' is not a valid constraints_ok training search trial.",
            "Pass a valid training search trial_id when binding holdout_best.",
        )
    src_params = normalize_param_value(extract_effective_params(src))
    run_source = {"params": merged_params} if merged_params is not None else run_records[0][1]
    run_params = normalize_param_value(extract_effective_params(run_source))
    if src_params != run_params:
        raise StudyError(
            "SOURCE_TRIAL_PARAM_MISMATCH",
            f"holdout_best params {run_params} do not match source_trial_id '{source_trial_id}' params {src_params}.",
            "Re-execute the exact parameter configuration of source_trial_id on holdout_inputs.",
        )


def _verify_holdout_inputs_and_dedup(
    doc: Mapping[str, Any],
    role: str,
    run_ids: Sequence[str],
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
    upstream_records: Sequence[tuple[Path, Mapping[str, Any]]] = (),
) -> None:
    holdout_raw = [str(p).strip() for p in ((doc.get("split") or {}).get("holdout") or []) if str(p).strip()]
    if not holdout_raw:
        raise StudyError("HOLDOUT_NOT_CONFIGURED", f"Cannot record '{role}' trial without configured holdout_inputs.", "Configure holdout_inputs in study_init.")
    holdout_specs = [(n, n.rsplit("/", 1)[-1], "/" in n) for n in (p.replace("\\", "/").lstrip("/") for p in holdout_raw)]
    upstream_paths = [
        p
        for _, urec in upstream_records
        for paths in extract_input_paths(urec.get("inputs") if isinstance(urec.get("inputs"), Mapping) else {}).values()
        for p in paths
    ]
    for _, rec in run_records:
        inputs_map = extract_input_paths(rec.get("inputs") if isinstance(rec.get("inputs"), Mapping) else {})
        all_paths = [p for paths in inputs_map.values() for p in paths] + upstream_paths
        if not any(_input_matches_holdout(p, holdout_specs) for p in all_paths):
            raise StudyError(
                "HOLDOUT_INPUT_MISMATCH",
                f"Run '{rec.get('run_id')}' inputs {all_paths} do not match configured holdout_inputs {holdout_raw}.",
                "Execute the tool on the declared holdout_inputs before recording a holdout trial.",
            )
    used_holdout_runs = {
        rid for t in (doc.get("trials") or []) if t.get("role") in ("holdout_baseline", "holdout_best") for rid in (t.get("run_ids") or [])
    }
    if set(run_ids) & used_holdout_runs:
        raise StudyError("HOLDOUT_DUPLICATE_RUN", f"{role} cannot reuse run_ids already recorded in another holdout trial.", "Execute each holdout evaluation as a distinct run.")


def verify_run_membership_and_holdout(
    doc: Mapping[str, Any],
    role: str,
    run_ids: Sequence[str],
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
    *,
    source_trial_id: str | None = None,
    lineage: tuple[Sequence[tuple[Path, Mapping[str, Any]]], Mapping[str, Any] | None] | None = None,
) -> None:
    """Fail-closed check on tool membership, holdout input confinement, run dedup, and source_trial_id binding."""
    allowed_tools = {str(t).strip() for t in (doc.get("tools") or []) if str(t).strip()}
    for _, rec in run_records:
        tool_name = str(rec.get("tool") or "").strip()
        if tool_name not in allowed_tools:
            raise StudyError(
                "TOOL_MISMATCH",
                f"Run '{rec.get('run_id')}' used tool '{tool_name}', which is not in study tools {sorted(allowed_tools)}.",
                "Only record runs produced by the study's declared tools.",
            )
    if role not in ("holdout_baseline", "holdout_best"):
        return
    upstream_records, merged_params = lineage if lineage is not None else ((), None)
    _verify_holdout_inputs_and_dedup(doc, role, run_ids, run_records, upstream_records=upstream_records)
    if role == "holdout_best" and source_trial_id:
        _verify_source_trial_binding(doc, source_trial_id, run_records, merged_params=merged_params)


def _evaluate_boolean_holdout(h_base: Mapping[str, Any], h_best: Mapping[str, Any]) -> tuple[bool, float]:
    base_bools = [o for o in h_base.get("outcomes") or [] if isinstance(o, Mapping) and o.get("kind") == "boolean"]
    best_bools = [o for o in h_best.get("outcomes") or [] if isinstance(o, Mapping) and o.get("kind") == "boolean"]
    if not best_bools:
        return False, 0.0
    base_passed = sum(1 for o in base_bools if o.get("passed") is True)
    best_passed = sum(1 for o in best_bools if o.get("passed") is True)
    if best_passed < base_passed:
        return False, -0.5
    if best_passed == len(best_bools) or best_passed > base_passed:
        return True, 0.8
    return False, (-0.5 if best_passed == 0 else 0.0)


def _evaluate_multi_holdout(
    doc: Mapping[str, Any],
    h_base: Mapping[str, Any],
    h_best: Mapping[str, Any],
    vector_fn: Callable[[Mapping[str, Any], Sequence[str]], list[float] | None],
    dominates_fn: Callable[[Sequence[float], Sequence[float]], bool],
) -> tuple[bool, float]:
    spec_keys = [str(item.get("key") or item.get("label")) for item in (doc.get("objective_spec") or [])]
    base_vec = vector_fn(h_base, spec_keys)
    best_vec = vector_fn(h_best, spec_keys)
    if not spec_keys or best_vec is None:
        return False, 0.0
    if base_vec is not None and dominates_fn(base_vec, best_vec):
        return False, -0.5
    return True, 0.8


def _resolve_paired_table_spec(
    doc: Mapping[str, Any],
    key_file_glob: str | None,
    key_columns: Sequence[str] | None,
) -> tuple[bool, str | None, list[str] | None, Mapping[str, Any] | None]:
    primary_scalar = next(
        (o for o in (doc.get("objective_spec") or []) if isinstance(o, Mapping) and o.get("kind") == "scalar"),
        None,
    )
    is_count_max = (
        doc.get("outcome_kind") == "scalar"
        and primary_scalar is not None
        and primary_scalar.get("source") == "table_row_count"
        and str(primary_scalar.get("direction") or "max") == "max"
    )
    if primary_scalar is not None and primary_scalar.get("source") == "table_row_count":
        eff_glob = key_file_glob or (str(primary_scalar["file_glob"]) if primary_scalar.get("file_glob") else None)
        distinct = primary_scalar.get("distinct_column")
        eff_cols = list(key_columns) if key_columns else ([str(distinct)] if isinstance(distinct, str) and distinct else None)
        eff_filter = primary_scalar if primary_scalar.get("filter_column") else None
        return is_count_max, eff_glob, eff_cols, eff_filter
    return False, key_file_glob, (list(key_columns) if key_columns else None), None


def _score_candidate(
    doc: Mapping[str, Any],
    h_base: Mapping[str, Any],
    h_best: Mapping[str, Any],
    paired: dict[str, Any] | None,
    helpers: Mapping[str, Any],
) -> tuple[bool, float, float | None]:
    kind = doc["outcome_kind"]
    rel = helpers["rel_gain"](h_base, h_best) if kind == "scalar" else None
    if helpers["enforce_mcnemar"]:
        if significantly_worse(paired):
            return False, -0.6, rel
        if rel is None or rel <= 0.0:
            return False, (0.0 if (rel is None or rel == 0.0) else -0.5), rel
        p_adj = helpers["p_adj"]
        if paired is not None and (p_adj is None or p_adj > ALPHA):
            return False, 0.0, rel
        return True, round(min(1.0, max(0.2, rel / 0.20)), 4), rel
    if kind == "scalar":
        if rel is None or rel <= 0.0:
            return False, (0.0 if (rel is None or rel == 0.0) else -0.5), rel
        return True, round(min(1.0, max(0.2, rel / 0.20)), 4), rel
    if kind == "boolean":
        passed, rew = _evaluate_boolean_holdout(h_base, h_best)
        return passed, rew, None
    if kind == "multi":
        passed, rew = _evaluate_multi_holdout(doc, h_base, h_best, helpers["vec_fn"], helpers["dom_fn"])
        return passed, rew, None
    return (True, 0.8, None) if h_best.get("evidence_note") else (False, 0.0, None)


def _select_winner(
    evaluated: Sequence[tuple[Mapping[str, Any], dict[str, Any] | None, dict[str, Any]]],
    score_fn: Callable[[Mapping[str, Any]], float | None],
) -> HoldoutEvalResult:
    audits = tuple(audit for _, _, audit in evaluated)
    passing = [(t, paired, audit) for t, paired, audit in evaluated if audit["passed"]]
    if passing:
        best_t, best_paired, best_audit = max(
            passing,
            key=lambda row: (
                row[2]["reward_r"],
                score_fn(row[0]) if score_fn(row[0]) is not None else float("-inf"),
                -(row[2]["p_adj"] if row[2]["p_adj"] is not None else 1.0),
            ),
        )
        src_id = str(best_t["source_trial_id"]) if best_t.get("source_trial_id") else None
        return HoldoutEvalResult("holdout_verified", float(best_audit["reward_r"]), best_paired, str(best_t["trial_id"]), src_id, audits)
    worst = min(evaluated, key=lambda row: row[2]["reward_r"])
    return HoldoutEvalResult("no_improvement", float(worst[2]["reward_r"]), worst[1], None, None, audits)


def _compute_paired_comparisons(
    h_base: Mapping[str, Any],
    h_bests: Sequence[Mapping[str, Any]],
    resolve_run_dir: Callable[[str], Path | None],
    spec_info: tuple[bool, str | None, list[str] | None, Mapping[str, Any] | None],
    explicit_keys: bool,
) -> list[dict[str, Any] | None]:
    enforce_mcnemar, eff_glob, eff_cols, eff_filter = spec_info
    if not (enforce_mcnemar or explicit_keys):
        return [None for _ in h_bests]
    base_dirs = [d for rid in (h_base.get("run_ids") or []) if (d := resolve_run_dir(str(rid))) is not None]
    out: list[dict[str, Any] | None] = []
    for h_best in h_bests:
        best_dirs = [d for rid in (h_best.get("run_ids") or []) if (d := resolve_run_dir(str(rid))) is not None]
        paired = (
            compare_run_table_dirs(base_dirs, best_dirs, file_glob=eff_glob, key_columns=eff_cols, row_filter=eff_filter)
            if (base_dirs and best_dirs)
            else None
        )
        out.append(paired)
    return out


def run_holdout_evaluation(
    doc: Mapping[str, Any],
    resolve_run_dir: Callable[[str], Path | None],
    callbacks: Mapping[str, Any],
    *,
    key_file_glob: str | None,
    key_columns: Sequence[str] | None,
) -> HoldoutEvalResult:
    """Verify single or Top-K holdout challengers with filtered McNemar and Holm-Bonferroni FWER."""
    trials = doc.get("trials") or []
    h_base = next((t for t in reversed(trials) if t.get("role") == "holdout_baseline" and t.get("constraints_ok")), None)
    base_runs = set(h_base.get("run_ids") or []) if h_base is not None else set()
    h_bests = [
        t for t in trials
        if t.get("role") == "holdout_best" and t.get("constraints_ok") and not (set(t.get("run_ids") or []) & base_runs)
    ]
    if h_base is None or not h_bests:
        any_failed = any(not t.get("constraints_ok") for t in trials)
        return HoldoutEvalResult("no_improvement", (-0.5 if any_failed else 0.0), None)
    spec_info = _resolve_paired_table_spec(doc, key_file_glob, key_columns)
    paired_list = _compute_paired_comparisons(h_base, h_bests, resolve_run_dir, spec_info, key_file_glob is not None or key_columns is not None)
    p_adjs = holm_bonferroni_adjust([float(p["p_gain"]) if isinstance(p, Mapping) else 1.0 for p in paired_list])
    evaluated: list[tuple[Mapping[str, Any], dict[str, Any] | None, dict[str, Any]]] = []
    for h_best, paired, p_adj in zip(h_bests, paired_list, p_adjs, strict=True):
        adj_val = p_adj if paired is not None else None
        enriched = {**paired, "p_adj": adj_val, "k_candidates": len(h_bests)} if paired is not None else None
        passed, rew, rel = _score_candidate(
            doc, h_base, h_best, enriched, {**callbacks, "enforce_mcnemar": spec_info[0], "p_adj": adj_val}
        )
        audit = {
            "trial_id": str(h_best["trial_id"]),
            "source_trial_id": str(h_best["source_trial_id"]) if h_best.get("source_trial_id") else None,
            "run_ids": list(h_best.get("run_ids") or []),
            "rel_gain": round(rel, 6) if rel is not None else None,
            "p_gain": enriched["p_gain"] if enriched is not None else None,
            "p_adj": adj_val,
            "decision": enriched["decision"] if enriched is not None else None,
            "passed": passed,
            "reward_r": rew,
        }
        evaluated.append((h_best, enriched, audit))
    return _select_winner(evaluated, callbacks["score_fn"])
