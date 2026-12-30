"""L2 ModelA_Cal belief-card surrogate selector with unconfounded early acquisition, Soft BMA, FB_MixLocalInt, and EHVI/ParEGO."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ._gp import (
    CardPriorMatrix,
    FittedModelACal,
    GPTrainData,
    SpaceCodec,
    check_frozen_search_space,
    check_trial_params_against_frozen,
    fit_model_a_cal,
    import_numpy,
    log_expected_improvement,
    pairwise_sq_dist,
    param_within_spec,
    validate_search_space,
)
from .cards import (
    TAU_FLOOR,
    BeliefCard,
    CardPosterior,
    calibrate_card_prior,
    card_effect_for_objective,
    compute_card_phi,
    compute_psi_matrix,
    validate_and_filter_cards,
)
from .eval import dominates_vector, evaluate_advisory_stop, select_post_lcb_finalists
from .metrics import canonical_param_sig, extract_effective_params

_TRAIN_ROLES: frozenset[str] = frozenset({"baseline", "search"})
_POSITIVE_COUNT_SOURCES: frozenset[str] = frozenset({"table_row_count", "output_count"})
_FAIL_REPULSION_DIST, _FAIL_REPULSION_WEIGHT, _FALLBACK_W1_THRESHOLD = 0.12, 4.0, 0.25
_POOL_LHS_COUNT, _POOL_LOCAL_COUNT = 460, 220
_LOW_CARD_MAX_CHOICES, _LOW_CARD_MAX_INT_SPAN = 3, 2

__all__ = ["check_frozen_search_space", "check_trial_params_against_frozen", "suggest_next_candidates", "validate_search_space"]


@dataclass(frozen=True)
class _ObjSpec:
    key: str
    direction: str
    source: str


@dataclass(frozen=True)
class _TrainState:
    u_train: Any
    c_train: Any
    trial_ids: tuple[str, ...]
    roles: tuple[str, ...]
    y_by_obj: dict[str, list[float | None]]
    valid_by_obj: dict[str, list[bool]]
    noise_floor_by_obj: dict[str, float]
    fail_indices: tuple[int, ...]
    seen_sigs: frozenset[str]


def _extract_objectives(doc: Mapping[str, Any]) -> list[_ObjSpec]:
    specs = [
        _ObjSpec(str(item.get("key") or item.get("label") or "primary"), "min" if item.get("direction") == "min" else "max", str(item.get("source") or ""))
        for item in (doc.get("objective_spec") or [])
        if isinstance(item, Mapping) and item.get("kind") == "scalar"
    ]
    return specs or [_ObjSpec("primary", "max", "")]


def _batch_within_run_var(outcome: Mapping[str, Any], trial: Mapping[str, Any]) -> float | None:
    per_run = outcome.get("per_run_values")
    if isinstance(per_run, Sequence) and not isinstance(per_run, (str, bytes)) and len(per_run) >= 2:
        nums = [float(v) for v in per_run if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))]
        if len(nums) >= 2:
            mean = sum(nums) / len(nums)
            return sum((x - mean) ** 2 for x in nums) / ((len(nums) - 1) * len(nums))
    for src in (outcome, trial):
        raw_var = src.get("within_run_var")
        if isinstance(raw_var, (int, float)) and not isinstance(raw_var, bool) and math.isfinite(float(raw_var)) and float(raw_var) >= 0.0:
            return float(raw_var)
    return None


def _outcome_value_and_var(trial: Mapping[str, Any], spec: _ObjSpec) -> tuple[float | None, float | None]:
    by_key = {str(o.get("key") or o.get("label")): o for o in (trial.get("outcomes") or []) if isinstance(o, Mapping) and o.get("kind") == "scalar"}
    out = by_key.get(spec.key) or (next(iter(by_key.values())) if len(by_key) == 1 else None)
    if out is None:
        return None, None
    raw = out.get("value")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(float(raw)):
        return None, None
    return (-float(raw) if spec.direction == "min" else float(raw)), _batch_within_run_var(out, trial)


def _collect_training_state(doc: Mapping[str, Any], codec: SpaceCodec, search_space: Mapping[str, Mapping[str, Any]], objectives: Sequence[_ObjSpec]) -> _TrainState:
    np = import_numpy()
    ordered = sorted([t for t in (doc.get("trials") or []) if t.get("role") in _TRAIN_ROLES], key=lambda t: 0 if t.get("role") == "baseline" else 1)
    u_rows, c_rows, tids, roles, fail_idxs, seen_sigs, base_pos = [], [], [], [], [], set(), {}
    y_by_obj: dict[str, list[float | None]] = {o.key: [] for o in objectives}
    valid_by_obj: dict[str, list[bool]] = {o.key: [] for o in objectives}
    vars_by_obj: dict[str, list[float]] = {o.key: [] for o in objectives}
    for trial in ordered:
        eff = extract_effective_params(trial)
        if len(sub := {k: eff[k] for k in search_space if k in eff}) == len(search_space):
            seen_sigs.add(canonical_param_sig("", sub, {}))
        if (enc := codec.encode_point(eff)) is None:
            continue
        row_idx, role, ok_trial = len(u_rows), str(trial.get("role") or "search"), bool(trial.get("constraints_ok"))
        u_rows.append(enc[0])
        c_rows.append(enc[1])
        tids.append(str(trial.get("trial_id") or f"t{row_idx}"))
        roles.append(role)
        any_failed = not ok_trial
        for spec in objectives:
            val, wvar = _outcome_value_and_var(trial, spec)
            if role == "baseline" and ok_trial and val is not None and val > 0.0:
                base_pos[spec.key] = True
            zero_bad = spec.direction == "max" and spec.source in _POSITIVE_COUNT_SOURCES and base_pos.get(spec.key, False) and val is not None and val <= 0.0
            ok_obj = ok_trial and val is not None and not zero_bad
            y_by_obj[spec.key].append(val if ok_obj else None)
            valid_by_obj[spec.key].append(ok_obj)
            if ok_obj and wvar is not None:
                vars_by_obj[spec.key].append(wvar)
            any_failed = any_failed or not ok_obj
        if any_failed:
            fail_idxs.append(row_idx)
    return _TrainState(
        np.asarray(u_rows, dtype=float).reshape(len(u_rows), len(codec.num_names)),
        np.asarray(c_rows, dtype=int).reshape(len(c_rows), len(codec.cat_names)),
        tuple(tids), tuple(roles), y_by_obj, valid_by_obj,
        {k: (sum(vs) / len(vs)) if vs else 0.0 for k, vs in vars_by_obj.items()}, tuple(fail_idxs), frozenset(seen_sigs),
    )


def _fit_objective_model(codec: SpaceCodec, state: _TrainState, spec: _ObjSpec, active_cards: Sequence[BeliefCard], *, single_objective: bool) -> tuple[FittedModelACal, list[BeliefCard]]:
    used_cards = [c for c in active_cards if card_effect_for_objective(c, spec.key, single_objective=single_objective) is not None]
    cal = [calibrate_card_prior(c, spec.key if spec.key in c.effects else next(iter(c.effects))) for c in used_cards]
    raw_var_floor = state.noise_floor_by_obj.get(spec.key, 0.0)
    valid_vals = [float(v) for v, ok in zip(state.y_by_obj[spec.key], state.valid_by_obj[spec.key], strict=True) if ok and v is not None]
    y_ref = valid_vals[0] if valid_vals else 1.0
    std_est = math.sqrt(sum((v - sum(valid_vals) / len(valid_vals)) ** 2 for v in valid_vals) / len(valid_vals)) if len(valid_vals) >= 2 else 0.0
    scale_est = max(std_est, 0.05 * abs(y_ref), 1e-6)
    train_data = GPTrainData(state.u_train, state.c_train, state.y_by_obj[spec.key], codec.dim, state.valid_by_obj[spec.key], (raw_var_floor / (scale_est * scale_est)) if raw_var_floor > 0.0 else 0.0)
    if not used_cards or int(state.u_train.shape[0]) == 0:
        return fit_model_a_cal(train_data), []
    psi_tr = compute_psi_matrix(used_cards, codec, state.u_train, state.c_train, state.u_train[0:1], state.c_train[0:1])
    return fit_model_a_cal(train_data, CardPriorMatrix(tuple(c.id for c in used_cards), psi_tr, tuple(d for d, _ in cal), tuple(t for _, t in cal))), used_cards


def _sample_region_points(codec: SpaceCodec, region: Mapping[str, list[Any]], anchor: tuple[Any, Any], n_points: int, rng: Any) -> tuple[Any, Any]:
    np = import_numpy()
    u_mat, c_mat = np.repeat(anchor[0].reshape(1, -1), n_points, axis=0), np.repeat(anchor[1].reshape(1, -1), n_points, axis=0)
    num_idx, cat_idx = {n: i for i, n in enumerate(codec.num_names)}, {n: i for i, n in enumerate(codec.cat_names)}
    num_bounds: list[tuple[int, float, float]] = []
    for name, vals in region.items():
        if name in num_idx and len(vals) == 2:
            col = num_idx[name]
            lo, hi = codec.encode_numeric_value(name, min(float(vals[0]), float(vals[1]))), codec.encode_numeric_value(name, max(float(vals[0]), float(vals[1])))
            num_bounds.append((col, lo, hi))
            u_mat[0, col] = 0.5 * (lo + hi)
            u_mat[1:, col] = rng.uniform(lo, hi, size=n_points - 1) if n_points > 1 else u_mat[1:, col]
        elif name in cat_idx:
            allowed = [i for i, ch in enumerate(codec.space[name]["choices"]) if any((isinstance(v, bool) == isinstance(ch, bool)) and v == ch for v in vals)]
            if allowed:
                c_mat[:, cat_idx[name]] = rng.choice(allowed, size=n_points)
    # For 2-axis numeric cards, seed coordinated quantile pairs so coupled bounds move jointly rather than asymmetrically.
    if len(region) == 2 and len(num_bounds) == 2 and n_points >= 5:
        (c0, lo0, hi0), (c1, lo1, hi1) = num_bounds
        for row_i, (q0, q1) in enumerate(((0.25, 0.75), (0.75, 0.25), (0.25, 0.25), (0.75, 0.75)), start=1):
            u_mat[row_i, c0], u_mat[row_i, c1] = lo0 + q0 * (hi0 - lo0), lo1 + q1 * (hi1 - lo1)
    return u_mat, c_mat


def _intersect_regions(reg_a: Mapping[str, list[Any]], reg_b: Mapping[str, list[Any]], search_space: Mapping[str, Mapping[str, Any]]) -> dict[str, list[Any]] | None:
    merged = {k: list(v) for k, v in reg_a.items()}
    for name, vals in reg_b.items():
        if name not in merged:
            merged[name] = list(vals)
        elif str(search_space[name]["type"]).lower() in ("float", "int"):
            lo = max(min(float(merged[name][0]), float(merged[name][1])), min(float(vals[0]), float(vals[1])))
            hi = min(max(float(merged[name][0]), float(merged[name][1])), max(float(vals[0]), float(vals[1])))
            if lo > hi + 1e-12:
                return None
            merged[name] = [lo, hi]
        else:
            inter = [v for v in merged[name] if any((isinstance(v, bool) == isinstance(b, bool)) and v == b for b in vals)]
            if not inter:
                return None
            merged[name] = inter
    return merged


def _merge_compatible_cards(positive: Sequence[BeliefCard], search_space: Mapping[str, Mapping[str, Any]]) -> dict[str, list[Any]]:
    combined: dict[str, list[Any]] = dict(positive[0].region)
    for card in positive[1:]:
        next_comb = _intersect_regions(combined, card.region, search_space)
        if next_comb is not None:
            combined = next_comb
    return combined


def _sample_card_candidates(
    codec: SpaceCodec,
    positive: Sequence[BeliefCard],
    anchor: tuple[Any, Any],
    rng: Any,
    tested_card_ids: frozenset[str] = frozenset(),
) -> list[tuple[Any, Any, list[str]]]:
    u_anc, c_anc = anchor[0].reshape(1, -1), anchor[1].reshape(1, -1)
    parts: list[tuple[Any, Any, list[str]]] = []
    for card in positive:
        # Allow Tier-0 unconfounded probes for 1-2 axis coupled cards not yet satisfied by x_inc; route 3-axis cards to Tier-1.
        actionable = 1 <= len(card.region) <= 2 and float(compute_card_phi(card, codec, u_anc, c_anc)[0]) < 0.9
        if actionable:
            tag = "card_center_untested" if card.id not in tested_card_ids else "card_center"
        else:
            tag = "card_intersection"
        parts.append((*_sample_region_points(codec, card.region, anchor, 8, rng), [tag] * 8))
    for i in range(len(positive)):
        for j in range(i + 1, len(positive)):
            if (inter := _intersect_regions(positive[i].region, positive[j].region, codec.space)) is not None:
                parts.append((*_sample_region_points(codec, inter, anchor, 6, rng), ["card_intersection"] * 6))
    if len(positive) >= 3:
        parts.append((*_sample_region_points(codec, _merge_compatible_cards(positive, codec.space), anchor, 12, rng), ["card_intersection"] * 12))
    return parts


def _low_cardinality_levels(spec: Mapping[str, Any]) -> list[Any]:
    """Return declared levels for bool/categorical (2<=K<=3) or small-span int (hi-lo<=2) axes."""
    kind = str(spec.get("type") or "").lower()
    if kind == "categorical":
        choices = list(spec.get("choices") or [])
        return choices if 2 <= len(choices) <= _LOW_CARD_MAX_CHOICES else []
    if kind == "int":
        lo, hi, step = int(spec["low"]), int(spec["high"]), max(1, int(spec.get("step") or 1))
        if hi - lo <= _LOW_CARD_MAX_INT_SPAN:
            levels = list(range(lo, hi + 1, step))
            return levels if 2 <= len(levels) <= _LOW_CARD_MAX_CHOICES else []
    return []


def _value_matches_region(val: Any, region_vals: Sequence[Any], spec: Mapping[str, Any]) -> bool:
    if str(spec.get("type") or "").lower() in ("float", "int") and len(region_vals) == 2:
        lo, hi = min(float(region_vals[0]), float(region_vals[1])), max(float(region_vals[0]), float(region_vals[1]))
        return lo - 1e-12 <= float(val) <= hi + 1e-12
    return any((isinstance(val, bool) == isinstance(r, bool)) and val == r for r in region_vals)


def _card_objective_keys(card: BeliefCard, primary_key: str, *, single_obj: bool) -> list[str]:
    if not single_obj:
        return list(card.effects)
    if card_effect_for_objective(card, primary_key, single_objective=True) is None:
        return []
    return [primary_key if primary_key in card.effects else next(iter(card.effects))]


def _discrete_level_support(
    axis: str,
    level: Any,
    anchor_params: Mapping[str, Any],
    active_cards: Sequence[BeliefCard],
    ctx: tuple[str, bool, Mapping[str, Mapping[str, Any]]],
) -> int | None:
    """Rank an unobserved discrete level (None=ruled out by negative card, 2=positive card, 1=neutral)."""
    primary_key, single_obj, space = ctx
    has_pos, has_soft_neg = False, False
    for card in active_cards:
        if axis not in card.region or not _value_matches_region(level, card.region[axis], space[axis]):
            continue
        if not all(_value_matches_region(anchor_params[k], vals, space[k]) for k, vals in card.region.items() if k != axis and k in anchor_params):
            continue
        obj_keys = _card_objective_keys(card, primary_key, single_obj=single_obj)
        if not obj_keys:
            continue
        cal = [calibrate_card_prior(card, k) for k in obj_keys]
        if all(d < 0.0 and tau <= TAU_FLOOR for d, tau in cal):
            return None
        has_pos = has_pos or any(d > 0.0 for d, _ in cal)
        has_soft_neg = has_soft_neg or (not any(d > 0.0 for d, _ in cal) and any(d < 0.0 for d, _ in cal))
    return None if (has_soft_neg and not has_pos) else (2 if has_pos else 1)


def _observed_axis_levels(codec: SpaceCodec, state: _TrainState) -> dict[str, list[Any]]:
    # Include both valid and failed rows so a crashing discrete level is tried at most once rather than repeatedly probed.
    n_rows = int(state.u_train.shape[0])
    num_idx, cat_idx = {n: i for i, n in enumerate(codec.num_names)}, {n: i for i, n in enumerate(codec.cat_names)}
    observed: dict[str, list[Any]] = {}
    for name, spec in codec.space.items():
        if not _low_cardinality_levels(spec):
            continue
        if name in cat_idx:
            col, choices = cat_idx[name], list(spec["choices"])
            observed[name] = [choices[int(state.c_train[r, col])] for r in range(n_rows) if 0 <= int(state.c_train[r, col]) < len(choices)]
        elif name in num_idx:
            col = num_idx[name]
            observed[name] = [codec.decode_numeric_value(name, float(state.u_train[r, col])) for r in range(n_rows)]
    return observed


def _sample_unobserved_discrete_probes(
    codec: SpaceCodec,
    state: _TrainState,
    active_cards: Sequence[BeliefCard],
    anchor: tuple[Any, Any],
    opts: Mapping[str, Any],
) -> tuple[Any, Any, list[str]]:
    """Build unconfounded single-axis probes {**x_inc, axis: v} for low-cardinality levels with zero observations."""
    np = import_numpy()
    pk = str(opts["primary_key"])
    n_valid = sum(1 for ok in state.valid_by_obj[pk] if ok)
    remaining = max(0, int(opts.get("budget_trials") or 12) - sum(1 for r in state.roles if r == "search"))
    if n_valid < 1 or remaining < 2:
        return np.empty((0, len(codec.num_names)), dtype=float), np.empty((0, len(codec.cat_names)), dtype=int), []
    anchor_params = codec.decode_point(anchor[0], anchor[1])
    observed = _observed_axis_levels(codec, state)
    u_rows, c_rows, srcs = [], [], []
    support_ctx = (pk, bool(opts.get("single_objective", True)), codec.space)
    for name, spec in codec.space.items():
        levels = _low_cardinality_levels(spec)
        if not levels:
            continue
        seen_vals = observed.get(name, [])
        for level in levels:
            if any((isinstance(level, bool) == isinstance(sv, bool)) and level == sv for sv in seen_vals):
                continue
            cand = {**anchor_params, name: level}
            if canonical_param_sig("", cand, {}) in state.seen_sigs:
                continue
            support = _discrete_level_support(name, level, anchor_params, active_cards, support_ctx)
            if support is None or (enc := codec.encode_point(cand)) is None:
                continue
            u_rows.append(enc[0])
            c_rows.append(enc[1])
            srcs.append("discrete_probe_supported" if support == 2 else ("discrete_probe" if support == 1 else "discrete_probe_low"))
    return np.asarray(u_rows, dtype=float).reshape(len(u_rows), len(codec.num_names)), np.asarray(c_rows, dtype=int).reshape(len(c_rows), len(codec.cat_names)), srcs


def _discrete_coverage_start(budget_trials: int) -> int:
    # Begin dedicated low-cardinality coverage at mid-search (e.g. trial 5 for budget=12) after early cards + initial global BO jump.
    return min(5, max(2, int(budget_trials) // 2))


def _mutate_axis(codec: SpaceCodec, u_row: Any, c_row: Any, axis: int, rng: Any) -> None:
    np = import_numpy()
    d_num = len(codec.num_names)
    if axis < d_num:
        u_row[axis] = float(np.clip(u_row[axis] + rng.normal(0.0, 0.12 if rng.random() < 0.5 else 0.25), 0.0, 1.0))
        return
    col = axis - d_num
    choices = codec.space[codec.cat_names[col]]["choices"]
    if len(choices) > 1:
        c_row[col] = int(rng.choice([ci for ci in range(len(choices)) if ci != int(c_row[col])]))


def _sample_sparse_local(codec: SpaceCodec, centers_u: Any, centers_c: Any, n_samples: int, rng: Any) -> tuple[Any, Any]:
    """Generate 1-2 axis sparse moves around incumbent centers."""
    np = import_numpy()
    d_num, d_cat = len(codec.num_names), len(codec.cat_names)
    d_tot = d_num + d_cat
    idx = rng.integers(0, max(1, int(centers_u.shape[0])), size=n_samples)
    u_mat = centers_u[idx].copy() if d_num else np.empty((n_samples, 0), dtype=float)
    c_mat = centers_c[idx].copy() if d_cat else np.empty((n_samples, 0), dtype=int)
    if d_tot == 0:
        return u_mat, c_mat
    for row in range(n_samples):
        for ax in rng.choice(d_tot, size=1 if (d_tot == 1 or rng.random() < 0.55) else 2, replace=False):
            _mutate_axis(codec, u_mat[row], c_mat[row], int(ax), rng)
    return u_mat, c_mat


def _encode_proposed(
    codec: SpaceCodec,
    proposed: Sequence[Mapping[str, Any]] | None,
    fallback: Mapping[str, Any],
    positive_cards: Sequence[BeliefCard],
    tested_card_ids: frozenset[str] = frozenset(),
) -> tuple[Any, Any, list[str]]:
    np = import_numpy()
    u_rows, c_rows, srcs = [], [], []
    untested_regions = [set(c.region) for c in positive_cards if 1 <= len(c.region) <= 2 and c.id not in tested_card_ids]
    coupled_regions = [set(c.region) for c in positive_cards if 1 <= len(c.region) <= 2]
    for raw in proposed or ():
        if not isinstance(raw, Mapping) or any(k not in codec.space or not param_within_spec(v, codec.space[k]) for k, v in raw.items()):
            continue
        merged = {**fallback, **raw}
        enc = codec.encode_point(merged)
        if enc is not None:
            u_rows.append(enc[0])
            c_rows.append(enc[1])
            if any(all(merged.get(k) == fallback.get(k) for k in codec.space if k not in reg) for reg in untested_regions):
                srcs.append("llm_proposed_untested")
            elif any(all(merged.get(k) == fallback.get(k) for k in codec.space if k not in reg) for reg in coupled_regions):
                srcs.append("llm_proposed_unconfounded")
            else:
                srcs.append("llm_proposed")
    return np.asarray(u_rows, dtype=float).reshape(len(u_rows), len(codec.num_names)), np.asarray(c_rows, dtype=int).reshape(len(c_rows), len(codec.cat_names)), srcs


def _incumbent_anchor_indices(state: _TrainState, primary_key: str) -> list[int]:
    valid = [(i, float(state.y_by_obj[primary_key][i])) for i in range(int(state.u_train.shape[0])) if state.valid_by_obj[primary_key][i] and state.y_by_obj[primary_key][i] is not None]  # type: ignore[arg-type]: guarded by valid_by_obj
    if not valid:
        return [0] if int(state.u_train.shape[0]) > 0 else []
    valid.sort(key=lambda pair: pair[1], reverse=True)
    return [pair[0] for pair in valid[:2]]


def _build_unified_pool(codec: SpaceCodec, state: _TrainState, active_cards: Sequence[BeliefCard], positive_cards: Sequence[BeliefCard], opts: Mapping[str, Any]) -> tuple[Any, Any, list[str]]:
    np = import_numpy()
    rng, shrink = opts["rng"], bool(opts["shrink_interior"])
    tested_ids: frozenset[str] = frozenset(opts.get("tested_card_ids") or ())
    inc_idxs = _incumbent_anchor_indices(state, str(opts["primary_key"]))
    anchor = (state.u_train[inc_idxs[0]], state.c_train[inc_idxs[0]]) if inc_idxs else (np.full(len(codec.num_names), 0.5, dtype=float), np.zeros(len(codec.cat_names), dtype=int))
    parts = _sample_card_candidates(codec, positive_cards, anchor, rng, tested_ids) if positive_cards else []
    if inc_idxs and int(state.u_train.shape[0]) > 0:
        du, dc, ds = _sample_unobserved_discrete_probes(codec, state, active_cards, anchor, opts)
        if int(du.shape[0]) > 0:
            parts.append((du, dc, ds))
        parts.append((*_sample_sparse_local(codec, state.u_train[inc_idxs], state.c_train[inc_idxs], _POOL_LOCAL_COUNT, rng), ["local_sparse"] * _POOL_LOCAL_COUNT))
    lhs_tag = "lhs_interior" if shrink else "lhs_full"
    parts.append((*codec.sample_lhs(_POOL_LHS_COUNT, rng, bounds=(0.10, 0.90) if shrink else (0.0, 1.0)), [lhs_tag] * _POOL_LHS_COUNT))
    pu, pc, ps = _encode_proposed(codec, opts.get("proposed_candidates"), codec.decode_point(anchor[0], anchor[1]), positive_cards, tested_ids)
    if int(pu.shape[0]) > 0:
        parts.append((pu, pc, ps))
    return np.vstack([p[0] for p in parts]), np.vstack([p[1] for p in parts]), [s for p in parts for s in p[2]]


def _failure_repulsion(codec: SpaceCodec, pool: tuple[Any, Any], state: _TrainState) -> Any:
    np = import_numpy()
    if not state.fail_indices:
        return np.zeros(int(pool[0].shape[0]), dtype=float)
    f_idx = list(state.fail_indices)
    min_d = np.min(np.sqrt(np.maximum(0.0, pairwise_sq_dist(pool[0], pool[1], state.u_train[f_idx], state.c_train[f_idx], codec.dim))), axis=1)
    close = np.maximum(0.0, 1.0 - min_d / _FAIL_REPULSION_DIST)
    return -_FAIL_REPULSION_WEIGHT * (close * close)


def _ehvi_2d_exact(mu1: Any, sig1: Any, mu2: Any, sig2: Any, y_z_mat: Any, ref: tuple[float, float]) -> Any:
    np = import_numpy()
    rows = [y_z_mat[i] for i in range(int(y_z_mat.shape[0]))]
    nd = sorted([p for i, p in enumerate(rows) if not any(dominates_vector(rows[j], p) for j in range(len(rows)) if j != i)], key=lambda r: float(r[0]))
    if not nd:
        return np.zeros(int(mu1.shape[0]), dtype=float)
    front, ehvi = np.asarray(nd, dtype=float).reshape(len(nd), 2), np.zeros(int(mu1.shape[0]), dtype=float)
    for k in range(len(nd)):
        l_k, u_k, y_k = (ref[0] if k == 0 else float(front[k - 1, 0])), float(front[k, 0]), float(front[k, 1])
        ehvi += np.maximum(0.0, np.exp(log_expected_improvement(mu1, sig1, l_k)) - np.exp(log_expected_improvement(mu1, sig1, u_k))) * np.exp(log_expected_improvement(mu2, sig2, y_k))
    return ehvi + np.exp(log_expected_improvement(mu1, sig1, float(front[-1, 0]))) * np.exp(log_expected_improvement(mu2, sig2, ref[1]))


def _hv_3d_exact(pts: Sequence[Sequence[float]], ref: Sequence[float]) -> float:
    valid = sorted([p for p in pts if p[0] > ref[0] and p[1] > ref[1] and p[2] > ref[2]], key=lambda p: p[2], reverse=True)
    hv, active_2d = 0.0, []
    for idx, p in enumerate(valid):
        active_2d.append((p[0], p[1]))
        dz = p[2] - (valid[idx + 1][2] if idx + 1 < len(valid) else ref[2])
        if dz <= 0.0:
            continue
        area, max_y = 0.0, ref[1]
        for qx, qy in sorted(active_2d, key=lambda q: q[0], reverse=True):
            if qy > max_y:
                area, max_y = area + (qx - ref[0]) * (qy - max_y), qy
        hv += area * dz
    return hv


def _parego_log_ei(mu_list: Sequence[Any], sig_list: Sequence[Any], y_z_mat: Any, rng: Any) -> Any:
    np = import_numpy()
    weights = rng.dirichlet(np.ones(len(mu_list), dtype=float))
    w_tr = y_z_mat * weights[None, :]
    scal_tr = np.min(w_tr, axis=1) + 0.05 * np.sum(w_tr, axis=1)
    mu_mat, sig_mat = np.column_stack(mu_list) * weights[None, :], np.column_stack(sig_list) * weights[None, :]
    rows, min_idx = np.arange(int(mu_mat.shape[0])), np.argmin(mu_mat, axis=1)
    mu_s = mu_mat[rows, min_idx] + 0.05 * np.sum(mu_mat, axis=1)
    var_s = sig_mat[rows, min_idx] ** 2 + (0.05 ** 2) * np.sum(sig_mat * sig_mat, axis=1)
    return log_expected_improvement(mu_s, np.sqrt(np.maximum(1e-9, var_s)), float(np.max(scal_tr)) if len(scal_tr) else 0.0)


def _score_multi_objective(models: Sequence[FittedModelACal], preds: Sequence[tuple[Any, Any]], rng: Any) -> tuple[Any, float]:
    np = import_numpy()
    m_obj, mu_list, sig_list = len(models), [p[0] for p in preds], [p[1] for p in preds]
    y_z_mat = np.column_stack([m.predict_train()[0] for m in models]) if int(models[0].u_orig.shape[0]) > 0 else np.empty((0, m_obj), dtype=float)
    parego = _parego_log_ei(mu_list, sig_list, y_z_mat, rng)
    max_ei_est = float(np.exp(np.clip(float(np.max(parego)), -30.0, 10.0))) if len(parego) else 0.0
    if int(y_z_mat.shape[0]) == 0 or m_obj > 3:
        return parego, max_ei_est
    ref = tuple(float(np.min(y_z_mat[:, j])) - 0.5 for j in range(m_obj))
    if m_obj == 2:
        ehvi = _ehvi_2d_exact(mu_list[0], sig_list[0], mu_list[1], sig_list[1], y_z_mat, (ref[0], ref[1]))
        return (np.log(np.maximum(1e-300, ehvi)), float(np.max(ehvi))) if float(np.max(ehvi)) > 1e-12 else (parego, max_ei_est)
    nd_3d = [tuple(float(v) for v in y_z_mat[i]) for i in range(int(y_z_mat.shape[0])) if not any(dominates_vector(y_z_mat[j], y_z_mat[i]) for j in range(int(y_z_mat.shape[0])) if j != i)]
    base_hv, z_draws = _hv_3d_exact(nd_3d, ref), rng.normal(0.0, 1.0, size=(24, 3))
    mc_ehvi = np.asarray([
        sum(max(0.0, _hv_3d_exact([*nd_3d, (float(mu_list[0][i] + sig_list[0][i] * z[0]), float(mu_list[1][i] + sig_list[1][i] * z[1]), float(mu_list[2][i] + sig_list[2][i] * z[2]))], ref) - base_hv) for z in z_draws) / len(z_draws)
        for i in range(int(mu_list[0].shape[0]))
    ], dtype=float)
    return (np.log(np.maximum(1e-300, mc_ehvi)), float(np.max(mc_ehvi))) if float(np.max(mc_ehvi)) > 1e-12 else (parego, max_ei_est)


def _select_top3_from_pool(codec: SpaceCodec, pool: tuple[Any, Any, list[str]], scores: Any, state: _TrainState, tier_masks: Sequence[Any] = ()) -> list[tuple[int, dict[str, Any], float]]:
    np = import_numpy()
    u_pool, c_pool, _ = pool
    ranked, picked, blocked = np.argsort(-scores), [], set(state.seen_sigs)
    for mask in [*tier_masks, None]:
        tier_idxs = [int(i) for i in ranked if mask is None or bool(mask[int(i)])]
        for idx in tier_idxs:
            cand = codec.decode_point(u_pool[idx], c_pool[idx])
            if (sig := canonical_param_sig("", cand, {})) in blocked:
                continue
            blocked.add(sig)
            picked.append((idx, cand, float(scores[idx])))
            if len(picked) >= 3:
                return picked
    return picked


def _build_card_posteriors(codec: SpaceCodec, state: _TrainState, fitted_by_obj: Mapping[str, tuple[FittedModelACal, list[BeliefCard]]], selected_params: Mapping[str, Any]) -> list[dict[str, Any]]:
    np = import_numpy()
    enc = codec.encode_point(selected_params) if selected_params else None
    u_sel = np.asarray([enc[0]], dtype=float) if enc else None
    c_sel = np.asarray([enc[1]], dtype=int) if enc else None
    out: list[dict[str, Any]] = []
    for obj_key, (model, used_cards) in fitted_by_obj.items():
        if not used_cards:
            continue
        psi_sel = compute_psi_matrix(used_cards, codec, u_sel, c_sel, state.u_train[0:1], state.c_train[0:1])[0] if (u_sel is not None and c_sel is not None and int(state.u_train.shape[0]) > 0) else None
        out.extend(
            CardPosterior(
                card_id=card.id, objective_key=obj_key, prior_delta=round(float(model.prior_deltas[i]), 6), prior_tau=round(float(model.prior_taus[i]), 6),
                post_mean=round(float(model.beta_post_mean[i]), 6), post_std=round(float(model.beta_post_std[i]), 6),
                psi_at_selected=round(float(psi_sel[i]), 6) if psi_sel is not None else None,
            ).model_dump()
            for i, card in enumerate(used_cards)
        )
    return out


def _find_tested_card_ids(codec: SpaceCodec, state: _TrainState, active_cards: Sequence[BeliefCard], *, threshold: float = 0.5) -> tuple[str, ...]:
    search_rows = [i for i, role in enumerate(state.roles) if role == "search"]
    if not search_rows or not active_cards:
        return ()
    u_s, c_s = state.u_train[search_rows], state.c_train[search_rows]
    return tuple(c.id for c in active_cards if float(compute_card_phi(c, codec, u_s, c_s).max()) >= threshold)


def _format_top3_audit(codec: SpaceCodec, top3: Sequence[tuple[int, dict[str, Any], float]], pool: tuple[Any, Any, list[str]], state: _TrainState, preds_by_obj: Mapping[str, tuple[Any, Any, FittedModelACal]]) -> list[dict[str, Any]]:
    np = import_numpy()
    u_pool, c_pool, sources = pool
    obj_keys, is_multi, audit = list(preds_by_obj.keys()), len(preds_by_obj) > 1, []
    for rank, (idx, params, acq_val) in enumerate(top3, start=1):
        min_d = round(float(np.min(np.sqrt(np.maximum(0.0, pairwise_sq_dist(u_pool[idx : idx + 1], c_pool[idx : idx + 1], state.u_train, state.c_train, codec.dim))))), 4) if int(state.u_train.shape[0]) > 0 else 1.0
        entry: dict[str, Any] = {"rank": rank, "source": sources[idx], "params": params, "acquisition_score": round(acq_val, 6), "min_dist_to_seen": min_d}
        if not obj_keys:
            entry["pred_mean"], entry["pred_std"] = None, None
        elif is_multi:
            entry["pred_means"] = {k: round(float(preds_by_obj[k][0][idx]) * preds_by_obj[k][2].y_std + preds_by_obj[k][2].y_mu, 4) for k in obj_keys}
            entry["pred_stds"] = {k: round(float(preds_by_obj[k][1][idx]) * preds_by_obj[k][2].y_std, 4) for k in obj_keys}
        else:
            mu_a, sig_a, mdl = preds_by_obj[obj_keys[0]]
            entry["pred_mean"], entry["pred_std"] = round(float(mu_a[idx]) * mdl.y_std + mdl.y_mu, 4), round(float(sig_a[idx]) * mdl.y_std, 4)
        audit.append(entry)
    return audit


def _select_zero_trial_suggestion(codec: SpaceCodec, active_cards: Sequence[BeliefCard], positive_cards: Sequence[BeliefCard], rejected_cards: list[dict[str, str]], opts: Mapping[str, Any]) -> dict[str, Any]:
    np = import_numpy()
    pk = str(opts["primary_key"])
    empty = _TrainState(np.empty((0, len(codec.num_names)), dtype=float), np.empty((0, len(codec.cat_names)), dtype=int), (), (), {pk: []}, {pk: []}, {}, (), frozenset())
    pool = _build_unified_pool(codec, empty, active_cards, positive_cards, {**opts, "shrink_interior": not positive_cards})
    d_center = np.sum((pool[0] - 0.5) ** 2, axis=1) if len(codec.num_names) else np.zeros(int(pool[0].shape[0]), dtype=float)
    scores = -d_center + 2.0 * np.asarray([s in ("card_intersection", "card_center", "card_center_untested") for s in pool[2]], dtype=float)
    audit = _format_top3_audit(codec, _select_top3_from_pool(codec, pool, scores, empty), pool, empty, {})
    selected = audit[0]["params"] if audit else {}
    return {"selected_params": selected, "params": selected, "top3_audit": audit, "candidates": audit, "gate_weight": 1.0 if positive_cards else 0.0, "gate_weights_by_objective": {pk: 1.0 if positive_cards else 0.0}, "card_posteriors": [], "rejected_cards": rejected_cards, "stop_recommended": False, "stop_reason": None, "declared_incumbent_trial_id": None, "mode": "initial_interior", "direction": opts["direction_label"], "trial_count_replayed": 0, "gp_hyperparams": None}


def _discrete_probe_tiers(pool_sources: Sequence[str]) -> list[Any]:
    np = import_numpy()
    # Only positively backed discrete probes may preempt GP/EI; neutral probes compete fairly in the unified pool.
    if any(s == "discrete_probe_supported" for s in pool_sources):
        return [np.asarray([s == "discrete_probe_supported" for s in pool_sources], dtype=bool)]
    return []


def _early_unconfounded_tiers(
    pool_sources: Sequence[str],
    n_obs: int,
    has_positive_cards: bool,
    gate_weight: float,
    *,
    coverage_start: int = 5,
    budget_trials: int = 12,
) -> list[Any]:
    np = import_numpy()
    disc_tiers = _discrete_probe_tiers(pool_sources)
    if not has_positive_cards or gate_weight < _FALLBACK_W1_THRESHOLD:
        return disc_tiers if n_obs >= coverage_start else []
    if n_obs > 3:
        # Give newly formed, untested 1-2 axis positive cards one unconfounded test before high-D LHS can hijack their prior boost,
        # while reserving the final exploitation rounds strictly for unconstrained full-pool LogEI.
        untested_mask = np.asarray([s in ("card_center_untested", "llm_proposed_untested") for s in pool_sources], dtype=bool)
        allow_mid_card = n_obs <= max(6, int(budget_trials) - 3)
        tiers: list[Any] = []
        if allow_mid_card and bool(np.any(untested_mask)):
            tiers.append(untested_mask)
        if disc_tiers and n_obs >= coverage_start:
            tiers.extend(disc_tiers)
        return tiers
    card_tiers = [
        np.asarray([s in ("card_center_untested", "card_center", "llm_proposed_untested", "llm_proposed_unconfounded") for s in pool_sources], dtype=bool),
        np.asarray([s == "card_intersection" for s in pool_sources], dtype=bool),
        np.asarray([s in ("local_sparse", "llm_proposed") for s in pool_sources], dtype=bool),
    ]
    if disc_tiers and n_obs >= 2:
        return [card_tiers[0], card_tiers[1], *disc_tiers, card_tiers[2]]
    return card_tiers


def _compute_single_obj_scores(
    codec: SpaceCodec,
    pool: tuple[Any, Any, list[str]],
    state: _TrainState,
    model: FittedModelACal,
    preds: tuple[Any, Any],
    *,
    schedule: tuple[int, int] = (5, 12),
) -> tuple[Any, list[Any], str, float]:
    np = import_numpy()
    coverage_start, budget_trials = schedule
    mu, sig, n_obs = preds[0], preds[1], int(state.u_train.shape[0])
    repel = _failure_repulsion(codec, (pool[0], pool[1]), state)
    log_ei = log_expected_improvement(mu, sig, model.y_best_z)
    max_ei_raw = float(np.exp(np.clip(float(np.max(log_ei)), -30.0, 10.0))) * model.y_std if len(log_ei) else 0.0
    if model.card_ids and model.gate_weight >= _FALLBACK_W1_THRESHOLD:
        has_pos = any(d > 0.0 for d in model.prior_deltas)
        tiers = _early_unconfounded_tiers(pool[2], n_obs, has_pos, model.gate_weight, coverage_start=coverage_start, budget_trials=budget_trials)
        return log_ei + repel, tiers, "model_a_cal", max_ei_raw
    disc_tiers = _discrete_probe_tiers(pool[2]) if n_obs >= coverage_start else []
    # FB_MixLocalInt cardless/low-gate fallback: maximin interior at n in {1,3}, local 1-2 axis on even rounds.
    if n_obs in (1, 3):
        min_d = np.min(np.sqrt(np.maximum(0.0, pairwise_sq_dist(pool[0], pool[1], state.u_train, state.c_train, codec.dim))), axis=1)
        interior = np.all((pool[0] >= 0.15) & (pool[0] <= 0.85), axis=1) if pool[0].shape[1] > 0 else np.ones(int(pool[0].shape[0]), dtype=bool)
        return min_d + repel, [*disc_tiers, interior], "cardless_fallback", max_ei_raw
    if n_obs == 2 or (n_obs >= 4 and n_obs % 2 == 0):
        return log_ei + repel, [*disc_tiers, np.asarray([s in ("local_sparse", "llm_proposed") for s in pool[2]], dtype=bool)], "cardless_fallback", max_ei_raw
    return log_ei + repel, disc_tiers, "cardless_fallback", max_ei_raw


def _finalize_suggestion(doc: Mapping[str, Any], codec: SpaceCodec, state: _TrainState, fitted_by_obj: Mapping[str, tuple[FittedModelACal, list[BeliefCard]]], ctx: Mapping[str, Any]) -> dict[str, Any]:
    p_mdl = fitted_by_obj[str(ctx["primary_key"])][0]
    mu_tr, sig_tr = p_mdl.predict_train()
    post_by_trial = {state.trial_ids[i]: (float(mu_tr[i]) * p_mdl.y_std + p_mdl.y_mu, float(sig_tr[i]) * p_mdl.y_std) for i in range(len(state.trial_ids))}
    lcb_sel = select_post_lcb_finalists(doc, posterior_by_trial=post_by_trial, k=2)
    stop_dec = evaluate_advisory_stop(doc, max_ei=ctx["max_ei_raw"], y_scale=ctx["y_scale"], active_cards=ctx["active_cards"], tested_card_ids=_find_tested_card_ids(codec, state, ctx["active_cards"]))
    selected = ctx["audit"][0]["params"] if ctx["audit"] else {}
    gp_hp = {"m0": {"lengthscale": p_mdl.gp0.lengthscale, "noise_var": p_mdl.gp0.noise_var}, "m1": {"lengthscale": p_mdl.gp1.lengthscale, "noise_var": p_mdl.gp1.noise_var} if p_mdl.gp1 is not None else None}
    return {"selected_params": selected, "params": selected, "top3_audit": ctx["audit"], "candidates": ctx["audit"], "gate_weight": ctx["gate_weight"], "gate_weights_by_objective": ctx["gate_by_obj"], "card_posteriors": _build_card_posteriors(codec, state, fitted_by_obj, selected), "rejected_cards": ctx["rejected_cards"], "stop_recommended": stop_dec.stop_recommended, "stop_reason": stop_dec.stop_reason, "declared_incumbent_trial_id": lcb_sel.declared_incumbent_trial_id, "mode": ctx["mode"], "direction": ctx["direction_label"], "trial_count_replayed": int(state.u_train.shape[0]), "gp_hyperparams": gp_hp}


def suggest_next_candidates(
    doc: Mapping[str, Any],
    search_space: Mapping[str, Mapping[str, Any]],
    *,
    belief_cards: Sequence[BeliefCard | Mapping[str, Any]] | None = None,
    proposed_candidates: Sequence[Mapping[str, Any]] | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Select the next authoritative parameter point using ModelA_Cal + Soft BMA + unified candidate pool."""
    validated = validate_search_space(search_space)
    if isinstance(doc.get("frozen_search_space"), Mapping) and doc["frozen_search_space"]:
        check_frozen_search_space(doc["frozen_search_space"], validated)
    np = import_numpy()
    codec, objectives = SpaceCodec(validated), _extract_objectives(doc)
    is_multi, primary_spec = len(objectives) >= 2, objectives[0]
    dir_label = "multi" if is_multi else ("minimize" if primary_spec.direction == "min" else "maximize")
    valid_cards, rejected_cards = validate_and_filter_cards(list(belief_cards) if belief_cards is not None else list(doc.get("belief_cards") or []), validated, objective_keys=[o.key for o in objectives])
    active_cards = [c for c in valid_cards if c.status == "active"]
    positive_cards = [c for c in active_cards if any(e.direction == "up" for e in c.effects.values())]
    rng = np.random.default_rng(int(seed) + len(doc.get("trials") or []) * 997 + 13)
    state = _collect_training_state(doc, codec, validated, objectives)
    budget_trials = max(1, int(doc.get("budget_trials") or 12))
    if int(state.u_train.shape[0]) == 0:
        return _select_zero_trial_suggestion(codec, active_cards, positive_cards, rejected_cards, {"rng": rng, "primary_key": primary_spec.key, "direction_label": dir_label, "proposed_candidates": proposed_candidates, "budget_trials": budget_trials, "single_objective": not is_multi})
    fitted_by_obj = {s.key: _fit_objective_model(codec, state, s, active_cards, single_objective=not is_multi) for s in objectives}
    gate_by_obj = {k: m.gate_weight for k, (m, _) in fitted_by_obj.items()}
    gate_weight = round(sum(gate_by_obj.values()) / len(gate_by_obj), 6)
    shrink = int(state.u_train.shape[0]) <= 3 and (not active_cards or gate_weight < _FALLBACK_W1_THRESHOLD)
    cov_start = _discrete_coverage_start(budget_trials)
    tested_ids = frozenset(_find_tested_card_ids(codec, state, active_cards, threshold=0.95))
    pool = _build_unified_pool(codec, state, active_cards, positive_cards, {"rng": rng, "primary_key": primary_spec.key, "shrink_interior": shrink, "proposed_candidates": proposed_candidates, "budget_trials": budget_trials, "single_objective": not is_multi, "tested_card_ids": tested_ids})
    preds_by_obj: dict[str, tuple[Any, Any, FittedModelACal]] = {}
    for spec in objectives:
        mdl, used = fitted_by_obj[spec.key]
        psi_pl = compute_psi_matrix(used, codec, pool[0], pool[1], state.u_train[0:1], state.c_train[0:1]) if used else None
        preds_by_obj[spec.key] = (*mdl.predict(pool[0], pool[1], psi_pl), mdl)
    if is_multi:
        raw_sc, max_ei_raw = _score_multi_objective([fitted_by_obj[o.key][0] for o in objectives], [(preds_by_obj[o.key][0], preds_by_obj[o.key][1]) for o in objectives], rng)
        tiers = _early_unconfounded_tiers(pool[2], int(state.u_train.shape[0]), bool(positive_cards), gate_weight, coverage_start=cov_start, budget_trials=budget_trials)
        scores, mode, y_scale = raw_sc + _failure_repulsion(codec, (pool[0], pool[1]), state), "multi_objective", 1.0
    else:
        p_mdl = fitted_by_obj[primary_spec.key][0]
        scores, tiers, mode, max_ei_raw = _compute_single_obj_scores(codec, pool, state, p_mdl, (preds_by_obj[primary_spec.key][0], preds_by_obj[primary_spec.key][1]), schedule=(cov_start, budget_trials))
        y_scale = p_mdl.y_std
    audit = _format_top3_audit(codec, _select_top3_from_pool(codec, pool, scores, state, tiers), pool, state, preds_by_obj)
    return _finalize_suggestion(doc, codec, state, fitted_by_obj, {"primary_key": primary_spec.key, "audit": audit, "gate_weight": gate_weight, "gate_by_obj": gate_by_obj, "rejected_cards": rejected_cards, "active_cards": active_cards, "mode": mode, "direction_label": dir_label, "max_ei_raw": max_ei_raw, "y_scale": y_scale})
