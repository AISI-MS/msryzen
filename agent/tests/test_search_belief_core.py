"""Red tests (5-10 + unconfounded early acquisition) for L2 belief cards, ModelA_Cal Soft BMA, PostLCB, and stop."""
from __future__ import annotations

import ast
import builtins
import math
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from msryzen.runtime.search._gp import (
    INTERCEPT_VAR,
    CardPriorMatrix,
    GPTrainData,
    SpaceCodec,
    fit_model_a_cal,
    import_numpy,
    iqr_linear_standardize,
)
from msryzen.runtime.search.cards import (
    BOX_DECAY_WIDTH,
    BeliefCard,
    BeliefEffect,
    ObservableSpec,
    calibrate_card_prior,
    compute_card_phi,
    compute_psi_matrix,
    evaluate_card_observable,
    flatten_trial_diagnostics,
    validate_and_filter_cards,
)
from msryzen.runtime.search.eval import evaluate_advisory_stop, select_post_lcb_finalists
from msryzen.runtime.search.surrogate import suggest_next_candidates

SEARCH_DIR = Path(__file__).resolve().parents[1] / "msryzen" / "runtime" / "search"


def _make_card(
    card_id: str = "c1",
    *,
    region: dict[str, list[Any]] | None = None,
    effects: dict[str, dict[str, str]] | None = None,
    source: str = "measured",
    **extra: Any,
) -> BeliefCard:
    payload: dict[str, Any] = {
        "id": card_id,
        "region": region or {"x": [0.7, 1.0]},
        "effects": effects or {"score": {"direction": "up", "magnitude": "large", "confidence": "high"}},
        "source": source,
        "cause": "domain mechanism hypothesis",
        "evidence": "observed diagnostic signal on Trial 0",
        **{k: v for k, v in extra.items() if v is not None},
    }
    return BeliefCard.model_validate(payload)


def _trial(
    tid: str,
    role: str,
    params: dict[str, Any],
    outcomes: list[dict[str, Any]],
    *,
    constraints_ok: bool = True,
    diagnostics: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "trial_id": tid,
        "role": role,
        "params": params,
        "constraints_ok": constraints_ok,
        "outcomes": outcomes,
        "diagnostics": diagnostics or [],
    }


def _scalar_out(key: str, val: float, direction: str = "max", **extra: Any) -> dict[str, Any]:
    return {"key": key, "label": key, "kind": "scalar", "value": val, "direction": direction, **extra}


def test_card_schema_forbids_extra_fields_and_enforces_limits() -> None:
    space = {
        "a": {"type": "float", "low": 0.0, "high": 10.0},
        "b": {"type": "float", "low": 0.0, "high": 10.0},
        "c": {"type": "int", "low": 1, "high": 5},
        "d": {"type": "categorical", "choices": [False, True]},
    }
    with pytest.raises(ValidationError):
        BeliefCard.model_validate(
            {
                "id": "bad_extra",
                "region": {"a": [1.0, 2.0]},
                "effects": {"s": {"direction": "up", "magnitude": "small", "confidence": "low"}},
                "source": "measured",
                "cause": "c",
                "evidence": "e",
                "delta": 99.0,
            }
        )
    with pytest.raises(ValidationError):
        _make_card("too_many_params", region={"a": [1, 2], "b": [1, 2], "c": [1, 2], "d": [True]})

    cards = [
        _make_card("dup1", region={"a": [1.0, 3.0]}),
        _make_card("dup2", region={"a": [1.0, 3.0]}),
        _make_card("oob", region={"a": [0.0, 12.0]}),
        _make_card("bad_cat", region={"d": [1]}),
    ]
    accepted, rejected = validate_and_filter_cards(cards, space)
    assert [c.id for c in accepted] == ["dup1"]
    assert {r["card_id"] for r in rejected} == {"dup2", "oob", "bad_cat"}

    many = [_make_card(f"c{i}", region={"a": [float(i), float(i) + 0.5]}) for i in range(10)]
    acc_many, rej_many = validate_and_filter_cards(many, space)
    assert len(acc_many) == 8 and len(rej_many) == 2


@pytest.mark.parametrize(
    ("source", "mag", "conf", "direction", "exp_delta", "exp_tau"),
    [
        ("measured", "large", "high", "up", 1.05, 0.45),
        ("measured", "medium", "medium", "down", -0.70, 0.65),
        ("measured", "small", "low", "up", 0.35, 0.90),
        ("documentation", "large", "high", "up", round(1.05 * 0.85, 6), 0.65),
        ("documentation", "medium", "low", "down", round(-0.70 * 0.85, 6), 0.90),
        ("experience", "large", "high", "up", round(1.05 * 0.70, 6), 0.90),
        ("general_knowledge", "large", "high", "down", round(-1.05 * 0.55, 6), 0.90),
    ],
)
def test_source_calibration_table_and_tau_floor(
    source: str, mag: str, conf: str, direction: str, exp_delta: float, exp_tau: float
) -> None:
    card = _make_card(
        source=source,
        effects={"s": {"direction": direction, "magnitude": mag, "confidence": conf}},
    )
    delta, tau = calibrate_card_prior(card, "s")
    assert delta == pytest.approx(exp_delta, abs=1e-6)
    assert tau == pytest.approx(exp_tau, abs=1e-6)
    assert abs(delta) <= 1.2 and tau >= 0.45


def test_smooth_psi_gaussian_decay_and_discrete_exact_match() -> None:
    np = import_numpy()
    space = {
        "x": {"type": "float", "low": 0.0, "high": 1.0},
        "flag": {"type": "categorical", "choices": [False, True]},
    }
    codec = SpaceCodec(space)
    card = _make_card("c_mix", region={"x": [0.4, 0.6], "flag": [True]})
    u_pts = np.array([[0.5], [0.6 + BOX_DECAY_WIDTH], [0.5]], dtype=float)
    c_pts = np.array([[1], [1], [0]], dtype=int)
    phi = compute_card_phi(card, codec, u_pts, c_pts)
    assert phi[0] == pytest.approx(1.0)
    assert phi[1] == pytest.approx(math.exp(-0.5), rel=1e-6)
    assert phi[2] == pytest.approx(0.0)
    psi = compute_psi_matrix([card], codec, u_pts, c_pts, u_pts[2:3], c_pts[2:3])
    assert psi[2, 0] == pytest.approx(0.0) and psi[0, 0] == pytest.approx(1.0)


def test_red_5_wrong_high_conf_card_protected_by_tau_and_soft_bma() -> None:
    """Red test (5): tau >= 0.45 & Soft BMA drop w1 < 0.3 and flip beta_h < 0 after bad trials."""
    np = import_numpy()
    space = {f"x{i}": {"type": "float", "low": 0.0, "high": 1.0} for i in range(4)}
    codec = SpaceCodec(space)
    u_tr = np.array(
        [
            [0.10, 0.10, 0.10, 0.10],
            [0.85, 0.10, 0.10, 0.10],
            [0.85, 0.90, 0.10, 0.90],
            [0.85, 0.10, 0.90, 0.90],
            [0.10, 0.90, 0.10, 0.90],
            [0.10, 0.10, 0.90, 0.90],
        ],
        dtype=float,
    )
    c_tr = np.empty((len(u_tr), 0), dtype=int)
    y_tr = [100.0, 10.0, 10.0, 10.0, 100.0, 100.0]

    # Case A: high-confidence wrong documentation card (clamped to tau=0.65) fails after 3 bad trials (n=4).
    doc_card = _make_card(
        "c_wrong_doc",
        region={"x0": [0.7, 1.0]},
        effects={"score": {"direction": "up", "magnitude": "large", "confidence": "high"}},
        source="documentation",
    )
    d_doc, t_doc = calibrate_card_prior(doc_card, "score")
    assert t_doc == pytest.approx(0.65) and t_doc >= 0.45
    psi4 = compute_psi_matrix([doc_card], codec, u_tr[:4], c_tr[:4], u_tr[0:1], c_tr[0:1])
    fit_doc = fit_model_a_cal(GPTrainData(u_tr[:4], c_tr[:4], y_tr[:4], codec.dim), CardPriorMatrix(("c_wrong_doc",), psi4, (d_doc,), (t_doc,)))
    assert fit_doc.gate_weight < 0.30 and fit_doc.beta_post_mean[0] < 0.0

    # Case B: measured high-confidence wrong card hits exact tau=0.45 floor -> drops w1 < 0.3 and flips beta < 0.
    meas_card = _make_card(
        "c_wrong_meas",
        region={"x0": [0.7, 1.0]},
        effects={"score": {"direction": "up", "magnitude": "medium", "confidence": "high"}},
        source="measured",
    )
    d_m, t_m = calibrate_card_prior(meas_card, "score")
    assert d_m == pytest.approx(0.70) and t_m == pytest.approx(0.45)
    psi6 = compute_psi_matrix([meas_card], codec, u_tr, c_tr, u_tr[0:1], c_tr[0:1])
    fit_m = fit_model_a_cal(GPTrainData(u_tr, c_tr, y_tr, codec.dim), CardPriorMatrix(("c_wrong_meas",), psi6, (d_m,), (t_m,)))
    assert fit_m.gate_weight < 0.30 and fit_m.beta_post_mean[0] < 0.0

    # Red-test check: removing the tau >= 0.45 floor keeps beta stubbornly positive near the prior.
    unprotected = fit_model_a_cal(GPTrainData(u_tr, c_tr, y_tr, codec.dim), CardPriorMatrix(("c_wrong_meas",), psi6, (d_m,), (0.01,)))
    assert unprotected.beta_post_mean[0] > 0.5

    # Red-test check: without Soft BMA (raw M1 only), M1 alone predicts higher at an unseen bad card point than BMA.
    u_test = np.array([[0.85, 0.50, 0.50, 0.50]], dtype=float)
    c_test = np.empty((1, 0), dtype=int)
    psi_test = compute_psi_matrix([meas_card], codec, u_test, c_test, u_tr[0:1], c_tr[0:1])
    assert fit_m.gp1 is not None
    mu_bma, _ = fit_m.predict(u_test, c_test, psi_test)
    mu_m1, _ = fit_m.gp1.predict(u_test, c_test, psi_test)
    assert float(mu_bma[0]) <= float(mu_m1[0]) + 1e-6


def test_red_6_observable_status_never_alters_gp_predictions() -> None:
    """Red test (6): changing observable status/spec NEVER alters GP mean, std, gate weight, or pick."""
    space = {"x": {"type": "float", "low": 0.0, "high": 10.0}, "y": {"type": "float", "low": 0.0, "high": 10.0}}
    card_confirmed = _make_card(
        "c_obs",
        region={"x": [6.0, 9.0]},
        effects={"hits": {"direction": "up", "magnitude": "medium", "confidence": "high"}},
        observable={"key": "err_ppm", "op": "decrease", "min_rel_delta": 0.1},
    )
    card_no_obs = _make_card(
        "c_obs",
        region={"x": [6.0, 9.0]},
        effects={"hits": {"direction": "up", "magnitude": "medium", "confidence": "high"}},
        observable=None,
    )
    doc_conf = {
        "outcome_kind": "scalar",
        "objective_spec": [{"key": "hits", "label": "Hits", "kind": "scalar", "direction": "max"}],
        "trials": [
            _trial("t0", "baseline", {"x": 2.0, "y": 5.0}, [_scalar_out("hits", 100.0)], diagnostics=[{"key": "err_ppm", "stats": {"p50": 10.0}}]),
            _trial("t1", "search", {"x": 7.5, "y": 5.0}, [_scalar_out("hits", 140.0)], diagnostics=[{"key": "err_ppm", "stats": {"p50": 5.0}}]),
        ],
    }
    doc_refuted = {
        **doc_conf,
        "trials": [
            doc_conf["trials"][0],
            _trial("t1", "search", {"x": 7.5, "y": 5.0}, [_scalar_out("hits", 140.0)], diagnostics=[{"key": "err_ppm", "stats": {"p50": 25.0}}]),
        ],
    }
    chk_conf = evaluate_card_observable(card_confirmed, flatten_trial_diagnostics(doc_conf["trials"][0]), flatten_trial_diagnostics(doc_conf["trials"][1]))
    chk_ref = evaluate_card_observable(card_confirmed, flatten_trial_diagnostics(doc_refuted["trials"][0]), flatten_trial_diagnostics(doc_refuted["trials"][1]))
    assert chk_conf.status == "confirmed" and chk_ref.status == "refuted"

    res_conf = suggest_next_candidates(doc_conf, space, belief_cards=[card_confirmed], seed=7)
    res_ref = suggest_next_candidates(doc_refuted, space, belief_cards=[card_confirmed], seed=7)
    res_none = suggest_next_candidates(doc_conf, space, belief_cards=[card_no_obs], seed=7)
    assert res_conf["selected_params"] == res_ref["selected_params"] == res_none["selected_params"]
    assert res_conf["gate_weight"] == res_ref["gate_weight"] == res_none["gate_weight"]
    assert res_conf["top3_audit"] == res_ref["top3_audit"] == res_none["top3_audit"]
    assert res_conf["card_posteriors"] == res_ref["card_posteriors"] == res_none["card_posteriors"]


def test_red_7_observable_missing_nonfinite_vacuous_and_timestamp() -> None:
    """Red test (7): missing/non-finite -> not_tested, Trial-0 satisfied -> vacuous, late freeze -> not_tested."""
    band_card = _make_card(
        "c_band",
        observable={"key": "mass_err_ppm", "op": "in_band", "target": [-6.0, 6.0]},
        frozen_at="2026-12-21T05:00:00Z",
    )
    assert evaluate_card_observable(band_card, {}, {"mass_err_ppm": 2.0}).status == "not_tested"
    assert evaluate_card_observable(band_card, {"mass_err_ppm": float("nan")}, {"mass_err_ppm": 2.0}).status == "not_tested"
    assert evaluate_card_observable(band_card, {"mass_err_ppm": True}, {"mass_err_ppm": 2.0}).status == "not_tested"
    # Baseline already in [-6, 6] -> vacuous (never confirmed!).
    assert evaluate_card_observable(band_card, {"mass_err_ppm": 3.0}, {"mass_err_ppm": 2.0}).status == "vacuous"
    assert evaluate_card_observable(band_card, {"mass_err_ppm": 12.0}, {"mass_err_ppm": 3.0}).status == "confirmed"
    assert evaluate_card_observable(band_card, {"mass_err_ppm": 12.0}, {"mass_err_ppm": 9.0}).status == "refuted"

    # Frozen after trial start -> fail-closed not_tested; frozen before -> confirmed.
    assert evaluate_card_observable(
        band_card, {"mass_err_ppm": 12.0}, {"mass_err_ppm": 3.0}, require_frozen_before="2026-12-21T04:59:59Z"
    ).status == "not_tested"
    assert evaluate_card_observable(
        band_card, {"mass_err_ppm": 12.0}, {"mass_err_ppm": 3.0}, require_frozen_before="2026-12-21T05:00:01Z"
    ).status == "confirmed"

    # Absolute scalar target already satisfied on Trial 0 -> vacuous.
    thr_card = _make_card("c_thr", observable={"key": "stall_ratio", "op": "decrease", "target": 0.2})
    assert evaluate_card_observable(thr_card, {"stall_ratio": 0.15}, {"stall_ratio": 0.10}).status == "vacuous"
    assert evaluate_card_observable(thr_card, {"stall_ratio": 0.35}, {"stall_ratio": 0.15}).status == "confirmed"


def test_red_8_near_ceiling_trial0_posterior_beats_bad_trials() -> None:
    """Red test (8): explicit intercept b_j prevents near-ceiling Trial 0 from regressing below bad trials."""
    assert INTERCEPT_VAR == pytest.approx(4.0)
    np = import_numpy()
    space = {"x": {"type": "float", "low": 0.0, "high": 10.0}, "y": {"type": "float", "low": 0.0, "high": 10.0}}
    codec = SpaceCodec(space)
    u_tr = np.array([[0.5, 0.5], [0.9, 0.9], [0.92, 0.88], [0.88, 0.92], [0.1, 0.1]], dtype=float)
    c_tr = np.empty((5, 0), dtype=int)
    y_tr = [100.0, 55.0, 54.0, 53.0, 50.0]
    mdl = fit_model_a_cal(GPTrainData(u_tr, c_tr, y_tr, codec.dim))
    mu_tr, sig_tr = mdl.predict_train()
    assert all(float(mu_tr[0]) >= float(mu_tr[i]) for i in range(1, len(y_tr)))

    doc = {
        "outcome_kind": "scalar",
        "frozen_search_space": space,
        "objective_spec": [{"key": "s", "label": "S", "kind": "scalar", "direction": "max"}],
        "trials": [
            _trial("t0", "baseline", {"x": 5.0, "y": 5.0}, [_scalar_out("s", 100.0)]),
            _trial("t1", "search", {"x": 9.0, "y": 9.0}, [_scalar_out("s", 55.0)]),
            _trial("t2", "search", {"x": 9.2, "y": 8.8}, [_scalar_out("s", 54.0)]),
            _trial("t3", "search", {"x": 8.8, "y": 9.2}, [_scalar_out("s", 53.0)]),
        ],
    }
    sel = select_post_lcb_finalists(doc)
    assert sel.declared_incumbent_trial_id == "t0"
    assert sel.post_lcb_scores["t0"] >= max(sel.post_lcb_scores[tid] for tid in ("t1", "t2", "t3"))


def test_red_9_conflicting_two_objective_card_opposite_signs_and_pareto() -> None:
    """Red test (9): conflicting 2-obj card produces opposite GP signs and Pareto-valid multi-obj pick."""
    space = {"x": {"type": "float", "low": 0.0, "high": 10.0}, "y": {"type": "float", "low": 0.0, "high": 10.0}}
    card = _make_card(
        "c_tradeoff",
        region={"x": [7.0, 9.5]},
        effects={
            "yield": {"direction": "up", "magnitude": "large", "confidence": "high"},
            "speed": {"direction": "down", "magnitude": "large", "confidence": "high"},
        },
        source="measured",
    )
    doc = {
        "outcome_kind": "multi",
        "objective_spec": [
            {"key": "yield", "label": "Yield", "kind": "scalar", "direction": "max"},
            {"key": "speed", "label": "Speed", "kind": "scalar", "direction": "max"},
        ],
        "trials": [
            _trial("t0", "baseline", {"x": 2.0, "y": 5.0}, [_scalar_out("yield", 50.0), _scalar_out("speed", 90.0)]),
            _trial("t1", "search", {"x": 8.0, "y": 5.0}, [_scalar_out("yield", 95.0), _scalar_out("speed", 40.0)]),
            _trial("t2", "search", {"x": 5.0, "y": 5.0}, [_scalar_out("yield", 75.0), _scalar_out("speed", 70.0)]),
            _trial("t3", "search", {"x": 3.0, "y": 2.0}, [_scalar_out("yield", 60.0), _scalar_out("speed", 85.0)]),
        ],
    }
    res = suggest_next_candidates(doc, space, belief_cards=[card], seed=11)
    assert res["mode"] == "multi_objective"
    by_obj = {p["objective_key"]: p for p in res["card_posteriors"]}
    assert by_obj["yield"]["prior_delta"] > 0.0 and by_obj["yield"]["post_mean"] > 0.0
    assert by_obj["speed"]["prior_delta"] < 0.0 and by_obj["speed"]["post_mean"] < 0.0
    assert "pred_means" in res["top3_audit"][0] and set(res["top3_audit"][0]["pred_means"]) == {"yield", "speed"}

    # Smoke test 3-objective MC-EHVI / ParEGO path too.
    doc3 = {
        "outcome_kind": "multi",
        "objective_spec": [
            {"key": "o1", "label": "O1", "kind": "scalar", "direction": "max"},
            {"key": "o2", "label": "O2", "kind": "scalar", "direction": "max"},
            {"key": "o3", "label": "O3", "kind": "scalar", "direction": "min"},
        ],
        "trials": [
            _trial("t0", "baseline", {"x": 2.0, "y": 5.0}, [_scalar_out("o1", 50.0), _scalar_out("o2", 80.0), _scalar_out("o3", 10.0, "min")]),
            _trial("t1", "search", {"x": 8.0, "y": 5.0}, [_scalar_out("o1", 90.0), _scalar_out("o2", 40.0), _scalar_out("o3", 30.0, "min")]),
        ],
    }
    res3 = suggest_next_candidates(doc3, space, seed=11)
    assert res3["mode"] == "multi_objective" and set(res3["selected_params"]) == {"x", "y"}


def test_red_10_zero_optuna_in_search_core_and_runtime_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """Red test (10): zero optuna imports/references in L2 belief core and works with optuna blocked."""
    for fname in ("cards.py", "_gp.py", "surrogate.py", "eval.py"):
        text = (SEARCH_DIR / fname).read_text(encoding="utf-8")
        assert "optuna" not in text.lower(), f"Found forbidden optuna reference in {fname}"
        assert "anti_anchor" not in text.lower(), f"Found legacy anti_anchoring in {fname}"
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(a.name != "optuna" for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert (node.module or "").split(".")[0] != "optuna"

    real_import = builtins.__import__
    monkeypatch.setattr(
        builtins,
        "__import__",
        lambda name, *a, **k: (_ for _ in ()).throw(ModuleNotFoundError("optuna blocked")) if name == "optuna" else real_import(name, *a, **k),
    )
    space = {"x": {"type": "float", "low": 0.0, "high": 10.0}}
    doc = {
        "outcome_kind": "scalar",
        "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "direction": "max"}],
        "trials": [
            _trial("t0", "baseline", {"x": 1.0}, [_scalar_out("n", 10.0)]),
            _trial("t1", "search", {"x": 3.0}, [_scalar_out("n", 20.0)]),
            _trial("t2", "search", {"x": 7.0}, [_scalar_out("n", 18.0)]),
            _trial("t3", "search", {"x": 5.0}, [_scalar_out("n", 25.0)]),
        ],
    }
    res = suggest_next_candidates(doc, space, seed=3)
    assert 0.0 <= res["selected_params"]["x"] <= 10.0


def test_red_unconfounded_trial1_single_axis_card_anchors_unmentioned_axes_to_x0() -> None:
    """Root-Cause-1 red test: on Trial 1 with a 1-axis active Belief Card, hold all unmentioned axes at x0."""
    space = {
        "a": {"type": "float", "low": 0.0, "high": 100.0},
        "b": {"type": "float", "low": 0.0, "high": 1.0},
        "c": {"type": "float", "low": -50.0, "high": 50.0},
        "d": {"type": "int", "low": 0, "high": 4},
        "flag": {"type": "categorical", "choices": [False, True]},
    }
    x0 = {"a": 10.0, "b": 0.5, "c": 20.0, "d": 2, "flag": False}
    doc = {
        "outcome_kind": "scalar",
        "objective_spec": [{"key": "hits", "label": "Hits", "kind": "scalar", "direction": "max"}],
        "trials": [_trial("t0", "baseline", x0, [_scalar_out("hits", 1000.0)])],
    }
    card_num = _make_card("c_a", region={"a": [60.0, 80.0]}, effects={"hits": {"direction": "up", "magnitude": "large", "confidence": "high"}})
    card_cat = _make_card("c_flag", region={"flag": [True]}, effects={"hits": {"direction": "up", "magnitude": "large", "confidence": "high"}})

    for seed in range(10):
        res_num = suggest_next_candidates(doc, space, belief_cards=[card_num], seed=seed)
        sel_n = res_num["selected_params"]
        assert 60.0 <= sel_n["a"] <= 80.0
        assert sel_n["b"] == x0["b"] and sel_n["c"] == x0["c"] and sel_n["d"] == x0["d"] and sel_n["flag"] is x0["flag"]

        res_cat = suggest_next_candidates(doc, space, belief_cards=[card_cat], seed=seed)
        sel_c = res_cat["selected_params"]
        assert sel_c["flag"] is True
        assert sel_c["a"] == x0["a"] and sel_c["b"] == x0["b"] and sel_c["c"] == x0["c"] and sel_c["d"] == x0["d"]


def test_cardless_fallback_fb_mix_local_int_and_crash_repulsion() -> None:
    space = {
        "x": {"type": "float", "low": 0.0, "high": 100.0},
        "y": {"type": "float", "low": 0.0, "high": 100.0},
        "z": {"type": "float", "low": 0.0, "high": 100.0},
    }
    doc1 = {
        "outcome_kind": "scalar",
        "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        "trials": [_trial("t0", "baseline", {"x": 50.0, "y": 50.0, "z": 50.0}, [_scalar_out("n", 100.0)])],
    }
    r1 = suggest_next_candidates(doc1, space, seed=5)
    assert r1["mode"] == "cardless_fallback" and r1["gate_weight"] == 0.0
    for k in ("x", "y", "z"):
        assert 15.0 <= r1["selected_params"][k] <= 85.0

    # Round 2 cardless -> FB_MixLocalInt restricts to 1-2 axis local sparse moves around incumbent.
    doc2 = {
        **doc1,
        "trials": [
            *doc1["trials"],
            _trial("t1", "search", {"x": 20.0, "y": 20.0, "z": 20.0}, [_scalar_out("n", 0.0)], constraints_ok=True),
        ],
    }
    r2 = suggest_next_candidates(doc2, space, seed=5)
    assert r2["mode"] == "cardless_fallback" and r2["trial_count_replayed"] == 2
    assert r2["top3_audit"][0]["source"] == "local_sparse"
    # Zero-ID collapse trial at (20,20,20) must be imputed & repelled, never repeated.
    assert r2["selected_params"] != {"x": 20.0, "y": 20.0, "z": 20.0}


def test_iqr_standardization_batch_variance_floor_post_lcb_and_advisory_stop() -> None:
    z, center, s_y, fail_z = iqr_linear_standardize([100.0, 110.0, 105.0, None], [True, True, True, False])
    assert z[3] == pytest.approx(fail_z) and fail_z < float(min(z[:3]))
    assert s_y >= 0.05 * 100.0 and math.isfinite(center)

    space = {"x": {"type": "float", "low": 0.0, "high": 10.0}}
    doc_batch = {
        "outcome_kind": "scalar",
        "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "direction": "max"}],
        "trials": [
            _trial("t0", "baseline", {"x": 1.0}, [_scalar_out("n", 100.0, per_run_values=[90.0, 110.0])]),
            _trial("t1", "search", {"x": 5.0}, [_scalar_out("n", 120.0, per_run_values=[110.0, 130.0])]),
            _trial("t2", "search", {"x": 9.0}, [_scalar_out("n", 115.0, per_run_values=[105.0, 125.0])]),
        ],
    }
    res_b = suggest_next_candidates(doc_batch, space, seed=1)
    assert res_b["gp_hyperparams"]["m0"]["noise_var"] >= 0.05

    # PostLCB picks denoised t1 as Top-1 and automatically includes distinct RawArgmax t2 as Top-2.
    doc_lcb = {
        "outcome_kind": "scalar",
        "frozen_search_space": space,
        "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "direction": "max"}],
        "trials": [
            _trial("t0", "baseline", {"x": 1.0}, [_scalar_out("n", 10.0)]),
            _trial("t1", "search", {"x": 5.0}, [_scalar_out("n", 20.0)]),
            _trial("t2", "search", {"x": 9.0}, [_scalar_out("n", 22.0)]),
        ],
    }
    sel = select_post_lcb_finalists(
        doc_lcb,
        posterior_by_trial={"t0": (10.0, 1.0), "t1": (20.5, 0.5), "t2": (21.0, 5.0)},
        k=2,
    )
    assert sel.declared_incumbent_trial_id == "t1"
    assert sel.raw_argmax_trial_id == "t2"
    assert sel.finalist_trial_ids == ["t1", "t2"]

    # Advisory early stop: requires n>=6, 3 stagnant rounds, max_ei < 0.02*s_y, no untested high-priority card.
    trials_stop = [
        _trial("t0", "baseline", {"x": 1.0}, [_scalar_out("n", 100.0)]),
        _trial("t1", "search", {"x": 2.0}, [_scalar_out("n", 110.0)]),
        _trial("t2", "search", {"x": 3.0}, [_scalar_out("n", 120.0)]),
        _trial("t3", "search", {"x": 4.0}, [_scalar_out("n", 130.0)]),
        _trial("t4", "search", {"x": 5.0}, [_scalar_out("n", 125.0)]),
        _trial("t5", "search", {"x": 6.0}, [_scalar_out("n", 122.0)]),
        _trial("t6", "search", {"x": 7.0}, [_scalar_out("n", 121.0)]),
    ]
    doc_stop = {"outcome_kind": "scalar", "trials": trials_stop}
    hp_card = _make_card("c_hp", region={"x": [8.0, 9.5]}, source="measured")
    assert evaluate_advisory_stop(doc_stop, max_ei=0.1, y_scale=10.0, active_cards=[hp_card], tested_card_ids=["c_hp"]).stop_recommended is True
    assert evaluate_advisory_stop(doc_stop, max_ei=0.1, y_scale=10.0, active_cards=[hp_card], tested_card_ids=[]).stop_recommended is False
    assert evaluate_advisory_stop(doc_stop, max_ei=0.5, y_scale=10.0).stop_recommended is False
    assert evaluate_advisory_stop({"trials": trials_stop[:-1]}, max_ei=0.1, y_scale=10.0).stop_recommended is False
    assert isinstance(BeliefEffect(direction="up", magnitude="small", confidence="low"), BeliefEffect)
    assert isinstance(ObservableSpec(key="k", op="increase"), ObservableSpec)


def test_validate_cards_rejects_param_named_or_unknown_effect_keys_fail_closed() -> None:
    """BeliefCard effects keyed by parameter names or unknown objectives must be rejected fail-closed."""
    space = {
        "precursor_tol_hi": {"type": "float", "low": 3.0, "high": 50.0},
        "missed_cleavages": {"type": "int", "low": 0, "high": 3},
    }
    bad_param_card = _make_card(
        "c_param_keyed",
        region={"precursor_tol_hi": [5.0, 12.0]},
        effects={"precursor_tol_hi": {"direction": "down", "magnitude": "medium", "confidence": "medium"}},
    )
    bad_obj_card = _make_card(
        "c_unknown_obj",
        region={"missed_cleavages": [2, 3]},
        effects={"wrong_metric": {"direction": "up", "magnitude": "large", "confidence": "high"}},
    )
    good_card = _make_card(
        "c_valid_obj",
        region={"precursor_tol_hi": [5.0, 12.0]},
        effects={"psms_1pct_fdr": {"direction": "up", "magnitude": "large", "confidence": "high"}},
    )
    # Even without explicit objective_keys, parameter-named effects are rejected fail-closed.
    acc_no_obj, rej_no_obj = validate_and_filter_cards([bad_param_card], space)
    assert acc_no_obj == []
    assert len(rej_no_obj) == 1 and "parameter names" in rej_no_obj[0]["reason"]

    # With objective_keys, both parameter-named and misspelled objective keys are rejected fail-closed.
    acc, rej = validate_and_filter_cards(
        [bad_param_card, bad_obj_card, good_card],
        space,
        objective_keys=["psms_1pct_fdr", "peptides_1pct_fdr"],
    )
    assert [c.id for c in acc] == ["c_valid_obj"]
    assert {r["card_id"] for r in rej} == {"c_param_keyed", "c_unknown_obj"}

    doc = {
        "outcome_kind": "multi",
        "objective_spec": [
            {"key": "psms_1pct_fdr", "label": "PSMs", "kind": "scalar", "direction": "max"},
            {"key": "peptides_1pct_fdr", "label": "Peptides", "kind": "scalar", "direction": "max"},
        ],
        "trials": [
            _trial(
                "t0",
                "baseline",
                {"precursor_tol_hi": 20.0, "missed_cleavages": 2},
                [_scalar_out("psms_1pct_fdr", 2000.0), _scalar_out("peptides_1pct_fdr", 1800.0)],
            )
        ],
    }
    res_bad = suggest_next_candidates(doc, space, belief_cards=[bad_param_card], seed=7)
    assert res_bad["gate_weight"] == 0.0
    assert any(r["card_id"] == "c_param_keyed" for r in res_bad["rejected_cards"])

    res_good = suggest_next_candidates(doc, space, belief_cards=[good_card], seed=7)
    assert res_good["rejected_cards"] == []
    assert res_good["gate_weights_by_objective"]["psms_1pct_fdr"] == 1.0
    assert len(res_good["card_posteriors"]) == 1


def test_unobserved_low_cardinality_axis_evidence_gated_at_incumbent() -> None:
    """Neutral unobserved discrete axes defer to the unified pool; positive-backed switches probe unconfounded at x_inc."""
    space = {
        "c0": {"type": "float", "low": 0.0, "high": 100.0},
        "c1": {"type": "float", "low": 0.0, "high": 100.0},
        "c2": {"type": "float", "low": 0.0, "high": 100.0},
        "flag": {"type": "categorical", "choices": [False, True]},
        "mode": {"type": "categorical", "choices": ["a", "b", "c"]},
        "k_step": {"type": "int", "low": 0, "high": 2},
    }
    x_inc = {"c0": 42.0, "c1": 65.0, "c2": 30.0, "flag": False, "mode": "a", "k_step": 0}
    trials = [
        _trial("t0", "baseline", {"c0": 10.0, "c1": 10.0, "c2": 10.0, "flag": False, "mode": "a", "k_step": 0}, [_scalar_out("s", 100.0)]),
        _trial("t1", "search", {"c0": 90.0, "c1": 20.0, "c2": 80.0, "flag": False, "mode": "a", "k_step": 0}, [_scalar_out("s", 140.0)]),
        _trial("t2", "search", {"c0": 25.0, "c1": 85.0, "c2": 15.0, "flag": False, "mode": "a", "k_step": 0}, [_scalar_out("s", 120.0)]),
        _trial("t3", "search", x_inc, [_scalar_out("s", 220.0)]),
        _trial("t4", "search", {"c0": 75.0, "c1": 75.0, "c2": 75.0, "flag": False, "mode": "a", "k_step": 0}, [_scalar_out("s", 180.0)]),
    ]
    low_cont_card = _make_card(
        "c_low_cont",
        region={"c0": [50.0, 95.0]},
        effects={"s": {"direction": "up", "magnitude": "small", "confidence": "low"}},
    )
    doc = {
        "outcome_kind": "scalar",
        "budget_trials": 12,
        "objective_spec": [{"key": "s", "label": "S", "kind": "scalar", "direction": "max"}],
        "trials": trials,
    }
    # Without positive discrete card support, neutral discrete probes do not hijack the unified pool.
    for seed in range(5):
        res = suggest_next_candidates(doc, space, belief_cards=[low_cont_card], seed=seed)
        assert res["top3_audit"][0]["source"] != "discrete_probe"

    # Active positive BeliefCard supporting an unobserved level prioritizes that level unconfounded at x_inc.
    pos_flag_card = _make_card(
        "c_flag_pos",
        region={"flag": [True]},
        effects={"s": {"direction": "up", "magnitude": "medium", "confidence": "medium"}},
    )
    res_sup = suggest_next_candidates(doc, space, belief_cards=[low_cont_card, pos_flag_card], seed=0)
    assert res_sup["selected_params"] == {**x_inc, "flag": True}
    assert res_sup["top3_audit"][0]["source"] in ("card_center_untested", "discrete_probe_supported")


def test_discrete_probe_negative_veto_crash_and_budget_gates() -> None:
    """Negative cards, failed discrete trials, and low remaining budget veto single-axis forced discrete probes."""
    space = {
        "c0": {"type": "float", "low": 0.0, "high": 100.0},
        "flag": {"type": "categorical", "choices": [False, True]},
        "mode": {"type": "categorical", "choices": ["a", "b", "c"]},
    }
    x_inc = {"c0": 42.0, "flag": False, "mode": "a"}
    base_trials = [
        _trial("t0", "baseline", {"c0": 10.0, "flag": False, "mode": "a"}, [_scalar_out("s", 100.0)]),
        _trial("t1", "search", {"c0": 90.0, "flag": False, "mode": "a"}, [_scalar_out("s", 140.0)]),
        _trial("t2", "search", x_inc, [_scalar_out("s", 220.0)]),
        _trial("t3", "search", {**x_inc, "mode": "b"}, [_scalar_out("s", 160.0)]),
        _trial("t4", "search", {**x_inc, "mode": "c"}, [_scalar_out("s", 150.0)]),
    ]
    doc = {
        "outcome_kind": "scalar",
        "budget_trials": 12,
        "objective_spec": [{"key": "s", "label": "S", "kind": "scalar", "direction": "max"}],
        "trials": base_trials,
    }
    probe_tags = ("discrete_probe", "discrete_probe_supported", "discrete_probe_low")

    # Negative BeliefCards without opposing positive evidence veto forced probing across all sources.
    for src in ("general_knowledge", "documentation", "measured"):
        neg_card = _make_card(
            f"c_flag_neg_{src}",
            region={"flag": [True]},
            effects={"s": {"direction": "down", "magnitude": "large", "confidence": "high"}},
            source=src,
        )
        res_neg = suggest_next_candidates(doc, space, belief_cards=[neg_card], seed=0)
        assert res_neg["top3_audit"][0]["source"] not in probe_tags

    # Failed discrete level counts as observed so a crashing level is not re-probed.
    pos_flag_card = _make_card(
        "c_flag_pos",
        region={"flag": [True]},
        effects={"s": {"direction": "up", "magnitude": "medium", "confidence": "high"}},
    )
    doc_crashed = {
        **doc,
        "trials": [*base_trials, _trial("t5", "search", {**x_inc, "flag": True}, [_scalar_out("s", 0.0)], constraints_ok=False)],
    }
    assert suggest_next_candidates(doc_crashed, space, belief_cards=[pos_flag_card], seed=0)["top3_audit"][0]["source"] not in probe_tags

    # With remaining_budget < 2, do not force discrete coverage on the final trial.
    doc_last = {**doc, "budget_trials": 5}
    assert suggest_next_candidates(doc_last, space, belief_cards=[pos_flag_card], seed=0)["top3_audit"][0]["source"] not in probe_tags


def test_coupled_two_axis_card_tier0_anchored_and_three_axis_routed_to_tier1() -> None:
    """Untested 2-axis coupled cards run unconfounded at x_inc while 3-axis cards route to Tier-1 intersection."""
    space = {
        "lo_bound": {"type": "float", "low": -1000.0, "high": -10.0},
        "hi_bound": {"type": "float", "low": 10.0, "high": 1000.0},
        "a": {"type": "float", "low": 0.0, "high": 100.0},
        "b": {"type": "float", "low": 0.0, "high": 100.0},
        "flag": {"type": "categorical", "choices": [False, True]},
    }
    x0 = {"lo_bound": -20.0, "hi_bound": 20.0, "a": 10.0, "b": 50.0, "flag": False}
    doc = {
        "outcome_kind": "scalar",
        "budget_trials": 12,
        "objective_spec": [{"key": "s", "label": "S", "kind": "scalar", "direction": "max"}],
        "trials": [_trial("t0", "baseline", x0, [_scalar_out("s", 1000.0)])],
    }
    card_2ax = _make_card(
        "c_coupled_2ax",
        region={"lo_bound": [-800.0, -400.0], "hi_bound": [400.0, 800.0]},
        effects={"s": {"direction": "up", "magnitude": "large", "confidence": "high"}},
    )
    card_3ax = _make_card(
        "c_3ax",
        region={"lo_bound": [-800.0, -400.0], "hi_bound": [400.0, 800.0], "a": [60.0, 90.0]},
        effects={"s": {"direction": "up", "magnitude": "large", "confidence": "high"}},
    )
    tier0_tags = ("card_center", "card_center_untested")
    for seed in range(10):
        res_2 = suggest_next_candidates(doc, space, belief_cards=[card_2ax], seed=seed)
        sel = res_2["selected_params"]
        assert res_2["top3_audit"][0]["source"] in tier0_tags
        assert -800.0 <= sel["lo_bound"] <= -400.0 and 400.0 <= sel["hi_bound"] <= 800.0
        assert sel["a"] == x0["a"] and sel["b"] == x0["b"] and sel["flag"] is x0["flag"]

    # When both 2-axis and 3-axis cards are active, Tier-0 probes the 2-axis card anchored at x0.
    res_both = suggest_next_candidates(doc, space, belief_cards=[card_2ax, card_3ax], seed=3)
    assert res_both["top3_audit"][0]["source"] in tier0_tags
    assert res_both["selected_params"]["a"] == x0["a"]

    # A standalone 3-axis card routes to Tier-1 (card_intersection), never Tier-0.
    res_3 = suggest_next_candidates(doc, space, belief_cards=[card_3ax], seed=3)
    assert res_3["top3_audit"][0]["source"] == "card_intersection"


