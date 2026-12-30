"""Unit tests for HDSA v2.3 categorical coverage guarantee and override/fingerprint invariant hardening."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from msryzen.runtime.search import init_study, record_trial, suggest_next_study_candidates
from msryzen.utils import write_json_atomic


def _seed_run(ws: Path, run_id: str, *, params: dict[str, Any], rows: int, inputs: dict[str, Any] | None = None) -> None:
    run_dir = ws / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    body = "id\n" + "\n".join(str(i) for i in range(rows)) + "\n"
    (run_dir / "out.tsv").write_text(body, encoding="utf-8")
    write_json_atomic(
        run_dir / "run.json",
        {
            "protocol": 1,
            "run_id": run_id,
            "tool": "demo_tool",
            "status": "completed",
            "exit_code": 0,
            "duration_s": 1.0,
            "params": params,
            "inputs": inputs or {"spectra": [{"path": "/data/train.dat"}]},
            "command": ["demo_tool"],
            "extra_args": [],
        },
    )


def test_surrogate_guarantees_categorical_coverage_in_cold_start_and_hybrid(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    space = {
        "tol": {"type": "float", "low": 5.0, "high": 50.0},
        "depth": {"type": "int", "low": 1, "high": 4},
        "switch_a": {"type": "categorical", "choices": [0, 1]},
        "switch_b": {"type": "categorical", "choices": ["off", "on"]},
    }
    sid = init_study(
        ws,
        tmp_path,
        {
            "goal": "categorical coverage test",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [
                {"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}
            ],
            "frozen_search_space": space,
            "budget_trials": 12,
        },
    )["study"]["study_id"]
    _seed_run(ws, "r-base", params={"tol": 20.0, "depth": 2, "switch_a": 0, "switch_b": "off"}, rows=100)
    record_trial(ws, sid, {"run_id": "r-base", "role": "baseline"})

    # First suggestion freezes authoritative selected_params with valid mixed categorical/continuous values.
    sug = suggest_next_study_candidates(ws, sid, seed=0)
    assert sug["mode"] == "cardless_fallback"
    assert 5.0 <= sug["selected_params"]["tol"] <= 50.0
    assert sug["selected_params"]["switch_a"] in (0, 1) and sug["selected_params"]["switch_b"] in ("off", "on")

    # Simulate 3 search trials that stayed stuck on switch_a=0, switch_b='off' (all other axes varied).
    for idx, (tol, depth, rows) in enumerate([(10.0, 3, 120), (35.0, 1, 90), (25.0, 4, 150)], start=1):
        _seed_run(ws, f"r-s{idx}", params={"tol": tol, "depth": depth, "switch_a": 0, "switch_b": "off"}, rows=rows)
        record_trial(ws, sid, {"run_id": f"r-s{idx}", "role": "search"})

    # ModelA_Cal / FB_MixLocalInt proposes a fresh unseen candidate (never duplicating previous points).
    sug_h = suggest_next_study_candidates(ws, sid, seed=42)
    assert sug_h["trial_count_replayed"] == 4 and len(sug_h["top3_audit"]) >= 1
    seen = {(20.0, 2, 0, "off"), (10.0, 3, 0, "off"), (35.0, 1, 0, "off"), (25.0, 4, 0, "off")}
    sel = sug_h["selected_params"]
    assert (sel["tol"], sel["depth"], sel["switch_a"], sel["switch_b"]) not in seen

    # Recording a winning switch flip updates PostLCB declared incumbent cleanly.
    _seed_run(ws, "r-s4", params={"tol": 25.0, "depth": 4, "switch_a": 1, "switch_b": "on"}, rows=220)
    rec_win = record_trial(ws, sid, {"run_id": "r-s4", "role": "search"})
    assert rec_win["declared_incumbent_trial_id"] == "t4"
    sug_done = suggest_next_study_candidates(ws, sid, seed=42)
    assert sug_done["trial_count_replayed"] == 5 and sug_done["declared_incumbent_trial_id"] == "t4"


def test_failed_categorical_trial_counts_as_attempted_and_never_loops(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    space = {
        "tol": {"type": "float", "low": 5.0, "high": 50.0},
        "risky_flag": {"type": "categorical", "choices": [False, True]},
    }
    sid = init_study(
        ws,
        tmp_path,
        {
            "goal": "no infinite retry on crashed categorical choice",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [
                {"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}
            ],
            "invariants": {"max_duration_s": 10.0},
            "frozen_search_space": space,
            "budget_trials": 12,
        },
    )["study"]["study_id"]
    _seed_run(ws, "r-base", params={"tol": 20.0, "risky_flag": False}, rows=100)
    record_trial(ws, sid, {"run_id": "r-base", "role": "baseline"})
    # Seed a failed run (exit_code=1) that attempted risky_flag=True.
    run_dir = ws / "runs" / "r-crash"
    run_dir.mkdir(parents=True, exist_ok=True)
    write_json_atomic(
        run_dir / "run.json",
        {
            "protocol": 1,
            "run_id": "r-crash",
            "tool": "demo_tool",
            "status": "error",
            "exit_code": 1,
            "duration_s": 0.5,
            "params": {"tol": 20.0, "risky_flag": True},
            "inputs": {"spectra": [{"path": "/data/train.dat"}]},
            "command": ["demo_tool"],
            "extra_args": [],
        },
    )
    rec = record_trial(ws, sid, {"run_id": "r-crash", "role": "search"})["trial"]
    assert rec["constraints_ok"] is False
    sug = suggest_next_study_candidates(ws, sid, seed=42)
    # Failed trial enters GP penalty/repulsion and is never re-proposed verbatim.
    assert sug["selected_params"] != {"tol": 20.0, "risky_flag": True}


def test_override_locked_params_and_input_fingerprint_slot_hint(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "train.dat").write_text("spectra", encoding="utf-8")
    sid = init_study(
        ws,
        tmp_path,
        {
            "goal": "override lock + fingerprint hint",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [
                {"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}
            ],
            "invariants": {
                "locked_params": {"override:mod.flag": "false"},
                "input_fingerprints": {"invented_sha256": "sha256:deadbeef"},
            },
        },
    )["study"]["study_id"]

    # Typo'd override key must fail closed on locked_params, and invented fingerprint key must report observed slots.
    _seed_run(ws, "r-typo", params={"overrides": ["wrong.flag=false"]}, rows=50)
    rec_typo = record_trial(ws, sid, {"run_id": "r-typo", "role": "baseline"})["trial"]
    assert rec_typo["constraints_ok"] is False
    viols = " | ".join(rec_typo.get("constraint_violations") or rec_typo.get("violations") or [])
    assert "override:mod.flag" in viols
    assert "observed input slots: ['spectra']" in viols

    # Exact override key satisfies locked_params (only fingerprint mismatch remains if invented key used).
    sid_ok = init_study(
        ws,
        tmp_path,
        {
            "goal": "override lock exact",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [
                {"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}
            ],
            "invariants": {"locked_params": {"override:mod.flag": "false"}},
        },
    )["study"]["study_id"]
    _seed_run(ws, "r-ok", params={"overrides": ["mod.flag=false"]}, rows=50)
    rec_ok = record_trial(ws, sid_ok, {"run_id": "r-ok", "role": "baseline"})["trial"]
    assert rec_ok["constraints_ok"] is True
