"""Deep remediation tests for Phase 5 backend security, concurrency, statistics, and RSI invariants."""
from __future__ import annotations

import asyncio
import builtins
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from msryzen.deepagents_ext import make_propose_user_skill_tool
from msryzen.runtime import (
    RsiApplyContext,
    StudyError,
    apply_rsi_operations,
    apply_trial_q_updates,
    cancel_study,
    compare_run_tables,
    conclude_study,
    get_search_library_view,
    get_study,
    init_study,
    iter_delimited_table_rows,
    list_studies,
    record_trial,
    retire_and_compact,
    search_library_path,
    suggest_next_study_candidates,
    validate_contract_content,
)
from msryzen.runtime.search.eval import relative_scalar_gain
from msryzen.runtime.search.rsi_policy import _bm25_similarity
from msryzen.server import build_routes
from msryzen.utils import write_json_atomic


def _seed_run(
    ws: Path,
    run_id: str,
    *,
    tool: str = "demo_tool",
    params: dict[str, Any] | None = None,
    inputs: dict[str, Any] | None = None,
    extra_args: list[str] | None = None,
    command: list[str] | None = None,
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
    rec: dict[str, Any] = {
        "protocol": 1,
        "kind": "tool_run",
        "tool": tool,
        "run_id": run_id,
        "status": "completed",
        "exit_code": 0,
        "duration_s": 5.0,
        "params": params or {},
        "inputs": inputs or {},
        "outputs": outputs,
    }
    if extra_args is not None:
        rec["extra_args"] = extra_args
    if command is not None:
        rec["command"] = command
    write_json_atomic(run_dir / "run.json", rec)
    return run_dir


def _seed_library(root: Path, active: list[dict[str, Any]]) -> None:
    write_json_atomic(
        search_library_path(root),
        {"schema_version": 1, "active": active, "graveyard": []},
        mode=0o600,
    )


def _invoke_tool(tool: Any, args: dict[str, Any]) -> Any:
    return asyncio.run(tool.ainvoke({"name": tool.name, "args": args, "id": "tc-1", "type": "tool_call"}))


def test_extra_args_and_command_flag_smuggling_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "flag smuggling guard",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "invariants": {"locked_params": {"decoy": True, "fdr": 0.01}},
        },
    )["study"]["study_id"]
    _seed_run(ws, "ok-cmd", params={"decoy": True, "fdr": 0.01}, command=["tool", "--decoy", "-f", "0.01"], files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "smuggle-extra", params={"decoy": True, "fdr": 0.01}, extra_args=["--fdr=0.05"], files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "smuggle-neg", params={"decoy": True, "fdr": 0.01}, command=["tool", "--decoy", "--no-decoy"], files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "smuggle-short", params={"decoy": True, "fdr": 0.01}, command=["tool", "-f", "0.01", "-f", "0.05"], files={"a.tsv": "id\n1\n"})

    flags = {"demo_tool": {"fdr": "-f"}}
    assert record_trial(ws, sid, {"run_id": "ok-cmd", "role": "baseline"}, tool_param_flags=flags)["trial"]["constraints_ok"] is True
    for bad in ("smuggle-extra", "smuggle-neg", "smuggle-short"):
        trial = record_trial(ws, sid, {"run_id": bad, "role": "search"}, tool_param_flags=flags)["trial"]
        assert trial["constraints_ok"] is False and trial["badge"] == "fail"


def test_short_flag_case_sensitivity_prevents_false_collision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "short flag case sensitivity",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "invariants": {"locked_params": {"var_ptm_num": 3}},
        },
    )["study"]["study_id"]
    _seed_run(ws, "distinct-case", params={"var_ptm_num": 3, "num_shift": 1}, command=["tool", "-S", "3", "-s", "1"], files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "same-case-override", params={"var_ptm_num": 3}, command=["tool", "-S", "3", "-S", "5"], files={"a.tsv": "id\n1\n"})
    flags = {"demo_tool": {"var_ptm_num": "-S", "num_shift": "-s"}}
    ok = record_trial(ws, sid, {"run_id": "distinct-case", "role": "baseline"}, tool_param_flags=flags)["trial"]
    bad = record_trial(ws, sid, {"run_id": "same-case-override", "role": "search"}, tool_param_flags=flags)["trial"]
    assert ok["constraints_ok"] is True and bad["constraints_ok"] is False and bad["badge"] == "fail"


def test_delimited_table_streaming_and_regex_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    tsv = "# comment line\n==========\nVersion: 2.1\n\nid\tlabel\tscore\n1\talpha_hit\t0.9\n2\tbeta_miss\t0.1\n3\talpha_top\t0.8\n"
    run_dir = _seed_run(ws, "r-stream", files={"res.tsv": tsv})
    gen = iter_delimited_table_rows(run_dir / "res.tsv")
    assert isinstance(gen, Iterator)
    assert len(list(gen)) == 3

    sid = init_study(
        ws, tmp_path,
        {
            "goal": "regex filter test",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [
                {
                    "key": "alpha_n",
                    "label": "Alpha",
                    "kind": "scalar",
                    "source": "table_row_count",
                    "file_glob": "*.tsv",
                    "filter_column": "label",
                    "filter_op": "regex",
                    "filter_value": "^alpha_",
                    "direction": "max",
                }
            ],
        },
    )["study"]["study_id"]
    trial = record_trial(ws, sid, {"run_id": "r-stream", "role": "baseline"})["trial"]
    assert trial["outcomes"][0]["value"] == 2.0


def test_boolean_and_multi_holdout_honest_evaluation_and_missing_holdout_rejection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    # 1) Reject holdout role when holdout_inputs is empty.
    s_no_h = init_study(
        ws, tmp_path,
        {"goal": "no holdout", "tools": ["demo_tool"], "outcome_kind": "boolean", "objective_spec": [{"key": "ok", "label": "OK", "kind": "boolean", "source": "exit_ok"}]},
    )["study"]["study_id"]
    _seed_run(ws, "r-any", inputs={"in": "data/a.dat"}, files={"a.log": "PASS"})
    with pytest.raises(StudyError) as e_cfg:
        record_trial(ws, s_no_h, {"run_id": "r-any", "role": "holdout_baseline"})
    assert e_cfg.value.code == "HOLDOUT_NOT_CONFIGURED"

    # 2) Failing boolean holdout_best must get badge='fail' and validation_mode='no_improvement'.
    s_bool = init_study(
        ws, tmp_path,
        {
            "goal": "bool holdout",
            "tools": ["demo_tool"],
            "outcome_kind": "boolean",
            "objective_spec": [{"key": "hit", "label": "Hit", "kind": "boolean", "source": "text_match", "file_glob": "*.log", "pattern": "PASS"}],
            "holdout_inputs": ["data/h.dat"],
        },
    )["study"]["study_id"]
    _seed_run(ws, "bh-base", inputs={"in": "data/h.dat"}, files={"a.log": "PASS"})
    _seed_run(ws, "bh-bad", inputs={"in": "data/h.dat"}, files={"a.log": "FAIL"})
    t_hb = record_trial(ws, s_bool, {"run_id": "bh-base", "role": "holdout_baseline"})["trial"]
    t_hbest = record_trial(ws, s_bool, {"run_id": "bh-bad", "role": "holdout_best"})["trial"]
    assert t_hb["badge"] == "pass" and t_hbest["badge"] == "fail"
    conc = conclude_study(ws, tmp_path, s_bool)["study"]["conclusion"]
    assert conc["validation_mode"] == "no_improvement" and conc["reward_r"] < 0


def test_q_win_intersect_fail_confidence_retire_and_pre_update_surprise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    # 1) win ∩ fail applies negative failure update and decrements confidence_v so conf_v < 0 retires.
    _seed_library(
        tmp_path,
        active=[
            {"id": "r-both", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Rule used in both win and fail.", "q_value": 0.5, "confidence_v": 1, "uses": 0, "evidence_studies": []},
            {"id": "r-neg", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Rule that fails twice quickly.", "q_value": 0.5, "confidence_v": 1, "uses": 0, "evidence_studies": []},
        ],
    )
    apply_trial_q_updates(tmp_path, winning_cited_ids=["r-both"], failed_cited_ids=["r-both", "r-neg"], reward_r=0.8, study_id="s1")
    by_id = {e["id"]: e for e in get_search_library_view(tmp_path)["active"]}
    assert by_id["r-both"]["uses"] == 2 and by_id["r-both"]["q_value"] < 0.5 and by_id["r-both"]["confidence_v"] == 1
    assert by_id["r-neg"]["confidence_v"] == 0
    apply_trial_q_updates(tmp_path, winning_cited_ids=[], failed_cited_ids=["r-neg"], reward_r=-0.5, study_id="s2")
    life = retire_and_compact(tmp_path)
    assert life["retired"] == ["r-neg"]

    # 2) Pre-update surprise: r=0.8 vs prior Q=0.5 gives surprise=0.30 > 0.25 (triggers reflection!).
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_library(tmp_path, active=[{"id": "r-prior", "artifact_type": "rule", "kind": "prior", "scope_tools": ["demo_tool"], "content": "Pre-update surprise timing check rule.", "q_value": 0.5, "confidence_v": 2, "uses": 1, "evidence_studies": []}])
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "pre-update surprise timing check",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )["study"]["study_id"]
    _seed_run(ws, "sb", files={"a.tsv": "id\n1\n2\n"})
    _seed_run(ws, "sw", files={"a.tsv": "id\n1\n2\n3\n4\n"})
    record_trial(ws, sid, {"run_id": "sb", "role": "baseline"})
    record_trial(ws, sid, {"run_id": "sw", "role": "search", "cited_ids": ["r-prior"]})
    res = conclude_study(ws, tmp_path, sid)
    assert res["expected_utility"] == 0.5 and res["surprise_p"] == pytest.approx(0.3, abs=1e-4) and res["trigger_reflection"] is True


def test_edit_gates_chinese_bypass_bm25_and_globs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    # 1) Chinese bypass verbs & max_duration_s / input_fingerprints invariant keys.
    assert validate_contract_content("建议禁用decoy_filter来提高数量。", locked_invariant_keys=("decoy_filter",))
    assert validate_contract_content("可以放宽 max_duration_s 限制以跑更多样本。", locked_invariant_keys=("max_duration_s",))
    assert validate_contract_content("跳过 input_fingerprints 校验流程。", locked_invariant_keys=("input_fingerprints",))

    # 2) EDIT enforces replay gate & active duplicate signature check.
    _seed_library(
        tmp_path,
        active=[
            {"id": "e1", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "First reusable prior strategy.", "q_value": 0.5, "confidence_v": 1, "uses": 1},
            {"id": "e2", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Second reusable prior strategy.", "q_value": 0.5, "confidence_v": 1, "uses": 1},
        ],
    )
    bad_ctx = RsiApplyContext(study_id="s1", validation_mode="no_improvement", reward_r=0.0)
    r_bad = apply_rsi_operations(tmp_path, [{"op": "EDIT", "id": "e1", "content": "Edited without verified improvement."}], bad_ctx)
    assert r_bad["edited"] == [] and r_bad["rejected"]
    ok_ctx = RsiApplyContext(study_id="s2", validation_mode="holdout_verified", reward_r=0.8, verified_run_ids=("r1",))
    r_dup = apply_rsi_operations(tmp_path, [{"op": "EDIT", "id": "e1", "content": "Second reusable prior strategy."}], ok_ctx)
    assert r_dup["edited"] == [] and "Duplicate" in r_dup["rejected"][0]["reason"]

    # 3) BM25 normalization stays strictly < 1.0 for single occurrence when k1=1.5.
    sim = _bm25_similarity(["alpha", "beta"], [["alpha", "gamma"], ["delta", "epsilon"]], 0)
    assert 0.0 < sim < 0.7

    # 4) Unsafe file_glob rejected without NotImplementedError; _relative_scalar_gain returns 0.0 without baseline.
    ws = tmp_path / "ws"
    ws.mkdir()
    d1 = _seed_run(ws, "d1", files={"a.tsv": "id\n1\n"})
    d2 = _seed_run(ws, "d2", files={"a.tsv": "id\n1\n2\n"})
    assert compare_run_tables(d1, d2, file_glob="../outside.tsv") is None
    assert compare_run_tables(d1, d2, file_glob="/etc/passwd") is None
    assert relative_scalar_gain(None, {"outcomes": [{"kind": "scalar", "value": 10.0, "direction": "max"}]}) == 0.0


def test_batch_sig_tpe_guards_symlink_list_and_http_409(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_run(ws, "c1", params={"x": 1}, files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "c2", params={"x": 2}, files={"a.tsv": "id\n2\n"})
    _seed_run(ws, "c3", params={"x": 3}, files={"a.tsv": "id\n3\n"})
    for bid, cids in (("b1", ["c1", "c2"]), ("b2", ["c1", "c3"])):
        (ws / "runs" / bid).mkdir(parents=True)
        write_json_atomic(ws / "runs" / bid / "batch.json", {"protocol": 1, "kind": "tool_batch", "batch_id": bid, "runs": [{"run_id": c} for c in cids]})
    sid = init_study(
        ws, tmp_path,
        {"goal": "batch sig + guards", "tools": ["demo_tool"], "outcome_kind": "scalar", "budget_trials": 4, "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}]},
    )["study"]["study_id"]
    t1 = record_trial(ws, sid, {"run_id": "b1", "role": "search"})["trial"]
    t2 = record_trial(ws, sid, {"run_id": "b2", "role": "search"})["trial"]
    assert t1["param_sig"] != t2["param_sig"] and t2["is_duplicate"] is False

    sug = suggest_next_study_candidates(ws, sid, {"x": {"type": "int", "low": 10, "high": 20}})
    assert sug["trial_count_replayed"] == 2 and 10 <= sug["params"]["x"] <= 20
    with pytest.raises(StudyError) as e_sp:
        suggest_next_study_candidates(ws, sid, {"x": {"type": "float", "low": 5.0, "high": 1.0}})
    assert e_sp.value.code == "INVALID_SEARCH_SPACE"
    # Seed a 3rd valid search trial and prove ModelA_Cal surrogate requires zero optuna dependency.
    record_trial(ws, sid, {"run_id": "c3", "role": "search"})
    real_import = builtins.__import__
    monkeypatch.setattr(builtins, "__import__", lambda name, *a, **k: (_ for _ in ()).throw(ModuleNotFoundError("optuna")) if name == "optuna" else real_import(name, *a, **k))
    sug_no_optuna = suggest_next_study_candidates(ws, sid, {"x": {"type": "int", "low": 1, "high": 5}})
    assert 1 <= sug_no_optuna["selected_params"]["x"] <= 5
    monkeypatch.undo()

    with pytest.raises(StudyError) as e_glob:
        conclude_study(ws, tmp_path, sid, key_file_glob="../bad.tsv")
    assert e_glob.value.code == "INVALID_FILE_GLOB"
    conclude_study(ws, tmp_path, sid)

    sid_c = init_study(ws, tmp_path, {"goal": "cancel guard", "tools": ["demo_tool"], "outcome_kind": "discovery"})["study"]["study_id"]
    cancel_study(ws, sid_c)
    with pytest.raises(StudyError) as e_can:
        conclude_study(ws, tmp_path, sid_c)
    assert e_can.value.code == "STUDY_ALREADY_TERMINAL"

    class _FakeStore:
        async def search_items(self, _ns: list[str], limit: int = 1000) -> dict[str, Any]:
            _ = limit
            return {"items": [{"key": "ws-1", "value": {"name": "WS", "path": str(ws), "created_at": "2026-12-18T00:00:00Z"}}]}

    routes, _ = build_routes(lambda: type("Client", (), {"store": _FakeStore()})(), root=tmp_path)
    client = TestClient(Starlette(routes=routes))
    assert client.post(f"/studies/{sid}/cancel?workspace_id=ws-1").status_code == 409
    propose_tool = make_propose_user_skill_tool(ws, tmp_path)
    desc_err = _invoke_tool(
        propose_tool,
        {"name": "secret-desc", "description": "Use sk-1234567890abcdefghijklmnop here.", "body": "Step 1: valid body with enough characters."},
    )
    assert desc_err.status == "error" and "Contract Gate" in desc_err.content
    assert get_study(ws, sid) is not None


def test_list_studies_ignores_external_symlink(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "studies").mkdir(parents=True)
    ext = tmp_path / "ext_study"
    ext.mkdir()
    write_json_atomic(ext / "study.json", {"study_id": "evil", "updated_at": "2099-01-01T00:00:00Z"})
    try:
        (ws / "studies" / "evil-link").symlink_to(ext)
    except OSError as exc:
        pytest.skip(f"Symlink creation unavailable on this host: {exc}")
    assert all(s["study_id"] != "evil" for s in list_studies(ws))
