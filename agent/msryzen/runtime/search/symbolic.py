"""L2 two-space hybrid symbolic-surrogate coordinator and generic mass-shift diagnostics."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .cards import (
    ObservableSpec,
    _grade_observable_values,
    _is_finite_real,
    _parse_iso_utc,
    _validate_non_empty,
    flatten_trial_diagnostics,
)
from .metrics import normalize_param_value

SYMBOLIC_OBSERVABLE_KEYS: frozenset[str] = frozenset(
    {"mass_shift_explained_ratio", "decoy_ptm_rate", "structural_gain_delta", "disambiguation_gap"}
)
_ISOTOPE_STEP_DA = 1.00235
_ISOTOPE_ZONE_DA = 0.045
_ISOTOPE_SHADOW_TOL_DA = 0.020
_COMPOSITE_SUM_TOL_DA = 0.018

__all__ = [
    "SYMBOLIC_OBSERVABLE_KEYS",
    "SymbolicCard",
    "SymbolicEvidence",
    "SymbolicVerification",
    "TwoSpacePhaseDecision",
    "allocate_two_space_step",
    "canonical_symbolic_config_key",
    "clusters_to_evidence",
    "evaluate_symbolic_card",
    "is_isotope_zone",
    "select_parsimonious_symbolic_winner",
    "should_accept_refinement_candidate",
    "summarize_shift_diagnostics",
]


class SymbolicEvidence(BaseModel):
    """Generic tool-agnostic diagnostic evidence supporting a symbolic hypothesis."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: str = "mass_shift_cluster"
    label: str
    value: float
    count: int = Field(default=0, ge=0)
    fraction: float = Field(default=0.0, ge=0.0, le=1.0)
    decoy_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("kind", "label")
    @classmethod
    def _validate_non_empty_str(cls, value: str) -> str:
        return _validate_non_empty(value)


class SymbolicCard(BaseModel):
    """Set-valued or structural hypothesis tracked outside continuous GP coordinates."""

    model_config = ConfigDict(extra="forbid")
    id: str
    status: Literal["active", "confirmed", "refuted", "retired"] = "active"
    space_key: str
    operation: Literal["add", "remove", "replace", "screen"] = "add"
    candidate_set: list[str]
    source: Literal["measured", "documentation", "experience", "general_knowledge"] = "measured"
    cause: str
    evidence: str
    observable: ObservableSpec | None = None
    frozen_at: str | None = None
    priority: Literal["low", "medium", "high"] = "medium"

    @field_validator("id", "space_key", "cause", "evidence")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return _validate_non_empty(value)

    @field_validator("candidate_set")
    @classmethod
    def _validate_candidate_set(cls, value: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(str(item).strip() for item in value if str(item).strip()))
        if not cleaned:
            raise ValueError("candidate_set must contain at least one non-empty symbol")
        return cleaned


class SymbolicVerification(BaseModel):
    """Deterministic grading outcome for a single symbolic hypothesis card."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    card_id: str
    status: Literal["confirmed", "refuted", "vacuous", "not_tested"]
    reason: str = ""
    observable_key: str | None = None
    baseline_value: float | None = None
    trial_value: float | None = None
    abs_delta: float | None = None
    rel_delta: float | None = None
    decoy_guard_triggered: bool = False


@dataclass(frozen=True)
class TwoSpacePhaseDecision:
    """Two-space phase allocation separating symbolic discovery from continuous surrogate fitting."""

    phase: Literal["symbolic_discovery", "numerical_surrogate", "targeted_refinement"]
    reason: str
    symbolic_trials_used: int
    symbolic_trials_remaining: int
    numerical_trials_remaining: int
    total_trials_remaining: int
    allow_surrogate_fit: bool
    freeze_symbolic_space: bool


def _pair_shift_observations(
    delta_masses: Sequence[float], decoy_flags: Sequence[bool] | None
) -> list[tuple[float, bool]]:
    if decoy_flags is not None and len(decoy_flags) != len(delta_masses):
        raise ValueError("decoy_flags length must match delta_masses length")
    flags = decoy_flags if decoy_flags is not None else [False] * len(delta_masses)
    return [(float(dm), bool(is_decoy)) for dm, is_decoy in zip(delta_masses, flags, strict=True) if _is_finite_real(dm)]


def _cluster_shifted_masses(shifted: Sequence[tuple[float, bool]], tol_da: float) -> list[list[tuple[float, bool]]]:
    if not shifted:
        return []
    ordered = sorted(shifted, key=lambda pair: pair[0])
    clusters: list[list[tuple[float, bool]]] = []
    cur: list[tuple[float, bool]] = [ordered[0]]
    cur_sum = ordered[0][0]
    for dm, is_decoy in ordered[1:]:
        mean_dm = cur_sum / len(cur)
        # Compare against running centroid rather than neighbor so broad noise cannot chain across bins.
        if abs(dm - mean_dm) <= tol_da:
            cur.append((dm, is_decoy))
            cur_sum += dm
        else:
            clusters.append(cur)
            cur = [(dm, is_decoy)]
            cur_sum = dm
    clusters.append(cur)
    return clusters


def _format_shift_cluster(cluster: Sequence[tuple[float, bool]], n_total: int, n_shifted: int) -> dict[str, Any]:
    masses = [dm for dm, _ in cluster]
    count = len(cluster)
    decoy_count = sum(1 for _, is_decoy in cluster if is_decoy)
    target_count = count - decoy_count
    centroid = sum(masses) / count
    return {
        "centroid_da": round(centroid, 6),
        "count": count,
        "target_count": target_count,
        "decoy_count": decoy_count,
        "fraction": round(count / n_total, 6),
        "shifted_fraction": round(count / n_shifted, 6),
        "decoy_rate": round(decoy_count / count, 6),
        "min_da": round(min(masses), 6),
        "max_da": round(max(masses), 6),
    }


def is_isotope_zone(
    mass_da: float,
    *,
    step_da: float = _ISOTOPE_STEP_DA,
    zone_da: float = _ISOTOPE_ZONE_DA,
    max_order: int = 2,
) -> bool:
    """Return True when mass_da lies near +/-k*step_da monoisotopic peak-picking errors."""
    if not _is_finite_real(mass_da):
        return False
    abs_m = abs(float(mass_da))
    return any(abs(abs_m - order * float(step_da)) <= float(zone_da) for order in range(1, max(1, int(max_order)) + 1))


def _find_isotope_shadow(clusters: Sequence[Mapping[str, Any]], idx: int, mass_da: float) -> float | None:
    for prev in clusters[:idx]:
        if prev.get("isotope_error_confounded"):
            continue
        prev_m = float(prev["centroid_da"])
        if any(abs(mass_da - (prev_m + sgn * _ISOTOPE_STEP_DA)) <= _ISOTOPE_SHADOW_TOL_DA for sgn in (-1.0, 1.0)):
            return round(prev_m, 4)
    return None


def _find_composite_sum(clusters: Sequence[Mapping[str, Any]], idx: int, mass_da: float) -> list[float] | None:
    non_iso = [float(c["centroid_da"]) for c in clusters[:idx] if not c.get("isotope_error_confounded")]
    for a_idx, mass_a in enumerate(non_iso):
        for mass_b in non_iso[a_idx:]:
            if abs(mass_da - (mass_a + mass_b)) <= _COMPOSITE_SUM_TOL_DA:
                return [round(mass_a, 4), round(mass_b, 4)]
    return None


def _annotate_cluster_physics(clusters: Sequence[dict[str, Any]]) -> None:
    for cluster in clusters:
        cluster["isotope_error_confounded"] = is_isotope_zone(float(cluster["centroid_da"]))
    for idx, cluster in enumerate(clusters):
        mass_i = float(cluster["centroid_da"])
        # Flag smaller clusters sitting at a larger cluster's +/-1 Da isotope shadow or pairwise sum.
        shadow = _find_isotope_shadow(clusters, idx, mass_i)
        if shadow is not None:
            cluster["isotope_shadow_of_da"] = shadow
        comp_pair = _find_composite_sum(clusters, idx, mass_i)
        if comp_pair is not None:
            cluster["possible_composite_sum_of_da"] = comp_pair


def summarize_shift_diagnostics(
    delta_masses: Sequence[float],
    decoy_flags: Sequence[bool] | None = None,
    *,
    tol_da: float = 0.05,
    top_k: int = 10,
) -> dict[str, Any]:
    """Summarize generic mass-shift clusters, decoy contamination, and unexplained shift fraction."""
    if not _is_finite_real(tol_da) or float(tol_da) <= 0.0:
        raise ValueError("tol_da must be a finite positive float")
    tol = float(tol_da)
    limit = max(1, int(top_k))
    obs = _pair_shift_observations(delta_masses, decoy_flags)
    n_total = len(obs)
    if n_total == 0:
        return {
            "total_count": 0,
            "shifted_count": 0,
            "unmodified_count": 0,
            "tol_da": tol,
            "decoy_ptm_rate": 0.0,
            "overall_decoy_rate": 0.0,
            "unexplained_mass_fraction": 0.0,
            "clustered_shift_fraction": 0.0,
            "top_clusters": [],
        }
    shifted = [(dm, flag) for dm, flag in obs if abs(dm) > tol]
    n_shifted = len(shifted)
    n_total_decoys = sum(1 for _, flag in obs if flag)
    n_shifted_decoys = sum(1 for _, flag in shifted if flag)
    clusters = [_format_shift_cluster(c, n_total, n_shifted) for c in _cluster_shifted_masses(shifted, tol)]
    clusters.sort(key=lambda item: (item["target_count"], item["count"], -abs(item["centroid_da"])), reverse=True)
    top_clusters = clusters[:limit]
    _annotate_cluster_physics(top_clusters)
    recurring = sum(c["count"] for c in clusters if c["count"] >= 2 and c["decoy_rate"] < 0.5)
    return {
        "total_count": n_total,
        "shifted_count": n_shifted,
        "unmodified_count": n_total - n_shifted,
        "tol_da": tol,
        "decoy_ptm_rate": round(n_shifted_decoys / n_shifted, 6) if n_shifted else 0.0,
        "overall_decoy_rate": round(n_total_decoys / n_total, 6),
        "unexplained_mass_fraction": round(n_shifted / n_total, 6),
        "clustered_shift_fraction": round(recurring / n_shifted, 6) if n_shifted else 0.0,
        "top_clusters": top_clusters,
    }


def clusters_to_evidence(summary: Mapping[str, Any]) -> list[SymbolicEvidence]:
    """Convert top clusters from summarize_shift_diagnostics into typed SymbolicEvidence records."""
    items = summary.get("top_clusters")
    if not isinstance(items, Sequence):
        return []
    evidence: list[SymbolicEvidence] = []
    for cluster in items:
        if not isinstance(cluster, Mapping) or not _is_finite_real(cluster.get("centroid_da")):
            continue
        centroid = float(cluster["centroid_da"])
        evidence.append(
            SymbolicEvidence(
                kind="mass_shift_cluster",
                label=f"{centroid:+.4f} Da",
                value=centroid,
                count=int(cluster.get("count") or 0),
                fraction=float(cluster.get("fraction") or 0.0),
                decoy_rate=float(cluster["decoy_rate"]) if _is_finite_real(cluster.get("decoy_rate")) else None,
                metadata={"min_da": cluster.get("min_da"), "max_da": cluster.get("max_da")},
            )
        )
    return evidence


def _coerce_symbolic_card(raw: SymbolicCard | Mapping[str, Any]) -> tuple[SymbolicCard | None, str, str]:
    if isinstance(raw, SymbolicCard):
        return raw, raw.id, ""
    cid = str(raw.get("id") or "<unknown>") if isinstance(raw, Mapping) else "<invalid>"
    try:
        card = SymbolicCard.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"msg": str(exc)}
        return None, cid, str(first.get("msg", "invalid symbolic card"))
    return card, card.id, ""


def _check_freeze_window(card: SymbolicCard, require_frozen_before: str | None) -> bool:
    if require_frozen_before is None:
        return True
    frozen_dt, started_dt = _parse_iso_utc(card.frozen_at), _parse_iso_utc(require_frozen_before)
    return frozen_dt is not None and started_dt is not None and frozen_dt <= started_dt


def evaluate_symbolic_card(
    card: SymbolicCard | Mapping[str, Any],
    baseline_diag: Mapping[str, Any],
    trial_diag: Mapping[str, Any],
    *,
    require_frozen_before: str | None = None,
    max_decoy_ptm_rate: float | None = None,
) -> SymbolicVerification:
    """Deterministically grade a symbolic/structural observable cleanly, including zero baselines."""
    parsed, cid, err = _coerce_symbolic_card(card)
    if parsed is None:
        return SymbolicVerification(card_id=cid, status="not_tested", reason=f"invalid symbolic card: {err}")
    if (obs := parsed.observable) is None:
        return SymbolicVerification(card_id=parsed.id, status="not_tested", reason="card has no observable rule")
    if not _check_freeze_window(parsed, require_frozen_before):
        return SymbolicVerification(
            card_id=parsed.id, status="not_tested", reason="card not frozen before trial start", observable_key=obs.key
        )
    flat_base = flatten_trial_diagnostics(baseline_diag)
    flat_trial = flatten_trial_diagnostics(trial_diag)
    b_raw, t_raw = flat_base.get(obs.key), flat_trial.get(obs.key)
    if not (_is_finite_real(b_raw) and _is_finite_real(t_raw)):
        return SymbolicVerification(
            card_id=parsed.id, status="not_tested", reason=f"missing or non-finite '{obs.key}'", observable_key=obs.key
        )
    b_val, t_val = float(b_raw), float(t_raw)
    abs_delta = round(t_val - b_val, 6)
    rel_delta = round((t_val - b_val) / abs(b_val), 6) if abs(b_val) >= 1e-9 else None
    status, reason = _grade_observable_values(obs, b_val, t_val)
    decoy_rate = flat_trial.get("decoy_ptm_rate")
    decoy_guard = (
        status == "confirmed"
        and max_decoy_ptm_rate is not None
        and _is_finite_real(decoy_rate)
        and float(decoy_rate) > float(max_decoy_ptm_rate)
    )
    if decoy_guard:
        status = "refuted"
        reason = f"decoy_ptm_rate {float(decoy_rate):.4f} exceeded max {float(max_decoy_ptm_rate):.4f} ({reason})"
    return SymbolicVerification(
        card_id=parsed.id,
        status=status,
        reason=reason,
        observable_key=obs.key,
        baseline_value=b_val,
        trial_value=t_val,
        abs_delta=abs_delta,
        rel_delta=rel_delta,
        decoy_guard_triggered=decoy_guard,
    )


def _extract_two_space_counts(
    state: Mapping[str, Any], budget_total: int, symbolic_budget_max: int
) -> tuple[int, int, int, int, int]:
    trials = state.get("trials") if isinstance(state.get("trials"), Sequence) else ()
    default_sym = sum(1 for t in trials if isinstance(t, Mapping) and t.get("space") == "symbolic")
    default_num = sum(
        1 for t in trials if isinstance(t, Mapping) and t.get("role") == "search" and t.get("space") != "symbolic"
    )
    sym_used = max(0, int(state.get("symbolic_trials_used", default_sym)))
    num_used = max(0, int(state.get("numerical_trials_used", default_num)))
    total_used = max(sym_used + num_used, int(state.get("total_trials_used", sym_used + num_used)))
    sym_cap = max(0, min(int(symbolic_budget_max), budget_total))
    default_reserve = min(2, max(1, budget_total // 4)) if budget_total >= 4 else 0
    raw_reserve = state.get("refinement_budget_reserve")
    reserve = max(0, int(raw_reserve)) if raw_reserve is not None else default_reserve
    return sym_used, num_used, total_used, sym_cap, reserve


def _pending_symbolic_card_count(state: Mapping[str, Any]) -> int | None:
    if isinstance(raw := state.get("pending_symbolic_cards"), int) and not isinstance(raw, bool):
        return max(0, raw)
    if isinstance(cards := state.get("symbolic_cards"), Sequence) and not isinstance(cards, (str, bytes)):
        return sum(1 for c in cards if isinstance(c, Mapping) and c.get("status", "active") == "active")
    return None


def _build_numerical_or_refinement_decision(
    *,
    sym_used: int,
    num_used: int,
    total_rem: int,
    reserve: int,
    stagnant: int,
    has_open_symbolic_space: bool,
) -> TwoSpacePhaseDecision:
    in_refinement = num_used > 0 and (total_rem <= reserve or stagnant >= 2)
    if in_refinement:
        reason = f"targeted refinement triggered (remaining={total_rem}, reserve={reserve}, stagnant={stagnant})"
        phase: Literal["symbolic_discovery", "numerical_surrogate", "targeted_refinement"] = "targeted_refinement"
    else:
        reason = (
            "symbolic space frozen; running continuous numerical surrogate"
            if has_open_symbolic_space
            else "closed symbolic space; running continuous numerical surrogate"
        )
        phase = "numerical_surrogate"
    unfreeze = in_refinement and has_open_symbolic_space
    return TwoSpacePhaseDecision(
        phase=phase,
        reason=reason,
        symbolic_trials_used=sym_used,
        symbolic_trials_remaining=total_rem if unfreeze else 0,
        numerical_trials_remaining=total_rem,
        total_trials_remaining=total_rem,
        allow_surrogate_fit=not unfreeze,
        freeze_symbolic_space=not unfreeze,
    )


def allocate_two_space_step(
    state: Mapping[str, Any],
    *,
    budget_total: int,
    symbolic_budget_max: int,
    has_open_symbolic_space: bool,
    has_numerical_space: bool = True,
) -> TwoSpacePhaseDecision:
    """Schedule decision-type routing across symbolic discovery, numerical GP, and pure-symbolic bypass."""
    if not has_open_symbolic_space and not has_numerical_space:
        raise ValueError("At least one tunable space (symbolic or numerical) must be active.")
    budget = max(1, int(budget_total))
    sym_used, num_used, total_used, sym_cap, reserve = _extract_two_space_counts(state, budget, symbolic_budget_max)
    total_rem = max(0, budget - total_used)
    if has_open_symbolic_space and not has_numerical_space:
        return TwoSpacePhaseDecision(
            phase="symbolic_discovery",
            reason=f"pure symbolic space without numerical axes ({sym_used}/{budget} used); skipping GP",
            symbolic_trials_used=sym_used,
            symbolic_trials_remaining=total_rem,
            numerical_trials_remaining=0,
            total_trials_remaining=total_rem,
            allow_surrogate_fit=False,
            freeze_symbolic_space=False,
        )
    sym_rem = max(0, min(sym_cap - sym_used, total_rem)) if has_open_symbolic_space else 0
    pending_cards = _pending_symbolic_card_count(state)
    sym_stagnant = max(0, int(state.get("symbolic_stagnant_rounds") or 0))
    has_zero_hit_items = int(state.get("symbolic_zero_hit_items") or 0) > 0
    # Prevent premature symbolic lock while dead zero-hit items remain unpruned.
    plateau_reached = sym_used >= 2 and sym_stagnant >= 2 and bool(state.get("has_symbolic_gain", False)) and not has_zero_hit_items
    sym_converged = bool(state.get("symbolic_converged", False)) or plateau_reached or (
        pending_cards == 0 and sym_used > 0 and not has_zero_hit_items
    )
    if has_open_symbolic_space and not sym_converged and sym_rem > 0:
        return TwoSpacePhaseDecision(
            phase="symbolic_discovery",
            reason=f"open symbolic space active ({sym_used}/{sym_cap} symbolic trials used)",
            symbolic_trials_used=sym_used,
            symbolic_trials_remaining=sym_rem,
            numerical_trials_remaining=max(0, total_rem - sym_rem),
            total_trials_remaining=total_rem,
            allow_surrogate_fit=False,
            freeze_symbolic_space=False,
        )
    return _build_numerical_or_refinement_decision(
        sym_used=sym_used,
        num_used=num_used,
        total_rem=total_rem,
        reserve=reserve,
        stagnant=max(0, int(state.get("stagnant_numerical_rounds") or 0)),
        has_open_symbolic_space=has_open_symbolic_space,
    )


def _normalize_symbol_token(item: Any) -> str:
    if isinstance(item, (tuple, list)):
        return ":".join(str(part).strip() for part in item)
    return str(item).strip()


def canonical_symbolic_config_key(
    symbols: Iterable[Any],
    params: Mapping[str, Any] | None = None,
    *,
    extra: Mapping[str, Any] | None = None,
) -> tuple[tuple[str, ...], tuple[tuple[str, Any], ...], tuple[tuple[str, Any], ...]]:
    """Build a canonical order-independent dedup key across symbolic sets and numeric parameters."""
    norm_syms = tuple(sorted({_normalize_symbol_token(s) for s in symbols if _normalize_symbol_token(s)}))
    norm_params = tuple(sorted((str(k), normalize_param_value(v)) for k, v in (params or {}).items()))
    norm_extra = tuple(sorted((str(k), normalize_param_value(v)) for k, v in (extra or {}).items()))
    return norm_syms, norm_params, norm_extra


def select_parsimonious_symbolic_winner(
    candidates: Sequence[Mapping[str, Any]],
    *,
    score_key: str = "score",
    complexity_key: str = "complexity",
    rel_tol: float = 0.015,
    zero_hit_key: str | None = None,
) -> dict[str, Any] | None:
    """Occam tie-breaker: among symbolic sets within rel_tol of peak score, pick cleanest & lowest complexity."""
    valid = [dict(c) for c in candidates if isinstance(c, Mapping) and _is_finite_real(c.get(score_key))]
    if not valid:
        return None
    best_score = max(float(c[score_key]) for c in valid)
    tol = max(0.0, float(rel_tol))
    threshold = best_score * (1.0 - tol) if best_score > 0.0 else best_score - abs(best_score) * tol
    near_best = [c for c in valid if float(c[score_key]) >= threshold - 1e-12]
    if zero_hit_key is not None:
        return min(
            near_best,
            key=lambda c: (max(0, int(c.get(zero_hit_key, 0))), int(c.get(complexity_key, 0)), -float(c[score_key])),
        )
    return min(near_best, key=lambda c: (int(c.get(complexity_key, 0)), -float(c[score_key])))


def _as_symbol_frozenset(raw: Any) -> frozenset[str]:
    if isinstance(raw, (str, bytes)):
        tok = _normalize_symbol_token(raw)
        return frozenset({tok}) if tok else frozenset()
    if isinstance(raw, Iterable):
        return frozenset(_normalize_symbol_token(item) for item in raw if _normalize_symbol_token(item))
    return frozenset()


def should_accept_refinement_candidate(
    incumbent: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    score_key: str = "score",
    complexity_key: str = "complexity",
    canonical_key: str = "canonical_set",
    rel_tol: float = 0.015,
) -> bool:
    """Symmetric Occam acceptance rule for targeted refinement across symbolic and numeric edits."""
    if not (_is_finite_real(incumbent.get(score_key)) and _is_finite_real(candidate.get(score_key))):
        return False
    best_score = float(incumbent[score_key])
    new_score = float(candidate[score_key])
    if _as_symbol_frozenset(incumbent.get(canonical_key)) == _as_symbol_frozenset(candidate.get(canonical_key)):
        return new_score > best_score
    tol = max(0.0, float(rel_tol))
    gain_bar = best_score * (1.0 + tol) if best_score > 0.0 else best_score + abs(best_score) * tol
    if new_score > gain_bar:
        return True
    keep_bar = best_score * (1.0 - tol) if best_score > 0.0 else best_score - abs(best_score) * tol
    return new_score >= keep_bar - 1e-12 and int(candidate.get(complexity_key, 0)) < int(incumbent.get(complexity_key, 0))
