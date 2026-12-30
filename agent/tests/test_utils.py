"""Unit tests for L0 cross-platform utilities (POSIX + simulated Windows branches)."""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path, PureWindowsPath

import psutil
import pytest

from msryzen import utils


def test_now_iso_is_utc_iso8601() -> None:
    stamp = utils.now_iso()
    assert stamp.endswith("+00:00")
    assert len(stamp) == 25


def test_process_start_token_valid_and_invalid() -> None:
    token = utils.process_start_token(os.getpid())
    assert token is not None
    assert float(token) > 0

    assert utils.process_start_token(0) is None
    assert utils.process_start_token(-5) is None
    assert utils.process_start_token(True) is None  # type: ignore[arg-type]: test bool guard


def test_is_pid_alive_start_token_tolerance_and_reuse(monkeypatch: pytest.MonkeyPatch) -> None:
    pid = os.getpid()
    actual_ct = psutil.Process(pid).create_time()

    assert utils.is_pid_alive(None) is False
    assert utils.is_pid_alive(0) is False
    assert utils.is_pid_alive(-1) is False
    assert utils.is_pid_alive(True) is False  # type: ignore[arg-type]: test bool guard
    assert utils.is_pid_alive(pid) is True

    # Tolerance < 2.0s succeeds; > 2.0s (clear of 100ns FILETIME rounding) indicates PID reuse.
    assert utils.is_pid_alive(pid, f"{actual_ct + 1.5:.3f}") is True
    assert utils.is_pid_alive(pid, f"{actual_ct - 1.9:.3f}") is True
    assert utils.is_pid_alive(pid, f"{actual_ct + 2.05:.3f}") is False
    assert utils.is_pid_alive(pid, f"{actual_ct - 2.5:.3f}") is False
    assert utils.is_pid_alive(pid, "legacy-non-float-token") is False

    class _ZombieProc:
        def status(self) -> str:
            return psutil.STATUS_ZOMBIE

    monkeypatch.setattr(utils.psutil, "Process", lambda _p: _ZombieProc())
    assert utils.is_pid_alive(pid) is False

    def _raise_denied(_p: int) -> object:
        raise psutil.AccessDenied(pid)

    monkeypatch.setattr(utils.psutil, "Process", _raise_denied)
    assert utils.is_pid_alive(pid) is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups only")
def test_kill_process_tree_self_guard_and_protected_pgid(monkeypatch: pytest.MonkeyPatch) -> None:
    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(utils.os, "killpg", lambda pgid, sig: killpg_calls.append((pgid, sig)))

    utils.kill_process_tree(os.getpid())
    utils.kill_process_tree(0)
    utils.kill_process_tree(-1)
    assert killpg_calls == []

    # Protected pgid guard: refuse killpg when target shares our pgid.
    my_pgid = os.getpgrp()
    monkeypatch.setattr(utils.os, "getpgid", lambda _p: my_pgid)
    utils.kill_process_tree(my_pgid)
    assert killpg_calls == []


def test_kill_process_tree_posix_kills_leader_and_descendants() -> None:
    script = (
        "import subprocess, sys, time; "
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
        "print(c.pid, flush=True); "
        "time.sleep(30)"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        text=True,
    )
    assert parent.stdout is not None
    child_pid = int(parent.stdout.readline().strip())
    try:
        assert utils.is_pid_alive(parent.pid)
        assert utils.is_pid_alive(child_pid)
        utils.kill_process_tree(parent.pid, grace_s=1.0)
        parent.wait(timeout=5)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and utils.is_pid_alive(child_pid):
            time.sleep(0.05)
        assert not utils.is_pid_alive(parent.pid)
        assert not utils.is_pid_alive(child_pid)
    finally:
        if parent.stdout is not None:
            parent.stdout.close()
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=2)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups only")
def test_kill_process_tree_posix_signals_orphan_pgid_when_leader_exited(monkeypatch: pytest.MonkeyPatch) -> None:
    signals: list[tuple[int, int]] = []
    alive_checks = [True, True, True]

    def _fake_getpgid(_pid: int) -> int:
        raise ProcessLookupError

    def _fake_killpg(pgid: int, sig: int) -> None:
        if sig == 0:
            if not alive_checks or not alive_checks.pop(0):
                raise ProcessLookupError
            return
        signals.append((pgid, sig))

    monkeypatch.setattr(utils, "_is_windows", lambda: False)
    monkeypatch.setattr(utils.os, "getpgid", _fake_getpgid)
    monkeypatch.setattr(utils.os, "killpg", _fake_killpg)
    monkeypatch.setattr(utils, "_is_protected_pgid", lambda _pgid: False)

    utils.kill_process_tree(42424, grace_s=0.05)
    assert signals == [(42424, utils.signal.SIGTERM), (42424, utils.signal.SIGKILL)]


def test_kill_process_tree_windows_bottom_up_and_force_kill(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, int]] = []

    class _FakeProc:
        def __init__(self, pid: int, children: list[_FakeProc] | None = None) -> None:
            self.pid = pid
            self._children = children or []

        def children(self, *, recursive: bool = False) -> list[_FakeProc]:
            assert recursive is True
            return list(self._children)

        def terminate(self) -> None:
            events.append(("terminate", self.pid))

        def kill(self) -> None:
            events.append(("kill", self.pid))

    child1 = _FakeProc(201)
    child2 = _FakeProc(202)
    root = _FakeProc(200, [child1, child2])

    monkeypatch.setattr(utils, "_is_windows", lambda: True)
    monkeypatch.setattr(utils.psutil, "Process", lambda pid: root if pid == 200 else child1)
    monkeypatch.setattr(utils.psutil, "wait_procs", lambda targets, timeout: ([child1], [child2, root]))

    utils.kill_process_tree(200, grace_s=1.5)
    assert events == [
        ("terminate", 202),
        ("terminate", 201),
        ("terminate", 200),
        ("kill", 202),
        ("kill", 200),
    ]


def test_clean_shell_env_strips_secrets_and_normalizes_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("DSPROXY_API_KEY", "ds-secret")
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-secret")
    monkeypatch.setenv("PATH", "/usr/bin")

    posix_env = utils.clean_shell_env(tmp_path, extra={"CUSTOM_FLAG": "1"}, is_windows=False)
    assert "OPENAI_API_KEY" not in posix_env
    assert "DSPROXY_API_KEY" not in posix_env
    assert "LANGSMITH_API_KEY" not in posix_env
    monkeypatch.setenv("JAVA_HOME", "/opt/java-17")
    monkeypatch.setenv("DOTNET_ROOT", "/opt/dotnet8")
    rt_env = utils.clean_shell_env(tmp_path, is_windows=False)
    assert rt_env["JAVA_HOME"] == "/opt/java-17"
    assert rt_env["DOTNET_ROOT"] == "/opt/dotnet8"
    assert posix_env["HOME"] == str(tmp_path)
    assert posix_env["PYTHONUTF8"] == "1"
    assert posix_env["PYTHONIOENCODING"] == "utf-8"
    assert posix_env["CUSTOM_FLAG"] == "1"

    monkeypatch.setenv("SYSTEMROOT", "C:\\Windows")
    win_env = utils.clean_shell_env(
        tmp_path,
        extra={"Path": "C:\\Tools", "PATH": "C:\\Tools2"},
        is_windows=True,
    )
    assert "OPENAI_API_KEY" not in win_env
    assert win_env["SystemRoot"] == "C:\\Windows"
    assert sum(1 for k in win_env if k.upper() == "PATH") == 1
    assert win_env["PATH"].startswith("C:\\Tools2;C:\\Tools;")


def test_merge_env_windows_dedup_and_lib_dir_prepend(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    lib_dir = tmp_path / "lib"

    # Windows simulated: Path/PATH deduplicated case-insensitively and lib_dir prepended to PATH.
    win_merged = utils.merge_env(
        {"Path": "C:\\Base", "SystemRoot": "C:\\Windows"},
        overrides={"PATH": "C:\\Override"},
        prepend_path=[bin_dir],
        prepend_lib_dir=[lib_dir],
        case_insensitive=True,
    )
    assert sum(1 for k in win_merged if k.upper() == "PATH") == 1
    assert win_merged["PATH"] == f"{bin_dir};{lib_dir};C:\\Override;C:\\Base"

    # Linux: lib_dir prepended to LD_LIBRARY_PATH without overwriting existing value.
    monkeypatch.setattr(utils.sys, "platform", "linux")
    linux_merged = utils.merge_env(
        {"PATH": "/usr/bin", "LD_LIBRARY_PATH": "/usr/lib"},
        overrides={"LD_LIBRARY_PATH": "/opt/plugin/lib"},
        prepend_path=[bin_dir],
        prepend_lib_dir=[lib_dir],
        case_insensitive=False,
    )
    assert linux_merged["PATH"] == f"{bin_dir}:/usr/bin"
    assert linux_merged["LD_LIBRARY_PATH"] == f"{lib_dir}:/opt/plugin/lib:/usr/lib"

    # macOS: lib_dir prepended to DYLD_LIBRARY_PATH.
    monkeypatch.setattr(utils.sys, "platform", "darwin")
    mac_merged = utils.merge_env(
        {"DYLD_LIBRARY_PATH": "/opt/lib"},
        prepend_lib_dir=[lib_dir],
        case_insensitive=False,
    )
    assert mac_merged["DYLD_LIBRARY_PATH"] == f"{lib_dir}:/opt/lib"


def test_write_json_atomic_retries_permission_error_and_reads_safely(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "nested" / "run.json"
    calls = 0
    real_replace = os.replace

    def _flaky_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise PermissionError("transient lock")
        real_replace(src, dst)

    monkeypatch.setattr(utils.os, "replace", _flaky_replace)
    monkeypatch.setattr(utils.time, "sleep", lambda _s: None)

    utils.write_json_atomic(target, {"status": "completed", "label": "中文"})
    assert calls == 3
    assert utils.read_json(target) == {"status": "completed", "label": "中文"}

    # Exhausting retries cleans up temporary files and raises PermissionError.
    monkeypatch.setattr(utils.os, "replace", lambda _s, _d: (_ for _ in ()).throw(PermissionError("locked")))
    with pytest.raises(PermissionError):
        utils.write_json_atomic(target, {"status": "error"}, retries=2)
    assert list(target.parent.glob("*.tmp")) == []

    # read_json returns None for missing, corrupt, or non-dict JSON.
    assert utils.read_json(tmp_path / "missing.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not-json", encoding="utf-8")
    assert utils.read_json(bad) is None
    arr = tmp_path / "arr.json"
    arr.write_text("[1, 2, 3]", encoding="utf-8")
    assert utils.read_json(arr) is None


def test_read_log_tail_bounded(tmp_path: Path) -> None:
    log_path = tmp_path / "run.log"
    assert utils.read_log_tail_bounded(log_path) == ""

    lines = [f"line-{idx:03d}-" + ("x" * 20) for idx in range(60)]
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    tail = utils.read_log_tail_bounded(log_path, max_bytes=400, max_lines=5)
    tail_lines = tail.splitlines()
    assert len(tail_lines) == 5
    assert tail_lines[-1] == lines[-1]
    assert utils.read_log_tail_bounded(log_path, max_bytes=0) == ""


def test_acquire_and_release_notify_lock(tmp_path: Path) -> None:
    token = utils.acquire_notify_lock(tmp_path, ttl_s=120.0)
    assert token is not None

    # Contended lock cannot be acquired while fresh.
    assert utils.acquire_notify_lock(tmp_path, ttl_s=120.0) is None

    # Wrong owner token cannot release another holder's lock.
    utils.release_notify_lock(tmp_path, "wrong-token")
    assert (tmp_path / ".notify.lock").exists()

    # Correct token releases cleanly.
    utils.release_notify_lock(tmp_path, token)
    assert not (tmp_path / ".notify.lock").exists()

    # Stale lock older than ttl_s is reaped and replaced.
    stale = tmp_path / ".notify.lock"
    stale.write_text("dead-holder\n", encoding="utf-8")
    old_ts = time.time() - 300.0
    os.utime(stale, (old_ts, old_ts))
    reclaimed = utils.acquire_notify_lock(tmp_path, ttl_s=120.0)
    assert reclaimed is not None
    assert stale.read_text(encoding="utf-8").strip() == reclaimed


def _can_create_symlink(base_dir: Path, target: Path) -> bool:
    probe = base_dir / ".symlink_probe"
    try:
        probe.symlink_to(target)
        probe.unlink()
        return True
    except (OSError, NotImplementedError):
        return False


def test_link_or_copy_symlink_hardlink_and_cross_drive_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    src_file = tmp_path / "src" / "sample.raw"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("payload", encoding="utf-8")

    dst_sym = tmp_path / "run1" / "sample.raw"
    dst_sym.parent.mkdir(parents=True)
    if _can_create_symlink(dst_sym.parent, src_file):
        assert utils.link_or_copy(src_file, dst_sym) == "symlink"
        assert dst_sym.is_symlink()
    else:
        # Unprivileged Windows hosts lack symlink rights; link_or_copy must fall back to copy.
        assert utils.link_or_copy(src_file, dst_sym) == "copy"
        assert not dst_sym.is_symlink()
    assert dst_sym.read_text(encoding="utf-8") == "payload"

    # Cross-drive relpath ValueError with allow_hardlink=False must copy, never hardlink.
    def _cross_drive(*_args: object, **_kwargs: object) -> str:
        raise ValueError("path is on mount 'D:', start on mount 'C:'")

    monkeypatch.setattr(utils.os.path, "relpath", _cross_drive)
    dst_copy = tmp_path / "run2" / "sample.raw"
    assert utils.link_or_copy(src_file, dst_copy, allow_hardlink=False) == "copy"
    assert not dst_copy.is_symlink()
    assert dst_copy.stat().st_ino != src_file.stat().st_ino

    # With allow_hardlink=True on a file, hardlink succeeds when symlink fails.
    dst_hard = tmp_path / "run3" / "sample.raw"
    assert utils.link_or_copy(src_file, dst_hard, allow_hardlink=True) == "hardlink"
    assert dst_hard.stat().st_ino == src_file.stat().st_ino

    # Directory fallback copies recursively even when allow_hardlink=True.
    src_dir = tmp_path / "src_dir"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("dir-data", encoding="utf-8")
    dst_dir = tmp_path / "run4" / "src_dir"
    assert utils.link_or_copy(src_dir, dst_dir, allow_hardlink=True) == "copy"
    assert (dst_dir / "a.txt").read_text(encoding="utf-8") == "dir-data"

    # Fail closed if destination already exists instead of silently overwriting.
    with pytest.raises(FileExistsError):
        utils.link_or_copy(src_file, dst_hard, allow_hardlink=False)


def test_list_folder_roots_and_directory_entries_posix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # POSIX root must be [Path("/")] and must never call psutil.disk_partitions.
    monkeypatch.setattr(utils, "_is_windows", lambda: False)
    monkeypatch.setattr(
        utils.psutil,
        "disk_partitions",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("must not call disk_partitions")),
    )
    assert utils.list_folder_roots() == [Path("/")]

    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".secret.txt").write_text("hidden", encoding="utf-8")
    (tmp_path / "Beta").mkdir()
    (tmp_path / "alpha").mkdir()
    (tmp_path / "DiaNN.exe").write_text("bin", encoding="utf-8")
    (tmp_path / "file.txt").write_text("x", encoding="utf-8")

    listing = utils.list_directory_entries(tmp_path)
    assert listing.is_virtual_root is False
    assert [f.name for f in listing.folders] == ["alpha", "Beta"]
    assert listing.files == ["DiaNN.exe", "file.txt"]
    assert listing.files_truncated is False
    assert listing.parent == str(tmp_path.parent)

    with pytest.raises(ValueError):
        utils.list_directory_entries(tmp_path / "file.txt")


def test_list_folder_roots_and_directory_entries_windows_simulated(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows simulated virtual root via os.listdrives(), filtering unready drives (e.g. empty optical drive).
    monkeypatch.setattr(utils, "_is_windows", lambda: True)
    monkeypatch.setattr(utils.os, "listdrives", lambda: ["C:\\", "D:\\", "Z:\\"], raising=False)
    monkeypatch.setattr(utils, "_is_drive_ready", lambda d: str(d) in ("C:\\", "D:\\"))
    assert utils.list_folder_roots() == [Path("C:\\"), Path("D:\\")]

    vroot = utils.list_directory_entries(None)
    assert vroot.is_virtual_root is True
    assert vroot.path == ""
    assert vroot.parent is None
    assert [f.path for f in vroot.folders] == ["C:\\", "D:\\"]
    assert utils.list_directory_entries("").is_virtual_root is True

    # Windows simulated drive root & UNC share parent resolution + A:-Z: fallback.
    monkeypatch.undo()
    monkeypatch.setattr(utils, "_is_windows", lambda: True)

    class _FakeWinDir:
        def __init__(self, p: str) -> None:
            self._p = PureWindowsPath(p)

        def expanduser(self) -> _FakeWinDir:
            return self

        def resolve(self) -> _FakeWinDir:
            return self

        def is_dir(self) -> bool:
            return str(self._p) in ("C:\\", "E:\\", "\\\\server\\share\\", r"\\server\share\sub")

        def exists(self) -> bool:
            return self.is_dir()

        def iterdir(self) -> list[Path]:
            return []

        @property
        def parent(self) -> _FakeWinDir:
            return _FakeWinDir(str(self._p.parent))

        def __eq__(self, other: object) -> bool:
            return isinstance(other, _FakeWinDir) and self._p == other._p

        def __str__(self) -> str:
            return str(self._p)

    monkeypatch.setattr(utils, "Path", lambda raw: _FakeWinDir(str(raw)))
    monkeypatch.delattr(utils.os, "listdrives", raising=False)
    assert [str(p) for p in utils.list_folder_roots()] == ["C:\\", "E:\\"]

    c_root = utils.list_directory_entries("C:\\")
    assert c_root.parent == ""
    assert c_root.is_virtual_root is False

    c_bare = utils.list_directory_entries("C:")
    assert c_bare.path == "C:\\"
    assert c_bare.parent == ""
    assert c_bare.is_virtual_root is False

    unc_root = utils.list_directory_entries(r"\\server\share")
    assert unc_root.parent == ""
    unc_sub = utils.list_directory_entries(r"\\server\share\sub")
    assert unc_sub.parent == "\\\\server\\share\\"
