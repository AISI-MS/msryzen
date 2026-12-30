"""Tests for 3-tier HITL approval policy and read-only shell classifier."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.messages import AIMessage

from msryzen.deepagents_ext.approval import (
    build_interrupt_on,
    is_read_only_shell,
    read_approval_mode,
    should_interrupt_execute,
    should_interrupt_run_tool,
)
from msryzen.deepagents_ext.middleware import (
    is_blocked_background_wait,
    is_blocked_sleep_or_poll,
    is_sleep_wait_command,
)


def _make_request(name: str, args: dict[str, Any], config: dict[str, Any] | None = None) -> ToolCallRequest:
    runtime = SimpleNamespace(config=config if config is not None else {})
    return ToolCallRequest(
        tool_call={"name": name, "args": args, "id": "call_1", "type": "tool_call"},
        tool=None,
        state={"messages": []},
        runtime=runtime,  # type: ignore[arg-type]: lightweight stub for ToolRuntime in unit tests
    )


@pytest.mark.parametrize(
    "command",
    [
        "ls",
        "ls -la /data/",
        "cat data/sample.txt",
        "head -n 20 data/sample.txt",
        "tail -n 5 runs/r1/log.txt",
        "wc -l data/sample.txt",
        "grep 'foo|bar' data/sample.txt",
        'grep "foo|bar" data/sample.txt',
        "grep -E 'a;b' data/sample.txt",
        "rg pattern data/",
        "find . -maxdepth 2 -name '*.tsv'",
        "pwd",
        "echo hello world",
        "stat data/sample.txt",
        "file data/sample.txt",
        "du -sh data/",
        "df -h .",
        "which python3",
        "sort -u data/a.txt",
        "uniq -c data/a.txt",
        "uniq -f 1 data/a.txt",
        "cut -f1,2 data/a.txt",
        "tr a-z A-Z",
        "tree -L 2 data/",
        "diff -u a.txt b.txt",
        "sha256sum data/a.txt",
        "ls -la /data/ && du -sh /data/* && ls -la /runs/ 2>/dev/null | head -50",
        "ls -la /data/ 2>&1 | wc -l",
        "cat data/a.txt | sort -u | uniq -c | head -n 20",
        "ls /data || pwd",
        "pwd; ls -la /data/",
        "du --exclude=*.tmp data/",
        "diff --exclude=*.tmp data/a.txt data/b.txt",
        "grep -ie hello data/sample.txt",
        "grep '[^a-z]' data/sample.txt",
        "rg --files data/",
        "find -P . -name '*.tsv'",
        "find -- . -name '*.tsv'",
    ],
)
def test_read_only_shell_allows_safe_commands(command: str) -> None:
    assert is_read_only_shell(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "",
        "   ",
        "rm -rf data",
        "mv a b",
        "cp a b",
        "chmod +x script.sh",
        "python3 -c 'print(1)'",
        "bash -c 'ls'",
        "sed -i 's/a/b/' file.txt",
        "sed 's/a/b/w evil.txt' file.txt",
        "awk '{print}' file.txt",
        "./ls",
        "/bin/ls",
        "FOO=1 ls",
        "ls; rm -rf /",
        "ls && rm -rf /",
        "cd /runs/r1 && rm -rf *",
        "cd /runs/r1 && python3 -c 'print(1)'",
        "ls || rm -rf /",
        "ls | xargs rm",
        "ls | tee out.txt",
        "ls | sort -o out.txt",
        "ls |& head",
        "ls & pwd",
        "ls ;",
        "; ls",
        "ls ||| head",
        "cat a > b",
        "cat a >> b",
        "cat < a",
        "ls 2>/tmp/out.txt",
        "ls 2>/dev/null>evil.txt",
        "ls 12>/dev/null",
        "echo $(whoami)",
        'echo "$(whoami)"',
        "echo `whoami`",
        'echo "`whoami`"',
        "(ls)",
        "{ ls; }",
        "ls\nrm -rf /",
        "ls\rrm -rf /",
        "ls 'unterminated",
        "ls \\",
        "find . -delete",
        "find . -exec rm {} +",
        "find . -execdir rm {} +",
        "find . -ok rm {} +",
        "find . -fprint out.txt",
        "find . -fls out.txt",
        "sort -o out.txt in.txt",
        "sort -uo out.txt in.txt",
        "sort --output=out.txt in.txt",
        "sort --output out.txt in.txt",
        "sort -S 1k --compress-program=/bin/sh data/file.txt",
        "sort --compress-program /bin/sh data/file.txt",
        "uniq in.txt out.txt",
        "uniq -c in.txt out.txt",
        "uniq -- in.txt out.txt",
        "env",
        "env rm -rf /",
        "rg --pre sh foo",
        "rg --pre=sh foo",
        "rg -L foo data/",
        "rg --follow foo data/",
        "rg --ignore-file /etc/passwd foo data/",
        "rg --ignore-file=/etc/passwd foo data/",
        "rg -f /etc/passwd data/",
        "rg --file=/etc/passwd data/",
        "grep -f /etc/passwd data/a.txt",
        "grep -Ef /etc/passwd data/a.txt",
        "grep --file /etc/passwd data/a.txt",
        "grep --file=/etc/passwd data/a.txt",
        "grep -R foo data/",
        "grep -iepat /etc/passwd",
        "file -f /etc/passwd",
        "file --files-from /etc/passwd",
        "file --files-from=/etc/passwd",
        "sort --files0-from /etc/passwd",
        "sort --files0-from=/etc/passwd",
        "wc --files0-from /etc/passwd",
        "wc --files0-from=/etc/passwd",
        "du --files0-from /etc/passwd",
        "du --files0-from=/etc/passwd",
        "du -L data/",
        "md5sum -c data/sums.txt",
        "md5sum --check data/sums.txt",
        "sha256sum -c data/sums.txt",
        "sha256sum --check data/sums.txt",
        "find -L .",
        "find -H .",
        "find . -L",
        "find . -H",
        "find . -follow",
        "find . -files0-from /etc/passwd",
        "find /etc -name passwd",
        "ls -L data/",
        "stat -L data/a.txt",
        "tree -o out.txt",
        "tree -Lo out.txt",
        "tree -l data/",
        "cd",
        "cd && ls",
        "cd -",
        "cd - && ls",
        "cd ~",
        "cd ~/sub",
        "cd ..",
        "cd data/.. && ls",
        "cd /",
        "cd /etc && cat passwd",
        "cat ~/.bashrc",
        "cat ~/.config/secret",
        "ls ~",
        "cat '~/secret'",
        'cat "~/secret"',
        "cat /etc/passwd",
        "head -n 5 /root/.config/secret",
        "ls /",
        "cat ../secret",
        "cat data/../../etc/passwd",
        "which /etc/passwd",
        # Finding 1: cd without workspace fails closed; cd with non-&& operators rejected.
        "cd /runs/r1 && ls",
        "cd a/b/c/d/e/f; cat ../../../../../../etc/hostname",
        "cd a/b/c/d/e/f || cat ../../../../../../etc/hostname",
        "cd runs/r1 | cat ../outside/secret.txt",
        # Finding 3: getopt_long prefix abbreviations & newly forbidden flags.
        "sort --out=pwned.txt data/sample.txt",
        "sort --compress=/bin/sh data/sample.txt",
        "diff --from=/etc/hostname data/sample.txt",
        "diff --to=/etc/hostname data/sample.txt",
        "file --files-f=/etc/hostname",
        "wc --files0=/etc/hostname",
        "du --files0=/etc/hostname",
        "grep --deref ok data/",
        "md5sum --ch data/sample.txt",
        "diff -ru . data",
        "diff --rec . data",
        "du --exclude-from=/etc/hostname .",
        "du -X /etc/hostname .",
        "du --exclude-f=/etc/hostname .",
        "rg --fol ok data/",
        "rg --ignore-f=/etc/hostname ok data/",
        "ls --deref data/",
        "stat --deref data/sample.txt",
        "wc --deref data/sample.txt",
        # Finding 4: optional-argument long flags must not skip the next path operand.
        "diff --unified /etc/hostname data/sample.txt",
        "diff --context /etc/hostname data/sample.txt",
        "ls --color /etc/hostname",
        "df --output /etc",
        # Finding 5: attached short options containing 'e' and rg --files.
        "grep root -drecurse /etc/hostname",
        "rg root -Tmake /etc/hostname",
        "rg root -g*e /etc/hostname",
        "rg --files /root/.config",
        "grep --reg=root /etc/hostname",
        # Finding 6: leading find options before starting paths.
        "find -P /etc/hostname",
        "find -- /etc/hostname",
        "find -P -- /etc/hostname",
        "find -O1 /etc/hostname",
        "find -D stat /etc/hostname",
        # Finding 7: bash negated/POSIX bracket globs fail closed.
        "cat [^z]scape_file",
        "cat [^z]scape_dir/secret.txt",
        "cat [[:lower:]]scape_file",
        # Finding 8: non-canonical virtual path tokens fail closed.
        'cat ""/data/sample.txt',
        "cat ''/data/sample.txt",
        r"cat \/data/sample.txt",
        "cat //data/sample.txt",
        'cat "//data/sample.txt"',
        'cat /"data"/sample.txt',
    ],
)
def test_read_only_shell_rejects_unsafe_or_unknown_commands(command: str) -> None:
    assert is_read_only_shell(command) is False


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        (None, "auto"),
        ({}, "auto"),
        ({"configurable": {}}, "auto"),
        ({"configurable": {"approval_mode": "ask"}}, "ask"),
        ({"configurable": {"approval_mode": "auto"}}, "auto"),
        ({"configurable": {"approval_mode": "yolo"}}, "yolo"),
        ({"metadata": {"approval_mode": "ask"}}, "ask"),
        ({"metadata": {"approval_mode": "yolo"}}, "yolo"),
        ({"configurable": {"approval_mode": "ask"}, "metadata": {"approval_mode": "yolo"}}, "ask"),
        ({"configurable": {"approval_mode": "invalid"}}, "ask"),
        ({"configurable": {"approval_mode": "AUTO"}}, "ask"),
        ({"configurable": {"approval_mode": ""}}, "ask"),
        ({"configurable": {"approval_mode": 123}}, "ask"),
    ],
)
def test_read_approval_mode_resolves_and_fails_closed(config: dict[str, Any] | None, expected: str) -> None:
    assert read_approval_mode(config) == expected


@pytest.mark.parametrize(
    ("mode", "command", "expect_interrupt"),
    [
        ("ask", "ls -la", True),
        ("ask", "rm -rf tmp", True),
        ("auto", "ls -la /data/", False),
        ("auto", "env", True),
        ("auto", "cat /etc/passwd", True),
        ("auto", "cd /etc && cat passwd", True),
        ("auto", "rm -rf tmp", True),
        ("auto", "python3 -c 'print(1)'", True),
        ("auto", "ls && rm -rf tmp", True),
        ("yolo", "ls -la", False),
        ("yolo", "rm -rf tmp", False),
        ("invalid", "ls -la", True),
    ],
)
def test_execute_interrupt_policy_by_tier(mode: str, command: str, expect_interrupt: bool) -> None:
    req = _make_request("execute", {"command": command}, {"configurable": {"approval_mode": mode}})
    assert should_interrupt_execute(req) is expect_interrupt


@pytest.mark.parametrize(
    ("mode", "expect_interrupt"),
    [
        ("ask", True),
        ("auto", False),
        ("yolo", False),
        ("invalid", True),
    ],
)
def test_run_tool_interrupt_policy_by_tier(mode: str, expect_interrupt: bool) -> None:
    req = _make_request("run_tool", {"tool": "example"}, {"configurable": {"approval_mode": mode}})
    assert should_interrupt_run_tool(req) is expect_interrupt


def test_hitl_middleware_auto_approves_readonly_and_run_tool_by_default() -> None:
    mw = HumanInTheLoopMiddleware(interrupt_on=build_interrupt_on())
    ai_msg = AIMessage(
        content="",
        tool_calls=[
            {"name": "execute", "args": {"command": "ls -la /data/"}, "id": "c1", "type": "tool_call"},
            {"name": "run_tool", "args": {"tool": "example"}, "id": "c2", "type": "tool_call"},
        ],
    )
    runtime = SimpleNamespace(context=None, stream_writer=None, store=None, execution_info=None, server_info=None)
    # No interrupt raised because default mode is "auto" and both calls are auto-approved.
    assert mw.after_model({"messages": [ai_msg]}, runtime) is None  # type: ignore[arg-type]: lightweight runtime stub


def test_hitl_middleware_should_interrupt_respects_config_modes() -> None:
    from langgraph.config import var_child_runnable_config

    mw = HumanInTheLoopMiddleware(interrupt_on=build_interrupt_on())
    runtime = SimpleNamespace(context=None, stream_writer=None, store=None, execution_info=None, server_info=None)
    readonly_call = {"name": "execute", "args": {"command": "ls -la /data/"}, "id": "c1", "type": "tool_call"}
    mutating_call = {"name": "execute", "args": {"command": "rm -rf tmp"}, "id": "c2", "type": "tool_call"}

    token = var_child_runnable_config.set({"configurable": {"approval_mode": "ask"}})
    try:
        assert mw._should_interrupt(readonly_call, mw.interrupt_on["execute"], {"messages": []}, runtime) is True  # type: ignore[arg-type]: test runtime stub
    finally:
        var_child_runnable_config.reset(token)

    token = var_child_runnable_config.set({"configurable": {"approval_mode": "auto"}})
    try:
        assert mw._should_interrupt(readonly_call, mw.interrupt_on["execute"], {"messages": []}, runtime) is False  # type: ignore[arg-type]: test runtime stub
        assert mw._should_interrupt(mutating_call, mw.interrupt_on["execute"], {"messages": []}, runtime) is True  # type: ignore[arg-type]: test runtime stub
    finally:
        var_child_runnable_config.reset(token)

    token = var_child_runnable_config.set({"configurable": {"approval_mode": "yolo"}})
    try:
        assert mw._should_interrupt(mutating_call, mw.interrupt_on["execute"], {"messages": []}, runtime) is False  # type: ignore[arg-type]: test runtime stub
    finally:
        var_child_runnable_config.reset(token)


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("sleep 90", True),
        ("sleep 90; echo done", True),
        ("sleep 30 && echo ready", True),
        ("sleep 5; true", True),
        ("echo done", False),
        ("sleep 5; rm -rf /", False),
        ("sleep 5 && ls -la", False),
        ("sleep 5 && python3 -c 'print(1)'", False),
        ("sleep $(id)", False),
    ],
)
def test_is_sleep_wait_command(command: str, expected: bool) -> None:
    assert is_sleep_wait_command(command) is expected


def test_blocked_background_wait_skips_hitl_for_sleep_only_when_job_active() -> None:
    active_state = {
        "messages": [],
        "background_jobs": {"r1": {"job_id": "r1", "kind": "tool_run", "tool": "fake", "status": "running", "started_at": "2026-01-01T00:00:00+00:00", "notified": False}},
    }
    idle_state = {"messages": [], "background_jobs": {}}
    assert is_blocked_background_wait("sleep 90; echo done", active_state) is True
    assert is_blocked_background_wait("sleep 90; echo done", idle_state) is False
    assert is_blocked_background_wait("sleep 5; rm -rf /", active_state) is False

    # Pure sleep wait skips HITL (BackgroundJobMiddleware rejects it); mutating command still interrupts.
    sleep_req = ToolCallRequest(
        tool_call={"name": "execute", "args": {"command": "sleep 90; echo done"}, "id": "c1", "type": "tool_call"},
        tool=None,
        state=active_state,
        runtime=SimpleNamespace(config={"configurable": {"approval_mode": "auto"}}),  # type: ignore[arg-type]: test runtime stub
    )
    evil_req = ToolCallRequest(
        tool_call={"name": "execute", "args": {"command": "sleep 5; rm -rf /"}, "id": "c2", "type": "tool_call"},
        tool=None,
        state=active_state,
        runtime=SimpleNamespace(config={"configurable": {"approval_mode": "auto"}}),  # type: ignore[arg-type]: test runtime stub
    )
    assert should_interrupt_execute(sleep_req, skip_execute=is_blocked_sleep_or_poll) is False
    assert should_interrupt_execute(evil_req, skip_execute=is_blocked_sleep_or_poll) is True
    # Without skip_execute injected, approval.py stays decoupled from background_jobs state.
    assert should_interrupt_execute(sleep_req) is True


@pytest.fixture
def containment_workspace(tmp_path: Path) -> tuple[Path, Path]:
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "sample.txt").write_text("hello\n", encoding="utf-8")
    (ws / "runs" / "r1").mkdir(parents=True)
    (ws / "runs" / "r1" / "out.tsv").write_text("a\tb\n1\t2\n", encoding="utf-8")
    (ws / "notes.txt").write_text("ok\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("top-secret\n", encoding="utf-8")
    (ws / "escape_file").symlink_to(outside / "secret.txt")
    (ws / "escape_dir").symlink_to(outside)
    (ws / "data" / "ok_link.txt").symlink_to(ws / "notes.txt")
    plugins = tmp_path / "plugins"
    (plugins / "demo-suite" / "scripts").mkdir(parents=True)
    (plugins / "demo-suite" / "SKILL.md").write_text("# skill\n", encoding="utf-8")
    (plugins / "demo-suite" / "bad_link").symlink_to(outside / "secret.txt")
    return ws, plugins


@pytest.mark.parametrize(
    "command",
    [
        "ls -la /data/",
        "cat /data/sample.txt",
        "cat data/ok_link.txt",
        "cd /runs/r1 && head -n 5 out.tsv",
        "cd /runs/r1 && head -1 out.tsv | tr '\\t' '\\n' | head -40; wc -l *.tsv",
        "cd data && cat ../notes.txt",
        "ls /data;cat /data/sample.txt",
        "grep hello /data/sample.txt",
        "grep '[^a-z]' /data/sample.txt",
        "rg hello /data/",
        "rg --files /data/",
        "find . -maxdepth 2 -name '*.txt'",
        "find -P /data -name '*.txt'",
        "find -- /data -name '*.txt'",
        "cat /plugins/demo-suite/SKILL.md",
        "ls /plugins/demo-suite",
    ],
)
def test_workspace_containment_allows_in_bounds_readonly(
    containment_workspace: tuple[Path, Path],
    command: str,
) -> None:
    ws, plugins = containment_workspace
    assert is_read_only_shell(command, workspace=ws, extra_roots={"/plugins": plugins}) is True


@pytest.mark.parametrize(
    "command",
    [
        "env",
        "cat /etc/passwd",
        "cat /root/.config/secret",
        "cat ../outside/secret.txt",
        "cat ~/secret.txt",
        "cat escape_file",
        "cat /escape_file",
        "cat escape_dir/secret.txt",
        "cat /escape_dir/secret.txt",
        "cd escape_dir && cat secret.txt",
        "cd /runs/r1 && cat ../../../outside/secret.txt",
        "cd /etc && cat passwd",
        "cd && ls",
        "cd - && ls",
        "cd .. && ls",
        "cd data/.. && ls",
        "cd /plugins && ls",
        "cat /plugins/../../outside/secret.txt",
        "cat /plugins/demo-suite/bad_link",
        "cat /nonexistent_host_dir/file.txt",
        "grep -f /etc/passwd /data/sample.txt",
        "rg --follow hello /data/",
        "find -L /data/",
        # Finding 1: cd CWD desync, nonexistent/file targets, and conditional chains.
        "cd a/b/c/d/e/f; cat ../../../../../../etc/hostname",
        "cd a/b/c/d/e/f || cat ../../../../../../etc/hostname",
        "cd runs/r1 | cat ../outside/secret.txt",
        "cd runs/r1; cat ../outside/secret.txt",
        "cd runs/r1 || cat ../outside/secret.txt",
        "cd data/sample.txt && ls",
        "cd nonexistent_dir && ls",
        "echo ok | cd runs/r1 && cat ../outside/secret.txt",
        "pwd || cd runs/r1 && cat ../outside/secret.txt",
        "grep nope data/sample.txt && cd runs/r1 && cat out.tsv; cat ../outside/secret.txt",
        # Finding 7: bash bracket glob mismatch and symlinked directory glob escape.
        "cat [^z]scape_file",
        "cat [^z]scape_dir/secret.txt",
        "cat *scape_dir/secret.txt",
        # Finding 8: non-canonical virtual path tokens and leading //.
        'cat ""/data/sample.txt',
        "cat ''/data/sample.txt",
        r"cat \/data/sample.txt",
        "cat //data/sample.txt",
        'cd ""/runs/r1 && ls',
        "cd //runs/r1 && ls",
    ],
)
def test_workspace_containment_rejects_escapes_and_bypasses(
    containment_workspace: tuple[Path, Path],
    command: str,
) -> None:
    ws, plugins = containment_workspace
    assert is_read_only_shell(command, workspace=ws, extra_roots={"/plugins": plugins}) is False


def test_workspace_containment_rejects_glob_symlink_escape(containment_workspace: tuple[Path, Path]) -> None:
    ws, _ = containment_workspace
    (ws / "data" / "evil.txt").symlink_to(ws.parent / "outside" / "secret.txt")
    assert is_read_only_shell("cat /data/*.txt", workspace=ws) is False


def test_workspace_containment_rejects_cd_symlink_bounce_outside_workspace(
    containment_workspace: tuple[Path, Path],
) -> None:
    ws, _ = containment_workspace
    outside = ws.parent / "outside"
    (outside / "back_in").symlink_to(ws / "data")
    assert is_read_only_shell("cd escape_dir/back_in && ls", workspace=ws) is False
    assert is_read_only_shell("cd /escape_dir/back_in && ls", workspace=ws) is False


def test_plugins_path_fails_closed_without_extra_roots(containment_workspace: tuple[Path, Path]) -> None:
    ws, plugins = containment_workspace
    assert is_read_only_shell("cat /plugins/demo-suite/SKILL.md", workspace=ws) is False
    assert is_read_only_shell("cat /plugins/demo-suite/SKILL.md", workspace=ws, extra_roots={"/plugins": plugins}) is True


def test_build_interrupt_on_enforces_workspace_containment(containment_workspace: tuple[Path, Path]) -> None:
    ws, plugins = containment_workspace
    rules = build_interrupt_on(workspace=ws, extra_roots={"/plugins": plugins})
    when_execute = rules["execute"]["when"]
    assert callable(when_execute)
    auto_cfg = {"configurable": {"approval_mode": "auto"}}
    assert when_execute(_make_request("execute", {"command": "cat /data/sample.txt"}, auto_cfg)) is False
    assert when_execute(_make_request("execute", {"command": "cat /plugins/demo-suite/SKILL.md"}, auto_cfg)) is False
    assert when_execute(_make_request("execute", {"command": "cat /etc/passwd"}, auto_cfg)) is True
    assert when_execute(_make_request("execute", {"command": "cat escape_file"}, auto_cfg)) is True
    assert when_execute(_make_request("execute", {"command": "env"}, auto_cfg)) is True


def test_rg_replace_short_flag_and_cd_chain_entry_fallback(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "runs" / "r1").mkdir(parents=True)
    (ws / "runs" / "r1" / "a.tsv").write_text("col\n", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")

    # In ripgrep, -r is --replace <TEXT> (not boolean), so -re / -rxe must never skip the next path operand.
    assert is_read_only_shell('rg "^" -re /etc/hostname', workspace=ws) is False
    assert is_read_only_shell('rg "^" -rxe /etc/hostname', workspace=ws) is False

    # If leading `cd` fails at runtime, subsequent `;` or `||` runs from workspace root and must not escape.
    assert is_read_only_shell("cd runs/r1 && echo hi || cat ../outside/secret.txt", workspace=ws) is False
    assert is_read_only_shell("cd runs/r1 && echo hi; cat ../outside/secret.txt", workspace=ws) is False
    # Safe workspace-local commands after `;` still pass.
    assert is_read_only_shell("cd /runs/r1 && head -1 a.tsv | tr '\\t' '\\n' | head -40; wc -l *.tsv", workspace=ws) is True
