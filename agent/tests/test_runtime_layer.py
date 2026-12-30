"""Comprehensive unit and integration tests for the L2 runtime package."""
from __future__ import annotations

import ast
import asyncio
import hashlib
import json
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest
import yaml

from msryzen.models import NotifyTarget
from msryzen.protocol import load_registry
from msryzen.runtime import (
    BatchExecutionConfig,
    RunExecutionConfig,
    RuntimeEnvironment,
    RuntimeExecutionError,
    WorkspaceError,
    build_lineage,
    cancel_job,
    execute_foreground_batch,
    execute_foreground_run,
    format_notification_text,
    launch_detached_worker,
    list_folders,
    list_recent_runs,
    notify_agent_server,
    prepare_batch_items,
    prepare_item,
    preview_workspace_file,
    reconcile_record,
    resolve_concurrency,
    resolve_workspace_file,
    sweep_unnotified_jobs,
    validate_new_workspace,
)
from msryzen.utils import is_pid_alive, process_start_token, write_json_atomic

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_DIR = ROOT / "agent" / "msryzen" / "runtime"
FAKE_PLUGINS = Path(__file__).parent / "fake_plugins"

FORBIDDEN_L2_PREFIXES = (
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langgraph",
    "langgraph_api",
    "langgraph_sdk",
    "deepagents",
    "starlette",
    "msryzen.deepagents_ext",
    "msryzen.server",
    "deepagents_ext",
    "server",
    "msryzen.jobs",
    "msryzen.job_worker",
    "msryzen.run_tool",
    "msryzen.command",
    "msryzen.shell_paths",
    "msryzen.approval",
    "msryzen.workspaces",
)

BANNED_OS_MODULES = frozenset({
    "ctypes",
    "fcntl",
    "msvcrt",
    "winreg",
    "resource",
    "pty",
    "termios",
    "pwd",
    "grp",
})


def _runtime_env(ws: Path, plugins_dir: Path = FAKE_PLUGINS) -> RuntimeEnvironment:
    from msryzen.protocol import current_platform

    registry = load_registry(plugins_dir, platform=current_platform())
    return RuntimeEnvironment(
        registry=registry,
        workspace_root=ws,
        locations={"fake-suite": str(plugins_dir / "fake-suite")},
        tools_root=ws / ".tools",
    )


def _wait_terminal(run_dir: Path, ws: Path, timeout_s: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        last = reconcile_record(run_dir, workspace_root=ws)
        if last is not None and last.get("status") in {"completed", "partial_error", "error", "cancelled"}:
            return last
        time.sleep(0.05)
    raise AssertionError(f"Job at {run_dir} did not reach terminal state within {timeout_s}s; last={last}")


def _collect_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    relative_cross = {
        "jobs",
        "job_worker",
        "run_tool",
        "command",
        "shell_paths",
        "approval",
        "workspaces",
        "deepagents_ext",
        "server",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            prefix = "msryzen." if node.level >= 2 and node.module in relative_cross else ""
            modules.append(f"{prefix}{node.module}")
    return modules


@pytest.mark.parametrize("py_file", sorted(RUNTIME_DIR.glob("*.py")), ids=lambda p: p.name)
def test_l2_ast_isolation_and_no_shell_patterns(py_file: Path) -> None:
    text = py_file.read_text(encoding="utf-8")
    assert "shell_line" not in text
    assert "shell=True" not in text
    assert "taskkill" not in text.lower()
    assert "/proc/" not in text
    for mod in _collect_imports(py_file):
        root_mod = mod.split(".")[0]
        assert root_mod not in BANNED_OS_MODULES, f"Banned OS import {mod} in {py_file.name}"
        assert not any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in FORBIDDEN_L2_PREFIXES), (
            f"Forbidden L2 import {mod} in {py_file.name}"
        )


def test_foreground_single_run_and_shell_metacharacters_safety(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    tricky_name = "sample (1); touch pwned.txt & $(id).txt"
    (ws / tricky_name).write_text("payload", encoding="utf-8")

    env = _runtime_env(ws)
    rec = asyncio.run(
        execute_foreground_run(
            RunExecutionConfig(
                runtime=env,
                tool_id="fake",
                inputs={"main": f"/{tricky_name}"},
                params={"level": 2, "verbose": True},
                label="meta",
                thread_id="t_fg",
            )
        )
    )
    assert rec["status"] == "completed"
    assert rec["exit_code"] == 0
    assert rec["mode"] == "foreground"
    assert rec["owner_pid"] == os.getpid()
    assert rec["pid"] is not None
    run_dir = ws / "runs" / rec["run_id"]
    assert not (ws / "pwned.txt").exists() and not (run_dir / "pwned.txt").exists()
    assert any(o["kind"] == "dat" and o["type"] == "dat" for o in rec["outputs"])
    assert any(o["kind"] == "stdout" for o in rec["outputs"])


def test_foreground_command_script_stdin_and_file_arg_modes(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    tricky_file = ws / "my sample; echo hi.txt"
    tricky_file.write_text("hello", encoding="utf-8")

    # 1. Existing stdin/stdout script (fakescript/scripts/build.py) works cleanly with shell=False.
    env = _runtime_env(ws)
    rec = asyncio.run(
        execute_foreground_run(
            RunExecutionConfig(
                runtime=env,
                tool_id="fakescript",
                inputs={"main": f"/{tricky_file.name}"},
                thread_id="t_script",
            )
        )
    )
    assert rec["status"] == "completed"
    assert any(o["path"].endswith("/config.txt") for o in rec["outputs"])

    # 2. argv[1]/argv[2] file-arg command_script also works cleanly with shell=False.
    plugins_copy = tmp_path / "plugins_copy"
    shutil.copytree(FAKE_PLUGINS, plugins_copy)
    script_path = plugins_copy / "fake-suite" / "skills" / "fakescript" / "scripts" / "build.py"
    script_path.write_text(
        "import json, pathlib, sys\n"
        "req = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
        "out = {'argv': req['program'] + ['--config', 'config.txt'], "
        "'files': {'config.txt': json.dumps(req['inputs'])}}\n"
        "pathlib.Path(sys.argv[2]).write_text(json.dumps(out), encoding='utf-8')\n",
        encoding="utf-8",
    )
    env2 = _runtime_env(ws, plugins_dir=plugins_copy)
    rec2 = asyncio.run(
        execute_foreground_run(
            RunExecutionConfig(
                runtime=env2,
                tool_id="fakescript",
                inputs={"main": f"/{tricky_file.name}"},
                thread_id="t_script_file",
            )
        )
    )
    assert rec2["status"] == "completed"
    assert any(o["path"].endswith("/config.txt") for o in rec2["outputs"])

    # Broken command script fails with COMMAND_BUILD_FAILED and records error in run.json.
    with pytest.raises(RuntimeExecutionError) as exc_info:
        asyncio.run(
            execute_foreground_run(
                RunExecutionConfig(
                    runtime=env,
                    tool_id="fakescript",
                    inputs={"main": f"/{tricky_file.name}"},
                    params={"broken": True},
                )
            )
        )
    assert exc_info.value.code == "COMMAND_BUILD_FAILED"


def test_foreground_async_cancellation_kills_child_process_and_marks_cancelled(tmp_path: Path) -> None:
    """RED-GREEN test: cancelling execute_foreground_run kills child PID and writes status=cancelled."""
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "slow.txt").write_text("slow", encoding="utf-8")

    # Raise timeout so the test is strictly exercising async cancellation, not timeout.
    plugins_copy = tmp_path / "plugins_slow"
    shutil.copytree(FAKE_PLUGINS, plugins_copy)
    tool_yml = plugins_copy / "fake-suite" / "skills" / "fake" / "tool.yml"
    spec_data = yaml.safe_load(tool_yml.read_text(encoding="utf-8"))
    spec_data["resources"] = {"timeout_s": 30}
    tool_yml.write_text(yaml.safe_dump(spec_data), encoding="utf-8")

    env = _runtime_env(ws, plugins_dir=plugins_copy)
    observed_pid: list[int] = []
    observed_token: list[str | None] = []
    observed_run_json: list[Path] = []

    async def _run_and_cancel() -> None:
        task = asyncio.create_task(
            execute_foreground_run(
                RunExecutionConfig(
                    runtime=env,
                    tool_id="fake",
                    inputs={"main": "slow.txt"},
                    params={"sleep": 20.0},
                    label="cancelme",
                    thread_id="t_cancel",
                )
            )
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            run_files = list((ws / "runs").glob("*/run.json")) if (ws / "runs").is_dir() else []
            if run_files:
                data = json.loads(run_files[0].read_text(encoding="utf-8"))
                if data.get("status") == "running" and isinstance(data.get("pid"), int):
                    observed_pid.append(data["pid"])
                    observed_token.append(data.get("start_token"))
                    observed_run_json.append(run_files[0])
                    break
            await asyncio.sleep(0.05)
        assert observed_pid, "Foreground run never reported spawned child PID"
        assert is_pid_alive(observed_pid[0], observed_token[0])
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run_and_cancel())
    assert not is_pid_alive(observed_pid[0], observed_token[0]), "Child process survived task cancellation!"
    saved = json.loads(observed_run_json[0].read_text(encoding="utf-8"))
    assert saved["status"] == "cancelled"
    assert saved.get("finished_at") is not None


def test_foreground_batch_concurrent_and_cancellation(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (ws / name).write_text(name, encoding="utf-8")
    env = _runtime_env(ws)

    # Normal foreground batch succeeds and writes batch.json + child run.json files.
    summary = asyncio.run(
        execute_foreground_batch(
            BatchExecutionConfig(
                runtime=env,
                tool_id="fake",
                batch_inputs=[{"main": "a.txt"}, {"main": "b.txt"}, {"main": "c.txt"}],
                max_concurrency=2,
                label="fgb",
                thread_id="t_fgb",
            )
        )
    )
    assert summary["status"] == "completed"
    assert summary["total"] == 3 and summary["completed"] == 3 and summary["failed"] == 0
    assert summary["owner_pid"] == os.getpid()

    # Foreground batch cancellation kills active child and marks batch + children cancelled.
    plugins_copy = tmp_path / "plugins_slow_batch"
    shutil.copytree(FAKE_PLUGINS, plugins_copy)
    tool_yml = plugins_copy / "fake-suite" / "skills" / "fake" / "tool.yml"
    spec_data = yaml.safe_load(tool_yml.read_text(encoding="utf-8"))
    spec_data["resources"] = {"timeout_s": 30}
    tool_yml.write_text(yaml.safe_dump(spec_data), encoding="utf-8")
    slow_env = _runtime_env(ws, plugins_dir=plugins_copy)
    child_pids: list[tuple[int, str | None]] = []

    async def _cancel_batch() -> None:
        task = asyncio.create_task(
            execute_foreground_batch(
                BatchExecutionConfig(
                    runtime=slow_env,
                    tool_id="fake",
                    batch_inputs=[{"main": "a.txt"}, {"main": "b.txt"}],
                    params={"sleep": 20.0},
                    max_concurrency=1,
                    label="cancelb",
                    thread_id="t_cancelb",
                )
            )
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            for rf in (ws / "runs").glob("*-cancelb-*/run.json"):
                rec = json.loads(rf.read_text(encoding="utf-8"))
                if rec.get("status") == "running" and isinstance(rec.get("pid"), int):
                    child_pids.append((rec["pid"], rec.get("start_token")))
                    break
            if child_pids:
                break
            await asyncio.sleep(0.05)
        assert child_pids, "Foreground batch child never spawned"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_cancel_batch())
    assert not is_pid_alive(child_pids[0][0], child_pids[0][1])
    batch_file = next((ws / "runs").glob("*-fake-batch-cancelb/batch.json"))
    final_batch = json.loads(batch_file.read_text(encoding="utf-8"))
    assert final_batch["status"] == "cancelled"
    assert final_batch["cancelled"] == 2 and final_batch["running"] == 0 and final_batch["pending"] == 0


def test_resolve_concurrency_respects_ram_and_cpu_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = load_registry(FAKE_PLUGINS, platform="linux-64")
    base_tool = registry.tools["fake"]
    heavy_tool = base_tool.model_copy(
        update={"spec": base_tool.spec.model_copy(update={"resources": base_tool.spec.resources.model_copy(update={"memory_gb": 4.0})})}
    )
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=10 * 1024**3))

    # 10 GiB * 0.85 / 4 GiB = 2.125 -> capped to 2 despite 16 CPUs.
    conc, threads = resolve_concurrency(heavy_tool, item_count=6, max_concurrency=None, threads_per_item=None)
    assert conc == 2
    assert threads == 8

    # Explicit max_concurrency and explicit threads_per_item preserved.
    conc2, threads2 = resolve_concurrency(heavy_tool, item_count=6, max_concurrency=3, threads_per_item=2)
    assert conc2 == 3 and threads2 == 2

    with pytest.raises(RuntimeExecutionError) as exc_info:
        resolve_concurrency(heavy_tool, item_count=2, max_concurrency=0)
    assert exc_info.value.code == "INVALID_PARAM"


def _start_fake_wake_server() -> tuple[ThreadingHTTPServer, dict[str, Any]]:
    state: dict[str, Any] = {"get_status": 200, "thread_status": "idle", "post_status": 200, "posted": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            code = state["get_status"]
            self.send_response(code)
            self.end_headers()
            if code == 200:
                body = {"status": state["thread_status"], "metadata": {"approval_mode": "ask"}}
                self.wfile.write(json.dumps(body).encode("utf-8"))

        def do_POST(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            state["posted"].append(json.loads(raw.decode("utf-8")))
            self.send_response(state["post_status"])
            self.end_headers()
            self.wfile.write(b'{"run_id": "wake-1"}')

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


def test_background_worker_single_and_batch_e2e_with_wake(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "a.txt").write_text("a", encoding="utf-8")
    (ws / "b.txt").write_text("b", encoding="utf-8")

    server, state = _start_fake_wake_server()
    try:
        api_url = f"http://127.0.0.1:{server.server_port}"
        env = _runtime_env(ws)

        # 1. Detached single background run via python -m msryzen.runtime.worker.
        notify = NotifyTarget(url=api_url, thread_id="th-single", assistant_id="deepagent", approval_mode="auto")
        prepared = prepare_item(
            RunExecutionConfig(
                runtime=env,
                tool_id="fake",
                inputs={"main": "a.txt"},
                label="bg1",
                thread_id="th-single",
                mode="background",
                notify=notify,
            )
        )
        spec_path = prepared.run_dir / ".job_spec.json"
        write_json_atomic(spec_path, prepared.worker_spec.to_json_dict())
        worker_pid, start_token = launch_detached_worker(spec_path, prepared.run_dir, ws)
        assert worker_pid > 0 and start_token is not None
        sidecar = json.loads((prepared.run_dir / ".worker.json").read_text(encoding="utf-8"))
        assert sidecar["worker_pid"] == worker_pid

        final = _wait_terminal(prepared.run_dir, ws)
        assert final["status"] == "completed"
        assert any(o["kind"] == "dat" for o in final["outputs"])
        deadline = time.monotonic() + 5.0
        while not (prepared.run_dir / ".notified").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (prepared.run_dir / ".notified").exists()
        lock_deadline = time.monotonic() + 2.0
        while (prepared.run_dir / ".notify.lock").exists() and time.monotonic() < lock_deadline:
            time.sleep(0.05)
        assert not (prepared.run_dir / ".notify.lock").exists()
        assert len(state["posted"]) == 1
        wake = state["posted"][0]
        assert wake["stream_resumable"] is True
        assert wake["metadata"] == {"source": "background_job_wake", "job_id": prepared.run_dir.name}
        assert wake["config"]["configurable"]["approval_mode"] == "ask"
        assert "finished with status" in format_notification_text(final)

        # 2. Detached concurrent batch via python -m msryzen.runtime.worker.
        batch_notify = NotifyTarget(url=api_url, thread_id="th-batch", assistant_id="deepagent")
        prep_batch = prepare_batch_items(
            BatchExecutionConfig(
                runtime=env,
                tool_id="fake",
                batch_inputs=[{"main": "a.txt"}, {"main": "b.txt"}],
                max_concurrency=2,
                label="bgb",
                thread_id="th-batch",
                mode="background",
                notify=batch_notify,
            )
        )
        batch_spec_path = prep_batch.batch_dir / ".job_spec.json"
        write_json_atomic(batch_spec_path, prep_batch.worker_spec.to_json_dict())
        launch_detached_worker(batch_spec_path, prep_batch.batch_dir, ws)
        final_batch = _wait_terminal(prep_batch.batch_dir, ws)
        assert final_batch["status"] == "completed"
        assert final_batch["total"] == 2 and final_batch["completed"] == 2 and final_batch["failed"] == 0

        all_recent = list_recent_runs(ws)
        assert len(all_recent) == 2
        only_batch = list_recent_runs(ws, thread_id="th-batch")
        assert len(only_batch) == 1 and only_batch[0]["batch_id"] == prep_batch.batch_dir.name
    finally:
        server.shutdown()
        server.server_close()


def test_notify_agent_server_retries_500_and_stops_on_404(tmp_path: Path) -> None:
    server, state = _start_fake_wake_server()
    try:
        api_url = f"http://127.0.0.1:{server.server_port}"
        rec_stub = {"kind": "tool_run", "run_id": "r500", "tool": "fake", "status": "completed", "outputs": []}

        d500 = tmp_path / "d500"
        d500.mkdir()
        state["post_status"] = 500
        assert notify_agent_server(d500, rec_stub, NotifyTarget(url=api_url, thread_id="th-500")) is False
        assert not (d500 / ".notified").exists() and not (d500 / ".notify.lock").exists()

        d404 = tmp_path / "d404"
        d404.mkdir()
        state["get_status"] = 404
        assert notify_agent_server(d404, rec_stub, NotifyTarget(url=api_url, thread_id="th-gone")) is False
        assert (d404 / ".notified").exists() and not (d404 / ".notify.lock").exists()
    finally:
        server.shutdown()
        server.server_close()


def test_worker_lost_reconciliation_cascades_to_batch_children(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    batch_id = "20260101-000003-fake-batch"
    batch_dir = ws / "runs" / batch_id
    c_done = ws / "runs" / "20260101-000003-fake-item1"
    c_run = ws / "runs" / "20260101-000003-fake-item2"
    c_pend = ws / "runs" / "20260101-000003-fake-item3"
    for d in (batch_dir, c_done, c_run, c_pend):
        d.mkdir(parents=True)
    write_json_atomic(
        c_done / "run.json",
        {"protocol": 1, "kind": "tool_run", "run_id": c_done.name, "batch_id": batch_id, "tool": "fake", "status": "completed"},
    )
    write_json_atomic(
        c_run / "run.json",
        {"protocol": 1, "kind": "tool_run", "run_id": c_run.name, "batch_id": batch_id, "tool": "fake", "status": "running"},
    )
    write_json_atomic(
        c_pend / "run.json",
        {"protocol": 1, "kind": "tool_run", "run_id": c_pend.name, "batch_id": batch_id, "tool": "fake", "status": "pending"},
    )
    write_json_atomic(
        batch_dir / "batch.json",
        {
            "protocol": 1,
            "kind": "tool_batch",
            "batch_id": batch_id,
            "tool": "fake",
            "mode": "background",
            "thread_id": "th-lost",
            "status": "running",
            "worker_pid": 999_999_999,
            "total": 3,
            "runs": [
                {"run_id": c_done.name, "status": "completed", "outputs": []},
                {"run_id": c_run.name, "status": "running", "outputs": []},
                {"run_id": c_pend.name, "status": "pending", "outputs": []},
            ],
        },
    )
    reconciled = reconcile_record(batch_dir, workspace_root=ws)
    assert reconciled is not None and reconciled["status"] == "error" and reconciled["error_code"] == "WORKER_LOST"
    assert reconciled["completed"] == 1 and reconciled["failed"] == 2
    assert json.loads((c_done / "run.json").read_text(encoding="utf-8"))["status"] == "completed"
    for child_dir in (c_run, c_pend):
        saved = json.loads((child_dir / "run.json").read_text(encoding="utf-8"))
        assert saved["status"] == "error" and saved["error_code"] == "WORKER_LOST"


def test_cancel_job_never_kills_self_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "ws"
    fg_dir = ws / "runs" / "20260101-000004-fg-self"
    fg_dir.mkdir(parents=True)
    write_json_atomic(
        fg_dir / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "run_id": fg_dir.name,
            "tool": "fake",
            "status": "running",
            "owner_pid": os.getpid(),
            "owner_start_token": process_start_token(os.getpid()),
            "worker_pid": os.getpid(),
            "worker_start_token": process_start_token(os.getpid()),
        },
    )
    killed: list[int] = []
    monkeypatch.setattr("msryzen.runtime.jobs.kill_process_tree", lambda pid, *a, **kw: killed.append(pid))
    cancelled = cancel_job(ws, fg_dir.name, grace_s=0.05)
    assert cancelled is not None and cancelled["status"] == "cancelled"
    assert killed == [], "cancel_job must never signal or kill current process PID"


def test_sweep_unnotified_jobs_filters_batch_children_before_limit(tmp_path: Path) -> None:
    sweep_ws = tmp_path / "sweep_ws"
    old_job = sweep_ws / "runs" / "20260101-000001-old-bg"
    old_job.mkdir(parents=True)
    write_json_atomic(
        old_job / "run.json",
        {
            "protocol": 1,
            "kind": "tool_run",
            "run_id": old_job.name,
            "tool": "fake",
            "mode": "background",
            "thread_id": "th-old",
            "status": "running",
            "worker_pid": 999_999_999,
        },
    )
    for idx in range(25):
        child = sweep_ws / "runs" / f"20260102-0000{idx:02d}-child"
        child.mkdir(parents=True)
        write_json_atomic(
            child / "run.json",
            {
                "protocol": 1,
                "kind": "tool_run",
                "run_id": child.name,
                "batch_id": "20260102-batch",
                "tool": "fake",
                "mode": "background",
                "thread_id": "th-b",
                "status": "completed",
            },
        )
    server, state = _start_fake_wake_server()
    try:
        api_url = f"http://127.0.0.1:{server.server_port}"
        write_json_atomic(old_job / ".job_spec.json", {"notify": {"url": api_url, "thread_id": "th-old"}})
        delivered = sweep_unnotified_jobs([sweep_ws], limit_per_workspace=5)
        assert delivered == 1
        assert (old_job / ".notified").exists()
        assert json.loads((old_job / "run.json").read_text(encoding="utf-8"))["error_code"] == "WORKER_LOST"
        assert state["posted"][0]["metadata"] == {"source": "background_job_wake", "job_id": old_job.name}
    finally:
        server.shutdown()
        server.server_close()


def test_build_lineage_reconciles_dead_running_run_and_builds_edges(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    r1 = ws / "runs" / "20260101-000001-step1"
    r2 = ws / "runs" / "20260101-000002-step2"
    r_dead = ws / "runs" / "20260101-000003-dead"
    r_other = ws / "runs" / "20260101-000004-other"
    for d in (r1, r2, r_dead, r_other):
        d.mkdir(parents=True)

    write_json_atomic(
        r1 / "run.json",
        {"run_id": r1.name, "tool": "step1", "thread_id": "t1", "status": "completed", "inputs": {}},
    )
    write_json_atomic(
        r2 / "run.json",
        {
            "run_id": r2.name,
            "tool": "step2",
            "thread_id": "t1",
            "status": "completed",
            "inputs": {"spectra": [{"path": f"/runs/{r1.name}/out.dat", "parent_run": r1.name}]},
        },
    )
    write_json_atomic(
        r_dead / "run.json",
        {
            "run_id": r_dead.name,
            "tool": "step3",
            "thread_id": "t1",
            "parent_run": r2.name,
            "status": "running",
            "worker_pid": 999_999_999,
            "inputs": {},
        },
    )
    write_json_atomic(
        r_other / "run.json",
        {"run_id": r_other.name, "tool": "step1", "thread_id": "t2", "status": "completed", "inputs": {}},
    )

    graph = build_lineage(ws, thread_id="t1")
    by_id = {n.run_id: n for n in graph.nodes}
    assert set(by_id) == {r1.name, r2.name, r_dead.name}
    assert by_id[r_dead.name].status == "error"
    assert by_id[r_dead.name].error_code == "WORKER_LOST"
    edge_tuples = {(e.source, e.target, e.input) for e in graph.edges}
    assert (r1.name, r2.name, "spectra") in edge_tuples
    assert (r2.name, r_dead.name, "parent_run") in edge_tuples


def test_workspaces_validation_containment_and_preview(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    reg = validate_new_workspace(str(proj), name="My Project")
    expected_id = hashlib.sha256(str(proj.resolve()).encode("utf-8")).hexdigest()[:12]
    assert reg.id == expected_id
    assert reg.name == "My Project"
    assert reg.path == str(proj.resolve())

    # Root, symlink-to-root, NUL bytes, relative paths, and missing dirs are rejected.
    root_link = tmp_path / "root_link"
    root_link.symlink_to("/")
    for bad in ("/", str(root_link), f"{proj}\x00bad", "relative/dir", str(tmp_path / "missing")):
        with pytest.raises(WorkspaceError) as exc_info:
            validate_new_workspace(bad)
        assert exc_info.value.code == "INVALID_WORKSPACE"

    # Duplicate real path raises WORKSPACE_EXISTS.
    with pytest.raises(WorkspaceError) as dup_err:
        validate_new_workspace(str(proj), existing=[reg.to_json_dict()])
    assert dup_err.value.code == "WORKSPACE_EXISTS"

    # list_folders delegates to L0 directory listing.
    (proj / "sub_b").mkdir()
    (proj / "sub_a").mkdir()
    (proj / ".hidden").mkdir()
    listing = list_folders(str(proj))
    assert [f.name for f in listing.folders] == ["sub_a", "sub_b"]

    # resolve_workspace_file enforces strict containment.
    text_file = proj / "sub_a" / "report.txt"
    text_file.write_bytes(b"A" * 600_000)
    bin_file = proj / "sub_a" / "data.bin"
    bin_file.write_bytes(b"MZ\x00\x01binary")
    escape_link = proj / "escape.txt"
    escape_link.symlink_to("/etc/hostname")

    resolved = resolve_workspace_file(proj, "/sub_a/report.txt")
    assert resolved == text_file.resolve()
    for bad_vpath in ("../etc/passwd", "/escape.txt", "sub_a/\x00bad", "/sub_a"):
        with pytest.raises(WorkspaceError):
            resolve_workspace_file(proj, bad_vpath)
    with pytest.raises(FileNotFoundError):
        resolve_workspace_file(proj, "/sub_a/missing.txt")

    # preview_workspace_file clamps max_bytes, flags truncation, and sniffs NUL binaries.
    trunc = preview_workspace_file(resolved, "/sub_a/report.txt", max_bytes=16)
    assert trunc.truncated is True and trunc.returned_bytes == 16 and trunc.total_bytes == 600_000
    assert trunc.content == "A" * 16 and trunc.is_binary is False

    clamped = preview_workspace_file(resolved, "/sub_a/report.txt", max_bytes=9_999_999)
    assert clamped.returned_bytes == 512_000 and clamped.truncated is True

    bin_preview = preview_workspace_file(bin_file, "/sub_a/data.bin")
    assert bin_preview.is_binary is True and bin_preview.content == "" and bin_preview.returned_bytes == 0
    assert bin_preview.truncated is False and bin_preview.total_bytes == 10


def test_cancel_running_detached_worker_kills_child_tree(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "slow.txt").write_text("slow", encoding="utf-8")

    plugins_copy = tmp_path / "plugins_bg_cancel"
    shutil.copytree(FAKE_PLUGINS, plugins_copy)
    tool_yml = plugins_copy / "fake-suite" / "skills" / "fake" / "tool.yml"
    spec_data = yaml.safe_load(tool_yml.read_text(encoding="utf-8"))
    spec_data["resources"] = {"timeout_s": 30}
    tool_yml.write_text(yaml.safe_dump(spec_data), encoding="utf-8")

    env = _runtime_env(ws, plugins_dir=plugins_copy)
    prepared = prepare_item(
        RunExecutionConfig(
            runtime=env,
            tool_id="fake",
            inputs={"main": "slow.txt"},
            params={"sleep": 20.0},
            label="bgcancel",
            thread_id="th-cancel",
            mode="background",
        )
    )
    spec_path = prepared.run_dir / ".job_spec.json"
    write_json_atomic(spec_path, prepared.worker_spec.to_json_dict())
    worker_pid, worker_token = launch_detached_worker(spec_path, prepared.run_dir, ws)

    child_pid: int | None = None
    child_token: str | None = None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        rec = reconcile_record(prepared.run_dir, workspace_root=ws, include_log_tail=False)
        if rec and rec.get("status") == "running" and isinstance(rec.get("pid"), int):
            child_pid = rec["pid"]
            child_token = rec.get("start_token")
            break
        time.sleep(0.05)
    assert child_pid is not None and is_pid_alive(child_pid, child_token)

    result = cancel_job(ws, prepared.run_dir.name, grace_s=3.0)
    assert result is not None and result["status"] == "cancelled"
    assert not is_pid_alive(child_pid, child_token)
    assert not is_pid_alive(worker_pid, worker_token)
    assert (prepared.run_dir / ".notified").exists()
