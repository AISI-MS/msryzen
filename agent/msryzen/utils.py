"""L0 cross-platform pure Python and psutil helpers (zero domain or framework imports)."""
from __future__ import annotations

import json
import os
import shutil
import signal
import string
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psutil

from .models import FolderEntry, FolderListing

_POSIX_ENV_ALLOWLIST: frozenset[str] = frozenset({
    "PATH",
    "USER",
    "LOGNAME",
    "LANG",
    "TERM",
    "TMPDIR",
    "TZ",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "JAVA_HOME",
    "DOTNET_ROOT",
})

_WIN_ENV_CANONICAL: dict[str, str] = {
    "PATH": "PATH",
    "SYSTEMROOT": "SystemRoot",
    "SYSTEMDRIVE": "SYSTEMDRIVE",
    "COMSPEC": "COMSPEC",
    "PATHEXT": "PATHEXT",
    "TEMP": "TEMP",
    "TMP": "TMP",
    "USERPROFILE": "USERPROFILE",
    "HOMEDRIVE": "HOMEDRIVE",
    "HOMEPATH": "HOMEPATH",
    "APPDATA": "APPDATA",
    "LOCALAPPDATA": "LOCALAPPDATA",
    "PROGRAMDATA": "PROGRAMDATA",
    "PROGRAMFILES": "PROGRAMFILES",
    "PROGRAMFILES(X86)": "PROGRAMFILES(X86)",
    "WINDIR": "WINDIR",
    "NUMBER_OF_PROCESSORS": "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE": "PROCESSOR_ARCHITECTURE",
    "OS": "OS",
    "SSL_CERT_FILE": "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE": "REQUESTS_CA_BUNDLE",
    "JAVA_HOME": "JAVA_HOME",
    "DOTNET_ROOT": "DOTNET_ROOT",
    "USERNAME": "USERNAME",
}


def _is_windows() -> bool:
    return os.name == "nt"


def now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 seconds precision."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def process_start_token(pid: int) -> str | None:
    """Return a formatted psutil create_time token to guard against PID reuse."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    try:
        ct = psutil.Process(pid).create_time()
    except psutil.Error:
        return None
    return f"{ct:.3f}"


def is_pid_alive(
    pid: int | None,
    expected_start_token: str | None = None,
    *,
    tolerance_s: float = 2.0,
) -> bool:
    """Return True only when pid is running, non-zombie, accessible, and matches start token."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return False
        if expected_start_token is not None:
            actual = float(proc.create_time())
            try:
                expected = float(expected_start_token)
            except ValueError:
                return f"{actual:.3f}" == expected_start_token
            return abs(actual - expected) < tolerance_s
        return proc.is_running()
    except psutil.Error:
        return False


def _is_protected_pgid(pgid: int) -> bool:
    """Refuse to signal init, our own process group, or our own session."""
    if pgid <= 1:
        return True
    protected = {os.getpgrp()}
    try:
        protected.add(os.getsid(0))
    except OSError:
        pass
    return pgid in protected


def _snapshot_process_tree(pid: int) -> list[psutil.Process]:
    try:
        root = psutil.Process(pid)
        children = root.children(recursive=True)
    except psutil.Error:
        return []
    return [*reversed(children), root]


def _kill_survivors(alive: list[psutil.Process]) -> None:
    self_pid = os.getpid()
    for proc in alive:
        if proc.pid == self_pid:
            continue
        try:
            proc.kill()
        except psutil.Error:
            pass


def _kill_psutil_tree(pid: int, grace_s: float) -> None:
    targets = _snapshot_process_tree(pid)
    if not targets:
        return
    self_pid = os.getpid()
    for proc in targets:
        if proc.pid == self_pid:
            continue
        try:
            proc.terminate()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(targets, timeout=max(0.0, grace_s))
    _kill_survivors(alive)


def _pgid_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _signal_orphan_pgid(pgid: int, grace_s: float) -> None:
    if _is_protected_pgid(pgid) or not _pgid_alive(pgid):
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + max(0.0, grace_s)
    while time.monotonic() < deadline and _pgid_alive(pgid):
        time.sleep(0.05)
    if _pgid_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass


def _kill_posix_tree(pid: int, grace_s: float) -> None:
    try:
        pgid = os.getpgid(pid)
    except ProcessLookupError:
        _signal_orphan_pgid(pid, grace_s)
        return
    except OSError:
        _kill_psutil_tree(pid, grace_s)
        return
    if pgid != pid:
        _kill_psutil_tree(pid, grace_s)
        return
    if _is_protected_pgid(pgid):
        return
    targets = _snapshot_process_tree(pid)
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        _kill_psutil_tree(pid, grace_s)
        return
    _, alive = psutil.wait_procs(targets, timeout=max(0.0, grace_s))
    if alive or is_pid_alive(pid) or _pgid_alive(pgid):
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
        _kill_survivors(alive)


def kill_process_tree(pid: int, grace_s: float = 3.0) -> None:
    """Terminate a subprocess tree safely using os.killpg on POSIX and psutil on Windows."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid == os.getpid():
        return
    if _is_windows():
        _kill_psutil_tree(pid, grace_s)
        return
    _kill_posix_tree(pid, grace_s)


_PATH_LIST_VARS: frozenset[str] = frozenset({"PATH", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"})


def _env_pathsep(*, case_insensitive: bool) -> str:
    return ";" if case_insensitive else ":"


def _set_env_key(env: dict[str, str], key: str, value: str, *, case_insensitive: bool) -> None:
    if case_insensitive:
        prior = next((k for k in env if k.upper() == key.upper()), None)
        if prior is not None and prior != key:
            del env[prior]
    env[key] = value


def _prepend_env_value(env: dict[str, str], var: str, prefix: str, *, case_insensitive: bool) -> None:
    if not prefix:
        return
    sep = _env_pathsep(case_insensitive=case_insensitive)
    prior_key = next((k for k in env if k.upper() == var.upper()), None) if case_insensitive else var
    existing = env.pop(prior_key, None) if prior_key is not None else None
    env[var] = f"{prefix}{sep}{existing}" if existing else prefix


def _prepend_env_var(env: dict[str, str], var: str, paths: list[Path], *, case_insensitive: bool) -> None:
    if not paths:
        return
    sep = _env_pathsep(case_insensitive=case_insensitive)
    prefix = sep.join(str(p) for p in paths)
    _prepend_env_value(env, var, prefix, case_insensitive=case_insensitive)


def _merge_override_key(env: dict[str, str], key: str, value: str, *, case_insensitive: bool) -> None:
    # Prepend path-list overrides so plugins never wipe host PATH or LD_LIBRARY_PATH.
    if key.upper() in _PATH_LIST_VARS:
        _prepend_env_value(env, key, value, case_insensitive=case_insensitive)
        return
    _set_env_key(env, key, value, case_insensitive=case_insensitive)


def _lib_dir_var(*, case_insensitive: bool) -> str:
    if case_insensitive:
        return "PATH"
    if sys.platform == "darwin":
        return "DYLD_LIBRARY_PATH"
    return "LD_LIBRARY_PATH"


def no_bytecode_enabled() -> bool:
    """Return True when bytecode writing is disabled via Python -B or PYTHONDONTWRITEBYTECODE."""
    return bool(sys.dont_write_bytecode or os.environ.get("PYTHONDONTWRITEBYTECODE"))


def python_subprocess_argv(*args: str, executable: str | None = None) -> list[str]:
    """Build a Python subprocess argv list, forwarding -B whenever bytecode writing is disabled."""
    exe = executable or sys.executable
    flags = ["-B"] if no_bytecode_enabled() else []
    return [exe, *flags, *args]


def clean_shell_env(
    workspace: Path | None = None,
    extra: dict[str, str] | None = None,
    *,
    is_windows: bool | None = None,
) -> dict[str, str]:
    """Build an allowlisted environment so host API keys and secrets never leak to subprocesses."""
    win = _is_windows() if is_windows is None else is_windows
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if win:
            canonical = _WIN_ENV_CANONICAL.get(key.upper())
            if canonical is not None:
                env[canonical] = value
        elif key in _POSIX_ENV_ALLOWLIST or key.startswith("LC_"):
            env[key] = value
    if not env.get("PATH"):
        env["PATH"] = os.defpath
    if not win and not env.get("LANG"):
        env["LANG"] = "C.UTF-8"
    if workspace is not None:
        env["HOME"] = str(workspace)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if no_bytecode_enabled():
        env["PYTHONDONTWRITEBYTECODE"] = "1"
    return merge_env(env, extra, case_insensitive=win)


def merge_env(
    base: dict[str, str],
    overrides: dict[str, str] | None = None,
    *,
    prepend_path: list[Path] | None = None,
    prepend_lib_dir: list[Path] | None = None,
    case_insensitive: bool | None = None,
) -> dict[str, str]:
    """Merge env mappings with Windows case-insensitive dedup and non-destructive path prepends."""
    ci = _is_windows() if case_insensitive is None else case_insensitive
    merged: dict[str, str] = {}
    for key, value in base.items():
        _set_env_key(merged, key, value, case_insensitive=ci)
    if overrides:
        for key, value in overrides.items():
            _merge_override_key(merged, key, value, case_insensitive=ci)
    if prepend_lib_dir:
        _prepend_env_var(merged, _lib_dir_var(case_insensitive=ci), prepend_lib_dir, case_insensitive=ci)
    if prepend_path:
        _prepend_env_var(merged, "PATH", prepend_path, case_insensitive=ci)
    return merged


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _replace_with_retry(src: Path, dst: Path, *, retries: int) -> None:
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            # Transient AV/indexer locks on Windows clear within tens of milliseconds.
            time.sleep(0.01 * (attempt + 1))


def _open_atomic_tmp(tmp: Path, mode: int | None) -> Any:
    if mode is None or _is_windows():
        return tmp.open("w", encoding="utf-8")
    # Set restrictive permissions on creation and via fchmod before writing any secret bytes.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.fchmod(fd, mode)
        return os.fdopen(fd, "w", encoding="utf-8")
    except OSError:
        os.close(fd)
        raise


def write_text_atomic(
    path: Path,
    content: str,
    *,
    retries: int = 5,
    mode: int | None = None,
) -> None:
    """Atomically replace a UTF-8 text file via fsync + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    succeeded = False
    try:
        with _open_atomic_tmp(tmp, mode) as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, path, retries=retries)
        succeeded = True
    finally:
        if not succeeded:
            _safe_unlink(tmp)


def write_json_atomic(
    path: Path,
    payload: dict[str, Any],
    *,
    retries: int = 5,
    mode: int | None = None,
) -> None:
    """Atomically replace a JSON file via fsync + os.replace so readers never see partial writes."""
    write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2), retries=retries, mode=mode)


def read_json(path: Path) -> dict[str, Any] | None:
    """Read a UTF-8 JSON object from disk, returning None when missing or malformed."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def read_log_tail_bounded(path: Path, max_bytes: int = 8192, max_lines: int = 40) -> str:
    """Read at most max_bytes from EOF and return up to the last max_lines lines."""
    if max_bytes <= 0 or max_lines <= 0:
        return ""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - max_bytes))
            chunk = fh.read(max_bytes)
    except OSError:
        return ""
    lines = chunk.decode("utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])


def _try_create_lock(lock_path: Path, token: str) -> bool | None:
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return False
    except OSError:
        return None
    try:
        os.write(fd, f"{token}\n".encode("utf-8"))
    except OSError:
        os.close(fd)
        _safe_unlink(lock_path)
        return None
    os.close(fd)
    return True


def _reap_stale_lock(lock_path: Path, ttl_s: float) -> bool:
    try:
        st = lock_path.stat()
        existing = lock_path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if (time.time() - st.st_mtime) < ttl_s:
        return False
    # Atomic rename prevents two concurrent contenders from unlinking a fresh winner's lock.
    stale_tmp = lock_path.with_name(f".notify.stale.{uuid.uuid4().hex}")
    try:
        os.rename(lock_path, stale_tmp)
    except OSError:
        return False
    try:
        if stale_tmp.read_text(encoding="utf-8").strip() != existing:
            if (time.time() - stale_tmp.stat().st_mtime) < ttl_s:
                os.replace(stale_tmp, lock_path)
                return False
    except OSError:
        pass
    _safe_unlink(stale_tmp)
    return True


def acquire_notify_lock(run_dir: Path, ttl_s: float = 120.0) -> str | None:
    """Atomically claim a token-owned .notify.lock file; reaps locks older than ttl_s."""
    lock_path = run_dir / ".notify.lock"
    token = f"{os.getpid()}-{threading.get_ident()}-{uuid.uuid4().hex}"
    claimed = _try_create_lock(lock_path, token)
    if claimed is True:
        return token
    if claimed is None or not _reap_stale_lock(lock_path, ttl_s):
        return None
    return token if _try_create_lock(lock_path, token) is True else None


def release_notify_lock(run_dir: Path, owner_token: str) -> None:
    """Unlink .notify.lock only when it still holds owner_token."""
    lock_path = run_dir / ".notify.lock"
    try:
        if lock_path.read_text(encoding="utf-8").strip() != owner_token:
            return
    except OSError:
        return
    _safe_unlink(lock_path)


def link_or_copy(
    src: Path,
    dst: Path,
    *,
    allow_hardlink: bool = False,
    prefer_hardlink: bool = False,
) -> str:
    """Stage src at dst preferring symlink (or hardlink on Windows/when preferred), then copy."""
    if dst.exists() or dst.is_symlink():
        raise FileExistsError(f"Destination already exists: {dst}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if prefer_hardlink and allow_hardlink and src.is_file():
        try:
            os.link(src, dst)
            return "hardlink"
        except OSError:
            pass
    try:
        # Cross-drive relpath on Windows raises ValueError; unprivileged symlinks raise OSError.
        rel = os.path.relpath(src.resolve(), start=dst.parent.resolve())
        dst.symlink_to(rel, target_is_directory=src.is_dir())
        return "symlink"
    except (OSError, ValueError, NotImplementedError):
        pass
    if allow_hardlink and src.is_file():
        try:
            os.link(src, dst)
            return "hardlink"
        except OSError:
            pass
    if src.is_dir():
        shutil.copytree(src, dst)
    else:
        shutil.copy2(src, dst)
    return "copy"


def _is_drive_ready(drive: Path) -> bool:
    try:
        return drive.is_dir()
    except OSError:
        return False


def _windows_drive_roots() -> list[Path]:
    listdrives = getattr(os, "listdrives", None)
    if callable(listdrives):
        return [Path(d) for d in listdrives() if _is_drive_ready(Path(d))]
    return [Path(f"{letter}:\\") for letter in string.ascii_uppercase if _is_drive_ready(Path(f"{letter}:\\"))]


def list_folder_roots() -> list[Path]:
    """Return browsable filesystem roots (fixed '/' on POSIX; ready drives on Windows)."""
    if not _is_windows():
        return [Path("/")]
    return _windows_drive_roots()


_MAX_LISTED_FILES = 100


def _classify_visible_entry(entry: Path) -> str | None:
    if entry.name.startswith("."):
        return None
    try:
        if entry.is_dir():
            return "dir"
        if entry.is_file():
            return "file"
    except OSError:
        return None
    return None


def _collect_visible_entries(resolved: Path) -> tuple[list[Path], list[str], bool]:
    subdirs: list[Path] = []
    files: list[str] = []
    for entry in resolved.iterdir():
        kind = _classify_visible_entry(entry)
        if kind == "dir":
            subdirs.append(entry)
        elif kind == "file":
            files.append(entry.name)
    subdirs.sort(key=lambda item: item.name.lower())
    files.sort(key=str.lower)
    truncated = len(files) > _MAX_LISTED_FILES
    return subdirs, files[:_MAX_LISTED_FILES], truncated


def _parent_for_listing(resolved: Path, *, is_windows: bool) -> str | None:
    if resolved.parent != resolved:
        return str(resolved.parent)
    return "" if is_windows else None


def list_directory_entries(path: Path | str | None = None) -> FolderListing:
    """List non-hidden subdirectories and read-only file previews for the folder picker."""
    win = _is_windows()
    is_empty = path is None or (isinstance(path, str) and path == "")
    if win and is_empty:
        roots = list_folder_roots()
        entries = [FolderEntry(name=str(r), path=str(r)) for r in roots]
        return FolderListing(path="", parent=None, folders=entries, is_virtual_root=True)
    if win and isinstance(path, str) and len(path) == 2 and path[0].isalpha() and path[1] == ":":
        # Bare Windows drive specs like "D:" are drive-relative; normalize to drive root "D:\\".
        path = f"{path}\\"
    target = Path("/") if is_empty else Path(path)
    resolved = target.expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"Not a folder: {target}")
    subdirs, files, files_truncated = _collect_visible_entries(resolved)
    return FolderListing(
        path=str(resolved),
        parent=_parent_for_listing(resolved, is_windows=win),
        folders=[FolderEntry(name=entry.name, path=str(entry)) for entry in subdirs],
        files=files,
        files_truncated=files_truncated,
        is_virtual_root=False,
    )


def parse_json_container(value: Any) -> Any:
    """Decode double-encoded JSON object/array strings from OpenAI-compatible tool serializers."""
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if stripped == "null":
        return None
    if not stripped or stripped[0] not in ("{", "["):
        return value
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return value
    return parsed if isinstance(parsed, (dict, list)) else value
