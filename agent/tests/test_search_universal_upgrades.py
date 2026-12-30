"""Regression tests for universal search upgrades (cliff scaling, two-space routing, cache, guards)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from msryzen.runtime.search import (
    BeliefCard,
    ObservableSpec,
    StageCacheEntry,
    StudyError,
    SymbolicCard,
    allocate_two_space_step,
    canonical_symbolic_config_key,
    clusters_to_evidence,
    collect_study_attribution,
    conclude_study,
    evaluate_card_observable,
    evaluate_symbolic_card,
    flatten_trial_diagnostics,
    init_study,
    is_isotope_zone,
    lookup_stage_cache,
    merge_stage_diagnostics,
    record_trial,
    select_parsimonious_symbolic_winner,
    should_accept_refinement_candidate,
    stage_cache_key,
    store_stage_cache,
    suggest_next_candidates,
    summarize_shift_diagnostics,
)
from msryzen.runtime.search._gp import iqr_linear_standardize
from msryzen.runtime.search.eval import HoldoutEvalResult, StudyAttribution
from msryzen.runtime.search.ledger import _build_conclusion_payload
from msryzen.utils import write_json_atomic

JOINT_SPACE: dict[str, dict[str, Any]] = {
    "sn_one": {"type": "float", "low": 1.0, "high": 5.0},
    "sn_two": {"type": "float", "low": 0.5, "high": 3.0},
    "tol": {"type": "int", "low": 5, "high": 25},
    "num_shift": {"type": "categorical", "choices": [0, 1, 2]},
    "mode": {"type": "categorical", "choices": ["A", "A,B", "A,B,C"]},
}
BASE_PARAMS: dict[str, Any] = {
    "sn_one": 3.0,
    "sn_two": 1.0,
    "tol": 10,
    "num_shift": 1,
    "mode": "A,B,C",
}


def _make_doc(trials: list[tuple[str, dict[str, Any], float]], *, budget: int = 12) -> dict[str, Any]:
    return {
        "study_id": "study_universal",
        "outcome_kind": "scalar",
        "budget_trials": budget,
        "objective_spec": [{"key": "score", "label": "score", "kind": "scalar", "direction": "max"}],
        "frozen_search_space": JOINT_SPACE,
        "trials": [
            {
                "trial_id": f"t{i}",
                "role": role,
                "status": "completed",
                "constraints_ok": True,
                "params": params,
                "outcomes": [{"key": "score", "kind": "scalar", "value": val}],
            }
            for i, (role, params, val) in enumerate(trials)
        ],
    }


def _seed_run(ws: Path, run_id: str, *, params: dict[str, Any], n_rows: int) -> None:
    run_dir = ws / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    rows = ["id\tscore", *(f"hit_{i}\t1.0" for i in range(n_rows))]
    (run_dir / "out.tsv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    write_json_atomic(
        run_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "tool": "demo_tool",
            "run_id": run_id,
            "status": "completed",
            "exit_code": 0,
            "duration_s": 1.0,
            "params": params,
            "inputs": {},
            "outputs": [{"path": f"/runs/{run_id}/out.tsv", "kind": "table", "bytes": 16}],
        },
    )


def test_cliff_standardization_bounds_variance_and_preserves_order() -> None:
    """Lower-tail compression keeps scale bounded on cliff crashes while staying exact linear on upper tails."""
    z_cliff, _, sy_cliff, _ = iqr_linear_standardize([160.0, 70.0, 150.0, 111.0, 81.0, 6.0, 9.0])
    z_upper, _, _, _ = iqr_linear_standardize([3862.0, 5200.0, 5400.0, 5350.0])
    z_small, _, _, _ = iqr_linear_standardize([0.0, 0.25, 0.33])

    assert sy_cliff < 25.0
    assert all(z_cliff[a] > z_cliff[b] for a, b in [(0, 2), (2, 3), (3, 4), (4, 1), (1, 6), (6, 5)])
    assert z_upper[0] < z_upper[1] < z_upper[3] < z_upper[2]
    assert abs((z_upper[2] - z_upper[1]) / (z_upper[3] - z_upper[1]) - 200.0 / 150.0) < 1e-6
    assert abs((z_small[2] - z_small[0]) / (z_small[1] - z_small[0]) - 0.33 / 0.25) < 1e-6


def test_mid_budget_untested_card_not_hijacked_by_neutral_discrete_probe() -> None:
    """Untested positive 1-2 axis cards run unconfounded at x_inc while negative discrete cards veto cliffs."""
    trials = [
        ("baseline", BASE_PARAMS, 160.0),
        ("search", {**BASE_PARAMS, "mode": "A,B"}, 70.0),
        ("search", {**BASE_PARAMS, "sn_one": 1.2}, 150.0),
        ("search", {**BASE_PARAMS, "tol": 21}, 111.0),
        ("search", {**BASE_PARAMS, "num_shift": 2}, 162.0),
    ]
    cards = [
        {
            "id": "c_tight_tol",
            "status": "active",
            "region": {"tol": [5, 8]},
            "effects": {"score": {"direction": "up", "magnitude": "medium", "confidence": "high"}},
            "source": "measured",
            "cause": "widening tol dropped score monotonically",
            "evidence": "measured trial drop",
        },
        {
            "id": "c_no_zero_shift",
            "status": "active",
            "region": {"num_shift": [0]},
            "effects": {"score": {"direction": "down", "magnitude": "large", "confidence": "high"}},
            "source": "documentation",
            "cause": "disabling shifts drops modified matches",
            "evidence": "baseline diagnostics",
        },
    ]
    sug = suggest_next_candidates(_make_doc(trials), JOINT_SPACE, belief_cards=cards, seed=42)
    sel = sug["selected_params"]
    assert "discrete_probe" not in sug["top3_audit"][0]["source"]
    assert 5 <= sel["tol"] <= 8
    assert sel["sn_one"] == 3.0 and sel["num_shift"] == 2 and sel["mode"] == "A,B,C"


def test_premature_conclusion_guard_enforced_when_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When min_search_trials > 0 is set, study_conclude fails closed until enough valid search trials exist."""
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data"))
    ws = tmp_path / "ws"
    ws.mkdir()
    init_res = init_study(
        ws,
        tmp_path,
        {
            "goal": "maximize hits",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "budget_trials": 8,
            "min_search_trials": 3,
            "objective_spec": [
                {
                    "key": "hits",
                    "label": "hits",
                    "kind": "scalar",
                    "source": "table_row_count",
                    "file_glob": "*.tsv",
                    "direction": "max",
                }
            ],
        },
    )
    sid = init_res["study"]["study_id"]
    _seed_run(ws, "r-base", params={"x": 1.0}, n_rows=10)
    _seed_run(ws, "r-s1", params={"x": 2.0}, n_rows=14)
    record_trial(ws, sid, {"run_id": "r-base", "role": "baseline"})
    record_trial(ws, sid, {"run_id": "r-s1", "role": "search"})

    with pytest.raises(StudyError) as exc_info:
        conclude_study(ws, tmp_path, sid)
    assert exc_info.value.code == "PREMATURE_CONCLUSION"

    _seed_run(ws, "r-s2", params={"x": 3.0}, n_rows=18)
    _seed_run(ws, "r-s3", params={"x": 4.0}, n_rows=16)
    record_trial(ws, sid, {"run_id": "r-s2", "role": "search"})
    record_trial(ws, sid, {"run_id": "r-s3", "role": "search"})
    concluded = conclude_study(ws, tmp_path, sid)
    assert concluded["study"]["phase"] == "done"
    assert concluded["study"]["conclusion"]["best_trial_ids"] == ["t2"]


def test_scalar_study_conclusion_emits_single_finalist() -> None:
    """Scalar studies collapse attribution and conclusion payloads to a single top finalist."""
    doc = {
        "study_id": "s-multi-badge",
        "outcome_kind": "scalar",
        "objective_spec": [{"key": "hits", "label": "hits", "kind": "scalar", "direction": "max"}],
        "frozen_search_space": {"x": {"type": "float", "low": 0.0, "high": 10.0}},
        "trials": [
            {
                "trial_id": "t0",
                "role": "baseline",
                "badge": "baseline",
                "constraints_ok": True,
                "run_ids": ["r0"],
                "params": {"x": 1.0},
                "outcomes": [{"key": "hits", "kind": "scalar", "direction": "max", "value": 100.0}],
            },
            *[
                {
                    "trial_id": f"t{i}",
                    "role": "search",
                    "badge": "best",
                    "constraints_ok": True,
                    "run_ids": [f"r{i}"],
                    "params": {"x": float(i + 1)},
                    "outcomes": [{"key": "hits", "kind": "scalar", "direction": "max", "value": float(val)}],
                }
                for i, val in enumerate([110, 125, 145, 130], start=1)
            ],
        ],
    }
    attrib = collect_study_attribution(doc)
    assert [t["trial_id"] for t in attrib.best_trials] == ["t3"]
    assert attrib.win_runs == ["r3"]

    synthetic_multi = StudyAttribution(
        best_trials=doc["trials"][1:],
        win_runs=["r1", "r2", "r3", "r4"],
        fail_runs=[],
        win_cited=[],
        fail_cited=[],
        search_cited=[],
    )
    payload = _build_conclusion_payload(
        HoldoutEvalResult(validation_mode="single_sample", reward_r=0.5, paired=None),
        synthetic_multi,
        {
            "reward_r": 0.5,
            "surprise_p": 0.0,
            "u_bar": 0.5,
            "trigger": False,
            "q_res": {"q_updated": []},
            "ops_res": {"added": [], "edited": [], "deleted": [], "rejected": []},
            "life_res": {"retired": [], "compacted": []},
        },
        outcome_kind="scalar",
    )
    assert payload["best_trial_ids"] == ["t3"]
    assert payload["winning_run_ids"] == ["r3"]


def test_zero_baseline_symbolic_observable_grading_and_clustering() -> None:
    """Zero-baseline observables avoid false positives on tiny noise and enforce decoy rate caps."""
    obs = ObservableSpec(key="mass_shift_explained_ratio", op="increase", min_abs_delta=0.10)
    card = SymbolicCard(
        id="sym_ox",
        space_key="variable_mods",
        operation="add",
        candidate_set=["M[+15.9949]"],
        cause="dominant shift cluster",
        evidence="open search",
        observable=obs,
        frozen_at="2026-01-01T00:00:00Z",
    )
    base_diag = {"symbolic": {"mass_shift_explained_ratio": 0.0, "structural_gain_delta": 0.0, "decoy_ptm_rate": 0.01}}
    good_diag = {"symbolic": {"mass_shift_explained_ratio": 0.42, "structural_gain_delta": 0.14, "decoy_ptm_rate": 0.02}}
    noise_diag = {"symbolic": {"mass_shift_explained_ratio": 0.01, "decoy_ptm_rate": 0.01}}
    decoy_diag = {"symbolic": {"mass_shift_explained_ratio": 0.50, "decoy_ptm_rate": 0.25}}

    v_good = evaluate_symbolic_card(card, base_diag, good_diag, require_frozen_before="2026-01-01T00:01:00Z", max_decoy_ptm_rate=0.05)
    v_noise = evaluate_symbolic_card(card, base_diag, noise_diag, require_frozen_before="2026-01-01T00:01:00Z")
    v_decoy = evaluate_symbolic_card(card, base_diag, decoy_diag, max_decoy_ptm_rate=0.05)
    assert v_good.status == "confirmed" and v_good.abs_delta == 0.42
    assert v_noise.status == "refuted"
    assert v_decoy.status == "refuted" and v_decoy.decoy_guard_triggered is True

    bcard = BeliefCard(
        id="b_struct",
        region={"x": [1.0, 2.0]},
        effects={"hits": {"direction": "up", "magnitude": "medium", "confidence": "high"}},
        source="measured",
        cause="structural improvement",
        evidence="diag",
        observable=ObservableSpec(key="structural_gain_delta", op="increase", min_rel_delta=0.05),
    )
    assert evaluate_card_observable(bcard, flatten_trial_diagnostics(base_diag), {"structural_gain_delta": 0.001}).status == "refuted"
    assert evaluate_card_observable(bcard, flatten_trial_diagnostics(base_diag), flatten_trial_diagnostics(good_diag)).status == "confirmed"

    shifts = [0.0, 0.01, -0.01, 15.994, 15.995, 15.996, 15.995, 42.010, 42.012, 123.45]
    decoys = [False, False, False, False, False, False, True, False, False, True]
    summary = summarize_shift_diagnostics(shifts, decoys, tol_da=0.05, top_k=5)
    assert summary["shifted_count"] == 7
    assert abs(summary["top_clusters"][0]["centroid_da"] - 15.995) < 1e-3
    assert len(clusters_to_evidence(summary)) == 3


def test_two_space_three_phase_routing_and_occam_parsimony() -> None:
    """Scheduler transitions cleanly through Phase A, Phase B, Phase C unfreeze, pure-symbolic bypass, and Occam tie-break."""
    d_phase_a = allocate_two_space_step(
        {"symbolic_trials_used": 0, "numerical_trials_used": 0, "pending_symbolic_cards": 2},
        budget_total=10,
        symbolic_budget_max=3,
        has_open_symbolic_space=True,
    )
    d_phase_b = allocate_two_space_step(
        {"symbolic_trials_used": 2, "numerical_trials_used": 0, "symbolic_stagnant_rounds": 2, "has_symbolic_gain": True},
        budget_total=10,
        symbolic_budget_max=5,
        has_open_symbolic_space=True,
    )
    d_phase_c = allocate_two_space_step(
        {"symbolic_trials_used": 2, "numerical_trials_used": 6, "symbolic_converged": True, "refinement_budget_reserve": 2},
        budget_total=10,
        symbolic_budget_max=3,
        has_open_symbolic_space=True,
    )
    d_pure_sym = allocate_two_space_step(
        {"symbolic_trials_used": 1, "numerical_trials_used": 0},
        budget_total=6,
        symbolic_budget_max=6,
        has_open_symbolic_space=True,
        has_numerical_space=False,
    )
    assert d_phase_a.phase == "symbolic_discovery" and not d_phase_a.freeze_symbolic_space
    assert d_phase_b.phase == "numerical_surrogate" and d_phase_b.allow_surrogate_fit and d_phase_b.freeze_symbolic_space
    assert d_phase_c.phase == "targeted_refinement" and not d_phase_c.freeze_symbolic_space
    assert d_pure_sym.phase == "symbolic_discovery" and not d_pure_sym.allow_surrogate_fit

    winner = select_parsimonious_symbolic_winner(
        [
            {"name": "simple", "score": 0.960, "complexity": 2},
            {"name": "bloated", "score": 0.968, "complexity": 5},
        ],
        rel_tol=0.015,
    )
    assert winner is not None and winner["name"] == "simple"


def test_stage_pipeline_cache_content_addressing_and_merge(tmp_path: Path) -> None:
    """Stage cache hits on identical input/param digests, misses on edits, and preserves prefixed diagnostics."""
    f_in = tmp_path / "sample.raw"
    f_in.write_bytes(b"HEADER_V1" * 64)
    k1 = stage_cache_key("deconv", [f_in], {"sn": 3.0, "mz_err": 0.02})
    k2 = stage_cache_key("deconv", [str(f_in)], {"mz_err": 0.02, "sn": 3})
    k_param = stage_cache_key("deconv", [f_in], {"sn": 2.5, "mz_err": 0.02})
    assert k1 == k2 and k1 != k_param

    art = tmp_path / "stage1.out"
    art.write_text("ok", encoding="utf-8")
    cache_dir = tmp_path / "cache"
    store_stage_cache(
        cache_dir,
        StageCacheEntry(
            cache_key=k1,
            stage_id="deconv",
            artifact_paths=(str(art),),
            diagnostics={"feature_count": 1200.0},
            metadata={"duration_s": 4.2},
        ),
    )
    hit = lookup_stage_cache(cache_dir, k2)
    assert hit is not None and hit.diagnostics["feature_count"] == 1200.0

    f_in.write_bytes(b"HEADER_V2" * 64)
    k_file = stage_cache_key("deconv", [f_in], {"sn": 3.0, "mz_err": 0.02})
    assert k_file != k1 and lookup_stage_cache(cache_dir, k_file) is None

    merged = merge_stage_diagnostics(
        {"feature_count": 1200, "noise_p50": 1.5, "stage1_already": 2.0},
        {"psm_count": 540, "noise_p50": 0.8},
        stage1_prefix="stage1_",
    )
    assert merged["stage1_feature_count"] == 1200.0
    assert merged["stage1_noise_p50"] == 1.5
    assert merged["noise_p50"] == 0.8
    assert merged["psm_count"] == 540.0


def test_isotope_zone_physics_annotations_and_shadow_composite_flags() -> None:
    """Isotope-zone guard flags +/-1 and +/-2 Da offsets, isotope shadows, and composite sums."""
    assert is_isotope_zone(0.984016) is True
    assert is_isotope_zone(-1.00235) is True
    assert is_isotope_zone(2.0047) is True
    assert is_isotope_zone(14.01565) is False
    assert is_isotope_zone(float("nan")) is False

    shifts = [
        *[14.0157] * 10,
        *[15.9949] * 8,
        *[15.0180] * 4,  # 14.0157 + 1.00235 Da isotope shadow
        *[30.0106] * 3,  # 14.0157 + 15.9949 Da composite sum
        *[0.9840] * 3,   # +1 Da isotope-zone confounded
    ]
    summary = summarize_shift_diagnostics(shifts, tol_da=0.05, top_k=10)
    by_mass = {round(c["centroid_da"], 2): c for c in summary["top_clusters"]}
    assert by_mass[14.02]["isotope_error_confounded"] is False
    assert by_mass[0.98]["isotope_error_confounded"] is True
    assert by_mass[15.02]["isotope_shadow_of_da"] == 14.0157
    assert by_mass[30.01]["possible_composite_sum_of_da"] == [14.0157, 15.9949]


def test_zero_hit_lock_gate_canonical_key_and_symmetric_occam_refinement() -> None:
    """Zero-hit items block premature convergence, prefer clean winners, and enforce symmetric Occam acceptance."""
    blocked = allocate_two_space_step(
        {
            "symbolic_trials_used": 3,
            "numerical_trials_used": 0,
            "symbolic_stagnant_rounds": 2,
            "has_symbolic_gain": True,
            "symbolic_zero_hit_items": 1,
        },
        budget_total=12,
        symbolic_budget_max=5,
        has_open_symbolic_space=True,
    )
    assert blocked.phase == "symbolic_discovery" and not blocked.freeze_symbolic_space

    k1 = canonical_symbolic_config_key([(1, "K"), (35, "M")], {"tol": 10.0, "s": 2}, extra={"fixed": ""})
    k2 = canonical_symbolic_config_key([(35, "M"), (1, "K"), (1, "K")], {"s": 2, "tol": 10}, extra={"fixed": ""})
    k3 = canonical_symbolic_config_key([(1, "K")], {"tol": 10, "s": 2}, extra={"fixed": ""})
    assert k1 == k2 and k1 != k3

    winner = select_parsimonious_symbolic_winner(
        [
            {"name": "dirty_higher", "score": 100.0, "complexity": 3, "zero_hit_count": 1},
            {"name": "clean_near", "score": 99.0, "complexity": 3, "zero_hit_count": 0},
        ],
        rel_tol=0.015,
        zero_hit_key="zero_hit_count",
    )
    assert winner is not None and winner["name"] == "clean_near"

    inc = {"score": 100.0, "complexity": 4, "canonical_set": ["1:K", "35:M"]}
    # Same symbolic set accepts any strict numeric improvement.
    assert should_accept_refinement_candidate(inc, {"score": 100.2, "complexity": 4, "canonical_set": ["35:M", "1:K"]}) is True
    # Different symbolic set requires >1.5% gain when complexity does not drop.
    assert should_accept_refinement_candidate(inc, {"score": 101.0, "complexity": 5, "canonical_set": ["1:K", "35:M", "21:S"]}) is False
    assert should_accept_refinement_candidate(inc, {"score": 102.0, "complexity": 5, "canonical_set": ["1:K", "35:M", "21:S"]}) is True
    # Strictly simpler set within 1.5% of incumbent is accepted under symmetric Occam rule.
    assert should_accept_refinement_candidate(inc, {"score": 98.8, "complexity": 3, "canonical_set": ["1:K"]}) is True
    assert should_accept_refinement_candidate(inc, {"score": 98.0, "complexity": 3, "canonical_set": ["1:K"]}) is False
