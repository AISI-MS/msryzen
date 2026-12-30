"""L2 generic belief-card study ledger, fail-closed verification, PostLCB selection, and causal RSI."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...utils import now_iso, read_json, write_json_atomic
from ..jobs import cancel_job, reconcile_job
from ..runner import TERMINAL_STATUSES
from ._ledger_io import (
    STUDIES_DIR,
    changed_axes_between,
    collect_causal_gate_evidence,
    compact_recalled_snapshot,
    freeze_invariants,
    has_existing_artifact,
    load_study_doc,
    matches_suggested_params,
    merge_lineage_params,
    merge_study_belief_cards,
    new_study_id,
    normalize_objective_spec,
    primary_objective_key,
    require_study_dir,
    resolve_run_records,
    resolve_tool_metadata,
    resolve_upstream_run_records,
    safe_run_dir,
    safe_study_dir,
    score_cards_for_trial,
    study_lock,
    validate_init_basics,
    validate_min_search_trials,
)
from .diagnostics import compute_landscape_feedback, extract_run_diagnostics, validate_diagnostic_spec
from .eval import (
    HoldoutEvalResult,
    StudyAttribution,
    attach_baseline_values,
    collect_study_attribution,
    compute_archive_heads,
    evaluate_holdout_outcome,
    evaluate_single_sample_outcome,
    primary_scalar_score,
    refresh_all_badges,
    select_post_lcb_finalists,
    verify_run_membership_and_holdout,
)
from .metrics import (
    StudyError,
    canonical_batch_param_sig,
    evaluate_objective_item,
    extract_effective_params,
    extract_locked_invariant_keys,
    is_safe_relative_glob,
    verify_invariants,
)
from .rsi_policy import (
    apply_rsi_operations,
    apply_trial_q_updates,
    derive_baseline_when_context,
    recall_experiences,
    recalled_to_belief_cards,
    retire_and_compact,
    should_trigger_reflection,
)
from .rsi_store import RsiApplyContext, get_search_library_view
from .surrogate import (
    check_frozen_search_space,
    check_trial_params_against_frozen,
    suggest_next_candidates,
    validate_search_space,
)

_VALID_ROLES: frozenset[str] = frozenset({"baseline", "search", "holdout_baseline", "holdout_best"})
_TERMINAL_PHASES: frozenset[str] = frozenset({"done", "cancelled"})


@dataclass(frozen=True)
class SuggestOptions:
    """Optional belief-card updates and explicit candidate proposals for study_suggest."""

    belief_cards: Sequence[Mapping[str, Any]] | None = None
    retire_card_ids: Sequence[str] | None = None
    proposed_candidates: Sequence[Mapping[str, Any]] | None = None


def _compute_changed_axes(
    doc: Mapping[str, Any],
    role: str,
    merged_params: Mapping[str, Any],
) -> tuple[list[str], list[str]]:
    if role != "search":
        return [], []
    trials = doc.get("trials") or []
    baseline = next((t for t in trials if t.get("role") == "baseline" and t.get("constraints_ok")), None)
    inc_id = doc.get("declared_incumbent_trial_id")
    prev_inc = next((t for t in trials if t.get("trial_id") == inc_id), None) if inc_id else None
    if prev_inc is None:
        prev_sel = select_post_lcb_finalists(doc, k=1).declared_incumbent_trial_id
        prev_inc = next((t for t in trials if t.get("trial_id") == prev_sel), baseline) if prev_sel else baseline
    space = doc.get("frozen_search_space") or doc.get("last_search_space")
    space_keys = list(space.keys()) if isinstance(space, Mapping) and space else None
    return (
        changed_axes_between(baseline, merged_params, space_keys),
        changed_axes_between(prev_inc, merged_params, space_keys),
    )


def _require_no_active_thread_study(workspace_root: Path, thread_id: str | None) -> None:
    """Reject starting a new study while the same thread already has a non-terminal study."""
    if not thread_id:
        return
    for existing in list_studies(workspace_root, thread_id=thread_id):
        phase = str(existing.get("phase") or "")
        if phase not in _TERMINAL_PHASES:
            active_id = str(existing.get("study_id") or "")
            raise StudyError(
                "ACTIVE_STUDY_EXISTS",
                (
                    f"Thread '{thread_id}' already has an active study '{active_id}' "
                    f"(phase='{phase}'). Only one active optimization study is allowed per thread."
                ),
                (
                    f"Continue and conclude '{active_id}' via study_suggest / study_record / study_conclude, "
                    "or ask the user to stop it in the Optimization panel before starting a new study."
                ),
            )


def init_study(workspace_root: Path, root: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    """Create a frozen study ledger and convert recalled experiences into wide-prior Belief Cards."""
    thread_id = str(request["thread_id"]).strip() if request.get("thread_id") else None
    _require_no_active_thread_study(workspace_root, thread_id)
    goal, tools, outcome_kind, budget = validate_init_basics(request)
    min_search_trials = validate_min_search_trials(request, budget)
    objective_spec = normalize_objective_spec(outcome_kind, request.get("objective_spec"))
    invariants = freeze_invariants(workspace_root, request.get("invariants"))
    raw_frozen = request.get("frozen_search_space")
    frozen_space = validate_search_space(raw_frozen) if raw_frozen is not None else None
    diagnostic_spec = validate_diagnostic_spec(request.get("diagnostic_spec"))
    when_context = dict(request["when_context"]) if isinstance(request.get("when_context"), Mapping) else None
    tool_versions = dict(request["tool_versions"]) if isinstance(request.get("tool_versions"), Mapping) else None
    recalled = recall_experiences(root, tools, goal, tool_versions=tool_versions, when_context=when_context)
    study_id, ts = new_study_id(), now_iso()
    exp_cards = (
        recalled_to_belief_cards(
            recalled, frozen_space, objective_key=primary_objective_key(objective_spec), frozen_at=ts
        )
        if frozen_space is not None
        else []
    )
    doc: dict[str, Any] = {
        "study_id": study_id,
        "thread_id": thread_id,
        "phase": "baseline",
        "goal": goal,
        "tools": tools,
        "outcome_kind": outcome_kind,
        "objective_spec": objective_spec,
        "diagnostic_spec": diagnostic_spec,
        "invariants": invariants,
        "frozen_search_space": frozen_space,
        "last_search_space": frozen_space,
        "split": {
            "train": [str(p) for p in (request.get("train_inputs") or []) if str(p).strip()],
            "holdout": [str(p) for p in (request.get("holdout_inputs") or []) if str(p).strip()],
        },
        "budget_trials": budget,
        "min_search_trials": min_search_trials,
        "when_context": when_context,
        "tool_versions": tool_versions,
        "baseline_when_context": None,
        "recalled_exp_ids": [str(item["id"]) for item in recalled if item.get("id")],
        "recalled_experience_snapshot": compact_recalled_snapshot(recalled),
        "belief_cards": [c.model_dump(mode="json") for c in exp_cards],
        "pending_suggestion": None,
        "declared_incumbent_trial_id": None,
        "trials": [],
        "archive_branch_heads": [],
        "conclusion": None,
        "created_at": ts,
        "updated_at": ts,
    }
    studies_root = workspace_root.resolve() / STUDIES_DIR
    with study_lock(studies_root):
        _require_no_active_thread_study(workspace_root, thread_id)
        write_json_atomic(studies_root / study_id / "study.json", doc)
    return {"study": doc, "recalled_experiences": recalled}


def _build_trial_record(
    doc: Mapping[str, Any],
    request: Mapping[str, Any],
    run_info: tuple[list[str], Sequence[tuple[Path, Mapping[str, Any]]], str, bool, dict[str, Any], list[str]],
    eval_info: tuple[str, list[str], list[dict[str, Any]], str, list[dict[str, Any]]],
) -> dict[str, Any]:
    run_ids, run_records, param_sig, is_dup, merged_params, upstream_ids = run_info
    role, violations, outcomes, evidence_note, diagnostics = eval_info
    _, primary_rec = run_records[0]
    trial: dict[str, Any] = {
        "trial_id": f"t{len(doc['trials'])}",
        "role": role,
        "status": "done" if not violations else "failed",
        "badge": None,
        "run_ids": run_ids,
        "tool": str(primary_rec.get("tool") or ""),
        "params": merged_params,
        "parent_trial_id": str(request["parent_trial_id"]) if request.get("parent_trial_id") else None,
        "source_trial_id": str(request["source_trial_id"]) if request.get("source_trial_id") else None,
        "change_summary": str(request.get("change_summary") or "").strip(),
        "hypothesis": str(request.get("hypothesis") or "").strip(),
        "cited_ids": [str(c).strip() for c in (request.get("cited_ids") or []) if str(c).strip()],
        "constraints_ok": not violations,
        "constraint_violations": violations,
        "is_duplicate": is_dup,
        "outcomes": outcomes,
        "diagnostics": diagnostics,
        "evidence_note": evidence_note or None,
        "param_sig": param_sig,
        "recorded_at": now_iso(),
    }
    if upstream_ids:
        trial["upstream_run_ids"] = upstream_ids
    return trial


def _apply_post_baseline_rescore(doc: dict[str, Any], root: Path | None) -> list[dict[str, Any]] | None:
    derived = derive_baseline_when_context(doc)
    user_ctx = doc.get("when_context") if isinstance(doc.get("when_context"), Mapping) else {}
    merged_ctx = {**derived, **user_ctx}
    doc["baseline_when_context"] = merged_ctx
    if root is None:
        return None
    post_recalled = recall_experiences(
        root,
        doc["tools"],
        doc["goal"],
        tool_versions=doc.get("tool_versions") if isinstance(doc.get("tool_versions"), Mapping) else None,
        when_context=merged_ctx,
    )
    if post_recalled:
        doc["recalled_exp_ids"] = [str(item["id"]) for item in post_recalled if item.get("id")]
        doc["recalled_experience_snapshot"] = compact_recalled_snapshot(post_recalled)
    return post_recalled


def _collect_trial_violations(
    doc: Mapping[str, Any],
    workspace_root: Path,
    role: str,
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
    opts: Mapping[str, Any],
) -> list[str]:
    tool_defaults, tool_flags = opts["tool_meta"]
    split = doc.get("split") if isinstance(doc.get("split"), Mapping) else None
    lineage_records = list(opts.get("upstream_records") or ()) + list(run_records)
    violations = verify_invariants(
        doc.get("invariants") or {},
        workspace_root,
        lineage_records,
        tool_defaults=tool_defaults,
        tool_param_flags=tool_flags,
        split_scope=(role, split) if split is not None else None,
    )
    frozen_space = doc.get("frozen_search_space")
    if role == "search" and isinstance(frozen_space, Mapping) and frozen_space:
        baseline = next((t for t in doc["trials"] if t.get("role") == "baseline" and t.get("constraints_ok")), None)
        base_params = extract_effective_params(baseline) if baseline is not None else None
        merged = opts.get("merged_params")
        trial_eff = extract_effective_params({"params": merged} if isinstance(merged, Mapping) else run_records[0][1])
        violations.extend(check_trial_params_against_frozen(frozen_space, trial_eff, base_params))
    if doc["outcome_kind"] == "discovery":
        if not str(opts["evidence_note"]):
            violations.append("Discovery trial requires a non-empty evidence_note bound to run artifacts.")
        if not has_existing_artifact(run_records):
            violations.append("Discovery trial run has no artifacts on disk.")
    return violations


def _validate_record_preconditions(doc: Mapping[str, Any], study_id: str, role: str) -> None:
    if doc.get("phase") in _TERMINAL_PHASES:
        raise StudyError("STUDY_TERMINAL", f"Study '{study_id}' is already {doc.get('phase')}.", "Start a new study.")
    if role not in _VALID_ROLES:
        raise StudyError("INVALID_ROLE", f"Invalid trial role '{role}'.", f"Use one of: {', '.join(sorted(_VALID_ROLES))}.")
    budget = max(1, int(doc.get("budget_trials") or 12))
    search_used = sum(1 for t in (doc.get("trials") or []) if t.get("role") == "search")
    if role == "search" and search_used >= budget:
        raise StudyError(
            "BUDGET_EXCEEDED",
            f"Search trial budget ({budget}) already exhausted for study '{study_id}'.",
            "Proceed to holdout verification or call study_conclude.",
        )


def _finalize_recorded_trial(
    study_dir: Path,
    doc: dict[str, Any],
    trial: dict[str, Any],
    *,
    role: str,
    root: Path | None,
) -> dict[str, Any]:
    doc["trials"].append(trial)
    if role in ("baseline", "search"):
        doc["pending_suggestion"] = None
    refresh_all_badges(doc)
    doc["archive_branch_heads"] = compute_archive_heads(
        doc["trials"], search_space=doc.get("frozen_search_space") or doc.get("last_search_space")
    )
    doc["phase"] = "verifying" if role in ("holdout_baseline", "holdout_best") else "exploring"
    post_recalled = _apply_post_baseline_rescore(doc, root) if (role == "baseline" and trial["constraints_ok"]) else None
    selection = select_post_lcb_finalists(doc, k=2)
    doc["declared_incumbent_trial_id"] = selection.declared_incumbent_trial_id
    doc["updated_at"] = now_iso()
    write_json_atomic(study_dir / "study.json", doc)
    payload: dict[str, Any] = {
        "study": doc,
        "trial": trial,
        "card_checks": trial.get("card_checks") or [],
        "followed_suggestion": trial.get("followed_suggestion"),
        "changed_axes_vs_x0": trial.get("changed_axes_vs_x0") or [],
        "changed_axes_vs_prev_incumbent": trial.get("changed_axes_vs_prev_incumbent") or [],
        "declared_incumbent_trial_id": selection.declared_incumbent_trial_id,
        "landscape_feedback": compute_landscape_feedback(doc, recommended_finalists=selection.finalist_trial_ids),
        "recommended_finalists": selection.finalist_trial_ids,
    }
    if post_recalled is not None:
        payload["post_baseline_recalled"] = post_recalled
    return payload


def _record_trial_locked(
    workspace_root: Path,
    study_dir: Path,
    study_id: str,
    request: Mapping[str, Any],
    opts: Mapping[str, Any],
) -> dict[str, Any]:
    doc = load_study_doc(study_dir, study_id)
    role = str(request.get("role") or "search").strip()
    _validate_record_preconditions(doc, study_id, role)
    source_tid = str(request["source_trial_id"]).strip() if request.get("source_trial_id") else None
    run_ids, run_records = resolve_run_records(workspace_root, str(request.get("run_id") or "").strip())
    upstream_records = resolve_upstream_run_records(workspace_root, run_records, doc.get("tools") or ())
    merged_params = merge_lineage_params(run_records[0][1], upstream_records)
    verify_run_membership_and_holdout(doc, role, run_ids, run_records, source_trial_id=source_tid, lineage=(upstream_records, merged_params))
    param_sig = canonical_batch_param_sig([*upstream_records, *run_records])
    is_dup = any(t.get("param_sig") == param_sig and t.get("role") == role for t in doc["trials"])
    evidence_note = str(request.get("evidence_note") or "").strip()
    v_opts = {**opts, "evidence_note": evidence_note, "upstream_records": upstream_records, "merged_params": merged_params}
    violations = _collect_trial_violations(doc, workspace_root, role, run_records, v_opts)
    outcomes = [evaluate_objective_item(item, run_records) for item in doc.get("objective_spec") or []]
    if role == "search":
        attach_baseline_values(outcomes, doc["trials"])
    diagnostics = extract_run_diagnostics(doc.get("diagnostic_spec") or [], run_records)
    upstream_ids = [d.name for d, _ in upstream_records]
    trial = _build_trial_record(doc, request, (run_ids, run_records, param_sig, is_dup, merged_params, upstream_ids), (role, violations, outcomes, evidence_note, diagnostics))
    changed_vs_x0, changed_vs_prev_inc = _compute_changed_axes(doc, role, merged_params)
    pending = doc.get("pending_suggestion") if isinstance(doc.get("pending_suggestion"), Mapping) else None
    followed = matches_suggested_params(pending.get("selected_params") if pending else None, merged_params) if role == "search" else None
    card_checks = score_cards_for_trial(doc, trial, [*upstream_records, *run_records])
    trial.update(
        followed_suggestion=followed,
        card_checks=card_checks,
        changed_axes_vs_x0=changed_vs_x0,
        changed_axes_vs_prev_incumbent=changed_vs_prev_inc,
    )
    return _finalize_recorded_trial(study_dir, doc, trial, role=role, root=opts["root"])


def record_trial(
    workspace_root: Path,
    study_id: str,
    request: Mapping[str, Any],
    *,
    root: Path | None = None,
    tool_defaults: Mapping[str, Mapping[str, Any]] | None = None,
    tool_param_flags: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Deterministically verify a run or batch, extract outcomes/diagnostics, and append a trial."""
    study_dir = require_study_dir(workspace_root, study_id)
    tool_meta = resolve_tool_metadata(root, tool_defaults, tool_param_flags)
    with study_lock(study_dir):
        return _record_trial_locked(workspace_root, study_dir, study_id, request, {"tool_meta": tool_meta, "root": root})


def _is_first_holdout_gain(root: Path, tools: Sequence[str], validation_mode: str) -> bool:
    if validation_mode != "holdout_verified":
        return False
    target = {t.lower() for t in tools}
    for entry in get_search_library_view(root).get("active") or []:
        if {str(t).lower() for t in (entry.get("scope_tools") or [])} & target and int(entry.get("confidence_v", 0)) >= 2:
            return False
    return True


def _existing_tool_rules(root: Path, tools: Sequence[str]) -> list[dict[str, Any]]:
    target = {t.strip().lower() for t in tools if t.strip()}
    matched = [
        {
            "id": entry.get("id"),
            "kind": entry.get("kind"),
            "content": entry.get("content"),
            "when": entry.get("when") or {},
            "param_priors": entry.get("param_priors") or {},
            "q_value": entry.get("q_value"),
            "uses": entry.get("uses"),
        }
        for entry in get_search_library_view(root).get("active") or []
        if {str(t).strip().lower() for t in (entry.get("scope_tools") or [])} & target
    ]
    return matched[:10]


def _build_reflection_context(
    root: Path, doc: Mapping[str, Any], best_trials: Sequence[Mapping[str, Any]], validation_mode: str, reward_r: float
) -> dict[str, Any]:
    trials = doc.get("trials") or []
    _, _, winning_checks = collect_causal_gate_evidence(doc, best_trials)
    return {
        "study_id": doc["study_id"],
        "goal": doc["goal"],
        "tools": doc["tools"],
        "validation_mode": validation_mode,
        "reward_r": reward_r,
        "baseline_when_context": doc.get("baseline_when_context") or {},
        "locked_invariant_keys": list(extract_locked_invariant_keys(doc.get("invariants"))),
        "baseline": next((t for t in trials if t.get("role") == "baseline"), None),
        "best_trials": list(best_trials),
        "belief_cards": list(doc.get("belief_cards") or []),
        "winning_card_checks": list(winning_checks),
        "failed_trials": [t for t in trials if not t.get("constraints_ok") or t.get("badge") == "fail"][:5],
        "existing_tool_rules": _existing_tool_rules(root, doc["tools"]),
    }


def _resolve_conclusion_winners(
    holdout: HoldoutEvalResult, attrib: StudyAttribution, outcome_kind: str | None
) -> tuple[list[str], list[str]]:
    trials = list(attrib.best_trials)
    if outcome_kind == "scalar" and len(trials) > 1:
        if holdout.winning_source_trial_id:
            matched = [t for t in trials if str(t.get("trial_id") or "") == holdout.winning_source_trial_id]
            trials = matched[:1] if matched else trials
        if len(trials) > 1:
            winner = max(
                trials,
                key=lambda t: primary_scalar_score(t) if primary_scalar_score(t) is not None else float("-inf"),
            )
            trials = [winner]
        return [str(t["trial_id"]) for t in trials], list(
            dict.fromkeys(str(rid) for t in trials for rid in (t.get("run_ids") or []))
        )
    return [str(t["trial_id"]) for t in trials], list(attrib.win_runs)


def _build_conclusion_payload(
    holdout: HoldoutEvalResult,
    attrib: StudyAttribution,
    stats: Mapping[str, Any],
    *,
    outcome_kind: str | None = None,
) -> dict[str, Any]:
    paired_res = holdout.paired
    p_gain = paired_res.get("p_gain") if isinstance(paired_res, Mapping) else None
    p_adj = paired_res.get("p_adj") if isinstance(paired_res, Mapping) else p_gain
    best_trial_ids, winning_run_ids = _resolve_conclusion_winners(holdout, attrib, outcome_kind)
    return {
        "validation_mode": holdout.validation_mode,
        "best_trial_ids": best_trial_ids,
        "winning_holdout_trial_id": holdout.winning_holdout_trial_id,
        "winning_source_trial_id": holdout.winning_source_trial_id,
        "winning_run_ids": winning_run_ids,
        "failed_run_ids": attrib.fail_runs,
        "paired_mcnemar": paired_res,
        "paired_mcnemar_p": p_gain,
        "paired_mcnemar_p_adj": p_adj,
        "holdout_candidates": list(holdout.holdout_candidates),
        "reward_r": stats["reward_r"],
        "surprise_p": stats["surprise_p"],
        "expected_utility": stats["u_bar"],
        "trigger_reflection": stats["trigger"],
        "rsi_summary": {
            "q_updated": stats["q_res"]["q_updated"],
            "added": stats["ops_res"]["added"],
            "edited": stats["ops_res"]["edited"],
            "deleted": stats["ops_res"]["deleted"],
            "rejected": stats["ops_res"]["rejected"],
            "retired": stats["life_res"]["retired"],
            "compacted": stats["life_res"]["compacted"],
        },
    }


def _run_conclude_rsi_pipeline(
    root: Path, doc: Mapping[str, Any], holdout: HoldoutEvalResult, attrib: StudyAttribution, rsi_ops: Sequence[Mapping[str, Any]] | None
) -> dict[str, Any]:
    study_id = str(doc["study_id"])
    # Compute SELM utility surprise against pre-update prior Q values before applying EMA updates.
    trigger, surprise_p, u_bar = should_trigger_reflection(
        root,
        reward_r=holdout.reward_r,
        recalled_ids=doc.get("recalled_exp_ids") or [],
        has_new_failure=bool(attrib.fail_runs),
        first_holdout_gain=_is_first_holdout_gain(root, doc["tools"], holdout.validation_mode),
    )
    neutral_cited = attrib.search_cited if (holdout.validation_mode == "no_improvement" and holdout.reward_r == 0.0) else ()
    q_res = apply_trial_q_updates(
        root, winning_cited_ids=attrib.win_cited, failed_cited_ids=attrib.fail_cited, reward_r=holdout.reward_r, study_id=study_id, neutral_cited_ids=neutral_cited
    )
    ops_res: dict[str, Any] = {"added": [], "edited": [], "deleted": [], "rejected": []}
    if rsi_ops and trigger:
        refuted_ids, refuted_params, win_checks = collect_causal_gate_evidence(doc, attrib.best_trials)
        ctx = RsiApplyContext(
            study_id=study_id,
            validation_mode=holdout.validation_mode,
            reward_r=holdout.reward_r,
            verified_run_ids=tuple(attrib.win_runs),
            failed_run_ids=tuple(attrib.fail_runs),
            locked_invariant_keys=extract_locked_invariant_keys(doc.get("invariants")),
            refuted_card_ids=refuted_ids,
            refuted_params=refuted_params,
            winning_card_checks=win_checks,
        )
        ops_res = apply_rsi_operations(root, rsi_ops, ctx)
    return {
        "reward_r": holdout.reward_r,
        "surprise_p": surprise_p,
        "u_bar": u_bar,
        "trigger": trigger,
        "q_res": q_res,
        "ops_res": ops_res,
        "life_res": retire_and_compact(root),
    }


def _conclude_study_locked(workspace_root: Path, root: Path, study_dir: Path, study_id: str, opts: Mapping[str, Any]) -> dict[str, Any]:
    doc = load_study_doc(study_dir, study_id)
    if doc.get("phase") in _TERMINAL_PHASES:
        raise StudyError("STUDY_ALREADY_TERMINAL", f"Study '{study_id}' is already '{doc.get('phase')}'.", "Start a new study.")
    min_search = max(0, int(doc.get("min_search_trials") or 0))
    valid_search_count = sum(
        1 for t in (doc.get("trials") or []) if t.get("role") == "search" and t.get("constraints_ok")
    )
    if min_search > 0 and doc.get("outcome_kind") in ("scalar", "multi") and valid_search_count < min_search:
        raise StudyError(
            "PREMATURE_CONCLUSION",
            f"Study '{study_id}' has only {valid_search_count} valid search trial(s), below min_search_trials={min_search}.",
            f"Record at least {min_search} valid constraints_ok search trial(s) before calling study_conclude.",
        )
    if (doc.get("split") or {}).get("holdout"):
        holdout = evaluate_holdout_outcome(
            doc, lambda rid: safe_run_dir(workspace_root, rid), key_file_glob=opts["key_file_glob"], key_columns=opts["key_columns"]
        )
        attrib = collect_study_attribution(doc, winning_source_trial_id=holdout.winning_source_trial_id)
    else:
        attrib = collect_study_attribution(doc)
        v_mode, rew = evaluate_single_sample_outcome(doc, attrib.best_trials)
        holdout = HoldoutEvalResult(validation_mode=v_mode, reward_r=rew, paired=None)
    stats = _run_conclude_rsi_pipeline(root, doc, holdout, attrib, opts.get("rsi_ops"))
    doc["conclusion"] = _build_conclusion_payload(holdout, attrib, stats, outcome_kind=str(doc.get("outcome_kind") or ""))
    doc["phase"], doc["updated_at"] = "done", now_iso()
    write_json_atomic(study_dir / "study.json", doc)
    return {
        "study": doc,
        "trigger_reflection": stats["trigger"],
        "surprise_p": stats["surprise_p"],
        "expected_utility": stats["u_bar"],
        "reflection_context": _build_reflection_context(root, doc, attrib.best_trials, holdout.validation_mode, holdout.reward_r),
    }


def conclude_study(
    workspace_root: Path, root: Path, study_id: str, *, rsi_ops: Sequence[Mapping[str, Any]] | None = None,
    key_file_glob: str | None = None, key_columns: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Conclude a study, verify Top-K holdout/McNemar, update MemRL Q-values, and gate SELM reflection."""
    if key_file_glob is not None and not is_safe_relative_glob(key_file_glob):
        raise StudyError("INVALID_FILE_GLOB", f"Invalid key_file_glob {key_file_glob!r}.", "Use a safe relative glob.")
    study_dir = require_study_dir(workspace_root, study_id)
    with study_lock(study_dir):
        return _conclude_study_locked(
            workspace_root, root, study_dir, study_id, {"rsi_ops": rsi_ops, "key_file_glob": key_file_glob, "key_columns": key_columns}
        )


def apply_study_reflection_ops(workspace_root: Path, root: Path, study_id: str, ops: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Apply post-conclude reflection CRUD operations through Contract/Replay/Graveyard gates."""
    study_dir = require_study_dir(workspace_root, study_id)
    with study_lock(study_dir):
        doc = load_study_doc(study_dir, study_id)
        conclusion = doc.get("conclusion")
        if not isinstance(conclusion, dict):
            raise StudyError("STUDY_NOT_CONCLUDED", f"Study '{study_id}' has no conclusion yet.", "Call conclude_study first.")
        win_tids = set(conclusion.get("best_trial_ids") or ())
        best_trials = [t for t in (doc.get("trials") or []) if str(t.get("trial_id") or "") in win_tids]
        refuted_ids, refuted_params, win_checks = collect_causal_gate_evidence(doc, best_trials)
        ctx = RsiApplyContext(
            study_id=study_id,
            validation_mode=str(conclusion.get("validation_mode") or "no_improvement"),
            reward_r=float(conclusion.get("reward_r") or 0.0),
            verified_run_ids=tuple(conclusion.get("winning_run_ids") or ()),
            failed_run_ids=tuple(conclusion.get("failed_run_ids") or ()),
            locked_invariant_keys=extract_locked_invariant_keys(doc.get("invariants")),
            refuted_card_ids=refuted_ids,
            refuted_params=refuted_params,
            winning_card_checks=win_checks,
        )
        ops_res, life_res = apply_rsi_operations(root, ops, ctx), retire_and_compact(root)
        summary = conclusion.setdefault("rsi_summary", {})
        for key in ("added", "edited", "deleted", "rejected"):
            summary[key] = [*list(summary.get(key) or []), *ops_res[key]]
        for key in ("retired", "compacted"):
            summary[key] = [*list(summary.get(key) or []), *life_res[key]]
        doc["updated_at"] = now_iso()
        write_json_atomic(study_dir / "study.json", doc)
        return {"study": doc, "applied": ops_res, "lifecycle": life_res}


def _cancel_trial_runs(workspace_root: Path, trials: Sequence[Mapping[str, Any]]) -> None:
    for trial in trials:
        for rid in trial.get("run_ids") or []:
            rec = reconcile_job(workspace_root, str(rid), include_log_tail=False)
            if rec is not None and rec.get("status") not in TERMINAL_STATUSES:
                cancel_job(workspace_root, str(rid))


def cancel_study(workspace_root: Path, study_id: str) -> dict[str, Any] | None:
    """Cancel any active runs referenced by study_id and mark the study phase as cancelled."""
    study_dir = safe_study_dir(workspace_root, study_id)
    if study_dir is None:
        return None
    with study_lock(study_dir):
        doc = read_json(study_dir / "study.json")
        if not isinstance(doc, dict):
            return None
        if doc.get("phase") == "done":
            raise StudyError("STUDY_ALREADY_DONE", f"Study '{study_id}' is already done and cannot be cancelled.", "Start a new study.")
        if doc.get("phase") == "cancelled":
            return doc
        _cancel_trial_runs(workspace_root, doc.get("trials") or [])
        doc["phase"], doc["updated_at"] = "cancelled", now_iso()
        write_json_atomic(study_dir / "study.json", doc)
        return doc


def list_studies(workspace_root: Path, *, thread_id: str | None = None) -> list[dict[str, Any]]:
    """List study ledgers inside workspace_root/studies/, optionally filtered by thread_id."""
    studies_root = (workspace_root / STUDIES_DIR).resolve()
    if not studies_root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for path in sorted(studies_root.glob("*/study.json")):
        if path.is_symlink() or path.parent.is_symlink() or not path.resolve().is_relative_to(studies_root):
            continue
        doc = read_json(path)
        if isinstance(doc, dict) and (thread_id is None or doc.get("thread_id") == thread_id):
            found.append(doc)
    found.sort(key=lambda item: str(item.get("updated_at") or item.get("created_at") or ""), reverse=True)
    return found


def get_study(workspace_root: Path, study_id: str) -> dict[str, Any] | None:
    """Read a single study ledger by study_id, returning None if absent or invalid."""
    study_dir = safe_study_dir(workspace_root, study_id)
    if study_dir is None:
        return None
    doc = read_json(study_dir / "study.json")
    return doc if isinstance(doc, dict) else None


def _resolve_effective_suggest_space(
    doc: Mapping[str, Any],
    search_space: Mapping[str, Mapping[str, Any]] | None,
) -> Mapping[str, Mapping[str, Any]]:
    frozen = doc.get("frozen_search_space")
    if search_space is not None:
        validated = validate_search_space(search_space)
        if isinstance(frozen, Mapping) and frozen:
            check_frozen_search_space(frozen, validated)
        return validated
    effective = frozen or doc.get("last_search_space") or {}
    if not isinstance(effective, Mapping) or not effective:
        raise StudyError(
            "INVALID_SEARCH_SPACE",
            "search_space is required without frozen_search_space.",
            "Pass search_space or declare frozen_search_space.",
        )
    return effective


def suggest_next_study_candidates(
    workspace_root: Path,
    study_id: str,
    search_space: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    options: SuggestOptions | None = None,
    seed: int = 42,
) -> dict[str, Any]:
    """Freeze belief cards, fit ModelA_Cal + Soft BMA, and persist the round's idempotent pending suggestion."""
    opts = options or SuggestOptions()
    study_dir = require_study_dir(workspace_root, study_id)
    with study_lock(study_dir):
        doc = load_study_doc(study_dir, study_id)
        if doc.get("phase") in _TERMINAL_PHASES:
            raise StudyError("STUDY_TERMINAL", f"Study '{study_id}' is already {doc.get('phase')}.", "Start a new study.")
        effective_space = _resolve_effective_suggest_space(doc, search_space)
        trial_count = len(doc.get("trials") or [])
        pending = doc.get("pending_suggestion")
        if isinstance(pending, Mapping) and pending.get("after_trial_count") == trial_count and isinstance(pending.get("suggestion"), Mapping):
            return {**dict(pending["suggestion"]), "frozen_at": pending.get("frozen_at"), "idempotent_replay": True}
        freeze_ts = now_iso()
        active_cards, retired_dicts, ledger_rejected = merge_study_belief_cards(
            doc, effective_space, incoming_cards=opts.belief_cards, retire_card_ids=opts.retire_card_ids, freeze_ts=freeze_ts
        )
        if opts.belief_cards and len(ledger_rejected) >= len(opts.belief_cards):
            # Fail closed before freezing pending_suggestion so callers can fix malformed cards in the same round.
            obj_keys = [str(s.get("key")) for s in (doc.get("objective_spec") or ()) if isinstance(s, Mapping) and s.get("key")]
            reasons = "; ".join(f"{r.get('id', '?')}: {r.get('reason', 'invalid')}" for r in ledger_rejected[:4])
            raise StudyError(
                "INVALID_BELIEF_CARDS",
                f"All {len(opts.belief_cards)} submitted belief_cards were rejected: {reasons}",
                f"Fix card schema (region={{<param>: [lo, hi]|[val,...]}}, effects={{<objective_key>: {{direction, magnitude, confidence}}}} with objective_key in {obj_keys}) and call study_suggest again.",
            )
        doc["belief_cards"] = [c.model_dump(mode="json") for c in active_cards] + retired_dicts
        result = suggest_next_candidates(
            doc, effective_space, belief_cards=active_cards, proposed_candidates=opts.proposed_candidates, seed=seed
        )
        if ledger_rejected:
            result["rejected_cards"] = [*ledger_rejected, *list(result.get("rejected_cards") or [])]
        result["frozen_at"], result["idempotent_replay"] = freeze_ts, False
        doc["declared_incumbent_trial_id"] = result.get("declared_incumbent_trial_id")
        doc["pending_suggestion"] = {
            "after_trial_count": trial_count,
            "frozen_at": freeze_ts,
            "selected_params": result.get("selected_params"),
            "suggestion": result,
        }
        if search_space is not None and not doc.get("frozen_search_space"):
            doc["last_search_space"] = validate_search_space(search_space)
        doc["updated_at"] = freeze_ts
        write_json_atomic(study_dir / "study.json", doc)
        return result
