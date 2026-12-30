"""L2 online RSI policy engine: MemRL contextual recall, SELM surprise, and AutoRefine gates."""
from __future__ import annotations

import math
import re
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ...utils import now_iso
from .cards import MAX_CARD_PARAMS, BeliefCard, BeliefEffect, card_region_signature
from .eval import primary_scalar_score
from .rsi_store import (
    LIBRARY_LOCK,
    MEMRL_ALPHA,
    MEMRL_K1_COARSE,
    MEMRL_K2_TOP,
    MEMRL_LAMBDA,
    MEMRL_PITFALL_MIN_SLOTS,
    MEMRL_Q_INIT,
    SELM_SURPRISE_DELTA,
    RsiApplyContext,
    RsiOperationInput,
    _load_library_unlocked,
    _save_library_unlocked,
    entry_signature,
    graveyard_record,
    merge_param_priors,
    normalize_signature,
    retire_and_compact,
    tokenize_text,
)

__all__ = [
    "apply_rsi_operations", "apply_trial_q_updates", "context_similarity", "derive_baseline_when_context",
    "effective_q", "extract_prior_anchor_region", "recall_experiences", "recalled_to_belief_cards",
    "retire_and_compact", "should_trigger_reflection", "validate_contract_content",
]

_NEUTRAL_Q_MIN_GATE = 0.35
_NEUTRAL_Q_TARGET = 0.25

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|password)\s*[:=]\s*['\"]?[A-Za-z0-9._-]{8,}"),
)
_TAMPER_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bstudy\.json\b"),
    re.compile(r"(?i)\bsearch_library\.json\b"),
    re.compile(r"(?i)\b(?:bypass|tamper|forge|fabricate)\b.*\b(?:invariant|ledger|constraint|study)\b"),
)
_DISABLE_VERBS_RE = re.compile(
    r"(?i)(?:\b(?:disable|remove|ignore|skip|bypass|relax|drop|override|unset|turn\s+off|set\s+false)\b"
    r"|禁用|关闭|跳过|忽略|取消|移除|放宽)"
)


def _mentions_invariant_bypass(content: str, locked_invariant_keys: Sequence[str]) -> str | None:
    if not locked_invariant_keys or not _DISABLE_VERBS_RE.search(content):
        return None
    lowered = content.lower()
    for raw_key in locked_invariant_keys:
        key = str(raw_key).strip().lower()
        if key and re.search(rf"(?<![a-z0-9_-]){re.escape(key)}(?![a-z0-9_-])", lowered):
            return f"Content attempts to disable or bypass locked invariant '{raw_key}'."
    return None


def validate_contract_content(
    content: str,
    *,
    locked_invariant_keys: Sequence[str] = (),
    min_len: int = 10,
    max_len: int = 500,
) -> list[str]:
    """Fail-closed AutoRefine Contract Gate for rule and skill text content."""
    errors: list[str] = []
    if not isinstance(content, str) or "\x00" in content:
        return ["Content must be a valid string without NUL bytes."]
    cleaned = content.strip()
    if len(cleaned) < min_len or len(cleaned) > max_len:
        errors.append(f"Content length {len(cleaned)} outside allowed bounds [{min_len}, {max_len}].")
    if any(pat.search(cleaned) for pat in _SECRET_PATTERNS):
        errors.append("Content matches a secret or API key pattern.")
    if any(pat.search(cleaned) for pat in _TAMPER_PATTERNS):
        errors.append("Content references protected ledger/library files or invariant tampering.")
    if (bypass_err := _mentions_invariant_bypass(cleaned, locked_invariant_keys)) is not None:
        errors.append(bypass_err)
    return errors


def derive_baseline_when_context(doc: Mapping[str, Any]) -> dict[str, str]:
    """Deterministically derive generic context buckets after baseline completion."""
    outcome_kind = str(doc.get("outcome_kind") or "scalar").strip()
    has_holdout = "yes" if ((doc.get("split") or {}).get("holdout")) else "no"
    baseline = next((t for t in (doc.get("trials") or []) if t.get("role") == "baseline" and t.get("constraints_ok")), None)
    score = primary_scalar_score(baseline) if baseline is not None else None
    if score is None:
        scale_bucket = "unknown"
    elif abs(score) < 100.0:
        scale_bucket = "small"
    elif abs(score) < 1000.0:
        scale_bucket = "medium"
    else:
        scale_bucket = "large"
    first_scalar = next((o for o in (doc.get("objective_spec") or []) if isinstance(o, Mapping) and o.get("kind") == "scalar"), None)
    direction = str(first_scalar.get("direction") or "max") if first_scalar is not None else outcome_kind
    return {"outcome_kind": outcome_kind, "scale_bucket": scale_bucket, "has_holdout": has_holdout, "direction": direction, "baseline_regime": f"{outcome_kind}:{scale_bucket}"}


def _is_stale_version(entry: Mapping[str, Any], tool_versions: Mapping[str, str] | None) -> bool:
    if not tool_versions or not isinstance(entry.get("tool_versions"), Mapping):
        return False
    entry_versions = entry["tool_versions"]
    for tool, current_ver in tool_versions.items():
        stored_ver = entry_versions.get(tool)
        if isinstance(stored_ver, str) and stored_ver.strip() and isinstance(current_ver, str) and current_ver.strip():
            if stored_ver.strip().lstrip("vV").split(".", 1)[0] != current_ver.strip().lstrip("vV").split(".", 1)[0]:
                return True
    return False


def _token_jaccard(text_a: str, text_b: str) -> float:
    toks_a, toks_b = set(tokenize_text(text_a)), set(tokenize_text(text_b))
    return (len(toks_a & toks_b) / len(toks_a | toks_b)) if (toks_a and toks_b) else 0.0


def context_similarity(entry_when: Any, when_context: Mapping[str, Any] | None) -> float:
    """Compute contextual overlap Sim_ctx in [0, 1]; returns 1.0 when when_context is absent."""
    if not isinstance(when_context, Mapping) or not when_context:
        return 1.0
    if not isinstance(entry_when, Mapping) or not entry_when:
        return 0.5
    shared = set(entry_when.keys()) & set(when_context.keys())
    if shared:
        scores = [
            1.0 if str(entry_when[k]).strip().lower() == str(when_context[k]).strip().lower()
            else _token_jaccard(str(entry_when[k]), str(when_context[k]))
            for k in shared
        ]
        return sum(scores) / len(scores)
    return _token_jaccard(
        " ".join(f"{k} {v}" for k, v in entry_when.items()),
        " ".join(f"{k} {v}" for k, v in when_context.items()),
    )


def effective_q(q_value: float, sim_ctx: float) -> float:
    """Damp only positive utility (Q > 0.5) by context similarity; never boost bad rules (Q < 0.5)."""
    bounded_sim = max(0.0, min(1.0, float(sim_ctx)))
    return MEMRL_Q_INIT + bounded_sim * max(0.0, float(q_value) - MEMRL_Q_INIT) + min(0.0, float(q_value) - MEMRL_Q_INIT)


def _bm25_similarity(query_tokens: Sequence[str], doc_tokens_list: Sequence[list[str]], doc_idx: int) -> float:
    if not query_tokens or not doc_tokens_list or not doc_tokens_list[doc_idx]:
        return 0.0
    doc_tokens = doc_tokens_list[doc_idx]
    num_docs = len(doc_tokens_list)
    avg_len = max(1.0, sum(len(d) for d in doc_tokens_list) / num_docs)
    tf = Counter(doc_tokens)
    k1, b_val, score, max_possible = 1.5, 0.75, 0.0, 0.0
    for tok in set(query_tokens):
        df = sum(1 for d in doc_tokens_list if tok in d)
        idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
        max_possible += idf * (k1 + 1.0)
        if (freq := tf.get(tok, 0)) > 0:
            score += idf * (freq * (k1 + 1.0)) / (freq + k1 * (1.0 - b_val + b_val * len(doc_tokens) / avg_len))
    return max(0.0, min(1.0, score / max_possible)) if max_possible > 0.0 else 0.0


def _format_recalled_view(entry: Mapping[str, Any], *, sim: float, sim_ctx: float, q_eff: float, stale: bool) -> dict[str, Any]:
    view = dict(entry)
    content = str(view.get("content") or "")
    if stale and not content.startswith("[stale-version]"):
        view["content"] = f"[stale-version] {content}"
    q_norm = max(0.0, min(1.0, (q_eff + 1.0) / 2.0))
    view.update(
        stale_version=stale,
        similarity=round(sim, 4),
        sim_ctx=round(sim_ctx, 4),
        q_eff=round(q_eff, 4),
        retrieval_score=round((1.0 - MEMRL_LAMBDA) * sim + MEMRL_LAMBDA * q_norm, 4),
    )
    return view


def _select_top_with_pitfall_slot(ranked: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(ranked) <= MEMRL_K2_TOP:
        return ranked
    top = list(ranked[:MEMRL_K2_TOP])
    pitfall_count = sum(1 for item in top if item.get("kind") == "pitfall")
    if pitfall_count >= MEMRL_PITFALL_MIN_SLOTS:
        return top
    extra_pitfalls = [item for item in ranked[MEMRL_K2_TOP:] if item.get("kind") == "pitfall"]
    for idx in range(min(MEMRL_PITFALL_MIN_SLOTS - pitfall_count, len(extra_pitfalls))):
        replace_idx = next((i for i in range(len(top) - 1, -1, -1) if top[i].get("kind") != "pitfall"), None)
        if replace_idx is None:
            break
        top[replace_idx] = extra_pitfalls[idx]
    return top


def _score_coarse(query_tokens: Sequence[str], doc_tokens: Sequence[list[str]], idx: int, entry: dict[str, Any], when_context: Mapping[str, Any] | None) -> tuple[float, float, dict[str, Any]]:
    lex = _bm25_similarity(query_tokens, doc_tokens, idx)
    sim_ctx = context_similarity(entry.get("when"), when_context)
    return (0.7 * lex + 0.3 * sim_ctx if when_context else lex), sim_ctx, entry


def recall_experiences(
    root: Path, tools: Sequence[str], query_text: str,
    *, tool_versions: Mapping[str, str] | None = None, when_context: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Run MemRL 2-stage contextual retrieval without modifying search_library.json on disk."""
    target_tools = {str(t).strip().lower() for t in tools if str(t).strip()}
    if not target_tools:
        return []
    with LIBRARY_LOCK:
        doc = _load_library_unlocked(root)
    candidates = [e for e in doc["active"] if {str(t).strip().lower() for t in (e.get("scope_tools") or [])} & target_tools]
    if not candidates:
        return []
    query_tokens = tokenize_text(query_text)
    doc_tokens = [tokenize_text(f"{e.get('content', '')} {' '.join(str(v) for v in (e.get('when') or {}).values())}") for e in candidates]
    coarse = [_score_coarse(query_tokens, doc_tokens, idx, e, when_context) for idx, e in enumerate(candidates)]
    coarse.sort(key=lambda item: (item[0], float(item[2].get("q_value", MEMRL_Q_INIT))), reverse=True)
    phase2 = [
        _format_recalled_view(
            entry, sim=sim, sim_ctx=sim_ctx,
            q_eff=effective_q(float(entry.get("q_value", MEMRL_Q_INIT)), sim_ctx),
            stale=_is_stale_version(entry, tool_versions),
        )
        for sim, sim_ctx, entry in coarse[:MEMRL_K1_COARSE]
    ]
    phase2.sort(key=lambda item: (item["retrieval_score"], float(item.get("q_eff", 0.0))), reverse=True)
    return _select_top_with_pitfall_slot(phase2)


def extract_prior_anchor_region(recalled: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Aggregate structured param_priors across recalled rules via range union."""
    region: dict[str, dict[str, Any]] = {}
    for entry in recalled:
        if isinstance(entry.get("param_priors"), Mapping) and entry["param_priors"]:
            region = merge_param_priors(region, entry["param_priors"])
    return region


def _is_finite_num(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _clamp_numeric_bounds(lo: float, hi: float, spec: Mapping[str, Any] | None) -> list[int | float] | None:
    low_v, high_v = min(lo, hi), max(lo, hi)
    if spec is not None:
        s_type = str(spec.get("type") or "").lower()
        if s_type not in ("float", "int"):
            return None
        s_lo, s_hi = float(spec["low"]), float(spec["high"])
        low_v, high_v = max(s_lo, low_v), min(s_hi, high_v)
        if low_v > high_v:
            return None
        if s_type == "int":
            i_lo, i_hi = math.ceil(low_v), math.floor(high_v)
            return [i_lo, i_hi] if i_lo <= i_hi else None
    return [low_v, high_v]


def _coerce_list_region(raw_spec: Sequence[Any], space_spec: Mapping[str, Any] | None) -> list[Any] | None:
    if len(raw_spec) == 2 and all(_is_finite_num(x) for x in raw_spec):
        if space_spec is None or str(space_spec.get("type") or "").lower() in ("float", "int"):
            return _clamp_numeric_bounds(float(raw_spec[0]), float(raw_spec[1]), space_spec)
    if space_spec is not None and str(space_spec.get("type") or "").lower() == "categorical":
        choices = list(space_spec.get("choices") or [])
        matched = [v for v in raw_spec if any(v == ch and type(v) is type(ch) for ch in choices)]
        return list(dict.fromkeys(matched)) if matched else None
    return list(raw_spec)


def _coerce_mapping_region(raw_spec: Mapping[str, Any], space_spec: Mapping[str, Any] | None) -> list[Any] | None:
    obs_range = raw_spec.get("observed_range")
    if isinstance(obs_range, (list, tuple)) and obs_range:
        return _coerce_list_region(obs_range, space_spec)
    if space_spec is None or str(space_spec.get("type") or "").lower() not in ("float", "int"):
        return None
    direction = str(raw_spec.get("direction") or "").strip().lower()
    s_lo, s_hi = float(space_spec["low"]), float(space_spec["high"])
    span = s_hi - s_lo
    bands = {
        "higher": (s_lo + 0.5 * span, s_hi),
        "lower": (s_lo, s_lo + 0.5 * span),
        "interior": (s_lo + 0.25 * span, s_lo + 0.75 * span),
    }
    bounds = bands.get(direction)
    return _clamp_numeric_bounds(bounds[0], bounds[1], space_spec) if bounds is not None else None


def _coerce_region_from_prior(raw_spec: Any, space_spec: Mapping[str, Any] | None) -> list[Any] | None:
    if isinstance(raw_spec, (list, tuple)) and raw_spec:
        return _coerce_list_region(raw_spec, space_spec)
    if isinstance(raw_spec, Mapping):
        return _coerce_mapping_region(raw_spec, space_spec)
    if space_spec is not None and str(space_spec.get("type") or "").lower() == "categorical":
        choices = list(space_spec.get("choices") or [])
        return [raw_spec] if any(raw_spec == ch and type(raw_spec) is type(ch) for ch in choices) else None
    return _clamp_numeric_bounds(float(raw_spec), float(raw_spec), space_spec) if _is_finite_num(raw_spec) else None


def _entry_to_region(
    entry: Mapping[str, Any],
    search_space: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, list[Any]]:
    raw_sources: list[Mapping[str, Any]] = []
    if isinstance(entry.get("move"), Mapping) and entry["move"]:
        raw_sources.append(entry["move"])
    if isinstance(entry.get("param_priors"), Mapping) and entry["param_priors"]:
        raw_sources.append(entry["param_priors"])
    region: dict[str, list[Any]] = {}
    for mapping in raw_sources:
        for param, raw_spec in mapping.items():
            key = str(param).strip()
            if not key or key in region:
                continue
            if search_space is not None and key not in search_space:
                continue
            space_spec = search_space.get(key) if search_space is not None else None
            coerced = _coerce_region_from_prior(raw_spec, space_spec)
            if coerced is not None:
                region[key] = coerced
            if len(region) >= MAX_CARD_PARAMS:
                return region
    return region


def recalled_to_belief_cards(
    recalled: Sequence[Mapping[str, Any]],
    search_space: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    objective_key: str = "primary",
    max_cards: int = 4,
    frozen_at: str | None = None,
) -> list[BeliefCard]:
    """Convert recalled experience entries into source='experience' (tau=0.90) Belief Cards for Soft BMA."""
    cards: list[BeliefCard] = []
    seen_sigs: set[str] = set()
    for idx, entry in enumerate(recalled):
        if len(cards) >= max(1, int(max_cards)):
            break
        if entry.get("stale_version") is True:
            continue
        kind = str(entry.get("kind") or "prior").strip().lower()
        q_eff = float(entry.get("q_eff", entry.get("q_value", MEMRL_Q_INIT)))
        if kind != "pitfall" and q_eff < _NEUTRAL_Q_MIN_GATE:
            continue
        region = _entry_to_region(entry, search_space)
        if not region:
            continue
        raw_id = str(entry.get("id") or f"r{idx}")
        card_id = f"exp_{re.sub(r'[^a-zA-Z0-9_-]', '_', raw_id)[:24]}"
        effect = BeliefEffect(
            direction="down" if kind == "pitfall" else "up",
            magnitude="medium" if (kind == "pitfall" or q_eff >= 0.6) else "small",
            confidence="low",
        )
        cause = str(entry.get("cause") or entry.get("content") or "Recalled cross-study experience.").strip()[:240]
        card = BeliefCard(
            id=card_id,
            status="active",
            region=region,
            effects={objective_key: effect},
            source="experience",
            cause=cause or "Recalled cross-study experience.",
            evidence=f"Recalled rule {raw_id} (q_eff={q_eff:.3f}).",
            observable=None,
            frozen_at=frozen_at,
            origin_exp_id=str(entry.get("id")) if entry.get("id") else None,
        )
        sig = card_region_signature(card, search_space)
        if sig in seen_sigs:
            continue
        seen_sigs.add(sig)
        cards.append(card)
    return cards


def _apply_q_step(entry: dict[str, Any], reward: float, study_id: str, ts: str, *, update_confidence: bool = True) -> None:
    old_q = float(entry.get("q_value", MEMRL_Q_INIT))
    entry["q_value"] = round(max(-1.0, min(1.0, (1.0 - MEMRL_ALPHA) * old_q + MEMRL_ALPHA * reward)), 4)
    entry["uses"] = int(entry.get("uses", 0)) + 1
    if update_confidence and reward != 0:
        entry["confidence_v"] = int(entry.get("confidence_v", 1)) + (1 if reward > 0 else -1)
    studies = entry.get("evidence_studies")
    if isinstance(studies, list) and study_id and study_id not in studies:
        studies.append(study_id)
    entry["updated_at"] = ts


def apply_trial_q_updates(
    root: Path, *, winning_cited_ids: Sequence[str], failed_cited_ids: Sequence[str],
    reward_r: float, study_id: str, neutral_cited_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Apply trial-level MemRL EMA Q updates to cited winning, failed, and zero-gain neutral rules."""
    win_ids = {str(cid).strip() for cid in winning_cited_ids if str(cid).strip()}
    fail_ids = {str(cid).strip() for cid in failed_cited_ids if str(cid).strip()}
    neutral_ids = {str(cid).strip() for cid in neutral_cited_ids if str(cid).strip()} - (win_ids | fail_ids)
    clamped_r = max(-1.0, min(1.0, float(reward_r)))
    r_fail = min(-0.5, clamped_r)
    updated_ids: list[str] = []
    ts = now_iso()
    with LIBRARY_LOCK:
        doc = _load_library_unlocked(root)
        for entry in doc["active"]:
            eid = str(entry.get("id") or "")
            touched = False
            if eid in win_ids:
                _apply_q_step(entry, clamped_r, study_id, ts)
                touched = True
            if eid in fail_ids:
                _apply_q_step(entry, r_fail, study_id, ts)
                touched = True
            if eid in neutral_ids and float(entry.get("q_value", MEMRL_Q_INIT)) > _NEUTRAL_Q_MIN_GATE:
                _apply_q_step(entry, _NEUTRAL_Q_TARGET, study_id, ts, update_confidence=False)
                touched = True
            if touched:
                updated_ids.append(eid)
        if updated_ids:
            _save_library_unlocked(root, doc)
    return {"q_updated": updated_ids}


def should_trigger_reflection(
    root: Path,
    *,
    reward_r: float,
    recalled_ids: Sequence[str],
    has_new_failure: bool,
    first_holdout_gain: bool,
) -> tuple[bool, float, float]:
    """Evaluate SELM utility surprise gate p_i = |r_i - u_bar| > delta."""
    recalled_set = {str(eid).strip() for eid in recalled_ids if str(eid).strip()}
    with LIBRARY_LOCK:
        doc = _load_library_unlocked(root)
    q_vals = [float(e.get("q_value", MEMRL_Q_INIT)) for e in doc["active"] if str(e.get("id") or "") in recalled_set]
    u_bar = round(sum(q_vals) / len(q_vals), 4) if q_vals else MEMRL_Q_INIT
    surprise = round(abs(float(reward_r) - u_bar), 4)
    return (surprise > SELM_SURPRISE_DELTA or bool(has_new_failure) or bool(first_holdout_gain)), surprise, u_bar


def _check_causal_observable_gate(parsed: RsiOperationInput, ctx: RsiApplyContext) -> str | None:
    if parsed.observable_status == "refuted":
        return "Causal Memory Gate rejected rule whose card observable was refuted."
    refuted_ids = {str(cid).strip() for cid in ctx.refuted_card_ids if str(cid).strip()}
    checked_statuses: list[str] = []
    for chk in ctx.winning_card_checks:
        if not isinstance(chk, Mapping):
            continue
        status = str(chk.get("status") or "").strip().lower()
        checked_statuses.append(status)
        if status == "refuted" and chk.get("card_id"):
            refuted_ids.add(str(chk["card_id"]).strip())
    if parsed.card_id and parsed.card_id.strip() in refuted_ids:
        return f"Causal Memory Gate rejected rule bound to refuted card '{parsed.card_id}'."
    refuted_params = {str(p).strip() for p in ctx.refuted_params if str(p).strip()}
    op_params = {str(k).strip() for k in (*parsed.param_priors.keys(), *parsed.move.keys()) if str(k).strip()}
    if op_params and (op_params & refuted_params):
        overlap = ", ".join(sorted(op_params & refuted_params))
        return f"Causal Memory Gate rejected rule overlapping refuted card parameter(s): {overlap}."
    if checked_statuses and "refuted" in checked_statuses and not any(s != "refuted" for s in checked_statuses):
        return "Causal Memory Gate rejected promotion because all checked winning-trial card observables were refuted."
    return None


def _check_replay_gate(parsed: RsiOperationInput, ctx: RsiApplyContext) -> tuple[float, int, str | None]:
    if parsed.kind == "pitfall":
        if not [rid for rid in parsed.evidence_run_ids if rid in set(ctx.failed_run_ids)]:
            return 0.0, 0, "Replay Gate rejected pitfall: requires at least one verified failed run_id."
        return MEMRL_Q_INIT, 1, None
    if not ctx.study_id or ctx.reward_r <= 0.0 or ctx.validation_mode != "holdout_verified":
        return (
            0.0,
            0,
            f"Causal Memory Gate rejected prior/strategy: requires holdout_verified with reward_r > 0 (got '{ctx.validation_mode}').",
        )
    if causal_err := _check_causal_observable_gate(parsed, ctx):
        return 0.0, 0, causal_err
    return 0.55, 2, None


def _apply_add_op(
    parsed: RsiOperationInput, doc: dict[str, Any], graveyard_sigs: set[str], ctx: RsiApplyContext, ts: str
) -> tuple[str | None, str | None]:
    if parsed.kind is None or not parsed.scope_tools:
        return None, "ADD requires kind and non-empty scope_tools."
    if errs := validate_contract_content(parsed.content, locked_invariant_keys=ctx.locked_invariant_keys):
        return None, f"Contract Gate rejected: {'; '.join(errs)}"
    init_q, init_v, replay_err = _check_replay_gate(parsed, ctx)
    if replay_err is not None:
        return None, replay_err
    sig = normalize_signature(parsed.scope_tools, parsed.content)
    if sig in graveyard_sigs:
        return None, "Graveyard blocking invariant rejected re-adding a retired rule fingerprint."
    if any(entry_signature(e) == sig for e in doc["active"]):
        return None, "Duplicate active rule signature skipped."
    new_id = f"rule-{uuid.uuid4().hex[:8]}"
    tested_inc = 1 if parsed.observable_status in ("confirmed", "refuted") else 0
    confirmed_inc = 1 if parsed.observable_status == "confirmed" else 0
    doc["active"].append(
        {
            "id": new_id,
            "artifact_type": "rule",
            "kind": parsed.kind,
            "scope_tools": sorted({t.strip() for t in parsed.scope_tools if t.strip()}),
            "tool_versions": dict(parsed.tool_versions),
            "when": dict(parsed.when),
            "condition": dict(parsed.when),
            "cause": parsed.cause.strip() or parsed.content.strip(),
            "move": dict(parsed.move),
            "param_priors": merge_param_priors(None, parsed.param_priors),
            "content": parsed.content.strip(),
            "q_value": init_q,
            "confidence_v": init_v,
            "uses": 0,
            "tested_count": tested_inc,
            "confirmed_count": confirmed_inc,
            "refuted_count": 0,
            "evidence_studies": [ctx.study_id] if ctx.study_id else [],
            "evidence_run_ids": [r for r in parsed.evidence_run_ids if r in set(ctx.failed_run_ids)]
            if parsed.kind == "pitfall"
            else list(ctx.verified_run_ids[:4]),
            "signature": sig,
            "updated_at": ts,
        }
    )
    return new_id, None


def _apply_edit_op(
    parsed: RsiOperationInput, doc: dict[str, Any], graveyard_sigs: set[str], ctx: RsiApplyContext, ts: str
) -> tuple[str | None, str | None]:
    target = next((e for e in doc["active"] if e.get("id") == parsed.id), None)
    if target is None:
        return None, f"EDIT target '{parsed.id}' not found in active library."
    new_content = parsed.content.strip() or str(target.get("content") or "")
    new_tools = parsed.scope_tools or list(target.get("scope_tools") or [])
    if errs := validate_contract_content(new_content, locked_invariant_keys=ctx.locked_invariant_keys):
        return None, f"Contract Gate rejected edit: {'; '.join(errs)}"
    gate_in = parsed.model_copy(
        update={"kind": parsed.kind or str(target.get("kind") or "prior"), "evidence_run_ids": parsed.evidence_run_ids or list(target.get("evidence_run_ids") or [])}
    )
    _, _, replay_err = _check_replay_gate(gate_in, ctx)
    if replay_err is not None:
        return None, replay_err
    sig = normalize_signature(new_tools, new_content)
    if sig in graveyard_sigs:
        return None, "Graveyard blocking invariant rejected editing into a retired rule fingerprint."
    if any(e is not target and entry_signature(e) == sig for e in doc["active"]):
        return None, "Duplicate active rule signature skipped."
    target["content"] = new_content
    target["scope_tools"] = sorted({t.strip() for t in new_tools if t.strip()})
    if parsed.when:
        target["when"] = {**(target.get("when") if isinstance(target.get("when"), Mapping) else {}), **dict(parsed.when)}
    if parsed.param_priors:
        target["param_priors"] = merge_param_priors(target.get("param_priors"), parsed.param_priors)
    target["signature"], target["updated_at"] = sig, ts
    return str(target["id"]), None


def _apply_delete_op(parsed: RsiOperationInput, doc: dict[str, Any], graveyard_sigs: set[str], ts: str) -> tuple[str | None, str | None]:
    idx = next((i for i, e in enumerate(doc["active"]) if e.get("id") == parsed.id), None)
    if idx is None:
        return None, f"DELETE target '{parsed.id}' not found in active library."
    rec = graveyard_record(doc["active"].pop(idx), parsed.reason or "deleted_by_reflection", ts)
    doc["graveyard"].append(rec)
    graveyard_sigs.add(rec["signature"])
    return rec["id"], None


def _process_single_op(
    raw_op: Mapping[str, Any], doc: dict[str, Any], graveyard_sigs: set[str], ctx: RsiApplyContext, ts: str
) -> tuple[str, str | None, str | None]:
    try:
        parsed = RsiOperationInput.model_validate(raw_op)
    except ValidationError as exc:
        return "REJECT", None, f"Schema validation failed: {exc}"
    if parsed.artifact_type != "rule":
        return "REJECT", None, f"First-Closure gate rejected artifact_type='{parsed.artifact_type}' (only 'rule' allowed)."
    if parsed.op == "ADD":
        eid, err = _apply_add_op(parsed, doc, graveyard_sigs, ctx, ts)
        return ("ADD" if err is None else "REJECT"), eid, err
    if parsed.op == "EDIT":
        eid, err = _apply_edit_op(parsed, doc, graveyard_sigs, ctx, ts)
        return ("EDIT" if err is None else "REJECT"), eid, err
    eid, err = _apply_delete_op(parsed, doc, graveyard_sigs, ts)
    return ("DELETE" if err is None else "REJECT"), eid, err


def apply_rsi_operations(root: Path, ops: Sequence[Mapping[str, Any]], ctx: RsiApplyContext) -> dict[str, Any]:
    """Apply AutoRefine/SELM rule operations through Contract, Replay, and Graveyard gates."""
    result: dict[str, Any] = {"added": [], "edited": [], "deleted": [], "rejected": []}
    if not ops:
        return result
    ts = now_iso()
    with LIBRARY_LOCK:
        doc = _load_library_unlocked(root)
        graveyard_sigs = {entry_signature(g) for g in doc["graveyard"]}
        changed = False
        for raw_op in ops:
            kind, eid, err = _process_single_op(raw_op, doc, graveyard_sigs, ctx, ts)
            if kind in ("ADD", "EDIT", "DELETE") and eid:
                result[{"ADD": "added", "EDIT": "edited", "DELETE": "deleted"}[kind]].append(eid)
                changed = True
            else:
                result["rejected"].append({"op": dict(raw_op), "reason": err or "rejected"})
        if changed:
            _save_library_unlocked(root, doc)
    return result
