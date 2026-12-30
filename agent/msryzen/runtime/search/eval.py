"""L2 trial badges, Pareto frontier, PostLCB finalist selection, advisory stop, and study attribution."""
from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._holdout import HoldoutEvalResult, run_holdout_evaluation, verify_run_membership_and_holdout
from .metrics import extract_effective_params, normalize_param_value
from .table_io import parse_finite_float

__all__ = [
    "AdvisoryStopDecision", "HoldoutEvalResult", "PostLCBSelection", "StudyAttribution",
    "attach_baseline_values", "collect_study_attribution", "compute_archive_heads", "compute_param_geometry",
    "compute_pareto_trial_ids", "dominates_vector", "evaluate_advisory_stop", "evaluate_holdout_outcome",
    "evaluate_single_sample_outcome", "normalized_param_distance", "primary_scalar_score", "refresh_all_badges",
    "relative_scalar_gain", "select_holdout_finalists", "select_post_lcb_finalists", "trial_objective_vector",
    "verify_run_membership_and_holdout",
]


@dataclass(frozen=True)
class StudyAttribution:
    """Trial, run, and rule-citation attribution collected at study conclusion."""

    best_trials: list[dict[str, Any]]
    win_runs: list[str]
    fail_runs: list[str]
    win_cited: list[str]
    fail_cited: list[str]
    search_cited: list[str]


@dataclass(frozen=True)
class PostLCBSelection:
    """Denoised PostLCB incumbent declaration and diverse Top-K holdout finalist selection."""

    declared_incumbent_trial_id: str | None
    finalist_trial_ids: list[str]
    raw_argmax_trial_id: str | None
    post_lcb_scores: dict[str, float]


@dataclass(frozen=True)
class AdvisoryStopDecision:
    """Advisory-only early stopping signal (never hard-truncates fixed benchmarks)."""

    stop_recommended: bool
    stop_reason: str | None
    stagnant_rounds: int
    max_ei: float | None
    ei_threshold: float | None
    untested_high_priority_cards: tuple[str, ...]


def _is_real_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _outcome_score(outcome: Mapping[str, Any]) -> float | None:
    if outcome.get("kind") == "boolean":
        return 1.0 if outcome.get("passed") is True else 0.0
    val = parse_finite_float(outcome.get("value"))
    return None if val is None else (-val if outcome.get("direction") == "min" else val)


def trial_objective_vector(trial: Mapping[str, Any], spec_keys: Sequence[str]) -> list[float] | None:
    """Return the signed objective score vector for a trial, or None if any objective is missing."""
    by_key = {str(o.get("key") or o.get("label")): o for o in trial.get("outcomes") or [] if isinstance(o, Mapping)}
    vec: list[float] = []
    for key in spec_keys:
        score = _outcome_score(by_key[key]) if key in by_key else None
        if score is None:
            return None
        vec.append(score)
    return vec


def dominates_vector(vec_a: Sequence[float], vec_b: Sequence[float]) -> bool:
    """Return True iff vec_a weakly dominates vec_b on all axes and strictly beats it on at least one."""
    return all(a >= b for a, b in zip(vec_a, vec_b, strict=True)) and any(a > b for a, b in zip(vec_a, vec_b, strict=True))


def compute_pareto_trial_ids(trials: Sequence[Mapping[str, Any]], objective_spec: Sequence[Mapping[str, Any]]) -> list[str]:
    """Return trial IDs on the non-dominated Pareto frontier among constraint-valid trials."""
    spec_keys = [str(item.get("key") or item.get("label")) for item in objective_spec]
    scored = [(str(t["trial_id"]), vec) for t in trials if t.get("constraints_ok") and (vec := trial_objective_vector(t, spec_keys)) is not None]
    return [tid for tid, vec in scored if not any(dominates_vector(ov, vec) for otid, ov in scored if otid != tid)]


def compute_param_geometry(
    trials: Sequence[Mapping[str, Any]],
    search_space: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[list[str], dict[str, tuple[float, float]]]:
    """Derive active parameter keys and numeric spans for normalized mixed-space distance."""
    obs_by_key: dict[str, list[Any]] = {}
    for trial in trials:
        for key, val in extract_effective_params(trial).items():
            obs_by_key.setdefault(key, []).append(normalize_param_value(val))
    space_keys = list(search_space.keys()) if isinstance(search_space, Mapping) else []
    all_keys = list(dict.fromkeys([*space_keys, *sorted(obs_by_key.keys())]))
    spans: dict[str, tuple[float, float]] = {}
    varied: list[str] = []
    for key in all_keys:
        vals = obs_by_key.get(key, [])
        spec = search_space.get(key) if isinstance(search_space, Mapping) else None
        if isinstance(spec, Mapping) and str(spec.get("type") or "").lower() in ("float", "int"):
            nums = [float(v) for v in vals if _is_real_number(v)]
            spans[key] = (min([float(spec["low"]), *nums]), max([float(spec["high"]), *nums]))
        elif vals and all(_is_real_number(v) for v in vals):
            nums = [float(v) for v in vals]
            spans[key] = (min(nums), max(nums))
        if key in space_keys or len({repr(v) for v in vals}) >= 2:
            varied.append(key)
    return (varied if varied else all_keys), spans


def normalized_param_distance(
    params_a: Mapping[str, Any], params_b: Mapping[str, Any], keys: Sequence[str], numeric_spans: Mapping[str, tuple[float, float]]
) -> float:
    """Compute RMS mixed-space distance in [0, 1] using numeric span scaling and Hamming categorical distance."""
    if not keys:
        return 0.0
    sq_sum = 0.0
    for key in keys:
        va, vb = normalize_param_value(params_a.get(key)), normalize_param_value(params_b.get(key))
        if key in numeric_spans and _is_real_number(va) and _is_real_number(vb):
            lo, hi = numeric_spans[key]
            diff = min(1.0, abs(float(va) - float(vb)) / (hi - lo)) if hi > lo else (0.0 if va == vb else 1.0)
        else:
            diff = 0.0 if va == vb else 1.0
        sq_sum += diff * diff
    return math.sqrt(sq_sum / len(keys))


def attach_baseline_values(outcomes: list[dict[str, Any]], trials: Sequence[Mapping[str, Any]]) -> None:
    """Attach baseline scalar values to search trial outcomes for delta rendering."""
    baseline = next((t for t in trials if t.get("role") == "baseline" and t.get("constraints_ok")), None)
    if baseline is None:
        return
    base_map = {str(o.get("key") or o.get("label")): o.get("value") for o in baseline.get("outcomes") or [] if isinstance(o, Mapping) and o.get("kind") == "scalar"}
    for out in outcomes:
        key = str(out.get("key") or out.get("label"))
        if out.get("kind") == "scalar" and base_map.get(key) is not None:
            out["baseline"] = base_map[key]


def primary_scalar_score(trial: Mapping[str, Any]) -> float | None:
    """Return the signed score (higher is better) of the first finite scalar outcome."""
    for outcome in trial.get("outcomes") or []:
        if isinstance(outcome, Mapping) and outcome.get("kind") == "scalar" and _is_real_number(outcome.get("value")):
            val = float(outcome["value"])
            return -val if outcome.get("direction") == "min" else val
    return None


def _refresh_scalar_badges(trials: list[dict[str, Any]]) -> None:
    baseline = next((t for t in trials if t.get("role") == "baseline" and t.get("constraints_ok")), None)
    best_score = primary_scalar_score(baseline) if baseline is not None else None
    best_trial: dict[str, Any] | None = None
    for trial in trials:
        if trial.get("role") != "search" or not trial.get("constraints_ok"):
            continue
        trial["badge"] = None
        score = primary_scalar_score(trial)
        if score is not None and (best_score is None or score > best_score):
            best_score, best_trial = score, trial
    if best_trial is not None:
        best_trial["badge"] = "best"


def _base_trial_badge(trial: Mapping[str, Any], outcome_kind: str) -> str | None:
    if not trial.get("constraints_ok"):
        return "fail"
    role = trial.get("role")
    if role == "baseline":
        return "baseline"
    if outcome_kind == "boolean":
        bools = [o for o in (trial.get("outcomes") or []) if isinstance(o, Mapping) and o.get("kind") == "boolean"]
        return "pass" if (bool(bools) and all(o.get("passed") is True for o in bools)) else "fail"
    if outcome_kind == "discovery":
        return "fail" if not trial.get("evidence_note") else ("pass" if role in ("holdout_baseline", "holdout_best") else "best")
    if role in ("holdout_baseline", "holdout_best"):
        return "pass" if primary_scalar_score(trial) is not None else "fail"
    return None


def refresh_all_badges(doc: dict[str, Any]) -> None:
    """Recompute deterministic badges across all recorded trials in a study."""
    trials, outcome_kind = doc["trials"], doc["outcome_kind"]
    for trial in trials:
        trial["badge"] = _base_trial_badge(trial, outcome_kind)
    if outcome_kind == "scalar":
        _refresh_scalar_badges(trials)
    elif outcome_kind == "multi":
        candidates = [t for t in trials if t.get("role") in ("baseline", "search") and t.get("constraints_ok")]
        frontier = set(compute_pareto_trial_ids(candidates, doc.get("objective_spec") or []))
        for trial in trials:
            if trial.get("role") == "search" and trial.get("constraints_ok"):
                trial["badge"] = "pareto" if trial["trial_id"] in frontier else None


def compute_archive_heads(
    trials: Sequence[Mapping[str, Any]], *, search_space: Mapping[str, Mapping[str, Any]] | None = None, min_param_dist: float = 0.25
) -> list[str]:
    """Select up to 3 top-performing diverse branch heads across valid training trials."""
    valid = [t for t in trials if t.get("constraints_ok") and t.get("role") in ("baseline", "search")]
    if not valid:
        return []
    keys, spans = compute_param_geometry(valid, search_space=search_space)
    prioritized = sorted(
        valid,
        key=lambda t: (1 if t.get("badge") in ("best", "pareto", "pass") else 0, primary_scalar_score(t) or float("-inf"), 1 if t.get("role") == "baseline" else 0),
        reverse=True,
    )
    selected: list[Mapping[str, Any]] = []
    seen_parents: set[str] = set()
    for trial in prioritized:
        parent, cand_p = trial.get("parent_trial_id"), extract_effective_params(trial)
        is_new_parent = isinstance(parent, str) and bool(parent) and parent not in seen_parents
        is_diverse = not selected or min(normalized_param_distance(cand_p, extract_effective_params(h), keys, spans) for h in selected) >= min_param_dist
        if is_new_parent or is_diverse:
            selected.append(trial)
        if isinstance(parent, str) and parent:
            seen_parents.add(parent)
        if len(selected) >= 3:
            break
    return [str(t["trial_id"]) for t in selected]


def _beats_training_baseline(doc: Mapping[str, Any], trial: Mapping[str, Any], baseline: Mapping[str, Any] | None) -> bool:
    kind = doc["outcome_kind"]
    if kind == "scalar":
        score, base_score = primary_scalar_score(trial), (primary_scalar_score(baseline) if baseline is not None else None)
        return score is not None and (base_score is None or score > base_score)
    if kind == "multi":
        return trial.get("badge") == "pareto"
    if kind == "boolean":
        return trial.get("badge") == "pass"
    return bool(trial.get("evidence_note"))


def _pick_diverse_trials(
    eligible: Sequence[tuple[int, Mapping[str, Any]]],
    geometry: tuple[list[str], dict[str, tuple[float, float]]],
    *,
    k: int,
    min_param_dist: float,
    force_second_id: str | None = None,
) -> list[str]:
    if not eligible:
        return []
    keys, spans = geometry
    picked: list[Mapping[str, Any]] = [eligible[0][1]]
    picked_ids: set[str] = {str(eligible[0][1]["trial_id"])}
    if k >= 2 and force_second_id is not None and force_second_id not in picked_ids:
        raw_trial = next((t for _, t in eligible if str(t["trial_id"]) == force_second_id), None)
        if raw_trial is not None:
            picked.append(raw_trial)
            picked_ids.add(force_second_id)
    for _, trial in eligible[1:]:
        if len(picked) >= k:
            break
        tid = str(trial["trial_id"])
        if tid not in picked_ids and min(normalized_param_distance(extract_effective_params(trial), extract_effective_params(p), keys, spans) for p in picked) >= min_param_dist:
            picked.append(trial)
            picked_ids.add(tid)
    return [str(t["trial_id"]) for t in picked]


def select_holdout_finalists(doc: Mapping[str, Any], *, k: int = 2, min_param_dist: float = 0.25) -> list[str]:
    """Greedily select up to K non-redundant valid search trials beating baseline for holdout verification."""
    trials = doc.get("trials") or []
    valid_train = [t for t in trials if t.get("constraints_ok") and t.get("role") in ("baseline", "search")]
    baseline = next((t for t in valid_train if t.get("role") == "baseline"), None)
    eligible = [(idx, t) for idx, t in enumerate(trials) if t.get("role") == "search" and t.get("constraints_ok") and _beats_training_baseline(doc, t, baseline)]
    eligible.sort(key=lambda p: (1 if p[1].get("badge") in ("best", "pareto", "pass") else 0, primary_scalar_score(p[1]) or float("-inf"), -p[0]), reverse=True)
    geom = compute_param_geometry(valid_train, search_space=doc.get("frozen_search_space") or doc.get("last_search_space"))
    return _pick_diverse_trials(eligible, geom, k=max(1, int(k)), min_param_dist=min_param_dist)


def _infer_posteriors_for_doc(doc: Mapping[str, Any], valid_train: Sequence[tuple[int, Mapping[str, Any]]]) -> dict[str, tuple[float, float]] | None:
    space = doc.get("frozen_search_space") or doc.get("last_search_space")
    if doc.get("outcome_kind") != "scalar" or not isinstance(space, Mapping) or not space or len(valid_train) < 2:
        return None
    from ._gp import CardPriorMatrix, GPTrainData, SpaceCodec, fit_model_a_cal, import_numpy
    from .cards import calibrate_card_prior, card_effect_for_objective, compute_psi_matrix, validate_and_filter_cards

    np, codec = import_numpy(), SpaceCodec(space)
    all_tr = sorted([t for t in (doc.get("trials") or []) if t.get("role") in ("baseline", "search")], key=lambda t: 0 if t.get("role") == "baseline" else 1)
    rows = [(str(t["trial_id"]), enc, sc if bool(t.get("constraints_ok")) else None, bool(t.get("constraints_ok")) and sc is not None) for t in all_tr if (enc := codec.encode_point(extract_effective_params(t))) is not None for sc in (primary_scalar_score(t),)]
    if sum(1 for r in rows if r[3]) < 2:
        return None
    u_tr = np.asarray([r[1][0] for r in rows], dtype=float).reshape(len(rows), len(codec.num_names))
    c_tr = np.asarray([r[1][1] for r in rows], dtype=int).reshape(len(rows), len(codec.cat_names))
    spec = next((o for o in (doc.get("objective_spec") or []) if isinstance(o, Mapping) and o.get("kind") == "scalar"), {})
    obj_key = str(spec.get("key") or spec.get("label") or "primary")
    valid_cards, _ = validate_and_filter_cards(list(doc.get("belief_cards") or []), space, objective_keys=[obj_key])
    used = [c for c in valid_cards if c.status == "active" and card_effect_for_objective(c, obj_key, single_objective=True) is not None]
    prior = None
    if used:
        cal = [calibrate_card_prior(c, obj_key if obj_key in c.effects else next(iter(c.effects))) for c in used]
        prior = CardPriorMatrix(tuple(c.id for c in used), compute_psi_matrix(used, codec, u_tr, c_tr, u_tr[0:1], c_tr[0:1]), tuple(d for d, _ in cal), tuple(t for _, t in cal))
    mdl = fit_model_a_cal(GPTrainData(u_tr, c_tr, [r[2] for r in rows], codec.dim, [r[3] for r in rows]), prior)
    mu_tr, sig_tr = mdl.predict_train()
    return {rows[i][0]: (float(mu_tr[i]) * mdl.y_std + mdl.y_mu, float(sig_tr[i]) * mdl.y_std) for i in range(len(rows))}


def select_post_lcb_finalists(
    doc: Mapping[str, Any], *, posterior_by_trial: Mapping[str, tuple[float, float]] | None = None,
    k: int = 2, min_param_dist: float = 0.25, kappa: float = 0.5,
) -> PostLCBSelection:
    """Rank valid training trials by PostLCB (mu - kappa*sigma), declare incumbent, and pick Top-K finalists."""
    trials = doc.get("trials") or []
    valid_train = [(idx, t) for idx, t in enumerate(trials) if t.get("constraints_ok") and t.get("role") in ("baseline", "search")]
    if not valid_train:
        return PostLCBSelection(None, [], None, {})
    post_map = posterior_by_trial if posterior_by_trial is not None else _infer_posteriors_for_doc(doc, valid_train)
    lcb_scores: dict[str, float] = {}
    for _, trial in valid_train:
        tid = str(trial["trial_id"])
        if post_map is not None and tid in post_map:
            lcb_scores[tid] = round(float(post_map[tid][0]) - float(kappa) * float(post_map[tid][1]), 6)
        elif (raw := primary_scalar_score(trial)) is not None:
            lcb_scores[tid] = round(raw, 6)
    ranked_all = sorted(valid_train, key=lambda p: (lcb_scores.get(str(p[1]["trial_id"]), float("-inf")), -p[0]), reverse=True)
    declared_incumbent = str(ranked_all[0][1]["trial_id"]) if lcb_scores else None
    raw_scored = [(idx, t, sc) for idx, t in valid_train if (sc := primary_scalar_score(t)) is not None]
    raw_argmax_id = str(max(raw_scored, key=lambda item: (item[2], -item[0]))[1]["trial_id"]) if raw_scored else None
    baseline = next((t for _, t in valid_train if t.get("role") == "baseline"), None)
    eligible = [(idx, t) for idx, t in valid_train if t.get("role") == "search" and _beats_training_baseline(doc, t, baseline)]
    eligible.sort(key=lambda p: (lcb_scores.get(str(p[1]["trial_id"]), float("-inf")), primary_scalar_score(p[1]) or float("-inf"), -p[0]), reverse=True)
    geom = compute_param_geometry([t for _, t in valid_train], search_space=doc.get("frozen_search_space") or doc.get("last_search_space"))
    finalists = _pick_diverse_trials(eligible, geom, k=max(1, int(k)), min_param_dist=min_param_dist, force_second_id=raw_argmax_id)
    return PostLCBSelection(declared_incumbent, finalists, raw_argmax_id, lcb_scores)


def _trailing_stagnant_rounds(trials: Sequence[Mapping[str, Any]]) -> tuple[int, int]:
    best_so_far: float | None = None
    stagnant, n_search = 0, 0
    for trial in trials:
        role = trial.get("role")
        if role == "baseline" and trial.get("constraints_ok"):
            sc = primary_scalar_score(trial)
            best_so_far = sc if (sc is not None and (best_so_far is None or sc > best_so_far)) else best_so_far
            continue
        if role != "search":
            continue
        n_search += 1
        sc = primary_scalar_score(trial) if trial.get("constraints_ok") else None
        if sc is not None and (best_so_far is None or sc > best_so_far):
            best_so_far, stagnant = sc, 0
        else:
            stagnant += 1
    return n_search, stagnant


def _find_untested_high_priority_cards(active_cards: Sequence[Any], tested_ids: set[str]) -> tuple[str, ...]:
    untested: list[str] = []
    for card in active_cards:
        cid = str(card["id"]) if isinstance(card, Mapping) else str(getattr(card, "id", ""))
        status = str(card.get("status", "active")) if isinstance(card, Mapping) else str(getattr(card, "status", "active"))
        source = str(card.get("source", "")) if isinstance(card, Mapping) else str(getattr(card, "source", ""))
        effects = card.get("effects") if isinstance(card, Mapping) else getattr(card, "effects", {})
        if not cid or status != "active" or cid in tested_ids or source not in ("measured", "documentation") or not isinstance(effects, Mapping):
            continue
        has_hp = any(
            (e.get("direction") if isinstance(e, Mapping) else getattr(e, "direction", None)) == "up"
            and (e.get("confidence") if isinstance(e, Mapping) else getattr(e, "confidence", None)) in ("high", "medium")
            for e in effects.values()
        )
        if has_hp:
            untested.append(cid)
    return tuple(untested)


def evaluate_advisory_stop(
    doc: Mapping[str, Any],
    *,
    max_ei: float | None = None,
    y_scale: float | None = None,
    active_cards: Sequence[Any] = (),
    tested_card_ids: Sequence[str] = (),
) -> AdvisoryStopDecision:
    """Evaluate advisory early stopping (n>=6, 3 stagnant rounds, max_ei<0.02*s_y, no untested high-priority card)."""
    n_search, stagnant = _trailing_stagnant_rounds(doc.get("trials") or [])
    untested_hp = _find_untested_high_priority_cards(active_cards, set(tested_card_ids))
    ei_thr = (0.02 * float(y_scale)) if (y_scale is not None and _is_real_number(y_scale) and float(y_scale) > 0.0) else None
    ei_low = max_ei is not None and ei_thr is not None and _is_real_number(max_ei) and float(max_ei) < ei_thr
    should_stop = n_search >= 6 and stagnant >= 3 and ei_low and not untested_hp
    reason = f"advisory stop: {n_search} search trials, {stagnant} stagnant rounds, max_ei={float(max_ei):.4g} < {ei_thr:.4g}" if (should_stop and max_ei is not None and ei_thr is not None) else None
    return AdvisoryStopDecision(should_stop, reason, stagnant, max_ei, ei_thr, untested_hp)


def relative_scalar_gain(baseline_trial: Mapping[str, Any] | None, best_trial: Mapping[str, Any]) -> float | None:
    """Compute signed relative improvement over baseline, returning 0.0 when no baseline exists."""
    best_score = primary_scalar_score(best_trial)
    if best_score is None:
        return None
    if baseline_trial is None:
        return 0.0
    base_score = primary_scalar_score(baseline_trial)
    return 0.0 if base_score is None else (best_score - base_score) / max(abs(base_score), 1.0)


def evaluate_holdout_outcome(
    doc: Mapping[str, Any], resolve_run_dir: Callable[[str], Path | None], *, key_file_glob: str | None, key_columns: Sequence[str] | None
) -> HoldoutEvalResult:
    """Verify single or Top-K holdout challengers with filtered McNemar and Holm-Bonferroni FWER."""
    callbacks = {"rel_gain": relative_scalar_gain, "score_fn": primary_scalar_score, "vec_fn": trial_objective_vector, "dom_fn": dominates_vector}
    return run_holdout_evaluation(doc, resolve_run_dir, callbacks, key_file_glob=key_file_glob, key_columns=key_columns)


def evaluate_single_sample_outcome(doc: Mapping[str, Any], best_trials: Sequence[Mapping[str, Any]]) -> tuple[str, float]:
    """Evaluate a study without holdout inputs using verified training search trials."""
    trials = doc.get("trials") or []
    search_trials = [t for t in trials if t.get("role") == "search"]
    if not best_trials:
        return "no_improvement", (-0.5 if (bool(search_trials) and all(not t.get("constraints_ok") for t in search_trials)) else 0.0)
    if doc["outcome_kind"] == "scalar":
        baseline = next((t for t in trials if t.get("role") == "baseline" and t.get("constraints_ok")), None)
        rel = relative_scalar_gain(baseline, best_trials[0])
        return ("no_improvement", 0.0) if (rel is None or rel <= 0.0) else ("single_sample", round(min(0.80, max(0.15, rel / 0.25)), 4))
    return "single_sample", 0.6


def _select_single_scalar_finalist(
    doc: Mapping[str, Any], candidates: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    trials = doc.get("trials") or []
    sel = select_post_lcb_finalists(doc, k=1)
    if sel.finalist_trial_ids:
        winner_id = sel.finalist_trial_ids[0]
        matched = next(
            (t for t in trials if t.get("trial_id") == winner_id and t.get("role") == "search" and t.get("constraints_ok")),
            None,
        )
        if matched is not None:
            return [matched]
    has_baseline = any(t.get("role") == "baseline" and t.get("constraints_ok") for t in trials)
    if has_baseline or not candidates:
        return []
    # Without a recorded baseline, narrow to the single highest PostLCB / scalar-score candidate.
    best = max(
        candidates,
        key=lambda t: (
            sel.post_lcb_scores.get(str(t.get("trial_id") or ""), float("-inf")),
            primary_scalar_score(t) if primary_scalar_score(t) is not None else float("-inf"),
        ),
    )
    return [best]


def collect_study_attribution(doc: Mapping[str, Any], *, winning_source_trial_id: str | None = None) -> StudyAttribution:
    """Collect winning/failed trials, run IDs, and cited experience IDs for honest credit assignment."""
    trials = doc.get("trials") or []
    best_trials: list[dict[str, Any]] = []
    if winning_source_trial_id:
        matched = next((t for t in trials if t.get("trial_id") == winning_source_trial_id and t.get("role") == "search" and t.get("constraints_ok")), None)
        best_trials = [matched] if matched is not None else []
    if not best_trials:
        badge_candidates = [t for t in trials if t.get("role") == "search" and t.get("constraints_ok") and t.get("badge") in ("best", "pareto", "pass")]
        best_trials = (
            _select_single_scalar_finalist(doc, badge_candidates)
            if doc.get("outcome_kind") == "scalar"
            else badge_candidates
        )
    failed_trials = [t for t in trials if not t.get("constraints_ok") or t.get("badge") == "fail"]
    search_cited = list(dict.fromkeys(str(cid) for t in trials if t.get("role") == "search" for cid in (t.get("cited_ids") or []) if str(cid).strip()))
    return StudyAttribution(
        best_trials=best_trials,
        win_runs=list(dict.fromkeys(str(rid) for t in best_trials for rid in (t.get("run_ids") or []))),
        fail_runs=list(dict.fromkeys(str(rid) for t in failed_trials for rid in (t.get("run_ids") or []))),
        win_cited=list(dict.fromkeys(str(cid) for t in best_trials for cid in (t.get("cited_ids") or []))),
        fail_cited=list(dict.fromkeys(str(cid) for t in failed_trials for cid in (t.get("cited_ids") or []))),
        search_cited=search_cited,
    )
