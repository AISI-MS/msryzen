"""Protocol behavior of run_tool, exercised with the fake plugin across POSIX and Windows."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

import msryzen.runtime._exec as exec_mod
from msryzen.deepagents_ext import make_run_tool
from msryzen.protocol import (
    CliSpec,
    FileType,
    InputSpec,
    ParamSpec,
    PlatformSpec,
    ProtocolError,
    ResourceSpec,
    build_staging_plan,
    load_registry,
    render,
    resolve_program,
    validate_params,
)
from msryzen.runtime import (
    RunExecutionConfig,
    RuntimeEnvironment,
    new_run_dir,
    prepare_item,
    resolve_concurrency,
)
from msryzen.utils import merge_env

FAKE = Path(__file__).parent / "fake_plugins"


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    (tmp_path / "b.txt").write_text("y", encoding="utf-8")
    (tmp_path / "side.dat").write_text("s", encoding="utf-8")
    (tmp_path / "bad.csv").write_text("z", encoding="utf-8")
    return tmp_path


def make(ws: Path, locations: dict[str, str] | None = None):
    registry = load_registry(FAKE)
    loc = {"fake-suite": str(FAKE / "fake-suite")} if locations is None else locations
    runtime_env = RuntimeEnvironment(
        registry=registry,
        workspace_root=ws,
        locations=loc,
        tools_root=ws / ".tools",
    )
    tool = make_run_tool(runtime_env)

    def call(**args: Any) -> tuple[str, dict[str, Any]]:
        msg = asyncio.run(
            tool.ainvoke(
                {"type": "tool_call", "name": "run_tool", "id": "c1", "args": args},
                config={"configurable": {"thread_id": "t1"}},
            )
        )
        return msg.status, json.loads(msg.content)

    return call


def test_success_stages_inputs_records_run_and_lineage(ws: Path) -> None:
    call = make(ws)
    status, rec = call(
        tool="fake",
        inputs={"main": "a.txt", "side": "/side.dat", "many": ["a.txt", "b.txt"]},
        params={"level": 2, "ratio": 0.5, "verbose": True, "tags": ["x", "y"]},
        label="first",
    )
    assert status == "success" and rec["status"] == "completed" and rec["thread_id"] == "t1"
    run_dir = ws / rec["run_dir"].lstrip("/")
    if os.name != "nt":
        assert (run_dir / "a.txt").is_symlink() and (run_dir / "a.dat").is_symlink()
        assert not os.readlink(run_dir / "a.txt").startswith("/")
    else:
        assert (run_dir / "a.txt").exists() and (run_dir / "a.dat").exists()
    assert rec["run_dir"].startswith("/runs/") and rec["inputs"]["main"][0]["path"] == "/a.txt"
    argv = json.loads((run_dir / "argv.json").read_text(encoding="utf-8"))
    assert argv["argv"][:8] == ["-l", "2", "--ratio=0.5", "-v", "--tag", "x", "--tag", "y"]
    assert "-t" in argv["argv"]
    assert argv["FAKE_HOME"] == str(FAKE / "fake-suite")
    assert str(FAKE / "fake-suite" / "lib") in (argv["LD"] or "")
    assert (run_dir / "captured.txt").read_text(encoding="utf-8").strip() == "stdout line"
    assert json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["status"] == "completed"
    out = next(o["path"] for o in rec["outputs"] if o["type"] == "dat")
    _, rec2 = call(tool="fake", inputs={"main": "a.txt", "side": out})
    assert rec2["inputs"]["side"][0]["parent_run"] == rec["run_id"]


@pytest.mark.parametrize(
    ("args", "code"),
    [
        ({"tool": "nope", "inputs": {}}, "TOOL_NOT_FOUND"),
        ({"tool": "fake", "inputs": {}}, "INVALID_INPUT"),
        ({"tool": "fake", "inputs": {"main": "bad.csv"}}, "INVALID_INPUT"),
        ({"tool": "fake", "inputs": {"main": "/etc/hostname"}}, "INVALID_INPUT"),
        ({"tool": "fake", "inputs": {"main": "../outside.txt"}}, "INVALID_INPUT"),
        ({"tool": "fake", "inputs": {"main": ["a.txt", "b.txt"]}}, "INVALID_INPUT"),
        ({"tool": "fake", "inputs": {"main": "a.txt", "other": "b.txt"}}, "INVALID_INPUT"),
        ({"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"level": 9}}, "INVALID_PARAM"),
        ({"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"level": "2"}}, "INVALID_PARAM"),
        ({"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"mode": "c"}}, "INVALID_PARAM"),
        ({"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"unknown": 1}}, "INVALID_PARAM"),
        ({"tool": "fake", "inputs": {"main": "a.txt"}, "extra_args": ["--x"]}, "INVALID_PARAM"),
        ({"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"fail": True}}, "EXECUTION_FAILED"),
        ({"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"no_output": True}}, "MISSING_REQUIRED_OUTPUT"),
        ({"tool": "fake", "inputs": {"main": "a.txt"}, "params": {"sleep": 5}}, "TIMEOUT"),
        ({"tool": "fakescript", "inputs": {"main": "a.txt"}, "params": {"broken": True}}, "COMMAND_BUILD_FAILED"),
    ],
)
def test_error_codes(ws: Path, args: dict[str, Any], code: str) -> None:
    status, rec = make(ws)(**args)
    assert status == "error" and rec["error_code"] == code and rec["next_step"]


def test_not_installed(ws: Path) -> None:
    status, rec = make(ws, locations={})(tool="fake", inputs={"main": "a.txt"})
    assert status == "error" and rec["error_code"] == "TOOL_NOT_INSTALLED"


def test_failed_run_still_writes_run_json(ws: Path) -> None:
    _, rec = make(ws)(tool="fake", inputs={"main": "a.txt"}, params={"fail": True})
    saved = json.loads((ws / rec["run_dir"].lstrip("/") / "run.json").read_text(encoding="utf-8"))
    assert saved["status"] == "error" and saved["error_code"] == "EXECUTION_FAILED" and "boom" in saved["log_tail"]


def test_command_script_writes_files_and_argv(ws: Path) -> None:
    status, rec = make(ws)(tool="fakescript", inputs={"main": "a.txt"})
    assert status == "success", rec
    run_dir = ws / rec["run_dir"].lstrip("/")
    assert json.loads((run_dir / "config.txt").read_text(encoding="utf-8"))["main"] == [str((ws / "a.txt").resolve())]
    assert rec["command"][-2:] == ["--config", "config.txt"]


def test_memory_aware_batch_concurrency_caps_auto_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = load_registry(FAKE)
    base_tool = registry.tools["fake"]
    mem_tool = base_tool.model_copy(
        update={"spec": base_tool.spec.model_copy(update={"resources": ResourceSpec(timeout_s=2, memory_gb=4.0)})}
    )
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    # 10 GiB available * 0.85 = 8.5 GiB -> int(8.5 / 4.0) == 2 slots.
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=10 * 1024**3))
    conc, _ = resolve_concurrency(mem_tool, 8, max_concurrency=None)
    assert conc == 2
    conc_explicit, _ = resolve_concurrency(mem_tool, 8, max_concurrency=5)
    assert conc_explicit == 5


def test_multiple_path_param_validation_and_virtual_display(ws: Path) -> None:
    registry = load_registry(FAKE)
    base_tool = registry.tools["fake"]
    multi_path_tool = base_tool.model_copy(
        update={
            "spec": base_tool.spec.model_copy(
                update={
                    "params": {
                        **base_tool.spec.params,
                        "refs": ParamSpec(type="path", multiple=True, cli=CliSpec(flag="--ref", style="repeat")),
                    }
                }
            )
        }
    )
    values = validate_params(multi_path_tool, {"refs": ["a.txt", "/b.txt"]}, ws)
    assert values["refs"] == [str((ws / "a.txt").resolve()), str((ws / "b.txt").resolve())]

    patched_registry = registry.model_copy(update={"tools": {**registry.tools, "fake": multi_path_tool}})
    runtime_env = RuntimeEnvironment(
        registry=patched_registry,
        workspace_root=ws.resolve(),
        locations={"fake-suite": str(FAKE / "fake-suite")},
        tools_root=ws / ".tools",
    )
    item = prepare_item(
        RunExecutionConfig(
            runtime=runtime_env,
            tool_id="fake",
            inputs={"main": "a.txt"},
            params={"refs": ["a.txt", "b.txt"]},
            mode="foreground",
        )
    )
    assert item.record["params"]["refs"] == ["/a.txt", "/b.txt"]
    assert item.record["owner_pid"] == os.getpid()


def test_staging_plan_multiple_rename_collision_raises_protocol_error(tmp_path: Path) -> None:
    registry = load_registry(FAKE)
    base_tool = registry.tools["fake"]
    colliding_tool = base_tool.model_copy(
        update={
            "spec": base_tool.spec.model_copy(
                update={"inputs": (InputSpec(name="many", types=("txt",), multiple=True, stage="link", rename="same.txt"),)}
            )
        }
    )
    with pytest.raises(ProtocolError) as exc_info:
        build_staging_plan(colliding_tool, {"many": [tmp_path / "a.txt", tmp_path / "b.txt"]}, tmp_path / "run")
    assert exc_info.value.code == "COMMAND_BUILD_FAILED"


def test_render_strips_longest_compound_extension_from_filetypes() -> None:
    filetypes = {
        "ms": FileType(extensions=(".mzml", ".mzml.gz"), label="Spectra"),
        "id": FileType(extensions=(".xml", ".pep.xml"), label="IDs"),
    }
    assert render("{input.s.stem}_out", {"s": [Path("/data/sample.mzML.gz")]}, filetypes=filetypes) == "sample_out"
    assert render("{input.p.stem}_out", {"p": [Path("/data/run1.PEP.XML")]}, filetypes=filetypes) == "run1_out"
    assert render("{input.s.stem}_out", {"s": [Path("/data/sample.mzML")]}) == "sample_out"


def test_lib_dir_prepends_existing_env_and_windows_path_merges_case_insensitively(tmp_path: Path) -> None:
    registry = load_registry(FAKE, platform="linux-64")
    base_tool = registry.tools["fake"]
    existing_lib = PlatformSpec(bin_dir="bin", lib_dir="lib", env={"LD_LIBRARY_PATH": "/opt/custom/lib"})
    patched_plugin = base_tool.plugin.model_copy(update={"platforms": {**base_tool.plugin.platforms, "linux-64": existing_lib}})
    patched_tool = base_tool.model_copy(update={"plugin": patched_plugin})
    resolved = resolve_program(patched_tool, "linux-64", {"fake-suite": str(FAKE / "fake-suite")}, tmp_path / ".tools")
    expected_lib = str(FAKE / "fake-suite" / "lib")
    assert resolved.env["LD_LIBRARY_PATH"] == f"{expected_lib}:/opt/custom/lib"

    merged = merge_env({"Path": r"C:\Windows\System32"}, {"PATH": r"C:\tools\lib"}, case_insensitive=True)
    assert list(merged.keys()) == ["PATH"]
    assert merged["PATH"] == r"C:\tools\lib;C:\Windows\System32"

    class _FakeDateTime:
        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            if tz is UTC:
                return datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
            return datetime(2026, 1, 2, 11, 4, 5)

    orig_dt = exec_mod.datetime
    exec_mod.datetime = _FakeDateTime  # type: ignore[assignment]  # test clock injection
    try:
        created = new_run_dir(tmp_path, "fake", "utc")
    finally:
        exec_mod.datetime = orig_dt
    assert created.name == "20260102-030405-fake-utc"


def test_tool_input_schemas_decode_double_encoded_json_containers_and_fail_closed() -> None:
    from pydantic import ValidationError

    from msryzen.deepagents_ext.study_tools import (
        StudyConcludeInput,
        StudyInitInput,
        StudyRecordInput,
        StudySuggestInput,
    )
    from msryzen.deepagents_ext.tools import RunToolInput

    single = RunToolInput.model_validate({
        "tool": "sage",
        "inputs": '{"spectra": "/data/a.mzML", "fasta": "/data/db.fasta"}',
        "params": '{"missed_cleavages": 2}',
        "extra_args": '["--flag"]',
        "tool_call_id": "tc-1",
    })
    assert single.inputs == {"spectra": "/data/a.mzML", "fasta": "/data/db.fasta"}
    assert single.params == {"missed_cleavages": 2}
    assert single.extra_args == ["--flag"]

    batch = RunToolInput.model_validate({
        "tool": "sage",
        "inputs": '[{"spectra": "/data/a.mzML"}, {"spectra": "/data/b.mzML"}]',
        "params": "null",
        "tool_call_id": "tc-2",
    })
    assert isinstance(batch.inputs, list) and len(batch.inputs) == 2
    assert batch.params is None

    for bad_inputs in ("not-json", '{"broken', "123", '"plain_string"', "null"):
        with pytest.raises(ValidationError):
            RunToolInput.model_validate({"tool": "sage", "inputs": bad_inputs, "tool_call_id": "tc-bad"})

    init = StudyInitInput.model_validate({
        "goal": "Optimize",
        "tools": '["sage"]',
        "outcome_kind": "scalar",
        "objective_spec": '[{"key": "psms", "label": "PSMs", "kind": "scalar", "source": "table_row_count", "direction": "max"}]',
        "invariants": '{"max_duration_s": 180}',
        "frozen_search_space": '{"missed_cleavages": {"type": "int", "low": 0, "high": 3}}',
        "tool_call_id": "tc-3",
    })
    assert init.tools == ["sage"]
    assert init.frozen_search_space == {"missed_cleavages": {"type": "int", "low": 0, "high": 3}}

    sug = StudySuggestInput.model_validate({
        "study_id": "s1",
        "search_space": '{"x": {"type": "float", "low": 1, "high": 10}}',
        "tool_call_id": "tc-4",
    })
    assert sug.search_space == {"x": {"type": "float", "low": 1, "high": 10}}

    rec = StudyRecordInput.model_validate({"study_id": "s1", "run_id": "r1", "cited_ids": '["rule-1"]', "tool_call_id": "tc-5"})
    assert rec.cited_ids == ["rule-1"]

    con = StudyConcludeInput.model_validate({"study_id": "s1", "key_columns": '["scan_id"]', "tool_call_id": "tc-6"})
    assert con.key_columns == ["scan_id"]

    with pytest.raises(ValidationError):
        StudySuggestInput.model_validate({"study_id": "s1", "search_space": "{bad", "tool_call_id": "tc-7"})


def test_resolve_runtime_env_strips_tmpdir_only_for_non_windows_wine(tmp_path: Path) -> None:
    from msryzen.protocol import ResolvedProgram
    from msryzen.runtime.runner import _resolve_runtime_env

    linux_env = RuntimeEnvironment(
        registry=load_registry(FAKE, platform="linux-64"),
        workspace_root=tmp_path,
        locations={},
        tools_root=tmp_path / ".tools",
        base_env={"PATH": "/usr/bin:/bin", "TMPDIR": "/tmp", "LANG": "C.UTF-8"},
    )
    wine_program = ResolvedProgram(
        executable=Path("/opt/tool/app.exe"),
        env={"WINEPREFIX": "/home/tester/.wine", "WINEDEBUG": "-all"},
        lib_dirs=[],
        platform="linux-64",
        launcher_argv=("/usr/bin/wine",),
        via="wine",
    )
    wine_resolved = _resolve_runtime_env(linux_env, wine_program, {"TMPDIR": "/custom/tmp", "EXTRA": "1"})
    assert "TMPDIR" not in wine_resolved
    assert wine_resolved["WINEPREFIX"] == "/home/tester/.wine"
    assert wine_resolved["WINEDEBUG"] == "-all"
    assert wine_resolved["EXTRA"] == "1"

    native_program = ResolvedProgram(
        executable=Path("/usr/bin/tool"),
        env={"NATIVE_FLAG": "1"},
        lib_dirs=[],
        platform="linux-64",
        via=None,
    )
    native_resolved = _resolve_runtime_env(linux_env, native_program, {})
    assert native_resolved["TMPDIR"] == "/tmp"
    assert native_resolved["NATIVE_FLAG"] == "1"
