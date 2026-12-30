"""Tests for virtual workspace path rewriting and WorkspaceCompositeBackend."""
from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest
from deepagents.backends import LocalShellBackend
from deepagents.middleware.filesystem import supports_execution

from msryzen.deepagents_ext.backend import (
    WorkspaceCompositeBackend,
    resolve_virtual_path,
    rewrite_virtual_shell_paths,
)
from msryzen.utils import clean_shell_env


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    (tmp_path / "data" / "sub").mkdir(parents=True)
    (tmp_path / "data" / "sub" / "sample.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "runs" / "r1").mkdir(parents=True)
    (tmp_path / "notes.txt").write_text("hi", encoding="utf-8")
    (tmp_path / "数据").mkdir()
    # Deliberately create a folder colliding with a host root entry to verify host path stays intact.
    (tmp_path / "tmp").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    ("raw", "expected_template"),
    [
        ("ls -la /data/", "ls -la {root}/data/"),
        ("ls -la /data", "ls -la {root}/data"),
        ("cat /data/sub/sample.txt", "cat {root}/data/sub/sample.txt"),
        ('cat "/data/sub/sample.txt"', 'cat "{root}/data/sub/sample.txt"'),
        ("cat '/data/sub/sample.txt'", "cat '{root}/data/sub/sample.txt'"),
        ("tool --input=/data/sub/sample.txt", "tool --input={root}/data/sub/sample.txt"),
        ('tool --input="/data/sub/sample.txt"', 'tool --input="{root}/data/sub/sample.txt"'),
        ("head -n 5 /data/*.txt", "head -n 5 {root}/data/*.txt"),
        ("cd /runs/r1 && cat /data/sub/sample.txt", "cd {root}/runs/r1 && cat {root}/data/sub/sample.txt"),
        ("ls /data && cat /notes.txt", "ls {root}/data && cat {root}/notes.txt"),
        ("ls /data;cat /data/sub/sample.txt", "ls {root}/data;cat {root}/data/sub/sample.txt"),
        ("ls /data&&cat /data/sub/sample.txt", "ls {root}/data&&cat {root}/data/sub/sample.txt"),
        ("ls /data||cat /data/sub/sample.txt", "ls {root}/data||cat {root}/data/sub/sample.txt"),
        ("cat /data/sub/sample.txt|head", "cat {root}/data/sub/sample.txt|head"),
        ("tool --input='/data/sub/sample.txt'", "tool --input='{root}/data/sub/sample.txt'"),
        ("ls /数据/file.txt", "ls {root}/数据/file.txt"),
        ("cat /runs/r1/run.json", "cat {root}/runs/r1/run.json"),
        # Host paths must stay untouched.
        ("ls /usr/bin /opt /etc/hosts", "ls /usr/bin /opt /etc/hosts"),
        ("ls /tmp/foo", "ls /tmp/foo"),
        ("cat /dev/null", "cat /dev/null"),
        # Quoted substrings, embedded code, non-canonical tokens, and leading // stay untouched.
        ("echo 'see /data/x'", "echo 'see /data/x'"),
        ("grep 'see /data/x' data/a.txt", "grep 'see /data/x' data/a.txt"),
        ('tool --msg="see /data/x"', 'tool --msg="see /data/x"'),
        ('python3 -c "print(\'/data\')"', 'python3 -c "print(\'/data\')"'),
        ("curl https://example.com/data/x", "curl https://example.com/data/x"),
        ("cat a/data/b", "cat a/data/b"),
        ("ls /nonexistent/file.txt", "ls /nonexistent/file.txt"),
        ("ls /. /..", "ls /. /.."),
        ("ls /", "ls /"),
        ("ls //data/sub/sample.txt", "ls //data/sub/sample.txt"),
        ('cat ""/data/sub/sample.txt', 'cat ""/data/sub/sample.txt'),
        ("cat ''/data/sub/sample.txt", "cat ''/data/sub/sample.txt"),
        (r"cat \/data/sub/sample.txt", r"cat \/data/sub/sample.txt"),
    ],
)
def test_rewrite_virtual_shell_paths(workspace: Path, raw: str, expected_template: str) -> None:
    expected = expected_template.format(root=workspace.resolve().as_posix().rstrip("/"))
    assert rewrite_virtual_shell_paths(raw, workspace) == expected


def test_rewrite_virtual_shell_paths_quotes_root_with_spaces(tmp_path: Path) -> None:
    spaced = tmp_path / "my workspace"
    (spaced / "data").mkdir(parents=True)
    root = spaced.resolve().as_posix().rstrip("/")
    assert rewrite_virtual_shell_paths("ls /data/*.txt", spaced) == f"ls '{root}'/data/*.txt"
    assert rewrite_virtual_shell_paths("ls /data/a.txt", spaced) == f"ls '{root}'/data/a.txt"
    assert rewrite_virtual_shell_paths('cat "/data/a.txt"', spaced) == f'cat "{root}/data/a.txt"'
    assert rewrite_virtual_shell_paths("echo 'see /data/x'", spaced) == "echo 'see /data/x'"


def test_rewrite_virtual_shell_paths_prevents_injection_in_quoted_literals(tmp_path: Path) -> None:
    evil_ws = tmp_path / "ws;echo PWNED"
    (evil_ws / "data").mkdir(parents=True)
    plugins = tmp_path / "plugins"
    (plugins / "foo").mkdir(parents=True)
    root = evil_ws.resolve().as_posix().rstrip("/")

    assert rewrite_virtual_shell_paths("echo 'see /data/x'", evil_ws) == "echo 'see /data/x'"
    assert rewrite_virtual_shell_paths('python3 -c "p=\'/plugins/foo\'"', evil_ws, extra_roots={"/plugins": plugins}) == (
        'python3 -c "p=\'/plugins/foo\'"'
    )
    assert rewrite_virtual_shell_paths("ls /data/a.txt", evil_ws) == f"ls '{root}'/data/a.txt"
    # Never produce double slashes on extra-root paths.
    assert rewrite_virtual_shell_paths("ls /plugins//foo", evil_ws, extra_roots={"/plugins": plugins}) == "ls /plugins//foo"


def test_rewrite_virtual_shell_paths_matches_broken_symlink(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    try:
        (ws / "dangling").symlink_to(tmp_path / "missing_target")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable on this host: {exc}")
    root = ws.resolve().as_posix().rstrip("/")
    assert rewrite_virtual_shell_paths("ls /dangling", ws) == f"ls {root}/dangling"


def test_workspace_composite_backend_executes_after_cd_and_preserves_local_shell(workspace: Path) -> None:
    shell = LocalShellBackend(root_dir=workspace, virtual_mode=True, env=clean_shell_env(workspace))
    backend = WorkspaceCompositeBackend(workspace=workspace, default=shell, routes={})

    assert supports_execution(backend) is True
    # LocalShellBackend.execute stays un-overridden so aexecute keeps its process-group cancellation cleanup.
    assert type(shell).execute is LocalShellBackend.execute

    sync_res = backend.execute("cd /runs/r1 && cat /data/sub/sample.txt")
    assert sync_res.exit_code == 0, sync_res.output
    assert sync_res.output.strip() == "ok"

    async_res = asyncio.run(backend.aexecute("cat /notes.txt"))
    assert async_res.exit_code == 0, async_res.output
    assert async_res.output.strip() == "hi"


def test_clean_shell_env_posix_allowlist_blocks_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        os,
        "environ",
        {
            "PATH": "/usr/local/bin:/usr/bin",
            "HOME": "/root",
            "USER": "alice",
            "LOGNAME": "alice",
            "LANG": "en_US.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TERM": "xterm-256color",
            "TMPDIR": "/tmp",
            "TZ": "UTC",
            "SSL_CERT_FILE": "/etc/ssl/cert.pem",
            "REQUESTS_CA_BUNDLE": "/etc/ssl/ca.pem",
            "DSPROXY_API_KEY": "secret-1",
            "OPENAI_API_KEY": "secret-2",
            "DATABASE_URL": "postgres://secret",
            "HTTP_PROXY": "http://proxy:8080",
            "HF_TOKEN": "hf_secret",
        },
    )
    env = clean_shell_env(tmp_path, extra={"PYTHONPATH": "/app/agent"}, is_windows=False)
    assert env["HOME"] == str(tmp_path)
    assert env["PATH"] == "/usr/local/bin:/usr/bin"
    assert env["USER"] == "alice"
    assert env["LOGNAME"] == "alice"
    assert env["LANG"] == "en_US.UTF-8"
    assert env["LC_ALL"] == "C.UTF-8"
    assert env["TERM"] == "xterm-256color"
    assert env["TMPDIR"] == "/tmp"
    assert env["TZ"] == "UTC"
    assert env["SSL_CERT_FILE"] == "/etc/ssl/cert.pem"
    assert env["REQUESTS_CA_BUNDLE"] == "/etc/ssl/ca.pem"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["PYTHONPATH"] == "/app/agent"
    for secret in ("DSPROXY_API_KEY", "OPENAI_API_KEY", "DATABASE_URL", "HTTP_PROXY", "HF_TOKEN"):
        assert secret not in env


def test_clean_shell_env_posix_defaults_path_and_lang(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(os, "environ", {"DSPROXY_API_KEY": "secret"})
    env = clean_shell_env(tmp_path, is_windows=False)
    assert env["PATH"] == os.defpath
    assert env["LANG"] == "C.UTF-8"
    assert env["HOME"] == str(tmp_path)
    assert "DSPROXY_API_KEY" not in env


def test_clean_shell_env_windows_case_insensitive_allowlist(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        os,
        "environ",
        {
            "Path": r"C:\Windows\System32;C:\Python",
            "systemroot": r"C:\Windows",
            "SYSTEMDRIVE": "C:",
            "ComSpec": r"C:\Windows\System32\cmd.exe",
            "PATHEXT": ".COM;.EXE;.BAT",
            "TEMP": r"C:\Temp",
            "TMP": r"C:\Temp",
            "USERPROFILE": r"C:\Users\alice",
            "HOMEDRIVE": "C:",
            "HOMEPATH": r"\Users\alice",
            "APPDATA": r"C:\Users\alice\AppData\Roaming",
            "LOCALAPPDATA": r"C:\Users\alice\AppData\Local",
            "PROGRAMDATA": r"C:\ProgramData",
            "PROGRAMFILES": r"C:\Program Files",
            "ProgramFiles(x86)": r"C:\Program Files (x86)",
            "WINDIR": r"C:\Windows",
            "NUMBER_OF_PROCESSORS": "8",
            "PROCESSOR_ARCHITECTURE": "AMD64",
            "OS": "Windows_NT",
            "SSL_CERT_FILE": r"C:\certs\ca.pem",
            "REQUESTS_CA_BUNDLE": r"C:\certs\bundle.pem",
            "username": "alice",
            "DSPROXY_API_KEY": "secret-1",
            "OPENAI_API_KEY": "secret-2",
            "DATABASE_URL": "postgres://secret",
            "HTTP_PROXY": "http://proxy:8080",
            "HF_TOKEN": "hf_secret",
        },
    )
    env = clean_shell_env(tmp_path, extra={"Path": r"C:\Tools"}, is_windows=True)
    assert env["Path"] == r"C:\Tools;C:\Windows\System32;C:\Python"
    assert "PATH" not in env
    assert env["SystemRoot"] == r"C:\Windows"
    assert env["COMSPEC"] == r"C:\Windows\System32\cmd.exe"
    assert env["PROGRAMFILES(X86)"] == r"C:\Program Files (x86)"
    assert env["SSL_CERT_FILE"] == r"C:\certs\ca.pem"
    assert env["REQUESTS_CA_BUNDLE"] == r"C:\certs\bundle.pem"
    assert env["USERNAME"] == "alice"
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["HOME"] == str(tmp_path)
    for secret in ("DSPROXY_API_KEY", "OPENAI_API_KEY", "DATABASE_URL", "HTTP_PROXY", "HF_TOKEN"):
        assert secret not in env


def test_rewrite_virtual_shell_paths_rewrites_extra_roots_and_spaces(tmp_path: Path) -> None:
    ws = tmp_path / "my workspace"
    (ws / "data").mkdir(parents=True)
    (ws / "my folder").mkdir(parents=True)
    plugins = tmp_path / "my plugins"
    (plugins / "suite" / "scripts").mkdir(parents=True)
    ws_root = ws.resolve().as_posix().rstrip("/")
    pl_root = plugins.resolve().as_posix().rstrip("/")
    extra = {"/plugins": plugins}

    cmd = "python3 /plugins/suite/scripts/summarize.py /data/out.tsv"
    assert rewrite_virtual_shell_paths(cmd, ws, extra_roots=extra) == (
        f"python3 '{pl_root}'/suite/scripts/summarize.py '{ws_root}'/data/out.tsv"
    )
    quoted_cmd = 'python3 "/plugins/suite/scripts/summarize.py" "/my folder/a b.tsv"'
    assert rewrite_virtual_shell_paths(quoted_cmd, ws, extra_roots=extra) == (
        f'python3 "{pl_root}/suite/scripts/summarize.py" "{ws_root}/my folder/a b.tsv"'
    )
    # Partial prefix collisions must stay untouched.
    assert rewrite_virtual_shell_paths("ls /plugins_other/x", ws, extra_roots=extra) == "ls /plugins_other/x"


def test_workspace_composite_backend_executes_mounted_plugin_script_with_spaces(tmp_path: Path) -> None:
    ws = tmp_path / "my workspace"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "input.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    plugins = tmp_path / "my plugins"
    script = plugins / "demo" / "scripts" / "summarize.py"
    script.parent.mkdir(parents=True)
    script.write_text(
        "import sys, pathlib\nprint(len(pathlib.Path(sys.argv[1]).read_text().splitlines()))\n",
        encoding="utf-8",
    )
    shell = LocalShellBackend(root_dir=ws, virtual_mode=True, env=clean_shell_env(ws))
    backend = WorkspaceCompositeBackend(
        workspace=ws,
        default=shell,
        routes={},
        extra_roots={"/plugins": plugins},
    )
    exe = f'"{Path(sys.executable).as_posix()}"'
    res = backend.execute(f"{exe} /plugins/demo/scripts/summarize.py /data/input.txt")
    assert res.exit_code == 0, res.output
    assert res.output.strip() == "2"


def test_resolve_virtual_path_enforces_workspace_and_extra_roots(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "a.txt").write_text("ok", encoding="utf-8")
    plugins = tmp_path / "plugins"
    (plugins / "s").mkdir(parents=True)
    (plugins / "s" / "SKILL.md").write_text("# s", encoding="utf-8")

    assert resolve_virtual_path("/data/a.txt", ws) == (ws / "data" / "a.txt").resolve()
    assert resolve_virtual_path("/plugins/s/SKILL.md", ws, extra_roots={"/plugins": plugins}) == (
        plugins / "s" / "SKILL.md"
    ).resolve()
    assert resolve_virtual_path("/plugins/s/SKILL.md", ws) is None
    assert resolve_virtual_path("/plugins/../../etc/passwd", ws, extra_roots={"/plugins": plugins}) is None
    assert resolve_virtual_path("/etc/passwd", ws) is None
    assert resolve_virtual_path("../outside.txt", ws) is None
    assert resolve_virtual_path("~/secret", ws) is None
    assert resolve_virtual_path("/", ws) is None
    assert resolve_virtual_path("//data/a.txt", ws) is None
    assert resolve_virtual_path("/plugins//s/SKILL.md", ws, extra_roots={"/plugins": plugins}) is None


def test_resolve_virtual_path_blocks_symlink_escape(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        (ws / "escape").symlink_to(outside)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable on this host: {exc}")

    assert resolve_virtual_path("escape", ws) is None
    assert resolve_virtual_path("/escape", ws) is None
    assert resolve_virtual_path("[^z]scape", ws) is None


def test_host_workspace_path_never_double_prefixed_or_shadowed(tmp_path: Path) -> None:
    # Simulate a non-FHS host mount whose top-level folder matches a workspace folder name (e.g. /data/.../ws/data/).
    ws = tmp_path / "proj" / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "sample.mzML").write_text("<mzML/>", encoding="utf-8")
    (ws / "tools").mkdir(parents=True)
    (ws / "tools" / "cli.exe").write_text("bin", encoding="utf-8")
    (ws / "runs" / "r1").mkdir(parents=True)
    (ws / "runs" / "r1" / "run.json").write_text("{}", encoding="utf-8")
    plugins = tmp_path / "repo" / "plugins"
    (plugins / "demo").mkdir(parents=True)
    (plugins / "demo" / "plugin.yml").write_text("protocol: 1\n", encoding="utf-8")

    ws_str = ws.resolve().as_posix().rstrip("/")
    plugins_str = plugins.resolve().as_posix().rstrip("/")

    # Already-absolute host workspace & mounted-root paths must NOT be double-prefixed by shell rewriter.
    assert rewrite_virtual_shell_paths(f"ls {ws_str}/tools/cli.exe", ws) == f"ls {ws_str}/tools/cli.exe"
    assert (
        rewrite_virtual_shell_paths(f"cat {plugins_str}/demo/plugin.yml", ws, extra_roots={"/plugins": plugins})
        == f"cat {plugins_str}/demo/plugin.yml"
    )
    # Virtual workspace paths still rewrite normally.
    assert rewrite_virtual_shell_paths("ls /data/sample.mzML", ws) == f"ls {ws_str}/data/sample.mzML"
    # resolve_virtual_path accepts already-absolute host workspace paths inside ws.
    assert resolve_virtual_path(f"{ws_str}/tools/cli.exe", ws) == (ws / "tools" / "cli.exe").resolve()

    shell = LocalShellBackend(root_dir=ws, virtual_mode=True, env=clean_shell_env(ws))
    backend = WorkspaceCompositeBackend(
        workspace=ws,
        default=shell,
        routes={"/plugins": LocalShellBackend(root_dir=plugins, virtual_mode=True)},
        extra_roots={"/plugins": plugins},
    )

    # write_file / read_file with host workspace prefix writes to <ws>/work/a.py, NOT <ws>/<ws>/work/a.py.
    w_res = backend.write(f"{ws_str}/work/a.py", "print(42)\n")
    assert w_res.error is None
    assert (ws / "work" / "a.py").read_text(encoding="utf-8") == "print(42)\n"
    assert not (ws / ws.parts[1]).exists() or not (ws / ws.parts[1] / ws.parts[2]).exists()
    r_res = backend.read(f"{ws_str}/work/a.py")
    assert r_res.error is None and "print(42)" in (r_res.file_data or {}).get("content", "")

    # Protected paths remain fail-closed even when addressed via host workspace or extra_root paths.
    denied_run = backend.write(f"{ws_str}/runs/r1/run.json", "{}")
    assert denied_run.error is not None and "Permission denied" in denied_run.error
    denied_plugin = backend.write(f"{plugins_str}/demo/evil.yml", "x")
    assert denied_plugin.error is not None and "Permission denied" in denied_plugin.error
