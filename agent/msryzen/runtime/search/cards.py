"""L2 belief card schema, source-calibrated priors, smooth basis functions, and deterministic observable checks."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from ._gp import SpaceCodec, import_numpy, param_within_spec
from .metrics import normalize_param_value

MAX_ACTIVE_CARDS, MIN_CARD_PARAMS, MAX_CARD_PARAMS = 8, 1, 3
BOX_DECAY_WIDTH, DELTA_CAP, TAU_FLOOR = 0.15, 1.2, 0.45

_MAGNITUDE_DELTA: dict[str, float] = {"small": 0.35, "medium": 0.70, "large": 1.05}
_SOURCE_SHRINK: dict[str, float] = {"measured": 1.00, "documentation": 0.85, "experience": 0.70, "general_knowledge": 0.55}
_SOURCE_MAX_TIER: dict[str, int] = {"measured": 2, "documentation": 1, "experience": 0, "general_knowledge": 0}
_CONFIDENCE_TO_TIER: dict[str, int] = {"low": 0, "medium": 1, "high": 2}
_TIER_TAU: tuple[float, float, float] = (0.90, 0.65, 0.45)


def _is_finite_real(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _exact_cat_equal(lhs: Any, rhs: Any) -> bool:
    return (lhs is rhs) if (isinstance(lhs, bool) or isinstance(rhs, bool)) else bool(lhs == rhs)


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not isinstance(raw, str) or not (text := raw.strip()):
        return None
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)


def _validate_non_empty(value: str) -> str:
    if not (cleaned := value.strip()):
        raise ValueError("Field must be a non-empty string")
    return cleaned


class BeliefEffect(BaseModel):
    """Discrete expected effect of a belief card on one objective."""

    model_config = ConfigDict(extra="forbid")
    direction: Literal["up", "down"]
    magnitude: Literal["small", "medium", "large"]
    confidence: Literal["low", "medium", "high"]


class ObservableSpec(BaseModel):
    """Deterministic mechanistic verification rule decoupled from GP weights."""

    model_config = ConfigDict(extra="forbid")
    key: str
    op: Literal["increase", "decrease", "in_band"]
    target: tuple[float, float] | float | None = None
    min_rel_delta: float = Field(default=0.05, ge=0.0, le=10.0)
    min_abs_delta: float | None = Field(default=None, ge=0.0)

    @field_validator("key")
    @classmethod
    def _validate_key(cls, value: str) -> str:
        return _validate_non_empty(value)

    @model_validator(mode="after")
    def _validate_target_for_op(self) -> ObservableSpec:
        if self.min_abs_delta is not None and not _is_finite_real(self.min_abs_delta):
            raise ValueError("observable.min_abs_delta must be a finite non-negative scalar")
        if self.op == "in_band":
            if not isinstance(self.target, tuple) or len(self.target) != 2 or not (_is_finite_real(self.target[0]) and _is_finite_real(self.target[1])):
                raise ValueError("observable.op='in_band' requires a 2-number finite target [lo, hi]")
            self.target = (min(float(self.target[0]), float(self.target[1])), max(float(self.target[0]), float(self.target[1])))
        elif self.target is not None:
            if not _is_finite_real(self.target):
                raise ValueError("observable.target for increase/decrease must be a finite scalar")
            self.target = float(self.target)
        return self


class BeliefCard(BaseModel):
    """Falsifiable structured hypothesis over 1-3 parameters."""

    model_config = ConfigDict(extra="forbid")
    id: str
    status: Literal["active", "retired"] = "active"
    region: dict[str, list[Any]]
    effects: dict[str, BeliefEffect]
    source: Literal["measured", "documentation", "experience", "general_knowledge"]
    cause: str
    evidence: str
    observable: ObservableSpec | None = None
    frozen_at: str | None = None
    origin_exp_id: str | None = None

    @field_validator("id", "cause", "evidence")
    @classmethod
    def _validate_text(cls, value: str) -> str:
        return _validate_non_empty(value)

    @field_validator("region")
    @classmethod
    def _validate_region_shape(cls, value: dict[str, list[Any]]) -> dict[str, list[Any]]:
        if not (MIN_CARD_PARAMS <= len(value) <= MAX_CARD_PARAMS):
            raise ValueError(f"region must cover {MIN_CARD_PARAMS}-{MAX_CARD_PARAMS} parameters")
        if len(cleaned := {str(k).strip(): list(v) for k, v in value.items() if str(k).strip() and v}) != len(value):
            raise ValueError("region entries must have non-empty parameter names and value lists")
        return cleaned

    @field_validator("effects")
    @classmethod
    def _validate_effects_non_empty(cls, value: dict[str, BeliefEffect]) -> dict[str, BeliefEffect]:
        if not (cleaned := {str(k).strip(): v for k, v in value.items() if str(k).strip()}):
            raise ValueError("effects must specify at least one objective")
        return cleaned


class CardPosterior(BaseModel):
    """Prior and GP-updated posterior summary for a single belief card on one objective."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    card_id: str
    objective_key: str
    prior_delta: float
    prior_tau: float
    post_mean: float
    post_std: float
    psi_at_selected: float | None = None


class CardCheckResult(BaseModel):
    """Deterministic observable verification result for one frozen belief card."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    card_id: str
    status: Literal["confirmed", "refuted", "vacuous", "not_tested"]
    reason: str = ""
    observable_key: str | None = None
    baseline_value: float | None = None
    trial_value: float | None = None


def card_effect_for_objective(card: BeliefCard, objective_key: str, *, single_objective: bool = False) -> BeliefEffect | None:
    """Resolve the effect entry targeting objective_key (with sole-effect fallback for single-objective studies)."""
    if objective_key in card.effects:
        return card.effects[objective_key]
    return next(iter(card.effects.values())) if (single_objective and len(card.effects) == 1) else None


def calibrate_card_prior(card: BeliefCard, objective_key: str | None = None) -> tuple[float, float]:
    """Map discrete card metadata to source-capped (delta, tau) with |delta| <= 1.2 and tau >= 0.45."""
    if objective_key is not None and objective_key not in card.effects:
        raise KeyError(f"Card '{card.id}' has no effect declared for objective '{objective_key}'")
    effect = next(iter(card.effects.values())) if objective_key is None else card.effects[objective_key]
    sign = 1.0 if effect.direction == "up" else -1.0
    delta = max(-DELTA_CAP, min(DELTA_CAP, sign * _MAGNITUDE_DELTA[effect.magnitude] * _SOURCE_SHRINK[card.source]))
    eff_tier = min(_CONFIDENCE_TO_TIER[effect.confidence], _SOURCE_MAX_TIER[card.source])
    return round(delta, 6), max(TAU_FLOOR, _TIER_TAU[eff_tier])


def _validate_region_against_space(card: BeliefCard, search_space: Mapping[str, Mapping[str, Any]]) -> str | None:
    for name, raw_vals in card.region.items():
        if name not in search_space:
            return f"region parameter '{name}' is not in search_space"
        spec = search_space[name]
        if str(spec["type"]).lower() in ("float", "int"):
            if len(raw_vals) != 2 or not (_is_finite_real(raw_vals[0]) and _is_finite_real(raw_vals[1])):
                return f"numeric parameter '{name}' requires [lo, hi] finite bounds"
            lo, hi = float(raw_vals[0]), float(raw_vals[1])
            if lo > hi or not (param_within_spec(lo, spec) and param_within_spec(hi, spec)):
                return f"numeric parameter '{name}' bounds [{lo}, {hi}] invalid or exceed search_space"
            continue
        choices = list(spec.get("choices") or [])
        if any(not any(_exact_cat_equal(val, ch) for ch in choices) for val in raw_vals):
            return f"categorical parameter '{name}' contains value outside search_space choices"
    return None


def card_region_signature(card: BeliefCard, search_space: Mapping[str, Mapping[str, Any]] | None = None) -> str:
    """Return a deterministic canonical JSON signature for duplicate-region rejection."""
    canonical: dict[str, Any] = {}
    for name in sorted(card.region):
        vals = card.region[name]
        spec = search_space.get(name) if isinstance(search_space, Mapping) else None
        kind = str(spec.get("type") or "").lower() if isinstance(spec, Mapping) else ""
        if kind in ("float", "int") and len(vals) == 2 and _is_finite_real(vals[0]) and _is_finite_real(vals[1]):
            lo, hi = min(float(vals[0]), float(vals[1])), max(float(vals[0]), float(vals[1]))
            canonical[name] = [normalize_param_value(lo), normalize_param_value(hi)]
        else:
            norm = [normalize_param_value(v) for v in vals]
            canonical[name] = sorted({(type(v).__name__, json.dumps(v, sort_keys=True, default=str)) for v in norm})
    return json.dumps(canonical, sort_keys=True, separators=(",", ":"))


def _coerce_card(raw: BeliefCard | Mapping[str, Any]) -> tuple[BeliefCard | None, str, str]:
    if isinstance(raw, BeliefCard):
        return raw, raw.id, ""
    cid = str(raw.get("id") or "<unknown>") if isinstance(raw, Mapping) else "<invalid>"
    try:
        card = BeliefCard.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0] if exc.errors() else {"msg": str(exc)}
        loc = ".".join(str(p) for p in first.get("loc", ()))
        return None, cid, f"{loc}: {first.get('msg', 'invalid card')}" if loc else str(first.get("msg", "invalid card"))
    return card, card.id, ""


def _validate_effects_keys(card: BeliefCard, search_space: Mapping[str, Mapping[str, Any]], objective_keys: Sequence[str] | None) -> str | None:
    if allowed := {str(k).strip() for k in (objective_keys or ()) if str(k).strip()}:
        bad = sorted(k for k in card.effects if k not in allowed)
        return f"effects keys {bad} not in objective keys {sorted(allowed)}; map objective_key -> effect (not parameter names)" if bad else None
    bad_params = sorted(k for k in card.effects if k in search_space)
    return f"effects keys {bad_params} are parameter names; key effects by objective_spec key instead" if bad_params else None


def validate_and_filter_cards(
    raw_cards: Sequence[BeliefCard | Mapping[str, Any]], search_space: Mapping[str, Mapping[str, Any]],
    *, existing_active: Sequence[BeliefCard] = (), max_active: int = MAX_ACTIVE_CARDS, objective_keys: Sequence[str] | None = None,
) -> tuple[list[BeliefCard], list[dict[str, str]]]:
    """Fail-closed per-card validation enforcing bounds, objective effect keys, duplicate-region rejection, and active cap."""
    active_by_id = {c.id: c for c in existing_active if c.status == "active"}
    seen_regions = {card_region_signature(c, search_space): c.id for c in active_by_id.values()}
    accepted, rejected = [], []
    for raw in raw_cards:
        card, cid, err = _coerce_card(raw)
        if card is None or (err := _validate_region_against_space(card, search_space) or _validate_effects_keys(card, search_space, objective_keys)) is not None:
            rejected.append({"card_id": cid, "reason": err or "invalid card"})
            continue
        if card.status == "retired":
            accepted.append(card)
            continue
        sig = card_region_signature(card, search_space)
        owner = seen_regions.get(sig)
        if owner is not None and owner != card.id:
            rejected.append({"card_id": cid, "reason": f"duplicate region matches active card '{owner}'"})
            continue
        if card.id not in active_by_id and len(active_by_id) >= max(1, int(max_active)):
            rejected.append({"card_id": cid, "reason": f"active card limit ({max_active}) exceeded"})
            continue
        if card.id in active_by_id:
            seen_regions.pop(card_region_signature(active_by_id[card.id], search_space), None)
        active_by_id[card.id], seen_regions[sig] = card, card.id
        accepted.append(card)
    return accepted, rejected


def compute_card_phi(card: BeliefCard, codec: SpaceCodec, u_mat: Any, c_mat: Any) -> Any:
    """Compute smooth membership phi_h(x) with 0.15 Gaussian boundary decay and exact discrete matching."""
    np = import_numpy()
    phi = np.ones(int(u_mat.shape[0]), dtype=float)
    num_idx, cat_idx = {n: i for i, n in enumerate(codec.num_names)}, {n: i for i, n in enumerate(codec.cat_names)}
    for name, vals in card.region.items():
        if name in num_idx and len(vals) == 2:
            col = num_idx[name]
            u_lo, u_hi = codec.encode_numeric_value(name, min(float(vals[0]), float(vals[1]))), codec.encode_numeric_value(name, max(float(vals[0]), float(vals[1])))
            phi *= np.exp(-0.5 * (np.maximum(0.0, np.maximum(u_lo - u_mat[:, col], u_mat[:, col] - u_hi)) / BOX_DECAY_WIDTH) ** 2)
        elif name in cat_idx:
            allowed = [i for i, ch in enumerate(codec.space[name]["choices"]) if any(_exact_cat_equal(v, ch) for v in vals)]
            phi *= np.isin(c_mat[:, cat_idx[name]], allowed).astype(float)
    return phi


def compute_psi_matrix(cards: Sequence[BeliefCard], codec: SpaceCodec, u_mat: Any, c_mat: Any, u_base: Any, c_base: Any) -> Any:
    """Compute baseline-centered smooth card basis psi_h(x) = phi_h(x) - phi_h(x0)."""
    np = import_numpy()
    if not cards:
        return np.zeros((int(u_mat.shape[0]), 0), dtype=float)
    return np.column_stack([compute_card_phi(c, codec, u_mat, c_mat) for c in cards]) - np.column_stack([compute_card_phi(c, codec, u_base, c_base) for c in cards])


_GENERIC_STAT_KEYS: frozenset[str] = frozenset(
    {"p50", "p90", "p95", "p99", "abs_p95", "mean", "std", "min", "max", "count", "value", "rows_seen", "sample_size"}
)
_SKIP_TRIAL_KEYS: frozenset[str] = frozenset(
    {"diagnostics", "outcomes", "params", "run_ids", "card_checks", "upstream_run_ids", "cited_ids", "constraint_violations"}
)


def _flatten_nested_mapping(
    mapping: Mapping[str, Any], out: dict[str, float], *, prefix: str = "", depth: int = 0
) -> None:
    if depth > 3:
        return
    for raw_k, val in mapping.items():
        key = str(raw_k).strip()
        if not key:
            continue
        full_key = f"{prefix}.{key}" if prefix else key
        if _is_finite_real(val):
            out.setdefault(full_key, float(val))
            # Expose non-generic nested leaf metrics directly so symbolic observables match with or without namespace.
            if prefix and key not in _GENERIC_STAT_KEYS:
                out.setdefault(key, float(val))
        elif isinstance(val, Mapping):
            _flatten_nested_mapping(val, out, prefix=full_key, depth=depth + 1)


def _ingest_structured_diags(items: Sequence[Any], out: dict[str, float]) -> None:
    for item in items:
        if not isinstance(item, Mapping) or not (key := str(item.get("key") or "").strip()):
            continue
        if isinstance(stats := item.get("stats"), Mapping):
            out.update({f"{key}.{k}": float(v) for k, v in stats.items() if _is_finite_real(v)})
            fallback = stats.get("p50") if _is_finite_real(stats.get("p50")) else stats.get("mean")
            if key not in out and _is_finite_real(fallback):
                out[key] = float(fallback)
        if isinstance(metrics := item.get("metrics"), Mapping):
            _flatten_nested_mapping(metrics, out, prefix=key, depth=1)


def flatten_trial_diagnostics(trial_or_diag: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None) -> dict[str, float]:
    """Flatten structured trial diagnostics, outcomes, and nested symbolic/structural maps into key -> finite float."""
    out: dict[str, float] = {}
    if isinstance(trial_or_diag, Sequence) and not isinstance(trial_or_diag, (str, bytes)):
        _ingest_structured_diags(trial_or_diag, out)
        return out
    if not isinstance(trial_or_diag, Mapping):
        return out
    diag_field = trial_or_diag.get("diagnostics")
    if isinstance(diag_field, list):
        _ingest_structured_diags(diag_field, out)
    elif isinstance(diag_field, Mapping):
        _flatten_nested_mapping(diag_field, out)
    for item in trial_or_diag.get("outcomes") or ():
        if isinstance(item, Mapping) and item.get("kind") == "scalar" and _is_finite_real(item.get("value")):
            if (k := str(item.get("key") or item.get("label") or "").strip()) and k not in out:
                out[k] = float(item["value"])
    extra = {k: v for k, v in trial_or_diag.items() if str(k) not in _SKIP_TRIAL_KEYS}
    _flatten_nested_mapping(extra, out)
    return out


def _grade_target_observable(
    obs: ObservableSpec, b_val: float, t_val: float
) -> tuple[Literal["confirmed", "refuted", "vacuous", "not_tested"], str] | None:
    if obs.op == "in_band" and isinstance(obs.target, tuple):
        lo, hi = obs.target
        if lo <= b_val <= hi:
            return "vacuous", f"baseline {b_val:.6g} already inside [{lo:.6g}, {hi:.6g}]"
        return ("confirmed", "trial entered target band") if lo <= t_val <= hi else ("refuted", "trial outside target band")
    if isinstance(obs.target, (int, float)):
        thr = float(obs.target)
        if obs.op == "increase":
            return ("vacuous", f"baseline {b_val:.6g} >= {thr:.6g}") if b_val >= thr else (("confirmed", "reached target") if t_val >= thr else ("refuted", "below target"))
        return ("vacuous", f"baseline {b_val:.6g} <= {thr:.6g}") if b_val <= thr else (("confirmed", "reached target") if t_val <= thr else ("refuted", "above target"))
    return None


def _grade_observable_values(obs: ObservableSpec, b_val: float, t_val: float) -> tuple[Literal["confirmed", "refuted", "vacuous", "not_tested"], str]:
    if (target_res := _grade_target_observable(obs, b_val, t_val)) is not None:
        return target_res
    diff = t_val - b_val
    if obs.min_abs_delta is not None:
        ok = (diff >= obs.min_abs_delta) if obs.op == "increase" else (diff <= -obs.min_abs_delta)
        return ("confirmed" if ok else "refuted"), f"abs {diff:+.4f} vs {obs.op} {obs.min_abs_delta:.4f}"
    # Avoid dividing by 1e-6 when baseline is zero; fall back to absolute delta against min_rel_delta.
    if abs(b_val) < 1e-9:
        ok = (diff >= obs.min_rel_delta) if obs.op == "increase" else (diff <= -obs.min_rel_delta)
        return ("confirmed" if ok else "refuted"), f"zero-base abs {diff:+.4f} vs {obs.op} {obs.min_rel_delta:.4f}"
    rel = diff / abs(b_val)
    ok = (rel >= obs.min_rel_delta) if obs.op == "increase" else (rel <= -obs.min_rel_delta)
    return ("confirmed" if ok else "refuted"), f"rel {rel:+.4f} vs {obs.op} {obs.min_rel_delta:.4f}"


def evaluate_card_observable(
    card: BeliefCard, baseline_diag: Mapping[str, Any], trial_diag: Mapping[str, Any], *, require_frozen_before: str | None = None
) -> CardCheckResult:
    """Deterministically grade a card's observable without affecting GP weights (anti-vacuous, fail-closed)."""
    if (obs := card.observable) is None:
        return CardCheckResult(card_id=card.id, status="not_tested", reason="card has no observable rule")
    if require_frozen_before is not None:
        frozen_dt, started_dt = _parse_iso_utc(card.frozen_at), _parse_iso_utc(require_frozen_before)
        if frozen_dt is None or started_dt is None or frozen_dt > started_dt:
            return CardCheckResult(card_id=card.id, status="not_tested", reason="card not frozen before trial start", observable_key=obs.key)
    b_raw, t_raw = baseline_diag.get(obs.key), trial_diag.get(obs.key)
    if not (_is_finite_real(b_raw) and _is_finite_real(t_raw)):
        return CardCheckResult(card_id=card.id, status="not_tested", reason=f"missing or non-finite '{obs.key}'", observable_key=obs.key)
    b_val, t_val = float(b_raw), float(t_raw)
    status, reason = _grade_observable_values(obs, b_val, t_val)
    return CardCheckResult(card_id=card.id, status=status, reason=reason, observable_key=obs.key, baseline_value=b_val, trial_value=t_val)


def evaluate_cards_for_trial(
    cards: Sequence[BeliefCard | Mapping[str, Any]], baseline_diag: Mapping[str, Any], trial_diag: Mapping[str, Any], *, require_frozen_before: str | None = None
) -> list[CardCheckResult]:
    """Grade all active belief cards against flattened baseline and trial diagnostics."""
    results: list[CardCheckResult] = []
    for raw in cards:
        card, cid, err = _coerce_card(raw)
        if card is None:
            results.append(CardCheckResult(card_id=cid, status="not_tested", reason=f"invalid card: {err}"))
        elif card.status == "active":
            results.append(evaluate_card_observable(card, baseline_diag, trial_diag, require_frozen_before=require_frozen_before))
    return results
