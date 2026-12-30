"""L2 generic landscape sensitivity diagnostics and bounded reservoir distribution summaries."""
from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .eval import primary_scalar_score, select_holdout_finalists
from .metrics import (
    VALID_FILTER_OPS,
    StudyError,
    build_row_filter,
    extract_effective_params,
    is_safe_relative_glob,
    matching_run_files,
    normalize_param_value,
)
from .table_io import RESERVOIR_MAX_ROWS, compute_quantile_stats, sample_numeric_column

MAX_DIAGNOSTIC_ITEMS = 3
DEFAULT_DIAGNOSTIC_STATS: tuple[str, ...] = ("p50", "p95", "abs_p95", "mean", "std")
VALID_DIAGNOSTIC_STATS: frozenset[str] = frozenset(
    {"p50", "p90", "p95", "p99", "abs_p95", "mean", "std", "min", "max", "count"}
)
_BOUNDARY_MARGIN_FRAC = 0.05
_MAX_PARAM_EFFECTS = 6


def _validate_diagnostic_item(raw: Mapping[str, Any]) -> dict[str, Any]:
    key = str(raw.get("key") or "").strip()
    if not key:
        raise StudyError("INVALID_DIAGNOSTIC_SPEC", "Diagnostic item requires a non-empty 'key'.", "Provide a diagnostic key.")
    file_glob = str(raw.get("file_glob") or "").strip()
    if not file_glob or not is_safe_relative_glob(file_glob):
        raise StudyError(
            "INVALID_DIAGNOSTIC_SPEC",
            f"Invalid file_glob {raw.get('file_glob')!r} for diagnostic '{key}'.",
            "Use a relative glob inside run_dir without '..' or leading '/'.",
        )
    value_column = str(raw.get("value_column") or "").strip()
    if not value_column:
        raise StudyError(
            "INVALID_DIAGNOSTIC_SPEC",
            f"Diagnostic '{key}' requires a non-empty 'value_column'.",
            "Specify the numeric column name to summarize.",
        )
    raw_stats = raw.get("stats")
    if raw_stats is None:
        stats = list(DEFAULT_DIAGNOSTIC_STATS)
    elif isinstance(raw_stats, list) and raw_stats:
        stats = [str(s).strip().lower() for s in raw_stats if str(s).strip()]
        invalid = [s for s in stats if s not in VALID_DIAGNOSTIC_STATS]
        if invalid:
            raise StudyError(
                "INVALID_DIAGNOSTIC_SPEC",
                f"Invalid diagnostic stats {invalid} for '{key}'.",
                f"Use stats from: {', '.join(sorted(VALID_DIAGNOSTIC_STATS))}.",
            )
    else:
        raise StudyError("INVALID_DIAGNOSTIC_SPEC", f"Diagnostic '{key}' stats must be a non-empty list.", "Provide valid stat names.")
    item: dict[str, Any] = {"key": key, "file_glob": file_glob, "value_column": value_column, "stats": list(dict.fromkeys(stats))}
    if raw.get("filter_column") is not None:
        op = str(raw.get("filter_op") or "==").strip()
        if op not in VALID_FILTER_OPS:
            raise StudyError("INVALID_DIAGNOSTIC_SPEC", f"Invalid filter_op {op!r} for diagnostic '{key}'.", "Use a valid filter_op.")
        item["filter_column"] = str(raw["filter_column"]).strip()
        item["filter_op"] = op
        item["filter_value"] = raw.get("filter_value")
    return item


def validate_diagnostic_spec(raw_spec: Any) -> list[dict[str, Any]]:
    """Fail-closed validation of optional study diagnostic_spec (at most 3 items)."""
    if raw_spec is None:
        return []
    if not isinstance(raw_spec, list) or not all(isinstance(item, Mapping) for item in raw_spec):
        raise StudyError("INVALID_DIAGNOSTIC_SPEC", "diagnostic_spec must be a list of objects.", "Provide up to 3 diagnostic items.")
    if len(raw_spec) > MAX_DIAGNOSTIC_ITEMS:
        raise StudyError(
            "INVALID_DIAGNOSTIC_SPEC",
            f"diagnostic_spec allows at most {MAX_DIAGNOSTIC_ITEMS} items (got {len(raw_spec)}).",
            "Keep at most 3 diagnostic descriptors.",
        )
    return [_validate_diagnostic_item(item) for item in raw_spec]


def extract_run_diagnostics(
    spec: Sequence[Mapping[str, Any]],
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """Extract bounded reservoir quantile diagnostics for each configured diagnostic item."""
    if not spec or not run_records:
        return []
    summaries: list[dict[str, Any]] = []
    for item in spec:
        files = [p for run_dir, _ in run_records for p in matching_run_files(run_dir, str(item["file_glob"]))]
        predicate = build_row_filter(item) if item.get("filter_column") else None
        sample, rows_seen = sample_numeric_column(
            files,
            str(item["value_column"]),
            row_filter=predicate,
            max_rows=RESERVOIR_MAX_ROWS,
        )
        summaries.append(
            {
                "key": str(item["key"]),
                "value_column": str(item["value_column"]),
                "rows_seen": rows_seen,
                "sample_size": len(sample),
                "stats": compute_quantile_stats(sample, item["stats"]),
            }
        )
    return summaries


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _compute_stagnation_count(valid_train: Sequence[Mapping[str, Any]]) -> int:
    best_so_far: float | None = None
    stagnation = 0
    for trial in valid_train:
        score = primary_scalar_score(trial)
        if score is None:
            continue
        if trial.get("role") == "baseline":
            best_so_far = score if best_so_far is None else max(best_so_far, score)
            continue
        if best_so_far is None or score > best_so_far:
            best_so_far = score
            stagnation = 0
        else:
            stagnation += 1
    return stagnation


def _numeric_param_effect(key: str, pairs: Sequence[tuple[float, float]]) -> dict[str, Any]:
    xs = [x for x, _ in pairs]
    med = statistics.median(xs)
    high = [y for x, y in pairs if x > med]
    low = [y for x, y in pairs if x <= med]
    if not high or not low:
        high = [y for x, y in pairs if x >= med]
        low = [y for x, y in pairs if x < med]
    high_mean = statistics.fmean(high) if high else statistics.fmean(y for _, y in pairs)
    low_mean = statistics.fmean(low) if low else statistics.fmean(y for _, y in pairs)
    delta = high_mean - low_mean
    best_x, best_y = max(pairs, key=lambda item: item[1])
    min_x, max_x = min(xs), max(xs)
    min_mean = statistics.fmean(y for x, y in pairs if x == min_x)
    max_mean = statistics.fmean(y for x, y in pairs if x == max_x)
    interior_gain = (best_y - max(min_mean, max_mean)) if (min_x < best_x < max_x) else 0.0
    amplitude = max(abs(delta), max(0.0, interior_gain))
    entry: dict[str, Any] = {
        "param": key,
        "kind": "numeric",
        "high_minus_low": round(delta, 4),
        "best_value": normalize_param_value(best_x),
        "amplitude": round(amplitude, 4),
    }
    if interior_gain > 0.0 and interior_gain >= abs(delta):
        entry["non_monotonic_peak"] = round(interior_gain, 4)
    return entry


def _categorical_param_effect(key: str, pairs: Sequence[tuple[Any, float]]) -> dict[str, Any]:
    groups: dict[Any, list[float]] = {}
    for val, score in pairs:
        groups.setdefault(val, []).append(score)
    means = {val: statistics.fmean(scores) for val, scores in groups.items()}
    best_val = max(means, key=lambda v: means[v])
    worst_val = min(means, key=lambda v: means[v])
    delta = means[best_val] - means[worst_val]
    return {
        "param": key,
        "kind": "categorical",
        "best_value": best_val,
        "worst_value": worst_val,
        "best_minus_worst": round(delta, 4),
        "amplitude": round(abs(delta), 4),
    }


def _compute_param_effects(
    scored_trials: Sequence[tuple[dict[str, Any], float]],
    candidate_keys: Sequence[str],
) -> list[dict[str, Any]]:
    effects: list[dict[str, Any]] = []
    for key in candidate_keys:
        pairs = [(normalize_param_value(params[key]), score) for params, score in scored_trials if key in params]
        if len({repr(val) for val, _ in pairs}) < 2:
            continue
        if all(_is_number(val) for val, _ in pairs):
            num_pairs = [(float(val), score) for val, score in pairs]
            effects.append(_numeric_param_effect(key, num_pairs))
        else:
            effects.append(_categorical_param_effect(key, pairs))
    effects.sort(key=lambda item: float(item["amplitude"]), reverse=True)
    return effects[:_MAX_PARAM_EFFECTS]


def _check_single_boundary(
    key: str,
    best_val: float,
    bounds: tuple[float, float],
    effect_map: Mapping[str, Mapping[str, Any]],
    num_pairs: Sequence[tuple[float, float]],
) -> dict[str, Any] | None:
    lo, hi = bounds
    span = hi - lo
    if span <= 0.0:
        return None
    slope = float(effect_map.get(key, {}).get("high_minus_low", 0.0))
    best_score = max(y for _, y in num_pairs)
    hi_frac = (hi - best_val) / span
    if hi_frac <= _BOUNDARY_MARGIN_FRAC:
        non_hi = [y for x, y in num_pairs if (hi - x) / span > _BOUNDARY_MARGIN_FRAC]
        if slope > 0.0 or (non_hi and best_score > statistics.fmean(non_hi)):
            return {"param": key, "bound": "high", "value": normalize_param_value(best_val), "limit": hi, "margin_pct": round(max(0.0, hi_frac * 100.0), 2)}
    lo_frac = (best_val - lo) / span
    if lo_frac <= _BOUNDARY_MARGIN_FRAC:
        non_lo = [y for x, y in num_pairs if (x - lo) / span > _BOUNDARY_MARGIN_FRAC]
        if slope < 0.0 or (non_lo and best_score > statistics.fmean(non_lo)):
            return {"param": key, "bound": "low", "value": normalize_param_value(best_val), "limit": lo, "margin_pct": round(max(0.0, lo_frac * 100.0), 2)}
    return None


def _compute_boundary_alerts(
    scored_trials: Sequence[tuple[dict[str, Any], float]],
    search_space: Mapping[str, Mapping[str, Any]] | None,
    effects: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    if len(scored_trials) < 2:
        return []
    best_params, _ = max(scored_trials, key=lambda item: item[1])
    effect_map = {str(e["param"]): e for e in effects}
    alerts: list[dict[str, Any]] = []
    all_keys = list(dict.fromkeys([*(search_space.keys() if isinstance(search_space, Mapping) else ()), *best_params.keys()]))
    for key in all_keys:
        if key not in best_params or not _is_number(best_params[key]):
            continue
        num_pairs = [(float(p[key]), s) for p, s in scored_trials if key in p and _is_number(p[key])]
        if len({x for x, _ in num_pairs}) < 2:
            continue
        spec = search_space.get(key) if isinstance(search_space, Mapping) else None
        if isinstance(spec, Mapping) and str(spec.get("type") or "").lower() in ("float", "int"):
            bounds = (float(spec["low"]), float(spec["high"]))
        else:
            xs = [x for x, _ in num_pairs]
            bounds = (min(xs), max(xs))
        alert = _check_single_boundary(key, float(best_params[key]), bounds, effect_map, num_pairs)
        if alert is not None:
            alerts.append(alert)
    return alerts


def _compute_uncovered_params(
    valid_train: Sequence[Mapping[str, Any]],
    search_space: Mapping[str, Mapping[str, Any]] | None,
) -> list[str]:
    if not isinstance(search_space, Mapping) or not search_space:
        return []
    uncovered: list[str] = []
    for key in search_space:
        observed = {
            repr(normalize_param_value(params[key]))
            for trial in valid_train
            if key in (params := extract_effective_params(trial))
        }
        if len(observed) <= 1:
            uncovered.append(str(key))
    return uncovered


def compute_landscape_feedback(
    doc: Mapping[str, Any],
    *,
    recommended_finalists: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Compute compact training-only landscape diagnostics with zero holdout leakage."""
    trials = doc.get("trials") or []
    # Strictly exclude holdout_* trials so validation metrics never leak into search decisions.
    valid_train = [t for t in trials if t.get("role") in ("baseline", "search") and t.get("constraints_ok")]
    search_space = doc.get("frozen_search_space") or doc.get("last_search_space")
    scored: list[tuple[dict[str, Any], float]] = []
    for trial in valid_train:
        score = primary_scalar_score(trial)
        if score is not None:
            scored.append((extract_effective_params(trial), score))
    candidate_keys = list(
        dict.fromkeys(
            [
                *(search_space.keys() if isinstance(search_space, Mapping) else ()),
                *(key for params, _ in scored for key in params),
            ]
        )
    )
    effects = _compute_param_effects(scored, candidate_keys)
    alerts = _compute_boundary_alerts(scored, search_space if isinstance(search_space, Mapping) else None, effects)
    uncovered = _compute_uncovered_params(valid_train, search_space if isinstance(search_space, Mapping) else None)
    finalists = list(recommended_finalists) if recommended_finalists is not None else select_holdout_finalists(doc, k=2)
    budget = max(1, int(doc.get("budget_trials") or 12))
    search_used = sum(1 for t in trials if t.get("role") == "search")
    return {
        "n_valid_train": len(valid_train),
        "search_trials_used": search_used,
        "search_trials_remaining": max(0, budget - search_used),
        "stagnation_count": _compute_stagnation_count(valid_train),
        "param_effects": effects,
        "boundary_alerts": alerts,
        "uncovered_params": uncovered,
        "recommended_finalists": finalists,
    }
