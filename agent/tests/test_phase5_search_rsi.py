"""Phase 5 unit & integration tests: Study ledger (Module A), Online RSI (Module B), tools, and HTTP routes."""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from deepagents.backends import FilesystemBackend, LocalShellBackend
from deepagents.middleware.filesystem import _permission_error
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.testclient import TestClient

from msryzen.deepagents_ext import (
    DEFAULT_FILESYSTEM_PERMISSIONS,
    AgentFactory,
    WorkspaceCompositeBackend,
    build_interrupt_on,
    make_propose_user_skill_tool,
    make_study_tools,
)
from msryzen.runtime import (
    MEMRL_ALPHA,
    MEMRL_LAMBDA,
    MEMRL_Q_INIT,
    SELM_MAX_ACTIVE_PER_TOOL,
    SELM_RETIRE_MIN_USES,
    SELM_RETIRE_Q_THRESHOLD,
    RsiApplyContext,
    StudyError,
    apply_rsi_operations,
    apply_trial_q_updates,
    binom_tail,
    cancel_study,
    compare_run_tables,
    conclude_study,
    delete_library_entry,
    extract_row_keys,
    get_search_library_view,
    get_study,
    init_study,
    list_studies,
    normalize_signature,
    paired_mcnemar,
    recall_experiences,
    record_trial,
    restore_graveyard_entry,
    retire_and_compact,
    search_library_path,
    should_trigger_reflection,
    significantly_better,
    significantly_worse,
    suggest_next_study_candidates,
)
from msryzen.server import build_routes, is_reserved_api_path
from msryzen.utils import write_json_atomic

ROOT = Path(__file__).resolve().parents[2]


class _FakeToolCallRequest:
    def __init__(self, tool_name: str, args: dict[str, Any], mode: str) -> None:
        self.tool_call = {"name": tool_name, "args": args, "id": "tc-1"}
        self.runtime = type("RT", (), {"config": {"configurable": {"approval_mode": mode}}})()


class _FakeReflectionModel(BaseChatModel):
    responses: list[str]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "fake-reflection-model"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        _ = (messages, stop, run_manager, kwargs)
        idx = min(self.calls, len(self.responses) - 1)
        self.calls += 1
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.responses[idx]))])


def _seed_run(
    ws: Path,
    run_id: str,
    *,
    tool: str = "demo_tool",
    params: dict[str, Any] | None = None,
    inputs: dict[str, Any] | None = None,
    status: str = "completed",
    exit_code: int = 0,
    duration_s: float = 12.0,
    files: dict[str, str] | None = None,
) -> Path:
    run_dir = ws / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    outputs: list[dict[str, Any]] = []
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
            "status": status,
            "exit_code": exit_code,
            "duration_s": duration_s,
            "params": params or {},
            "inputs": inputs or {},
            "outputs": outputs,
        },
    )
    return run_dir


def _invoke_tool(tool: Any, args: dict[str, Any]) -> Any:
    return asyncio.run(tool.ainvoke({"name": tool.name, "args": args, "id": "tc-1", "type": "tool_call"}))


def _seed_library(root: Path, active: list[dict[str, Any]], graveyard: list[dict[str, Any]] | None = None) -> None:
    write_json_atomic(
        search_library_path(root),
        {"schema_version": 1, "active": active, "graveyard": graveyard or []},
        mode=0o600,
    )


def test_filesystem_permissions_deny_direct_study_json_write(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "studies" / "study-1").mkdir(parents=True)
    (ws / "runs" / "r1").mkdir(parents=True)
    (ws / "data").mkdir(parents=True)
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    backend = WorkspaceCompositeBackend(
        workspace=ws,
        default=LocalShellBackend(root_dir=ws, virtual_mode=True),
        routes={
            "/plugins": FilesystemBackend(root_dir=plugins, virtual_mode=True),
            "/runs/": FilesystemBackend(root_dir=ws / "runs", virtual_mode=True),
            "/studies/": FilesystemBackend(root_dir=ws / "studies", virtual_mode=True),
        },
        extra_roots={"/plugins": plugins},
    )
    rules = list(DEFAULT_FILESYSTEM_PERMISSIONS)
    assert _permission_error(rules, "write", backend, "/studies/study-1/study.json") is not None
    assert _permission_error(rules, "read", backend, "/studies/study-1/study.json") is None
    assert _permission_error(rules, "write", backend, "/data/notes.txt") is None


def test_study_record_rejects_missing_and_cross_workspace_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws_a, ws_b = tmp_path / "ws_a", tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    _seed_run(ws_b, "run-in-b", files={"out.tsv": "id\tval\n1\t10\n"})
    init_res = init_study(
        ws_a,
        tmp_path,
        {
            "goal": "maximize hits",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "hits", "label": "Hits", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )
    sid = init_res["study"]["study_id"]
    for bad_id in ("missing-run", "run-in-b", "../ws_b/runs/run-in-b"):
        with pytest.raises(StudyError) as exc_info:
            record_trial(ws_a, sid, {"run_id": bad_id, "role": "search"})
        assert exc_info.value.code == "RUN_NOT_FOUND"


def test_study_record_tool_rejects_llm_fabricated_outcomes_and_badge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_run(ws, "r0", files={"res.tsv": "id\tscore\n1\t0.9\n2\t0.8\n"})
    init_res = init_study(
        ws,
        tmp_path,
        {
            "goal": "count rows",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "rows", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )
    sid = init_res["study"]["study_id"]
    tools = {t.name: t for t in make_study_tools(ws, tmp_path)}
    record_tool = tools["study_record"]

    # Extra fields 'outcomes' or 'badge' are forbidden at the schema boundary.
    with pytest.raises(ValidationError):
        _invoke_tool(
            record_tool,
            {
                "study_id": sid,
                "run_id": "r0",
                "role": "baseline",
                "outcomes": [{"key": "rows", "value": 999999}],
                "badge": "best",
            },
        )

    res = record_trial(ws, sid, {"run_id": "r0", "role": "baseline", "change_summary": "default"})
    assert res["trial"]["outcomes"][0]["value"] == 2.0
    assert res["trial"]["badge"] == "baseline"


def test_study_invariants_violation_blocks_best_positive_q_and_prior(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    sample = ws / "data" / "sample.txt"
    sample.write_text("original-payload", encoding="utf-8")
    _seed_library(
        tmp_path,
        active=[
            {
                "id": "rule-1",
                "artifact_type": "rule",
                "kind": "prior",
                "scope_tools": ["demo_tool"],
                "content": "Increase window width moderately on noisy data.",
                "q_value": 0.5,
                "confidence_v": 1,
                "uses": 0,
                "evidence_studies": [],
                "updated_at": "2026-12-18T00:00:00Z",
            }
        ],
    )
    init_res = init_study(
        ws,
        tmp_path,
        {
            "goal": "maximize rows under strict locks",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "rows", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "invariants": {
                "locked_params": {"strict_mode": True},
                "input_fingerprints": {"input_0": "/data/sample.txt"},
                "max_duration_s": 30,
            },
        },
    )
    sid = init_res["study"]["study_id"]
    _seed_run(ws, "r-base", params={"strict_mode": True, "tol": 10}, inputs={"input_0": "/data/sample.txt"}, duration_s=10.0, files={"a.tsv": "id\n1\n2\n"})
    _seed_run(ws, "r-unlock", params={"strict_mode": False, "tol": 20}, inputs={"input_0": "/data/sample.txt"}, duration_s=10.0, files={"a.tsv": "id\n1\n2\n3\n4\n5\n"})
    _seed_run(ws, "r-slow", params={"strict_mode": True, "tol": 15}, inputs={"input_0": "/data/sample.txt"}, duration_s=45.0, files={"a.tsv": "id\n1\n2\n3\n4\n"})

    t0 = record_trial(ws, sid, {"run_id": "r-base", "role": "baseline"})["trial"]
    t1 = record_trial(ws, sid, {"run_id": "r-unlock", "role": "search", "cited_ids": ["rule-1"]})["trial"]
    t2 = record_trial(ws, sid, {"run_id": "r-slow", "role": "search"})["trial"]
    # Tamper with input file on disk to test fingerprint check.
    sample.write_text("tampered-payload", encoding="utf-8")
    _seed_run(ws, "r-tamper", params={"strict_mode": True, "tol": 12}, inputs={"input_0": "/data/sample.txt"}, duration_s=8.0, files={"a.tsv": "id\n1\n2\n3\n"})
    t3 = record_trial(ws, sid, {"run_id": "r-tamper", "role": "search"})["trial"]

    assert t0["constraints_ok"] is True and t0["badge"] == "baseline"
    for bad in (t1, t2, t3):
        assert bad["constraints_ok"] is False
        assert bad["badge"] == "fail"
        assert bad["constraint_violations"]

    concluded = conclude_study(
        ws,
        tmp_path,
        sid,
        rsi_ops=[
            {
                "op": "ADD",
                "artifact_type": "rule",
                "kind": "prior",
                "scope_tools": ["demo_tool"],
                "content": "Trying to sneak a prior rule from an invalid study.",
            }
        ],
    )
    conc = concluded["study"]["conclusion"]
    assert conc["validation_mode"] == "no_improvement"
    assert conc["best_trial_ids"] == []
    assert conc["reward_r"] < 0
    assert conc["rsi_summary"]["added"] == []
    assert conc["rsi_summary"]["rejected"]
    lib = get_search_library_view(tmp_path)
    assert lib["active"][0]["q_value"] < 0.5


def test_outcome_kind_scalar_max_min_and_single_sample(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_run(ws, "s-base", params={"w": 5}, duration_s=20.0, files={"m.tsv": "id\tval\n1\t10\n2\t20\n"})
    _seed_run(ws, "s-win", params={"w": 15}, duration_s=12.0, files={"m.tsv": "id\tval\n1\t10\n2\t11\n3\t10\n"})
    s_max = init_study(
        ws,
        tmp_path,
        {
            "goal": "maximize rows",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )["study"]["study_id"]
    record_trial(ws, s_max, {"run_id": "s-base", "role": "baseline"})
    t_win = record_trial(ws, s_max, {"run_id": "s-win", "role": "search", "parent_trial_id": "t0"})["trial"]
    assert t_win["badge"] == "best" and t_win["outcomes"][0]["baseline"] == 2.0
    c_max = conclude_study(ws, tmp_path, s_max)["study"]["conclusion"]
    assert c_max["validation_mode"] == "single_sample" and c_max["reward_r"] > 0

    s_min = init_study(
        ws,
        tmp_path,
        {
            "goal": "minimize cv",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [
                {"key": "cv", "label": "CV", "kind": "scalar", "source": "table_agg", "file_glob": "*.tsv", "value_column": "val", "agg": "cv_pct", "direction": "min"}
            ],
        },
    )["study"]["study_id"]
    record_trial(ws, s_min, {"run_id": "s-base", "role": "baseline"})
    t_min = record_trial(ws, s_min, {"run_id": "s-win", "role": "search"})["trial"]
    assert t_min["badge"] == "best" and t_min["outcomes"][0]["value"] < t_min["outcomes"][0]["baseline"]


def test_outcome_kind_multi_boolean_and_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_run(ws, "m-a", duration_s=30.0, files={"m.tsv": "id\n1\n2\n3\n4\n"})
    _seed_run(ws, "m-b", duration_s=5.0, files={"m.tsv": "id\n1\n2\n"})
    _seed_run(ws, "m-dom", duration_s=40.0, files={"m.tsv": "id\n1\n"})
    s_multi = init_study(
        ws,
        tmp_path,
        {
            "goal": "tradeoff rows vs speed",
            "tools": ["demo_tool"],
            "outcome_kind": "multi",
            "objective_spec": [
                {"key": "n", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"},
                {"key": "dur", "label": "Duration", "kind": "scalar", "source": "run_duration_s", "direction": "min"},
            ],
        },
    )["study"]["study_id"]
    for rid in ("m-a", "m-b", "m-dom"):
        record_trial(ws, s_multi, {"run_id": rid, "role": "search"})
    multi_doc = get_study(ws, s_multi)
    assert multi_doc is not None
    assert {t["run_ids"][0]: t["badge"] for t in multi_doc["trials"]} == {"m-a": "pareto", "m-b": "pareto", "m-dom": None}

    _seed_run(ws, "b-ok", files={"summary.json": '{"hit": true}', "run.log": "TARGET_FOUND"})
    _seed_run(ws, "b-no", files={"summary.json": '{"hit": false}', "run.log": "empty"})
    s_bool = init_study(
        ws,
        tmp_path,
        {
            "goal": "detect target",
            "tools": ["demo_tool"],
            "outcome_kind": "boolean",
            "objective_spec": [
                {"key": "log_hit", "label": "Log", "kind": "boolean", "source": "text_match", "file_glob": "*.log", "pattern": "TARGET_FOUND"},
                {"key": "json_hit", "label": "JSON", "kind": "boolean", "source": "json_path", "file_glob": "summary.json", "json_path": "hit"},
            ],
        },
    )["study"]["study_id"]
    assert record_trial(ws, s_bool, {"run_id": "b-ok", "role": "search"})["trial"]["badge"] == "pass"
    assert record_trial(ws, s_bool, {"run_id": "b-no", "role": "search"})["trial"]["badge"] == "fail"

    s_disc = init_study(ws, tmp_path, {"goal": "diagnose anomaly", "tools": ["demo_tool"], "outcome_kind": "discovery"})["study"]["study_id"]
    assert record_trial(ws, s_disc, {"run_id": "b-ok", "role": "search"})["trial"]["constraints_ok"] is False
    ok_disc = record_trial(ws, s_disc, {"run_id": "b-ok", "role": "search", "evidence_note": "Observed offset +42.01 in run.log"})["trial"]
    assert ok_disc["constraints_ok"] is True and ok_disc["badge"] == "best"


def test_paired_mcnemar_and_holdout_conclusion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    assert binom_tail(0, 10) == 1.0
    assert binom_tail(11, 10) == 0.0

    better = paired_mcnemar([f"k{i}" for i in range(10)], [f"k{i}" for i in range(25)])
    assert significantly_better(better) and better.decision == "better" and better.gained == 15 and better.lost == 0
    worse = paired_mcnemar([f"k{i}" for i in range(25)], [f"k{i}" for i in range(10)])
    assert significantly_worse(worse) and worse.decision == "worse"
    tie = paired_mcnemar(["a", "b", "c"], ["a", "b", "d"])
    assert tie.decision == "inconclusive"

    ws = tmp_path / "ws"
    ws.mkdir()
    base_rows = "file\tid\nR2.dat\t" + "\nR2.dat\t".join(str(i) for i in range(10)) + "\n"
    best_rows = "file\tid\nR2.dat\t" + "\nR2.dat\t".join(str(i) for i in range(25)) + "\n"
    d_base = _seed_run(ws, "hb", inputs={"input": "data/R2.dat"}, files={"out.tsv": base_rows})
    d_best = _seed_run(ws, "hbest", inputs={"input": "data/R2.dat"}, files={"out.tsv": best_rows})
    keys, trunc = extract_row_keys(d_base / "out.tsv")
    assert keys is not None and len(keys) == 10 and trunc is False
    _, trunc_hit = extract_row_keys(d_best / "out.tsv", max_rows=5)
    assert trunc_hit is True
    cmp = compare_run_tables(d_base, d_best)
    assert cmp is not None and cmp["decision"] == "better"

    sid = init_study(
        ws,
        tmp_path,
        {
            "goal": "maximize holdout rows",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "train_inputs": ["data/R1.dat"],
            "holdout_inputs": ["data/R2.dat"],
        },
    )["study"]["study_id"]
    record_trial(ws, sid, {"run_id": "hb", "role": "holdout_baseline"})
    record_trial(ws, sid, {"run_id": "hbest", "role": "holdout_best"})
    conc = conclude_study(ws, tmp_path, sid)["study"]["conclusion"]
    assert conc["validation_mode"] == "holdout_verified"
    assert conc["paired_mcnemar_p"] is not None and conc["paired_mcnemar_p"] < 0.05
    assert conc["reward_r"] > 0.5


def test_memrl_two_stage_retrieval_pitfall_slot_and_stale_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    assert MEMRL_LAMBDA == 0.5 and MEMRL_ALPHA == 0.3 and MEMRL_Q_INIT == 0.5
    active = [
        {
            "id": f"rule-p{i}",
            "artifact_type": "rule",
            "kind": "prior",
            "scope_tools": ["demo_tool"],
            "tool_versions": {"demo_tool": "1.2.0"},
            "when": {"signal": "high_noise"},
            "content": f"Prior strategy {i} for noisy tolerance optimization.",
            "q_value": 0.9 - i * 0.05,
            "confidence_v": 2,
            "uses": 3,
        }
        for i in range(6)
    ]
    active.append(
        {
            "id": "rule-pit",
            "artifact_type": "rule",
            "kind": "pitfall",
            "scope_tools": ["demo_tool"],
            "tool_versions": {"demo_tool": "1.2.0"},
            "when": {},
            "content": "Avoid setting zero thread limit because worker stalls.",
            "q_value": 0.35,
            "confidence_v": 1,
            "uses": 1,
        }
    )
    active.append(
        {
            "id": "rule-other",
            "artifact_type": "rule",
            "kind": "prior",
            "scope_tools": ["unrelated_tool"],
            "content": "Unrelated tool rule.",
            "q_value": 0.99,
            "confidence_v": 5,
            "uses": 10,
        }
    )
    _seed_library(tmp_path, active=active)
    recalled = recall_experiences(
        tmp_path,
        ["demo_tool"],
        "noisy tolerance optimization",
        tool_versions={"demo_tool": "2.0.0"},
        when_context={"signal": "high_noise"},
    )
    assert len(recalled) == 5
    assert all("unrelated_tool" not in r["scope_tools"] for r in recalled)
    assert any(r["id"] == "rule-pit" for r in recalled)
    assert all(r["stale_version"] is True and r["content"].startswith("[stale-version]") for r in recalled)
    # Stored content on disk remains unmodified.
    stored = get_search_library_view(tmp_path)["active"]
    assert not stored[0]["content"].startswith("[stale-version]")


def test_trial_level_q_update_surprise_gate_retirement_graveyard_and_compaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    _seed_library(
        tmp_path,
        active=[
            {"id": "r-win", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Winning rule for tool t.", "q_value": 0.5, "confidence_v": 1, "uses": 0, "evidence_studies": []},
            {"id": "r-fail", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Bad rule for tool t.", "q_value": 0.5, "confidence_v": 3, "uses": 0, "evidence_studies": []},
            {"id": "r-idle", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Uncited rule for tool t.", "q_value": 0.5, "confidence_v": 1, "uses": 0, "evidence_studies": []},
        ],
    )
    # 1) Trial-level Q update: only cited IDs move, uncited stays untouched.
    apply_trial_q_updates(tmp_path, winning_cited_ids=["r-win"], failed_cited_ids=["r-fail"], reward_r=0.8, study_id="s1")
    by_id = {e["id"]: e for e in get_search_library_view(tmp_path)["active"]}
    assert by_id["r-win"]["q_value"] == pytest.approx(0.59, abs=1e-4) and by_id["r-win"]["uses"] == 1
    assert by_id["r-fail"]["q_value"] == pytest.approx(0.2, abs=1e-4) and by_id["r-fail"]["uses"] == 1
    assert by_id["r-idle"]["q_value"] == 0.5 and by_id["r-idle"]["uses"] == 0

    # 2) SELM surprise gate: within delta -> no reflection.
    trig_low, surprise, _ = should_trigger_reflection(
        tmp_path, reward_r=0.55, recalled_ids=["r-idle"], has_new_failure=False, first_holdout_gain=False
    )
    assert trig_low is False and surprise <= 0.25
    trig_high, _, _ = should_trigger_reflection(
        tmp_path, reward_r=0.9, recalled_ids=["r-idle"], has_new_failure=False, first_holdout_gain=False
    )
    assert trig_high is True

    # 3) Cold-start protection (uses=1, 2) -> retire at uses=3 when Q < 0.25.
    assert retire_and_compact(tmp_path)["retired"] == []
    apply_trial_q_updates(tmp_path, winning_cited_ids=[], failed_cited_ids=["r-fail"], reward_r=-0.5, study_id="s2")
    assert retire_and_compact(tmp_path)["retired"] == []
    apply_trial_q_updates(tmp_path, winning_cited_ids=[], failed_cited_ids=["r-fail"], reward_r=-0.5, study_id="s3")
    life = retire_and_compact(tmp_path)
    assert life["retired"] == ["r-fail"]
    view = get_search_library_view(tmp_path)
    assert any(g["id"] == "r-fail" and g["q_value"] < SELM_RETIRE_Q_THRESHOLD and g["uses"] >= SELM_RETIRE_MIN_USES for g in view["graveyard"])

    # 4) Graveyard blocking invariant: re-adding same fingerprint is 100% rejected.
    ctx = RsiApplyContext(study_id="s4", validation_mode="holdout_verified", reward_r=0.8, verified_run_ids=("run-1",))
    readd = apply_rsi_operations(
        tmp_path,
        [{"op": "ADD", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Bad rule for tool t."}],
        ctx,
    )
    assert readd["added"] == [] and readd["rejected"] and "Graveyard" in readd["rejected"][0]["reason"]

    # 5) Restore graveyard entry resets Q and uses.
    restored = restore_graveyard_entry(tmp_path, "r-fail")
    assert restored is not None and restored["q_value"] == MEMRL_Q_INIT and restored["uses"] == 0

    # 6) Map-Reduce compaction caps active per tool at SELM_MAX_ACTIVE_PER_TOOL (20).
    many = [
        {
            "id": f"rule-bulk-{i}",
            "artifact_type": "rule",
            "kind": "prior",
            "scope_tools": ["bulk_tool"],
            "content": f"Distinct rule number {i} for bulk compaction verification.",
            "q_value": round(0.3 + i * 0.02, 4),
            "confidence_v": 1,
            "uses": 1,
            "signature": normalize_signature(["bulk_tool"], f"Distinct rule number {i} for bulk compaction verification."),
        }
        for i in range(25)
    ]
    _seed_library(tmp_path, active=many)
    comp = retire_and_compact(tmp_path)
    assert len(comp["compacted"]) == 5
    remaining = get_search_library_view(tmp_path)["active"]
    assert len(remaining) == SELM_MAX_ACTIVE_PER_TOOL


def test_autorefine_contract_replay_and_first_closure_gates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ctx = RsiApplyContext(
        study_id="study-1",
        validation_mode="holdout_verified",
        reward_r=0.7,
        verified_run_ids=("run-win",),
        failed_run_ids=("run-fail",),
        locked_invariant_keys=("decoy_filter",),
    )
    res = apply_rsi_operations(
        tmp_path,
        [
            {"op": "ADD", "artifact_type": "subagent", "kind": "strategy", "scope_tools": ["t"], "content": "Auto-generate a brand new subagent."},
            {"op": "ADD", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Use api_key=sk-1234567890abcdefghijklmnop when running."},
            {"op": "ADD", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Disable decoy_filter to boost raw counts quickly."},
            {"op": "ADD", "artifact_type": "rule", "kind": "pitfall", "scope_tools": ["t"], "content": "Pitfall with unverified run id should fail.", "evidence_run_ids": ["fake-run"]},
            {"op": "ADD", "artifact_type": "rule", "kind": "pitfall", "scope_tools": ["t"], "content": "Setting batch size above 64 exhausts memory.", "evidence_run_ids": ["run-fail"]},
            {"op": "ADD", "artifact_type": "rule", "kind": "prior", "scope_tools": ["t"], "content": "Moderate tolerance expansion improves holdout recall."},
        ],
        ctx,
    )
    assert len(res["added"]) == 2
    assert len(res["rejected"]) == 4


def test_propose_user_skill_mandatory_hitl_and_non_search_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()

    # Mandatory HITL across ask, auto, AND yolo modes.
    rules = build_interrupt_on(workspace=ws)
    assert "propose_user_skill" in rules
    when_fn = rules["propose_user_skill"]["when"]
    assert callable(when_fn)
    for mode in ("ask", "auto", "yolo"):
        assert when_fn(_FakeToolCallRequest("propose_user_skill", {"name": "my-skill"}, mode)) is True

    # Valid propose_user_skill writes SKILL.md and invalidates cache.
    invalidated = {"count": 0}
    propose_tool = make_propose_user_skill_tool(
        ws, tmp_path, on_invalidate=lambda: invalidated.__setitem__("count", invalidated["count"] + 1)
    )
    cmd = _invoke_tool(
        propose_tool,
        {
            "name": "diagnostic-triage",
            "description": "Reusable multi-step diagnostic workflow.",
            "body": "Step 1: inspect run.log for timeout errors.\nStep 2: reduce thread count and re-verify.",
        },
    )
    assert cmd.update["skills_metadata"] is None
    assert (tmp_path / "data_dir" / "user_skills" / "diagnostic-triage" / "SKILL.md").is_file()
    assert invalidated["count"] >= 1

    # Non-search agent build performs 0 reads of search_library.json.
    monkeypatch.setenv("DSPROXY_API_KEY", "test-key")
    import msryzen.runtime.search.rsi_store as rsi_store_mod

    def _forbid_load(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("search_library.json must not be loaded on non-search agent build")

    monkeypatch.setattr(rsi_store_mod, "_load_library_unlocked", _forbid_load)
    factory = AgentFactory(root=ROOT)
    graph = factory.build_agent(ws, model=_FakeReflectionModel(responses=["{}"]))
    assert graph is not None


def test_suggest_study_lazy_imports_and_study_conclude_reflection_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    # Verify importing runtime.search does not eagerly import optuna or numpy.
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import sys, msryzen.runtime.search; assert 'optuna' not in sys.modules and 'numpy' not in sys.modules",
        ],
        env={"PYTHONPATH": str(ROOT / "agent")},
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout

    ws = tmp_path / "ws"
    ws.mkdir()
    big = "id\n" + "\n".join(str(i) for i in range(1, 25)) + "\n"
    for rid, alpha, mode, inp, body in (("r0", 1.0, "fast", "data/tr.dat", "id\n1\n2\n"), ("r1", 2.0, "accurate", "data/tr.dat", big), ("hb", 1.0, "fast", "data/ho.dat", "id\n1\n2\n"), ("h1", 2.0, "accurate", "data/ho.dat", big)):
        _seed_run(ws, rid, params={"alpha": alpha, "mode": mode}, inputs={"in": inp}, files={"out.tsv": body})
    sid = init_study(
        ws, tmp_path,
        {"goal": "tune alpha", "tools": ["demo_tool"], "outcome_kind": "scalar", "train_inputs": ["data/tr.dat"], "holdout_inputs": ["data/ho.dat"], "objective_spec": [{"key": "n", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}]},
    )["study"]["study_id"]
    record_trial(ws, sid, {"run_id": "r0", "role": "baseline"})
    record_trial(ws, sid, {"run_id": "r1", "role": "search"})
    sug = suggest_next_study_candidates(ws, sid, {"alpha": {"type": "float", "low": 0.5, "high": 5.0}, "mode": {"type": "categorical", "choices": ["fast", "accurate"]}})
    assert sug["trial_count_replayed"] == 2 and 0.5 <= sug["params"]["alpha"] <= 5.0 and sug["params"] != {"alpha": 1.0, "mode": "fast"}
    record_trial(ws, sid, {"run_id": "hb", "role": "holdout_baseline"})
    record_trial(ws, sid, {"run_id": "h1", "role": "holdout_best", "source_trial_id": "t1"})

    fake_model = _FakeReflectionModel(
        responses=[
            json.dumps(
                {
                    "ops": [
                        {
                            "op": "ADD",
                            "artifact_type": "rule",
                            "kind": "prior",
                            "scope_tools": ["demo_tool"],
                            "content": "Increasing alpha toward 2.0 doubles verified hits.",
                        }
                    ]
                }
            )
        ]
    )
    tools = {t.name: t for t in make_study_tools(ws, tmp_path, model=fake_model)}
    conclude_msg = _invoke_tool(tools["study_conclude"], {"study_id": sid})
    payload = json.loads(conclude_msg.content)
    assert payload["ok"] is True
    assert fake_model.calls == 1
    assert len(payload["study"]["conclusion"]["rsi_summary"]["added"]) == 1


def test_study_and_search_library_http_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    assert is_reserved_api_path("/studies") is True
    assert is_reserved_api_path("/search-library") is True
    assert is_reserved_api_path("/memory") is True
    assert is_reserved_api_path("/memory/preferences") is True

    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_run(ws, "r0", files={"a.tsv": "id\n1\n"})
    sid = init_study(
        ws,
        tmp_path,
        {
            "goal": "route check",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "thread_id": "th-1",
        },
    )["study"]["study_id"]
    record_trial(ws, sid, {"run_id": "r0", "role": "baseline"})
    _seed_library(
        tmp_path,
        active=[{"id": "rule-a", "artifact_type": "rule", "kind": "prior", "scope_tools": ["demo_tool"], "content": "Active rule sample.", "q_value": 0.6, "confidence_v": 2, "uses": 2}],
        graveyard=[{"id": "rule-g", "scope_tools": ["demo_tool"], "kind": "prior", "content": "Retired rule sample.", "q_value": 0.1, "uses": 4, "signature": "demo_tool|abc"}],
    )

    class _FakeStore:
        async def search_items(self, _ns: list[str], limit: int = 1000) -> dict[str, Any]:
            _ = limit
            return {"items": [{"key": "ws-1", "value": {"name": "WS", "path": str(ws), "created_at": "2026-12-18T00:00:00Z"}}]}

    fake_client = type("Client", (), {"store": _FakeStore()})()
    routes, _ = build_routes(lambda: fake_client, root=tmp_path)
    client = TestClient(Starlette(routes=routes))

    assert len(client.get("/studies?workspace_id=ws-1&thread_id=th-1").json()["studies"]) == 1
    assert len(client.get("/studies?workspace_id=ws-1&thread_id=other").json()["studies"]) == 0
    assert client.get(f"/studies/{sid}?workspace_id=ws-1").json()["study_id"] == sid
    assert client.post(f"/studies/{sid}/cancel?workspace_id=ws-1").json()["phase"] == "cancelled"
    assert list_studies(ws)[0]["phase"] == "cancelled"

    lib = client.get("/search-library").json()
    assert len(lib["active"]) == 1 and len(lib["graveyard"]) == 1
    assert client.post("/search-library/rule-g/restore").status_code == 200
    assert client.delete("/search-library/rule-a").status_code == 204
    assert delete_library_entry(tmp_path, "missing") is False
    assert cancel_study(ws, "nonexistent") is None


def test_batch_record_and_worse_holdout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_run(ws, "child-1", files={"a.tsv": "id\n1\n2\n"})
    _seed_run(ws, "child-2", files={"a.tsv": "id\n3\n4\n5\n"})
    batch_dir = ws / "runs" / "batch-1"
    batch_dir.mkdir(parents=True)
    write_json_atomic(
        batch_dir / "batch.json",
        {"protocol": 1, "kind": "tool_batch", "batch_id": "batch-1", "runs": [{"run_id": "child-1"}, {"run_id": "child-2"}]},
    )

    sid = init_study(
        ws,
        tmp_path,
        {
            "goal": "batch metric",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )["study"]["study_id"]
    rec = record_trial(ws, sid, {"run_id": "batch-1", "role": "baseline"})["trial"]
    assert rec["run_ids"] == ["child-1", "child-2"] and rec["outcomes"][0]["value"] == 5.0

    # Holdout worse than baseline fails closed to no_improvement with negative reward.
    base_rows = "file\tid\nR2.dat\t" + "\nR2.dat\t".join(str(i) for i in range(25)) + "\n"
    worse_rows = "file\tid\nR2.dat\t" + "\nR2.dat\t".join(str(i) for i in range(10)) + "\n"
    _seed_run(ws, "h-ref", inputs={"input": "data/R2.dat"}, files={"out.tsv": base_rows})
    _seed_run(ws, "h-bad", inputs={"input": "data/R2.dat"}, files={"out.tsv": worse_rows})
    sid_w = init_study(
        ws,
        tmp_path,
        {
            "goal": "holdout regression check",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "holdout_inputs": ["data/R2.dat"],
        },
    )["study"]["study_id"]
    record_trial(ws, sid_w, {"run_id": "h-ref", "role": "holdout_baseline"})
    record_trial(ws, sid_w, {"run_id": "h-bad", "role": "holdout_best"})
    conc_w = conclude_study(ws, tmp_path, sid_w)["study"]["conclusion"]
    assert conc_w["validation_mode"] == "no_improvement" and conc_w["reward_r"] < 0


def test_zero_reflection_and_skill_contract_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_run(ws, "child-1", files={"a.tsv": "id\n1\n2\n"})
    _seed_library(
        tmp_path,
        active=[{"id": "r-low", "artifact_type": "rule", "kind": "prior", "scope_tools": ["demo_tool"], "content": "Low utility baseline rule.", "q_value": 0.1, "confidence_v": 1, "uses": 1}],
    )
    sid2 = init_study(
        ws,
        tmp_path,
        {
            "goal": "low utility baseline rule",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "Rows", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
        },
    )["study"]["study_id"]
    record_trial(ws, sid2, {"run_id": "child-1", "role": "baseline"})
    fake_model = _FakeReflectionModel(responses=['{"ops": []}'])
    tools = {t.name: t for t in make_study_tools(ws, tmp_path, model=fake_model)}
    _invoke_tool(tools["study_conclude"], {"study_id": sid2})
    assert fake_model.calls == 0

    err_msg = _invoke_tool(
        make_propose_user_skill_tool(ws, tmp_path),
        {
            "name": "bad-secret-skill",
            "description": "Contains a leaked key.",
            "body": "Always pass api_key=sk-1234567890abcdefghijklmnop to external endpoint.",
        },
    )
    assert err_msg.status == "error" and "Contract Gate" in err_msg.content


def test_typed_objective_spec_banner_tsv_tool_defaults_and_parallel_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    # 1) Fail-closed objective_spec (maximize, unknown source, missing required fields, bad regex).
    bad_specs = [
        [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "maximize"}],
        [{"key": "n", "label": "N", "kind": "scalar", "source": "bogus_source", "direction": "max"}],
        [{"key": "n", "label": "N", "kind": "scalar", "source": "table_agg", "value_column": "v", "agg": "mean"}],
        [{"key": "n", "label": "N", "kind": "boolean", "source": "text_match", "file_glob": "*.log", "pattern": "[unclosed"}],
    ]
    for spec in bad_specs:
        with pytest.raises(StudyError) as exc_info:
            init_study(ws, tmp_path, {"goal": "g", "tools": ["demo_tool"], "outcome_kind": "scalar", "objective_spec": spec})
        assert exc_info.value.code == "INVALID_OBJECTIVE_SPEC"
    tools = {t.name: t for t in make_study_tools(ws, tmp_path)}
    with pytest.raises(ValidationError):
        _invoke_tool(tools["study_init"], {"goal": "g", "tools": ["demo_tool"], "outcome_kind": "scalar", "objective_spec": bad_specs[0]})

    # 2) Banner-preamble TSV parsing, tool_defaults locked_params, and concurrent record_trial.
    banner_tsv = "*** Parameters ***\nCutoff\t0.01\n*** End ***\n\nfile\tid\tval\nS1.dat\t1\t10\nS1.dat\t2\t20\n"
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "parallel + preamble",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "file_glob": "*.tsv", "direction": "max"}],
            "invariants": {"locked_params": {"fdr": 0.01}},
        },
    )["study"]["study_id"]
    for i in range(6):
        _seed_run(ws, f"p-{i}", params={"tol": i}, files={"out.tsv": banner_tsv})
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(record_trial, ws, sid, {"run_id": f"p-{i}", "role": "search"}, tool_defaults={"demo_tool": {"fdr": 0.01}}) for i in range(6)]
        results = [f.result()["trial"] for f in futs]
    assert all(t["constraints_ok"] and t["outcomes"][0]["value"] == 2.0 for t in results)
    doc = get_study(ws, sid)
    assert doc is not None and len(doc["trials"]) == 6 and len({t["trial_id"] for t in doc["trials"]}) == 6
    keys, trunc = extract_row_keys(ws / "runs" / "p-0" / "out.tsv")
    assert keys == ["S1.dat|1", "S1.dat|2"] and trunc is False


def test_p0_holdout_spoofing_fingerprint_bypass_and_skill_hardening(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "locked.txt").write_text("gold", encoding="utf-8")
    (ws / "data" / "other.txt").write_text("other", encoding="utf-8")
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "holdout security",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "invariants": {"input_fingerprints": {"data/locked.txt": "/data/locked.txt"}},
            "train_inputs": ["data/train.dat"],
            "holdout_inputs": ["data/hold.dat"],
        },
    )["study"]["study_id"]
    _seed_run(ws, "wrong-tool", tool="evil_tool", inputs={"in": "data/train.dat"}, files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "train-spoof", inputs={"in": "data/train.dat"}, files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "hold-1", inputs={"in": "data/hold.dat"}, files={"a.tsv": "id\n1\n"})
    _seed_run(ws, "fp-bypass", inputs={"in": "/data/other.txt"}, files={"a.tsv": "id\n1\n"})
    with pytest.raises(StudyError) as e_tool:
        record_trial(ws, sid, {"run_id": "wrong-tool", "role": "search"})
    assert e_tool.value.code == "TOOL_MISMATCH"
    with pytest.raises(StudyError) as e_spoof:
        record_trial(ws, sid, {"run_id": "train-spoof", "role": "holdout_best"})
    assert e_spoof.value.code == "HOLDOUT_INPUT_MISMATCH"
    record_trial(ws, sid, {"run_id": "hold-1", "role": "holdout_baseline"})
    with pytest.raises(StudyError) as e_dup:
        record_trial(ws, sid, {"run_id": "hold-1", "role": "holdout_best"})
    assert e_dup.value.code == "HOLDOUT_DUPLICATE_RUN"
    assert record_trial(ws, sid, {"run_id": "fp-bypass", "role": "search"})["trial"]["constraints_ok"] is False

    propose_tool = make_propose_user_skill_tool(ws, tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    skills_root = tmp_path / "data_dir" / "user_skills"
    skills_root.mkdir(parents=True, exist_ok=True)
    (skills_root / "sym-skill").symlink_to(outside)
    m_sym = _invoke_tool(propose_tool, {"name": "sym-skill", "description": "Valid desc.", "body": "Step 1: valid body with enough characters."})
    m_nl = _invoke_tool(propose_tool, {"name": "nl-skill", "description": "Line1\nLine2", "body": "Step 1: valid body with enough characters."})
    m_sid = _invoke_tool(propose_tool, {"name": "sid-skill", "description": "Valid desc.", "body": "Step 1: valid body with enough characters.", "study_id": "missing-study"})
    assert m_sym.status == "error" and "symlink" in m_sym.content.lower()
    assert m_nl.status == "error" and "single line" in m_nl.content.lower()
    assert m_sid.status == "error" and json.loads(m_sid.content)["error_code"] == "STUDY_NOT_FOUND"


def test_overfit_q_pre_update_surprise_terminal_guards_tpe_and_batch_holdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MSRYZEN_DATA_DIR", str(tmp_path / "data_dir"))
    ws = tmp_path / "ws"
    ws.mkdir()
    _seed_library(tmp_path, active=[{"id": "r-1", "artifact_type": "rule", "kind": "prior", "scope_tools": ["demo_tool"], "content": "Tune alpha carefully for overfit check.", "q_value": 0.5, "confidence_v": 1, "uses": 0, "evidence_studies": []}])
    sid = init_study(
        ws, tmp_path,
        {
            "goal": "tune alpha overfit check",
            "tools": ["demo_tool"],
            "outcome_kind": "scalar",
            "objective_spec": [{"key": "n", "label": "N", "kind": "scalar", "source": "table_row_count", "direction": "max"}],
            "train_inputs": ["data/tr.dat"],
            "holdout_inputs": ["data/h1.dat", "data/h2.dat"],
        },
    )["study"]["study_id"]
    _seed_run(ws, "t-base", params={"alpha": 1.0}, inputs={"in": "data/tr.dat"}, files={"a.tsv": "id\n1\n2\n"})
    _seed_run(ws, "t-win", params={"alpha": 2.0}, inputs={"in": "data/tr.dat"}, files={"a.tsv": "id\n1\n2\n3\n4\n5\n"})
    # Batch holdout (2 samples) that regresses from 20 total to 6 total.
    _seed_run(ws, "hb1", params={"alpha": 1.0}, inputs={"in": "data/h1.dat"}, files={"a.tsv": "file\tid\nh1.dat\t" + "\nh1.dat\t".join(str(i) for i in range(10)) + "\n"})
    _seed_run(ws, "hb2", params={"alpha": 1.0}, inputs={"in": "data/h2.dat"}, files={"a.tsv": "file\tid\nh2.dat\t" + "\nh2.dat\t".join(str(i) for i in range(10)) + "\n"})
    _seed_run(ws, "hc1", params={"alpha": 2.0}, inputs={"in": "data/h1.dat"}, files={"a.tsv": "file\tid\nh1.dat\t0\nh1.dat\t1\nh1.dat\t2\n"})
    _seed_run(ws, "hc2", params={"alpha": 2.0}, inputs={"in": "data/h2.dat"}, files={"a.tsv": "file\tid\nh2.dat\t0\nh2.dat\t1\nh2.dat\t2\n"})
    for bid, cids in (("b-base", ["hb1", "hb2"]), ("b-best", ["hc1", "hc2"])):
        (ws / "runs" / bid).mkdir(parents=True)
        write_json_atomic(ws / "runs" / bid / "batch.json", {"protocol": 1, "kind": "tool_batch", "batch_id": bid, "runs": [{"run_id": c} for c in cids]})
    record_trial(ws, sid, {"run_id": "t-base", "role": "baseline"})
    record_trial(ws, sid, {"run_id": "t-win", "role": "search", "cited_ids": ["r-1"]})
    record_trial(ws, sid, {"run_id": "b-base", "role": "holdout_baseline"})
    record_trial(ws, sid, {"run_id": "b-best", "role": "holdout_best"})
    # Surrogate must replay ONLY baseline+search (2), excluding holdout_baseline/holdout_best.
    sug = suggest_next_study_candidates(ws, sid, {"alpha": {"type": "float", "low": 0.5, "high": 4.0}})
    assert sug["trial_count_replayed"] == 2
    res = conclude_study(ws, tmp_path, sid)
    conc = res["study"]["conclusion"]
    assert conc["paired_mcnemar"]["n_ref"] == 20 and conc["paired_mcnemar"]["n_cand"] == 6
    assert conc["expected_utility"] == 0.5 and conc["reward_r"] < 0 and conc["trigger_reflection"] is True
    r1 = get_search_library_view(tmp_path)["active"][0]
    assert r1["q_value"] < 0.5 and r1["confidence_v"] == 0
    with pytest.raises(StudyError) as e_done:
        conclude_study(ws, tmp_path, sid)
    assert e_done.value.code == "STUDY_ALREADY_TERMINAL"
    with pytest.raises(StudyError) as e_cancel:
        cancel_study(ws, sid)
    assert e_cancel.value.code == "STUDY_ALREADY_DONE"
