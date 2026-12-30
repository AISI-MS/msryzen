"""Phase 5 v2.2 HDSA unit & red tests: filtered McNemar, Top-K Holm-Bonferroni, MLL GP/MV-TPE, diagnostics, and contextual RSI."""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from msryzen.deepagents_ext import (
    BUILTIN_RESERVED_TOOL_NAMES,
    STUDY_FS_PERMISSIONS,
    STUDY_TOOL_NAMES,
    make_study_tools,
)
from msryzen.runtime import (
    StudyError,
    apply_rsi_operations,
    canonical_param_sig,
    compare_run_table_dirs,
    compute_landscape_feedback,
    compute_quantile_stats,
    conclude_study,
    derive_baseline_when_context,
    effective_q,
    extract_effective_params,
    extract_row_keys,
    get_search_library_view,
    get_study,
    holm_bonferroni_adjust,
    init_study,
    record_trial,
    sample_numeric_column,
    search_library_path,
    select_holdout_finalists,
    suggest_next_study_candidates,
    validate_diagnostic_spec,
)
from msryzen.runtime.search._gp import (
    SpaceCodec,
    fit_matern52_gp,
    import_numpy,
    log_expected_improvement_scalar,
    pairwise_sq_dist,
)
from msryzen.runtime.search.rsi_store import RsiApplyContext
from msryzen.utils import write_json_atomic

ROOT = Path(__file__).resolve().parents[2]
SEARCH_DIR = ROOT / "agent" / "msryzen" / "runtime" / "search"
STUDY_TOOLS_FILE = ROOT / "agent" / "msryzen" / "deepagents_ext" / "study_tools.py"
SEARCH_SKILL_FILE = ROOT / "skills" / "parameter-search" / "SKILL.md"


def _seed_run(
    ws: Path,
    run_id: str,
    *,
    tool: str = "demo_tool",
    params: dict[str, Any] | None = None,
    inputs: dict[str, Any] | None = None,
    duration_s: float = 10.0,
    files: dict[str, str] | None = None,
) -> Path:
    run_dir = ws / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    outputs = []
    for name, content in (files or {}).items():
        target = run_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        outputs.append({"path": f"/runs/{run_id}/{name}", "kind": "table", "bytes": len(content)})
    write_json_atomic(
        run_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "tool": tool,
            "run_id": run_id,
            "status": "completed",
            "exit_code": 0,
            "duration_s": duration_s,
            "params": params or {},
            "inputs": inputs or {},
            "outputs": outputs,
        },
    )
    return run_dir


def _seed_library(root: Path, active: list[dict[str, Any]]) -> None:
    write_json_atomic(
        search_library_path(root),
        {"schema_version": 1, "active": active, "graveyard": []},
        mode=0o600,
    )


def _make_filtered_tsv(n_valid: int, n_noise: int, *, col_name: str = "id") -> str:
    rows = [f"{col_name}\tq_val\tval"]
    rows.extend(f"hit_{i}\t0.005\t{10.0 + (i % 3)}" for i in range(n_valid))
    rows.extend(f"noise_{i}\t0.25\t99.0" for i in range(n_noise))
    return "\n".join(rows) + "\n"


def test_filtered_paired_stats_nested_globs_key_fallbacks_and_holm_bonferroni(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    # Holm-Bonferroni step-down monotonicity & K=1 identity.
    assert holm_bonferroni_adjust([0.03]) == [0.03]
    assert holm_bonferroni_adjust([0.01, 0.04]) == [0.02, 0.04]
    assert holm_bonferroni_adjust([0.03, 0.04]) == [0.06, 0.06]
    assert holm_bonferroni_adjust([0.04, 0.01, 0.02]) == [0.04, 0.03, 0.04]

    ws = tmp_path / "ws"
    ws.mkdir()
    # Red-test contrast: unfiltered rows would count 210 vs 225 (noise pollutes McNemar);
    # filtered rows (q_val <= 0.01) count exact 10 vs 25.
    d_ref = _seed_run(ws, "ref-nested", files={"out/report.tsv": _make_filtered_tsv(10, 200, col_name="Precursor.Id")})
    d_cand = _seed_run(ws, "cand-nested", files={"out/report.tsv": _make_filtered_tsv(25, 200, col_name="Precursor.Id")})
    row_filter = {"filter_column": "q_val", "filter_op": "<=", "filter_value": 0.01}
    unfiltered_keys, _ = extract_row_keys(d_ref / "out/report.tsv")
    filtered_keys, _ = extract_row_keys(d_ref / "out/report.tsv", row_filter=row_filter)
    assert unfiltered_keys is not None and len(unfiltered_keys) == 210
    assert filtered_keys is not None and len(filtered_keys) == 10

    cmp = compare_run_table_dirs([d_ref], [d_cand], file_glob="out/report.tsv", row_filter=row_filter)
    assert cmp is not None and cmp["n_ref"] == 10 and cmp["n_cand"] == 25 and cmp["gained"] == 15 and cmp["lost"] == 0

    # Nested */psm.tsv with Spectrum fallback & explicit distinct_column priority.
    d_s1 = _seed_run(ws, "s1", files={"sub/psm.tsv": "Spectrum\tentity\tq_val\ns1\tE1\t0.001\ns2\tE1\t0.001\ns3\tE2\t0.5\n"})
    keys_spec, _ = extract_row_keys(d_s1 / "sub/psm.tsv", row_filter=row_filter)
    keys_dist, _ = extract_row_keys(d_s1 / "sub/psm.tsv", key_columns=["entity"], row_filter=row_filter)
    assert keys_spec == ["s1", "s2"] and keys_dist == ["E1"]


def test_non_count_and_min_objectives_not_falsely_gated_by_row_gain_mcnemar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    # Challenger has FEWER rows (10 vs 25) but much LOWER CV and faster duration -> must pass holdout!
    base_tsv = "id\tval\n" + "\n".join(f"{i}\t{10.0 if i % 2 == 0 else 50.0}" for i in range(25)) + "\n"
    cand_tsv = "id\tval\n" + "\n".join(f"{i}\t{20.0 + 0.1 * i}" for i in range(10)) + "\n"
    _seed_run(ws, "h-b", inputs={"in": "data/h.dat"}, duration_s=30.0, files={"m.tsv": base_tsv})
    _seed_run(ws, "h-c", inputs={"in": "data/h.dat"}, duration_s=10.0, files={"m.tsv": cand_tsv})

    # 1) table_agg direction="min" (CV%)
    s_cv = init_study(
        ws, tmp_path,
        {
            "goal": "minimize cv",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "cv", "label": "CV", "kind": "scalar", "source": "table_agg", "file_glob": "*.tsv", "value_column": "val", "agg": "cv_pct", "direction": "min"}],
            "holdout_inputs": ["data/h.dat"],
        },
    )["study"]["study_id"]
    record_trial(ws, s_cv, {"run_id": "h-b", "role": "holdout_baseline"})
    record_trial(ws, s_cv, {"run_id": "h-c", "role": "holdout_best"})
    conc_cv = conclude_study(ws, tmp_path, s_cv)["study"]["conclusion"]
    assert conc_cv["validation_mode"] == "holdout_verified" and conc_cv["reward_r"] > 0.5

    # 2) table_row_count direction="min" (minimize error rows)
    s_min_rows = init_study(
        ws, tmp_path,
        {
            "goal": "minimize error rows",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "errs", "label": "Errs", "kind": "scalar", "source": "table_row_count", "direction": "min"}],
            "holdout_inputs": ["data/h.dat"],
        },
    )["study"]["study_id"]
    record_trial(ws, s_min_rows, {"run_id": "h-b", "role": "holdout_baseline"})
    record_trial(ws, s_min_rows, {"run_id": "h-c", "role": "holdout_best"})
    conc_min = conclude_study(ws, tmp_path, s_min_rows)["study"]["conclusion"]
    assert conc_min["validation_mode"] == "holdout_verified" and conc_min["reward_r"] > 0.5


def test_topk_holdout_holm_bonferroni_and_verified_source_trial_attribution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_library(
        tmp_path,
        active=[
            {"id": "rule-overfit", "artifact_type": "rule", "kind": "prior", "scope_tools": ["demo_tool"], "content": "Aggressive parameter rule that overfits.", "q_value": 0.5, "confidence_v": 1, "uses": 0, "evidence_studies": []},
            {"id": "rule-general", "artifact_type": "rule", "kind": "prior", "scope_tools": ["demo_tool"], "content": "Balanced parameter rule that generalizes.", "q_value": 0.5, "confidence_v": 1, "uses": 0, "evidence_studies": []},
        ],
    )
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "maximize filtered hits",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "hits", "label": "Hits", "kind": "scalar", "source": "table_row_count", "file_glob": "out/report.tsv", "filter_column": "q_val", "filter_op": "<=", "filter_value": 0.01, "direction": "max"}],
            "train_inputs": ["data/tr.dat"],
            "holdout_inputs": ["data/ho.dat"],
        },
    )["study"]["study_id"]
    _seed_run(ws, "r-t0", params={"x": 1.0}, inputs={"in": "data/tr.dat"}, files={"out/report.tsv": _make_filtered_tsv(10, 50)})
    _seed_run(ws, "r-t1", params={"x": 10.0}, inputs={"in": "data/tr.dat"}, files={"out/report.tsv": _make_filtered_tsv(30, 50)})
    _seed_run(ws, "r-t1b", params={"x": 9.8}, inputs={"in": "data/tr.dat"}, files={"out/report.tsv": _make_filtered_tsv(29, 50)})
    _seed_run(ws, "r-t2", params={"x": 5.0}, inputs={"in": "data/tr.dat"}, files={"out/report.tsv": _make_filtered_tsv(24, 50)})

    record_trial(ws, sid, {"run_id": "r-t0", "role": "baseline"})
    record_trial(ws, sid, {"run_id": "r-t1", "role": "search", "cited_ids": ["rule-overfit"]})
    record_trial(ws, sid, {"run_id": "r-t1b", "role": "search"})
    rec_t2 = record_trial(ws, sid, {"run_id": "r-t2", "role": "search", "cited_ids": ["rule-general"]})
    # Finalist selection skips near-duplicate t2 (r-t1b at x=9.8) and picks diverse t1 (x=10) + t3 (x=5).
    assert rec_t2["recommended_finalists"] == ["t1", "t3"]
    assert select_holdout_finalists(rec_t2["study"], k=2, min_param_dist=0.25) == ["t1", "t3"]

    _seed_run(ws, "ho-base", params={"x": 1.0}, inputs={"in": "data/ho.dat"}, files={"out/report.tsv": _make_filtered_tsv(10, 50)})
    _seed_run(ws, "ho-t1-overfit", params={"x": 10.0}, inputs={"in": "data/ho.dat"}, files={"out/report.tsv": _make_filtered_tsv(8, 50)})
    _seed_run(ws, "ho-t3-winner", params={"x": 5.0}, inputs={"in": "data/ho.dat"}, files={"out/report.tsv": _make_filtered_tsv(28, 50)})
    _seed_run(ws, "ho-mismatch", params={"x": 7.5}, inputs={"in": "data/ho.dat"}, files={"out/report.tsv": _make_filtered_tsv(30, 50)})

    record_trial(ws, sid, {"run_id": "ho-base", "role": "holdout_baseline"})
    with pytest.raises(StudyError) as e_mm:
        record_trial(ws, sid, {"run_id": "ho-mismatch", "role": "holdout_best", "source_trial_id": "t3"})
    assert e_mm.value.code == "SOURCE_TRIAL_PARAM_MISMATCH"
    with pytest.raises(StudyError) as e_bad:
        record_trial(ws, sid, {"run_id": "ho-t3-winner", "role": "holdout_best", "source_trial_id": "t0"})
    assert e_bad.value.code == "INVALID_SOURCE_TRIAL"

    record_trial(ws, sid, {"run_id": "ho-t1-overfit", "role": "holdout_best", "source_trial_id": "t1"})
    record_trial(ws, sid, {"run_id": "ho-t3-winner", "role": "holdout_best", "source_trial_id": "t3"})
    with pytest.raises(StudyError) as e_dup:
        record_trial(ws, sid, {"run_id": "ho-t3-winner", "role": "holdout_best", "source_trial_id": "t3"})
    assert e_dup.value.code == "HOLDOUT_DUPLICATE_RUN"

    concluded = conclude_study(ws, tmp_path, sid)
    conc = concluded["study"]["conclusion"]
    assert conc["validation_mode"] == "holdout_verified"
    assert conc["best_trial_ids"] == ["t3"]
    assert conc["winning_source_trial_id"] == "t3"
    assert conc["winning_run_ids"] == ["r-t2"]
    assert len(conc["holdout_candidates"]) == 2
    assert all("p_gain" in c and "p_adj" in c for c in conc["holdout_candidates"])
    assert concluded["reflection_context"]["best_trials"][0]["trial_id"] == "t3"
    assert len(concluded["reflection_context"]["existing_tool_rules"]) == 2

    # Credit assignment: rule-general rewarded, rule-overfit NOT rewarded!
    by_id = {e["id"]: e for e in get_search_library_view(tmp_path)["active"]}
    assert by_id["rule-general"]["q_value"] > 0.5 and by_id["rule-general"]["uses"] == 1
    assert by_id["rule-overfit"]["q_value"] == 0.5 and by_id["rule-overfit"]["uses"] == 0


def test_holm_bonferroni_fwer_blocks_borderline_topk_false_positive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "fwer guard",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "hits", "label": "Hits", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "holdout_inputs": ["data/ho.dat"],
        },
    )["study"]["study_id"]
    # gained=5, lost=0 -> binom_tail(5, 5) = 1/32 = 0.03125 <= 0.05 individually,
    # but with K=2 candidates Holm-Bonferroni p_adj = 2 * 0.03125 = 0.0625 > 0.05 -> rejected!
    _seed_run(ws, "hb", params={"x": 1}, inputs={"in": "data/ho.dat"}, files={"a.tsv": "id\n" + "\n".join(str(i) for i in range(10)) + "\n"})
    _seed_run(ws, "hc1", params={"x": 2}, inputs={"in": "data/ho.dat"}, files={"a.tsv": "id\n" + "\n".join(str(i) for i in range(15)) + "\n"})
    _seed_run(ws, "hc2", params={"x": 3}, inputs={"in": "data/ho.dat"}, files={"a.tsv": "id\n" + "\n".join(str(i) for i in range(11)) + "\n"})
    record_trial(ws, sid, {"run_id": "hb", "role": "holdout_baseline"})
    record_trial(ws, sid, {"run_id": "hc1", "role": "holdout_best"})
    record_trial(ws, sid, {"run_id": "hc2", "role": "holdout_best"})
    conc = conclude_study(ws, tmp_path, sid)["study"]["conclusion"]
    assert conc["validation_mode"] == "no_improvement"
    assert conc["holdout_candidates"][0]["p_gain"] == pytest.approx(0.03125, abs=1e-4)
    assert conc["holdout_candidates"][0]["p_adj"] == pytest.approx(0.0625, abs=1e-4)


def test_surrogate_gp_logei_hamming_and_dedup() -> None:
    # 1) LogEI zero-underflow & monotonicity at extreme negative z.
    lei_m50 = log_expected_improvement_scalar(-50.0, 1.0, 0.0)
    lei_m500 = log_expected_improvement_scalar(-500.0, 1.0, 0.0)
    assert math.isfinite(lei_m50) and math.isfinite(lei_m500) and lei_m50 > lei_m500

    # 2) Exact Hamming categorical distance independent of K choices.
    np = import_numpy()
    codec_k2 = SpaceCodec({"c": {"type": "categorical", "choices": ["a", "b"]}})
    codec_k10 = SpaceCodec({"c": {"type": "categorical", "choices": [f"v{i}" for i in range(10)]}})
    d_k2 = pairwise_sq_dist(np.empty((1, 0)), np.array([[0]]), np.empty((1, 0)), np.array([[1]]), codec_k2.dim)
    d_k10 = pairwise_sq_dist(np.empty((1, 0)), np.array([[0]]), np.empty((1, 0)), np.array([[7]]), codec_k10.dim)
    assert float(d_k2[0, 0]) == pytest.approx(1.0) and float(d_k10[0, 0]) == pytest.approx(1.0)

    # 3) Exact MLL Matern-5/2 GP handles constant y, duplicate X, and inverted-U non-monotonic peak.
    u_const = np.array([[0.1], [0.1], [0.5], [0.9]])
    c_empty = np.empty((4, 0), dtype=int)
    gp_const = fit_matern52_gp(u_const, c_empty, [10.0, 10.0, 10.0, 10.0], dim=1)
    mu_c, sig_c = gp_const.predict(np.array([[0.3]]), np.empty((1, 0), dtype=int))
    assert math.isfinite(float(mu_c[0])) and float(sig_c[0]) > 0.0

    # Inverted-U: y = 100 - (x - 5)^2 observed at 0, 2, 8, 10 -> GP posterior peaks near x=5 (u=0.5).
    u_inv = np.array([[0.0], [0.2], [0.8], [1.0]])
    gp_inv = fit_matern52_gp(u_inv, c_empty, [75.0, 91.0, 91.0, 75.0], dim=1)
    mu_mid, _ = gp_inv.predict(np.array([[0.5]]), np.empty((1, 0), dtype=int))
    mu_edge, _ = gp_inv.predict(np.array([[0.05]]), np.empty((1, 0), dtype=int))
    assert float(mu_mid[0]) > float(mu_edge[0])

    # 4) Float precision dedup (15 == 15.0, log noise dedup, tiny 1e-10 != 0) & overrides flattening.
    assert canonical_param_sig("t", {"a": 15}, {}) == canonical_param_sig("t", {"a": 15.0}, {})
    assert canonical_param_sig("t", {"a": 1e-5}, {}) == canonical_param_sig("t", {"a": 1.0000000001e-5}, {})
    assert canonical_param_sig("t", {"a": 1e-10}, {}) != canonical_param_sig("t", {"a": 0.0}, {})
    assert extract_effective_params({"params": {"overrides": ["alpha=2.5", "flag=true"]}}) == {"alpha": 2.5, "flag": True}
    assert canonical_param_sig("t", {"overrides": ["alpha=2", "flag=true"]}, {}) == canonical_param_sig("t", {"alpha": 2.0, "flag": True}, {})


def test_surrogate_stages_frozen_dynamic_and_trust_region(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    frozen_space = {"x": {"type": "float", "low": 0.0, "high": 10.0}, "mode": {"type": "categorical", "choices": ["fast", "exact"]}}
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "inverted-u search",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "budget_trials": 6,
            "frozen_search_space": frozen_space,
            "invariants": {"locked_params": {"guard": 1}},
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )["study"]["study_id"]
    with pytest.raises(StudyError) as e_frz:
        suggest_next_study_candidates(ws, sid, {"x": {"type": "float", "low": 0.0, "high": 20.0}, "mode": {"type": "categorical", "choices": ["fast", "exact"]}})
    assert e_frz.value.code == "FROZEN_SEARCH_SPACE_VIOLATION"

    # With search_space=None, suggest reuses frozen_search_space and returns authoritative selected_params.
    s1 = suggest_next_study_candidates(ws, sid)
    assert "selected_params" in s1 and len(s1["top3_audit"]) >= 1

    # Seed baseline + 2 search trials.
    pts = [(0.0, "fast", 5), (2.0, "exact", 18), (8.0, "exact", 18)]
    for idx, (xv, mv, rows) in enumerate(pts):
        _seed_run(ws, f"r{idx}", params={"guard": 1, "x": xv, "mode": mv}, files={"a.tsv": "id\n" + "\n".join(str(i) for i in range(rows)) + "\n"})
        record_trial(ws, sid, {"run_id": f"r{idx}", "role": "baseline" if idx == 0 else "search"})
    # Out-of-bounds search trial & overrides locked-param smuggling fail closed!
    _seed_run(ws, "r-oob", params={"guard": 1, "x": 99.0, "mode": "fast"}, files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "r-ov-bad", params={"overrides": ["guard=2", "x=3.0"], "mode": "fast"}, files={"a.tsv": "id\n1\n"})
    assert record_trial(ws, sid, {"run_id": "r-oob", "role": "search"})["trial"]["constraints_ok"] is False
    assert record_trial(ws, sid, {"run_id": "r-ov-bad", "role": "search"})["trial"]["constraints_ok"] is False

    s2 = suggest_next_study_candidates(ws, sid)
    assert s2["mode"] == "cardless_fallback" and s2["trial_count_replayed"] == 5
    seen = {canonical_param_sig("", {"x": xv, "mode": mv}, {}) for xv, mv, _ in pts}
    assert canonical_param_sig("", s2["selected_params"], {}) not in seen
    assert all(canonical_param_sig("", c["params"], {}) not in seen for c in s2["top3_audit"])

    # Additional valid search trial updates declared_incumbent_trial_id via PostLCB.
    _seed_run(ws, "r3", params={"guard": 1, "x": 5.0, "mode": "exact"}, files={"a.tsv": "id\n" + "\n".join(str(i) for i in range(30)) + "\n"})
    record_trial(ws, sid, {"run_id": "r3", "role": "search"})
    s3 = suggest_next_study_candidates(ws, sid)
    assert s3["declared_incumbent_trial_id"] == "t5" and "stop_recommended" in s3

    # Dynamic space expansion persists last_search_space cleanly.
    sid_dyn = init_study(
        ws, tmp_path,
        {"goal": "dynamic space", "tools": ["demo_tool"], "outcome_kind": "scalar", "budget_trials": 20, "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}]},
    )["study"]["study_id"]
    for idx in range(17):
        rows = 5 + idx if idx < 5 else 10
        _seed_run(ws, f"d{idx}", params={"x": float(idx)}, files={"a.tsv": "id\n" + "\n".join(str(i) for i in range(rows)) + "\n"})
        record_trial(ws, sid_dyn, {"run_id": f"d{idx}", "role": "baseline" if idx == 0 else "search"})
    s_dyn = suggest_next_study_candidates(ws, sid_dyn, {"x": {"type": "float", "low": 0.0, "high": 30.0}})
    assert 0.0 <= s_dyn["selected_params"]["x"] <= 30.0
    assert (get_study(ws, sid_dyn) or {})["last_search_space"]["x"]["high"] == 30.0


def test_diagnostics_reservoir_sampling_non_monotonic_boundary_and_no_holdout_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    # Diagnostic spec caps at 3 items fail-closed.
    with pytest.raises(StudyError) as e_max:
        validate_diagnostic_spec([{"key": f"d{i}", "file_glob": "*.tsv", "value_column": "v"} for i in range(4)])
    assert e_max.value.code == "INVALID_DIAGNOSTIC_SPEC"

    ws = tmp_path / "ws"
    ws.mkdir()
    big_tsv = "id\terr\n" + "\n".join(f"{i}\t{(i - 500) * 0.1:.3f}" for i in range(1000)) + "\n"
    d_big = _seed_run(ws, "big", params={"x": 0.0, "unused": 1}, files={"res.tsv": big_tsv})
    sample, seen = sample_numeric_column([d_big / "res.tsv"], "err", max_rows=200, seed=7)
    assert seen == 1000 and len(sample) == 200
    qstats = compute_quantile_stats(sample, ["p50", "p95", "abs_p95", "mean", "std"])
    assert qstats["p50"] is not None and abs(qstats["p50"]) < 10.0 and qstats["abs_p95"] is not None and qstats["abs_p95"] > 35.0

    sid = init_study(
        ws, tmp_path,
        {
            "goal": "diagnostics check",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "frozen_search_space": {
                "x": {"type": "float", "low": 0.0, "high": 10.0},
                "y": {"type": "float", "low": 0.0, "high": 10.0},
                "z": {"type": "float", "low": 0.0, "high": 10.0},
            },
            "diagnostic_spec": [{"key": "err_dist", "file_glob": "*.tsv", "value_column": "err", "stats": ["p50", "abs_p95"]}],
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "holdout_inputs": ["data/ho.dat"],
        },
    )["study"]["study_id"]
    # x: symmetric inverted-U (0->5, 5->25, 10->5); y: boundary-pinned upward (0->5, 5->15, 9.8->25); z: uncovered!
    for idx, (xv, yv, rows) in enumerate([(0.0, 0.0, 5), (5.0, 9.8, 25), (10.0, 5.0, 5), (2.0, 3.0, 10)]):
        _seed_run(ws, f"diag-{idx}", params={"x": xv, "y": yv, "z": 5.0}, inputs={"in": "data/tr.dat"}, files={"res.tsv": "id\terr\n" + "\n".join(f"{i}\t{i}" for i in range(rows)) + "\n"})
        rec = record_trial(ws, sid, {"run_id": f"diag-{idx}", "role": "baseline" if idx == 0 else "search"})
    # Record holdout trial with z=9.0 -> MUST NOT leak into landscape_feedback!
    _seed_run(ws, "diag-ho", params={"x": 5.0, "y": 5.0, "z": 9.0}, inputs={"in": "data/ho.dat"}, files={"res.tsv": "id\terr\n1\t0\n"})
    record_trial(ws, sid, {"run_id": "diag-ho", "role": "holdout_baseline"})

    fb = compute_landscape_feedback(get_study(ws, sid) or {})
    assert rec["trial"]["diagnostics"][0]["key"] == "err_dist"
    assert fb["stagnation_count"] == 2
    assert fb["uncovered_params"] == ["z"]
    eff_by_name = {e["param"]: e for e in fb["param_effects"]}
    assert "non_monotonic_peak" in eff_by_name["x"] and eff_by_name["x"]["best_value"] == 5
    assert any(a["param"] == "y" and a["bound"] == "high" for a in fb["boundary_alerts"])


def test_contextual_rsi_effective_q_and_union_edit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    # Q_eff damps ONLY Q > 0.5 and NEVER boosts Q < 0.5.
    assert effective_q(0.9, 0.0) == pytest.approx(0.5)
    assert effective_q(0.9, 0.5) == pytest.approx(0.7)
    assert effective_q(0.1, 0.0) == pytest.approx(0.1)
    assert effective_q(-0.4, 0.0) == pytest.approx(-0.4)

    # EDIT merges param_priors observed_range via union (never narrows).
    _seed_library(
        tmp_path,
        active=[
            {
                "id": "r-union",
                "artifact_type": "rule",
                "kind": "prior",
                "scope_tools": ["demo_tool"],
                "when": {"scale_bucket": "large", "outcome_kind": "scalar"},
                "param_priors": {"alpha": {"direction": "interior", "observed_range": [5.0, 15.0]}},
                "content": "Tune alpha across moderate regimes for large datasets.",
                "q_value": 0.9,
                "confidence_v": 2,
                "uses": 2,
                "evidence_studies": [],
            }
        ],
    )
    ctx_ok = RsiApplyContext(study_id="s-edit", validation_mode="holdout_verified", reward_r=0.8, verified_run_ids=("r1",))
    edit_res = apply_rsi_operations(
        tmp_path,
        [
            {
                "op": "EDIT",
                "id": "r-union",
                "content": "Tune alpha across broad regimes for large datasets.",
                "param_priors": {"alpha": {"direction": "interior", "observed_range": [12.0, 30.0]}},
            }
        ],
        ctx_ok,
    )
    assert edit_res["edited"] == ["r-union"]
    updated = next(e for e in get_search_library_view(tmp_path)["active"] if e["id"] == "r-union")
    assert updated["param_priors"]["alpha"]["observed_range"] == [5.0, 30.0]


def test_post_baseline_rescore_anti_anchoring_quota_and_zero_gain_calibration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    _seed_library(
        tmp_path,
        active=[
            {
                "id": "r-large",
                "artifact_type": "rule",
                "kind": "prior",
                "scope_tools": ["demo_tool"],
                "when": {"scale_bucket": "large", "outcome_kind": "scalar"},
                "param_priors": {"alpha": {"direction": "interior", "observed_range": [5.0, 20.0]}},
                "content": "Tune alpha across broad regimes for large datasets.",
                "q_value": 0.9,
                "confidence_v": 2,
                "uses": 2,
                "evidence_studies": [],
            },
            {
                "id": "r-text-only",
                "artifact_type": "rule",
                "kind": "strategy",
                "scope_tools": ["demo_tool"],
                "when": {"scale_bucket": "small", "outcome_kind": "scalar"},
                "param_priors": {},
                "content": "For small datasets prefer conservative alpha near baseline.",
                "q_value": 0.75,
                "confidence_v": 2,
                "uses": 1,
                "evidence_studies": [],
            },
        ],
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "tune alpha on dataset",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "budget_trials": 10,
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )["study"]["study_id"]
    _seed_run(ws, "b0", params={"alpha": 10.0}, files={"a.tsv": "id\n" + "\n".join(str(i) for i in range(20)) + "\n"})
    rec_base = record_trial(ws, sid, {"run_id": "b0", "role": "baseline"}, root=tmp_path)
    assert derive_baseline_when_context(rec_base["study"])["scale_bucket"] == "small"
    post = {item["id"]: item for item in rec_base["post_baseline_recalled"]}
    assert post["r-large"]["q_eff"] < post["r-large"]["q_value"]
    assert post["r-text-only"]["sim_ctx"] > post["r-large"]["sim_ctx"]

    # Recalled experience enters ModelA_Cal as source='experience' (tau=0.90) Belief Cards via Soft BMA.
    for idx, val in enumerate((11.0, 12.0, 13.0), start=1):
        _seed_run(ws, f"s{idx}", params={"alpha": val}, files={"a.tsv": "id\n" + "\n".join(str(i) for i in range(18)) + "\n"})
        record_trial(ws, sid, {"run_id": f"s{idx}", "role": "search", "cited_ids": ["r-text-only"]}, root=tmp_path)
    sug = suggest_next_study_candidates(ws, sid, {"alpha": {"type": "float", "low": 0.0, "high": 100.0}})
    assert 0.0 <= float(sug["gate_weight"]) <= 1.0
    assert any(cp["prior_tau"] == pytest.approx(0.90) for cp in sug["card_posteriors"])
    assert 0.0 <= float(sug["selected_params"]["alpha"]) <= 100.0

    # Zero-gain no_improvement study calibrates cited search rules (Q > 0.35 -> pulled toward 0.25, confidence_v intact).
    conc = conclude_study(ws, tmp_path, sid)["study"]["conclusion"]
    assert conc["validation_mode"] == "no_improvement" and conc["reward_r"] == 0.0
    assert "r-text-only" in conc["rsi_summary"]["q_updated"]
    calibrated = next(e for e in get_search_library_view(tmp_path)["active"] if e["id"] == "r-text-only")
    assert calibrated["q_value"] == pytest.approx(0.6, abs=1e-4) and calibrated["uses"] == 2 and calibrated["confidence_v"] == 2


def test_l3_single_entry_zero_domain_hardcoding_and_lazy_imports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    tools = {t.name: t for t in make_study_tools(ws, tmp_path)}
    assert set(tools.keys()) == STUDY_TOOL_NAMES == {"study_init", "study_record", "study_suggest", "study_conclude"}
    assert "suggest_tpe" not in tools and "propose_user_skill" not in tools
    assert STUDY_TOOL_NAMES.issubset(BUILTIN_RESERVED_TOOL_NAMES)
    assert STUDY_FS_PERMISSIONS

    # Invoke study_suggest L3 StructuredTool end-to-end.
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "tool check",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "frozen_search_space": {"k": {"type": "int", "low": 1, "high": 10}},
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )["study"]["study_id"]
    msg = asyncio.run(tools["study_suggest"].ainvoke({"name": "study_suggest", "args": {"study_id": sid}, "id": "tc-1", "type": "tool_call"}))
    payload = json.loads(msg.content)
    assert payload["ok"] is True and 1 <= payload["params"]["k"] <= 10

    # Zero domain/tool hardcoding in runtime/search/, study_tools.py, and parameter-search SKILL.md.
    forbidden = re.compile(r"\b(sage|toppic|diann|fragpipe|fdr|prsm|ppm)\b", re.IGNORECASE)
    checked_files = [*sorted(SEARCH_DIR.glob("*.py")), STUDY_TOOLS_FILE, SEARCH_SKILL_FILE]
    hits = [
        f"{p.relative_to(ROOT).as_posix()}:{m.group(0)}"
        for p in checked_files
        if (m := forbidden.search(p.read_text(encoding="utf-8"))) is not None
    ]
    assert not hits, f"Forbidden domain/tool tokens found: {hits}"

    # Strictly lazy optuna/numpy imports across runtime and runtime.search entrypoints.
    script = (
        "import sys, msryzen.runtime, msryzen.runtime.search, "
        "msryzen.runtime.search.ledger, msryzen.runtime.search.surrogate; "
        "loaded = [m for m in ('optuna', 'numpy') if m in sys.modules]; "
        "assert not loaded, loaded"
    )
    sub_env = {"PYTHONPATH": str(ROOT / "agent")}
    if "SYSTEMROOT" in os.environ:
        sub_env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    proc = subprocess.run(
        [sys.executable, "-B", "-c", script],
        env=sub_env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_split_aware_input_fingerprints_and_search_budget_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "train.dat").write_text("train-payload", encoding="utf-8")
    (ws / "data" / "holdout.dat").write_text("holdout-payload", encoding="utf-8")
    (ws / "data" / "shared.db").write_text("shared-db", encoding="utf-8")

    sid = init_study(
        ws, tmp_path,
        {
            "goal": "maximize hits",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "budget_trials": 5,
            "objective_spec": [{"key": "hits", "label": "Hits", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "train_inputs": ["/data/train.dat"],
            "holdout_inputs": ["/data/holdout.dat"],
            "invariants": {
                "input_fingerprints": {
                    "train_spectra": "/data/train.dat",
                    "holdout_spectra": "/data/holdout.dat",
                    "database": "/data/shared.db",
                }
            },
        },
    )["study"]["study_id"]

    _seed_run(ws, "r-base", params={"x": 1}, inputs={"s": "/data/train.dat", "db": "/data/shared.db"}, files={"out.tsv": _make_filtered_tsv(10, 20)})
    rec_base = record_trial(ws, sid, {"run_id": "r-base", "role": "baseline"})
    # Baseline on train split passes even though holdout.dat is also in input_fingerprints.
    assert rec_base["trial"]["constraints_ok"] is True
    assert rec_base["landscape_feedback"]["search_trials_used"] == 0
    assert rec_base["landscape_feedback"]["search_trials_remaining"] == 5

    _seed_run(ws, "r-s1", params={"x": 2}, inputs={"s": "/data/train.dat", "db": "/data/shared.db"}, files={"out.tsv": _make_filtered_tsv(15, 20)})
    rec_s1 = record_trial(ws, sid, {"run_id": "r-s1", "role": "search"})
    assert rec_s1["trial"]["constraints_ok"] is True
    assert rec_s1["landscape_feedback"]["search_trials_used"] == 1
    assert rec_s1["landscape_feedback"]["search_trials_remaining"] == 4

    # Holdout run passes when using holdout.dat + shared.db (does not falsely demand train.dat).
    _seed_run(ws, "r-ho", params={"x": 1}, inputs={"s": "/data/holdout.dat", "db": "/data/shared.db"}, files={"out.tsv": _make_filtered_tsv(12, 20)})
    rec_ho = record_trial(ws, sid, {"run_id": "r-ho", "role": "holdout_baseline"})
    assert rec_ho["trial"]["constraints_ok"] is True

    # Tampering shared.db STILL fails closed on subsequent runs.
    (ws / "data" / "shared.db").write_text("tampered-db", encoding="utf-8")
    _seed_run(ws, "r-tamper", params={"x": 3}, inputs={"s": "/data/train.dat", "db": "/data/shared.db"}, files={"out.tsv": _make_filtered_tsv(20, 20)})
    rec_tamper = record_trial(ws, sid, {"run_id": "r-tamper", "role": "search"})
    assert rec_tamper["trial"]["constraints_ok"] is False
    assert any("mismatch" in v.lower() for v in rec_tamper["trial"]["constraint_violations"])


def test_multistage_lineage_surrogate_replay_and_holdout_verification(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "optimize coupled upstream -> downstream pipeline",
            "tools": ["upstream_tool", "downstream_tool"],
            "outcome_kind": "scalar",
            "budget_trials": 8,
            "invariants": {"locked_params": {"up_lock": True, "ds_lock": 1}},
            "frozen_search_space": {
                "alpha": {"type": "float", "low": 0.1, "high": 2.0},
                "k_cut": {"type": "int", "low": 1, "high": 10},
            },
            "objective_spec": [{"key": "hits", "label": "Hits", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "train_inputs": ["/data/train.raw"],
            "holdout_inputs": ["/data/holdout.raw"],
        },
    )["study"]["study_id"]

    for idx, (alpha, k_cut, hits, role) in enumerate([
        (0.5, 3, 10, "baseline"),
        (1.0, 5, 22, "search"),
        (1.6, 8, 30, "search"),
        (1.8, 9, 28, "search"),
    ]):
        up_id = f"up-{idx}"
        ds_id = f"ds-{idx}"
        _seed_run(ws, up_id, tool="upstream_tool", params={"alpha": alpha, "k_cut": k_cut, "up_lock": True}, inputs={"raw": "/data/train.raw"})
        _seed_run(
            ws,
            ds_id,
            tool="downstream_tool",
            params={"ds_lock": 1},
            inputs={"stage1": f"/runs/{up_id}/stage1.out"},
            files={"out.tsv": _make_filtered_tsv(hits, 40)},
        )
        rec = record_trial(ws, sid, {"run_id": ds_id, "role": role})
        assert rec["trial"]["constraints_ok"] is True
        assert rec["trial"]["is_duplicate"] is False
        assert rec["trial"]["upstream_run_ids"] == [up_id]
        assert rec["trial"]["params"]["alpha"] == alpha and rec["trial"]["params"]["k_cut"] == k_cut

    # Surrogate must replay ALL 4 coupled trials and fit ModelA_Cal GP over upstream + downstream params!
    sug = suggest_next_study_candidates(ws, sid, seed=7)
    assert sug["trial_count_replayed"] == 4
    assert sug["mode"] == "cardless_fallback" and "selected_params" in sug
    assert sug["gp_hyperparams"] is not None and sug["gp_hyperparams"]["m0"]["lengthscale"] >= 0.20

    # Holdout lineage verification: holdout_baseline and holdout_best pass via upstream holdout.raw!
    _seed_run(ws, "up-hb", tool="upstream_tool", params={"alpha": 0.5, "k_cut": 3, "up_lock": True}, inputs={"raw": "/data/holdout.raw"})
    _seed_run(ws, "ds-hb", tool="downstream_tool", params={"ds_lock": 1}, inputs={"stage1": "/runs/up-hb/stage1.out"}, files={"out.tsv": _make_filtered_tsv(10, 40)})
    record_trial(ws, sid, {"run_id": "ds-hb", "role": "holdout_baseline"})

    # Red-test: changing upstream param alpha breaks source_trial_id binding fail-closed.
    _seed_run(ws, "up-bad", tool="upstream_tool", params={"alpha": 1.2, "k_cut": 8, "up_lock": True}, inputs={"raw": "/data/holdout.raw"})
    _seed_run(ws, "ds-bad", tool="downstream_tool", params={"ds_lock": 1}, inputs={"stage1": "/runs/up-bad/stage1.out"}, files={"out.tsv": _make_filtered_tsv(30, 40)})
    with pytest.raises(StudyError) as err_mm:
        record_trial(ws, sid, {"run_id": "ds-bad", "role": "holdout_best", "source_trial_id": "t2"})
    assert err_mm.value.code == "SOURCE_TRIAL_PARAM_MISMATCH"

    # Matching upstream param alpha=1.6, k_cut=8 passes and concludes holdout_verified!
    _seed_run(ws, "up-win", tool="upstream_tool", params={"alpha": 1.6, "k_cut": 8, "up_lock": True}, inputs={"raw": "/data/holdout.raw"})
    _seed_run(ws, "ds-win", tool="downstream_tool", params={"ds_lock": 1}, inputs={"stage1": "/runs/up-win/stage1.out"}, files={"out.tsv": _make_filtered_tsv(29, 40)})
    record_trial(ws, sid, {"run_id": "ds-win", "role": "holdout_best", "source_trial_id": "t2"})
    conc = conclude_study(ws, tmp_path, sid)["study"]["conclusion"]
    assert conc["validation_mode"] == "holdout_verified" and conc["winning_source_trial_id"] == "t2"
