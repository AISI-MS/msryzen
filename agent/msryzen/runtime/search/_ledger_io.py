"""L2 study ledger path confinement, locking, invariant freezing, and run/tool metadata helpers."""
from __future__ import annotations

import math
import threading
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ...protocol import ProtocolError, load_registry
from ...utils import read_json
from ..runner import RUNS_DIR
from ..settings import user_plugins_dir
from .cards import (
    BOX_DECAY_WIDTH,
    MAX_ACTIVE_CARDS,
    BeliefCard,
    CardCheckResult,
    card_region_signature,
    evaluate_card_observable,
    flatten_trial_diagnostics,
    validate_and_filter_cards,
)
from .metrics import (
    StudyError,
    extract_effective_params,
    normalize_param_value,
    resolve_confined_workspace_path,
    sha256_file,
    validate_objective_item,
)
from .rsi_policy import recalled_to_belief_cards

STUDIES_DIR = "studies"
_VALID_OUTCOME_KINDS: frozenset[str] = frozenset({"scalar", "multi", "boolean", "discovery"})
_STUDY_LOCKS_GUARD = threading.Lock()
_STUDY_LOCKS: dict[Path, threading.RLock] = {}


def study_lock(study_dir: Path) -> threading.RLock:
    """Return a re-entrant per-study directory lock."""
    key = study_dir.resolve()
    with _STUDY_LOCKS_GUARD:
        lock = _STUDY_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STUDY_LOCKS[key] = lock
        return lock


def safe_study_dir(workspace_root: Path, study_id: str) -> Path | None:
    """Resolve a confined study directory under workspace_root/studies/."""
    if not study_id or "/" in study_id or "\\" in study_id or study_id in (".", "..") or "\x00" in study_id:
        return None
    studies_root = (workspace_root / STUDIES_DIR).resolve()
    candidate = (studies_root / study_id).resolve()
    return candidate if (candidate.is_relative_to(studies_root) and candidate != studies_root) else None


def safe_run_dir(workspace_root: Path, run_id: str) -> Path | None:
    """Resolve a confined run directory under workspace_root/runs/."""
    if not run_id or "/" in run_id or "\\" in run_id or run_id in (".", "..") or "\x00" in run_id:
        return None
    runs_root = (workspace_root / RUNS_DIR).resolve()
    candidate = (runs_root / run_id).resolve()
    return candidate if (candidate.is_relative_to(runs_root) and candidate != runs_root) else None


def require_study_dir(workspace_root: Path, study_id: str) -> Path:
    """Return a validated study_dir or raise StudyError('INVALID_STUDY_ID')."""
    study_dir = safe_study_dir(workspace_root, study_id)
    if study_dir is None:
        raise StudyError("INVALID_STUDY_ID", f"Invalid study_id: {study_id!r}.", "Pass a valid study_id from study_init.")
    return study_dir


def load_study_doc(study_dir: Path, study_id: str) -> dict[str, Any]:
    """Read study.json from study_dir or raise StudyError('STUDY_NOT_FOUND')."""
    doc = read_json(study_dir / "study.json")
    if not isinstance(doc, dict):
        raise StudyError("STUDY_NOT_FOUND", f"Study not found: {study_id}.", "Initialize a study with study_init first.")
    return doc


def new_study_id() -> str:
    """Generate a unique timestamped study identifier."""
    return f"study-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"


def validate_init_basics(request: Mapping[str, Any]) -> tuple[str, list[str], str, int]:
    """Validate goal, tools, outcome_kind, and budget_trials fail-closed."""
    goal = str(request.get("goal") or "").strip()
    if not goal:
        raise StudyError("INVALID_STUDY_REQUEST", "goal is required.", "Provide a non-empty study goal.")
    raw_tools = request.get("tools")
    tools = [str(t).strip() for t in raw_tools if str(t).strip()] if isinstance(raw_tools, list) else []
    if not tools:
        raise StudyError("INVALID_STUDY_REQUEST", "tools must be a non-empty list.", "Specify target tool IDs.")
    outcome_kind = str(request.get("outcome_kind") or "").strip()
    if outcome_kind not in _VALID_OUTCOME_KINDS:
        raise StudyError("INVALID_OUTCOME_KIND", f"Unsupported outcome_kind '{outcome_kind}'.", f"Use one of: {', '.join(sorted(_VALID_OUTCOME_KINDS))}.")
    budget = request.get("budget_trials", 12)
    if isinstance(budget, bool) or not isinstance(budget, int) or not (1 <= budget <= 100):
        raise StudyError("INVALID_BUDGET", "budget_trials must be an integer between 1 and 100.", "Choose a budget in 1..100.")
    return goal, tools, outcome_kind, budget


def validate_min_search_trials(request: Mapping[str, Any], budget: int) -> int:
    """Validate optional min_search_trials fail-closed against [0, budget_trials]."""
    raw = request.get("min_search_trials", 0)
    if raw is None:
        return 0
    if isinstance(raw, bool) or not isinstance(raw, int) or not (0 <= raw <= budget):
        raise StudyError(
            "INVALID_MIN_SEARCH_TRIALS",
            f"min_search_trials must be an integer between 0 and budget_trials ({budget}).",
            f"Choose min_search_trials in 0..{budget}.",
        )
    return raw


def normalize_objective_spec(outcome_kind: str, raw_spec: Any) -> list[dict[str, Any]]:
    """Validate and normalize study objective_spec list."""
    items = [] if raw_spec is None else raw_spec
    if not isinstance(items, list) or not all(isinstance(item, Mapping) for item in items):
        raise StudyError("INVALID_OBJECTIVE_SPEC", "objective_spec must be a list of objects.", "Provide structured objectives.")
    spec = [validate_objective_item(item) for item in items]
    if outcome_kind in ("scalar", "multi", "boolean") and not spec:
        raise StudyError("INVALID_OBJECTIVE_SPEC", f"objective_spec cannot be empty for outcome_kind='{outcome_kind}'.", "Declare at least one objective.")
    return spec


def _freeze_input_fingerprints(
    workspace_root: Path, raw_fps: Mapping[str, Any]
) -> tuple[dict[str, str], dict[str, str]]:
    ws = workspace_root.resolve()
    frozen: dict[str, str] = {}
    paths: dict[str, str] = {}
    for key, val in raw_fps.items():
        text = str(val or "").strip()
        if text.startswith("sha256:") and len(text) > 10:
            frozen[str(key)] = text
            continue
        resolved = resolve_confined_workspace_path(workspace_root, text)
        if resolved is None or not resolved.is_file():
            raise StudyError("INVALID_INPUT_FINGERPRINT", f"Cannot hash input '{key}': file not found ({text}).", "Provide a valid workspace path or sha256:<hex>.")
        frozen[str(key)] = sha256_file(resolved)
        paths[str(key)] = "/" + resolved.relative_to(ws).as_posix()
    return frozen, paths


def freeze_invariants(workspace_root: Path, raw: Any) -> dict[str, Any]:
    """Validate and freeze study invariants including SHA-256 input fingerprints."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise StudyError("INVALID_INVARIANTS", "invariants must be a JSON object.", "Provide locked_params/input_fingerprints/max_duration_s.")
    frozen: dict[str, Any] = {}
    if isinstance(raw.get("locked_params"), Mapping) and raw["locked_params"]:
        frozen["locked_params"] = dict(raw["locked_params"])
    max_dur = raw.get("max_duration_s")
    if max_dur is not None:
        if isinstance(max_dur, bool) or not isinstance(max_dur, (int, float)) or max_dur <= 0:
            raise StudyError("INVALID_INVARIANTS", "max_duration_s must be a positive number.", "Set max_duration_s > 0.")
        frozen["max_duration_s"] = float(max_dur)
    if isinstance(raw.get("input_fingerprints"), Mapping) and raw["input_fingerprints"]:
        fp_hashes, fp_paths = _freeze_input_fingerprints(workspace_root, raw["input_fingerprints"])
        frozen["input_fingerprints"] = fp_hashes
        if fp_paths:
            frozen["input_fingerprint_paths"] = fp_paths
    return frozen


def _load_registry_tool_metadata(root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    plugins_dir = root.resolve() / "plugins"
    if not (plugins_dir / "filetypes.yml").is_file():
        return {}, {}
    try:
        reg = load_registry(plugins_dir, user_plugins_dir=user_plugins_dir(root.resolve()))
    except (ProtocolError, OSError, ValueError):
        return {}, {}
    defaults = {tid: {k: p.default for k, p in tool.spec.params.items() if p.default is not None} for tid, tool in reg.tools.items()}
    flags = {tid: {k: p.cli.flag for k, p in tool.spec.params.items() if p.cli.flag} for tid, tool in reg.tools.items()}
    return defaults, flags


def resolve_tool_metadata(
    root: Path | None,
    explicit_defaults: Mapping[str, Mapping[str, Any]] | None,
    explicit_flags: Mapping[str, Mapping[str, str]] | None,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, str]]]:
    """Merge plugin registry parameter defaults/flags with explicit caller overrides."""
    defaults, flags = _load_registry_tool_metadata(root) if root is not None else ({}, {})
    for tid, dmap in (explicit_defaults or {}).items():
        defaults.setdefault(str(tid), {}).update(dict(dmap))
    for tid, fmap in (explicit_flags or {}).items():
        flags.setdefault(str(tid), {}).update({str(k): str(v) for k, v in fmap.items()})
    return defaults, flags


def resolve_run_records(workspace_root: Path, run_id: str) -> tuple[list[str], list[tuple[Path, dict[str, Any]]]]:
    """Load run.json or expand batch.json child runs strictly inside workspace_root/runs/."""
    run_dir = safe_run_dir(workspace_root, run_id)
    if run_dir is None or not run_dir.is_dir():
        raise StudyError("RUN_NOT_FOUND", f"Run '{run_id}' does not exist inside this workspace.", "Run the tool via run_tool first.")
    run_json = read_json(run_dir / "run.json")
    if isinstance(run_json, dict):
        return [run_dir.name], [(run_dir, run_json)]
    batch_json = read_json(run_dir / "batch.json")
    if isinstance(batch_json, dict):
        child_ids: list[str] = []
        records: list[tuple[Path, dict[str, Any]]] = []
        for item in batch_json.get("runs") or []:
            cid = str(item.get("run_id") or "") if isinstance(item, Mapping) else ""
            cdir = safe_run_dir(workspace_root, cid)
            crec = read_json(cdir / "run.json") if cdir is not None else None
            if cdir is None or not isinstance(crec, dict):
                raise StudyError("RUN_NOT_FOUND", f"Batch child run '{cid}' missing in workspace.", "Wait for batch runs to complete.")
            child_ids.append(cid)
            records.append((cdir, crec))
        if records:
            return child_ids, records
    raise StudyError("RUN_NOT_FOUND", f"No run.json or batch.json found for '{run_id}'.", "Pass a completed run_id or batch_id.")


def _extract_parent_run_ids(record: Mapping[str, Any]) -> list[str]:
    inputs = record.get("inputs")
    if not isinstance(inputs, Mapping):
        return []
    found: list[str] = []
    for vals in inputs.values():
        items = vals if isinstance(vals, list) else [vals]
        for item in items:
            raw = item.get("path") if isinstance(item, Mapping) else item
            if not isinstance(raw, str):
                continue
            norm = raw.strip().replace("\\", "/")
            marker = "/runs/"
            idx = norm.find(marker)
            if idx != -1:
                rest = norm[idx + len(marker) :].lstrip("/")
            elif norm.startswith("runs/"):
                rest = norm[5:].lstrip("/")
            else:
                continue
            cand_id = rest.split("/", 1)[0].strip()
            if cand_id and cand_id not in found:
                found.append(cand_id)
    return found


def _step_upstream_frontier(
    workspace_root: Path,
    frontier: Sequence[tuple[Path, Mapping[str, Any]]],
    allowed: set[str],
    seen: set[str],
) -> list[tuple[Path, dict[str, Any]]]:
    found: list[tuple[Path, dict[str, Any]]] = []
    for _, rec in frontier:
        for pid in _extract_parent_run_ids(rec):
            if pid in seen:
                continue
            pdir = safe_run_dir(workspace_root, pid)
            prec = read_json(pdir / "run.json") if pdir is not None else None
            if pdir is None or not isinstance(prec, dict) or str(prec.get("tool") or "").strip() not in allowed:
                continue
            seen.add(pid)
            found.append((pdir, prec))
    return found


def resolve_upstream_run_records(
    workspace_root: Path,
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
    allowed_tools: Sequence[str],
    *,
    max_depth: int = 3,
) -> list[tuple[Path, dict[str, Any]]]:
    """Walk workspace /runs/<id>/... input provenance to collect upstream study tool runs."""
    allowed = {str(t).strip() for t in allowed_tools if str(t).strip()}
    seen = {d.name for d, _ in run_records}
    upstream: list[tuple[Path, dict[str, Any]]] = []
    frontier: Sequence[tuple[Path, Mapping[str, Any]]] = list(run_records)
    for _ in range(max_depth):
        next_frontier = _step_upstream_frontier(workspace_root, frontier, allowed, seen)
        if not next_frontier:
            break
        upstream.extend(next_frontier)
        frontier = next_frontier
    return upstream


def merge_lineage_params(
    primary_rec: Mapping[str, Any],
    upstream_records: Sequence[tuple[Path, Mapping[str, Any]]],
) -> dict[str, Any]:
    """Merge upstream and primary run params so multi-stage tuned parameters remain visible to surrogates."""
    merged: dict[str, Any] = {}
    for _, urec in reversed(upstream_records):
        uparams = urec.get("params")
        if isinstance(uparams, Mapping):
            merged.update(uparams)
    pparams = primary_rec.get("params")
    if isinstance(pparams, Mapping):
        merged.update(pparams)
    return merged


def has_existing_artifact(run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> bool:
    """Return True iff at least one run record declares or contains an on-disk output artifact."""
    for run_dir, record in run_records:
        if isinstance(record.get("outputs"), list) and record["outputs"]:
            return True
        if any(p.is_file() and p.name != "run.json" for p in run_dir.iterdir()):
            return True
    return False


def primary_objective_key(objective_spec: Sequence[Mapping[str, Any]]) -> str:
    """Return the first declared scalar objective key, defaulting to 'primary'."""
    for item in objective_spec:
        if isinstance(item, Mapping) and item.get("kind") == "scalar":
            key = str(item.get("key") or item.get("label") or "").strip()
            if key:
                return key
    return "primary"


def compact_recalled_snapshot(recalled: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Persist only compact experience prior fields needed to materialize Belief Cards."""
    return [
        {
            "id": e.get("id"),
            "kind": e.get("kind"),
            "content": e.get("content"),
            "cause": e.get("cause"),
            "move": e.get("move") or {},
            "param_priors": e.get("param_priors") or {},
            "q_eff": e.get("q_eff", e.get("q_value", 0.5)),
            "stale_version": bool(e.get("stale_version")),
        }
        for e in recalled
        if isinstance(e, Mapping)
    ]


def parse_iso_utc(raw: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string into timezone-aware UTC datetime."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def earliest_run_started_at(run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> str | None:
    """Return the earliest valid ISO started_at timestamp across single/batch/upstream run records."""
    parsed: list[tuple[datetime, str]] = []
    for _, rec in run_records:
        raw = rec.get("started_at")
        dt = parse_iso_utc(raw)
        if dt is not None and isinstance(raw, str):
            parsed.append((dt, raw.strip()))
    return min(parsed, key=lambda pair: pair[0])[1] if parsed else None


def matches_suggested_params(suggested: Mapping[str, Any] | None, observed_params: Mapping[str, Any]) -> bool | None:
    """Check whether observed effective params match frozen selected_params on all suggested keys."""
    if not isinstance(suggested, Mapping) or not suggested:
        return None
    eff = extract_effective_params(observed_params)
    for key, expected in suggested.items():
        if key not in eff or normalize_param_value(eff[key]) != normalize_param_value(expected):
            return False
    return True


def changed_axes_between(
    reference: Mapping[str, Any] | None,
    observed: Mapping[str, Any],
    space_keys: Sequence[str] | None,
) -> list[str]:
    """Return parameter names whose normalized values differ between reference and observed params."""
    if reference is None:
        return []
    eff_ref = extract_effective_params(reference)
    eff_obs = extract_effective_params(observed)
    keys = list(space_keys) if space_keys else sorted(set(eff_ref.keys()) | set(eff_obs.keys()))
    return [k for k in keys if normalize_param_value(eff_ref.get(k)) != normalize_param_value(eff_obs.get(k))]


def _is_finite_real(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _encode_unit_value(value: float, spec: Mapping[str, Any]) -> float:
    lo, hi = float(spec["low"]), float(spec["high"])
    if hi <= lo:
        return 0.5
    if bool(spec.get("log")) and lo > 0.0 and hi > 0.0 and value > 0.0:
        u = (math.log(value) - math.log(lo)) / (math.log(hi) - math.log(lo))
    else:
        u = (value - lo) / (hi - lo)
    return max(0.0, min(1.0, u))


def _exact_cat_match(val: Any, allowed: Sequence[Any]) -> bool:
    norm_v = normalize_param_value(val)
    for item in allowed:
        if isinstance(val, bool) != isinstance(item, bool):
            continue
        if norm_v == normalize_param_value(item):
            return True
    return False


def _trial_entered_card_region(
    card: BeliefCard,
    trial_params: Mapping[str, Any],
    search_space: Mapping[str, Mapping[str, Any]] | None,
) -> bool:
    """Pure-Python equivalent of compute_card_phi >= 0.5 (zero eager numpy)."""
    eff = extract_effective_params(trial_params)
    phi = 1.0
    for param, vals in card.region.items():
        if param not in eff:
            return False
        obs = eff[param]
        spec = search_space.get(param) if isinstance(search_space, Mapping) else None
        is_num_spec = isinstance(spec, Mapping) and str(spec.get("type") or "").lower() in ("float", "int")
        if is_num_spec and len(vals) == 2 and _is_finite_real(obs) and all(_is_finite_real(v) for v in vals):
            u_obs = _encode_unit_value(float(obs), spec)
            u_lo = _encode_unit_value(min(float(vals[0]), float(vals[1])), spec)
            u_hi = _encode_unit_value(max(float(vals[0]), float(vals[1])), spec)
            dist = max(0.0, u_lo - u_obs, u_obs - u_hi)
            phi *= math.exp(-0.5 * (dist / BOX_DECAY_WIDTH) ** 2)
        elif spec is None and len(vals) == 2 and _is_finite_real(obs) and all(_is_finite_real(v) for v in vals):
            lo, hi = min(float(vals[0]), float(vals[1])), max(float(vals[0]), float(vals[1]))
            phi *= 1.0 if (lo <= float(obs) <= hi) else 0.0
        else:
            phi *= 1.0 if _exact_cat_match(obs, vals) else 0.0
    return phi >= 0.5


def score_cards_for_trial(
    doc: Mapping[str, Any],
    trial: Mapping[str, Any],
    lineage_records: Sequence[tuple[Path, Mapping[str, Any]]],
) -> list[dict[str, Any]]:
    """Score active belief cards entered by trial params whose frozen_at <= run.json started_at."""
    if trial.get("role") != "search":
        return []
    active_raw = [
        c for c in (doc.get("belief_cards") or []) if isinstance(c, Mapping) and c.get("status", "active") == "active"
    ]
    if not active_raw:
        return []
    baseline = next((t for t in (doc.get("trials") or []) if t.get("role") == "baseline" and t.get("constraints_ok")), None)
    base_diag = flatten_trial_diagnostics(baseline)
    trial_diag = flatten_trial_diagnostics(trial)
    started_at = earliest_run_started_at(lineage_records)
    space = doc.get("frozen_search_space") or doc.get("last_search_space")
    search_space = space if isinstance(space, Mapping) and space else None
    results: list[dict[str, Any]] = []
    for raw in active_raw:
        try:
            card = BeliefCard.model_validate(raw)
        except ValidationError as exc:
            cid = str(raw.get("id") or "<unknown>")
            results.append(CardCheckResult(card_id=cid, status="not_tested", reason=f"invalid card: {exc}").model_dump(mode="json"))
            continue
        if not _trial_entered_card_region(card, trial, search_space):
            results.append(
                CardCheckResult(
                    card_id=card.id,
                    status="not_tested",
                    reason="trial params did not enter card region",
                    observable_key=card.observable.key if card.observable else None,
                ).model_dump(mode="json")
            )
            continue
        # Fail-closed: pass empty string when run.json lacks started_at so cards cannot bypass timestamp ordering.
        chk = evaluate_card_observable(card, base_diag, trial_diag, require_frozen_before=started_at or "")
        results.append(chk.model_dump(mode="json"))
    return results


def collect_causal_gate_evidence(
    doc: Mapping[str, Any],
    best_trials: Sequence[Mapping[str, Any]],
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[dict[str, Any], ...]]:
    """Extract refuted card IDs, overlapping parameter names, and winning-trial observable checks."""
    checks = [
        dict(item)
        for trial in best_trials
        for item in (trial.get("card_checks") or [])
        if isinstance(item, Mapping)
    ]
    refuted_ids = [str(c["card_id"]) for c in checks if c.get("status") == "refuted" and c.get("card_id")]
    refuted_set = set(refuted_ids)
    refuted_params = [
        str(k)
        for card in (doc.get("belief_cards") or [])
        if isinstance(card, Mapping)
        and str(card.get("id") or "") in refuted_set
        and isinstance(card.get("region"), Mapping)
        for k in card["region"].keys()
    ]
    return tuple(dict.fromkeys(refuted_ids)), tuple(dict.fromkeys(refuted_params)), tuple(checks)


def _study_objective_keys(doc: Mapping[str, Any]) -> tuple[str, ...]:
    return tuple(
        str(spec["key"]).strip()
        for spec in (doc.get("objective_spec") or ())
        if isinstance(spec, Mapping) and str(spec.get("key") or "").strip()
    )


def _load_existing_belief_cards(
    doc: Mapping[str, Any],
    effective_space: Mapping[str, Mapping[str, Any]],
    retire_set: set[str],
    freeze_ts: str,
    objective_keys: Sequence[str] | None = None,
) -> tuple[dict[str, BeliefCard], list[dict[str, Any]]]:
    raw_stored = [dict(c) for c in (doc.get("belief_cards") or []) if isinstance(c, Mapping)]
    active_by_id: dict[str, BeliefCard] = {}
    retired_dicts: list[dict[str, Any]] = []
    for raw in raw_stored:
        cid = str(raw.get("id") or "").strip()
        if cid in retire_set or raw.get("status") == "retired":
            retired_dicts.append({**raw, "status": "retired"})
            continue
        parsed, _ = validate_and_filter_cards(
            [raw], effective_space, existing_active=list(active_by_id.values()),
            max_active=MAX_ACTIVE_CARDS, objective_keys=objective_keys,
        )
        if parsed and parsed[0].status == "active":
            active_by_id[parsed[0].id] = parsed[0]
    if not raw_stored and isinstance(doc.get("recalled_experience_snapshot"), list):
        exp_cards = recalled_to_belief_cards(
            doc["recalled_experience_snapshot"],
            effective_space,
            objective_key=primary_objective_key(doc.get("objective_spec") or ()),
            frozen_at=freeze_ts,
        )
        for card in exp_cards:
            if card.id not in retire_set and card.id not in active_by_id and len(active_by_id) < MAX_ACTIVE_CARDS:
                active_by_id[card.id] = card
    return active_by_id, retired_dicts


def _apply_incoming_belief_cards(
    active_by_id: dict[str, BeliefCard],
    retired_dicts: list[dict[str, Any]],
    effective_space: Mapping[str, Mapping[str, Any]],
    incoming_cards: Sequence[Mapping[str, Any]],
    freeze_ts: str,
    *,
    objective_keys: Sequence[str] | None = None,
) -> list[dict[str, str]]:
    # Strip caller-supplied frozen_at so the backend exclusively owns freeze timestamps.
    cleaned = [{k: v for k, v in item.items() if k != "frozen_at"} for item in incoming_cards if isinstance(item, Mapping)]
    # Allow incoming study cards to supersede auto-seeded recalled experience cards on the same region.
    exp_by_sig = {
        card_region_signature(c, effective_space): c
        for c in active_by_id.values()
        if c.source == "experience" and c.origin_exp_id
    }
    non_exp_active = [c for c in active_by_id.values() if not (c.source == "experience" and c.origin_exp_id)]
    accepted, rejected = validate_and_filter_cards(
        cleaned, effective_space, existing_active=non_exp_active,
        max_active=MAX_ACTIVE_CARDS, objective_keys=objective_keys,
    )
    for card in accepted:
        sig = card_region_signature(card, effective_space)
        if (old_exp := exp_by_sig.pop(sig, None)) is not None and old_exp.id != card.id:
            active_by_id.pop(old_exp.id, None)
            retired_dicts.append({**old_exp.model_dump(mode="json"), "status": "retired"})
        if card.status == "retired":
            active_by_id.pop(card.id, None)
            retired_dicts.append(card.model_dump(mode="json"))
        else:
            active_by_id[card.id] = card.model_copy(update={"frozen_at": freeze_ts})
    while len(active_by_id) > MAX_ACTIVE_CARDS:
        drop_exp = next((c.id for c in active_by_id.values() if c.source == "experience" and c.origin_exp_id), None)
        if drop_exp is None:
            break
        retired_dicts.append({**active_by_id.pop(drop_exp).model_dump(mode="json"), "status": "retired"})
    return rejected


def merge_study_belief_cards(
    doc: Mapping[str, Any],
    effective_space: Mapping[str, Mapping[str, Any]],
    *,
    incoming_cards: Sequence[Mapping[str, Any]] | None,
    retire_card_ids: Sequence[str] | None,
    freeze_ts: str,
) -> tuple[list[BeliefCard], list[dict[str, Any]], list[dict[str, str]]]:
    """Merge persisted, recalled-experience, retired, and incoming belief cards fail-closed."""
    retire_set = {str(cid).strip() for cid in (retire_card_ids or ()) if str(cid).strip()}
    obj_keys = _study_objective_keys(doc) or None
    active_by_id, retired_dicts = _load_existing_belief_cards(
        doc, effective_space, retire_set, freeze_ts, objective_keys=obj_keys
    )
    rejected = (
        _apply_incoming_belief_cards(
            active_by_id, retired_dicts, effective_space, incoming_cards, freeze_ts, objective_keys=obj_keys
        )
        if incoming_cards is not None
        else []
    )
    return list(active_by_id.values()), retired_dicts, rejected
