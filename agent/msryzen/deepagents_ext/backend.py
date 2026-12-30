"""L3 virtual shell path rewriting and cross-platform WorkspaceCompositeBackend."""
from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path

from deepagents.backends import CompositeBackend
from deepagents.backends.protocol import (
    BackendProtocol,
    DeleteResult,
    EditResult,
    ExecuteResponse,
    FileInfo,
    GlobResult,
    GrepMatch,
    GrepResult,
    LsResult,
    ReadResult,
    WriteResult,
)

from ..utils import clean_shell_env, kill_process_tree, merge_env
from ._virtual_paths import (
    _HOST_SYSTEM_ROOTS as _HOST_SYSTEM_ROOTS,
)
from ._virtual_paths import (
    _UNSAFE_GLOB_TOKENS as _UNSAFE_GLOB_TOKENS,
)
from ._virtual_paths import (
    detect_unscoped_root_scan,
    is_protected_write_path,
    normalize_extra_roots,
    normalize_host_virtual_path,
    rewrite_virtual_shell_paths,
)
from ._virtual_paths import (
    is_canonical_virtual_path_token as is_canonical_virtual_path_token,
)
from ._virtual_paths import (
    resolve_virtual_path as resolve_virtual_path,
)
from ._virtual_paths import (
    split_raw_shell_words as split_raw_shell_words,
)
from ._virtual_paths import (
    walk_components_in_root as walk_components_in_root,
)

_CREATE_NO_WINDOW = 0x08000000
DEFAULT_EXEC_TIMEOUT = 180
_DEFAULT_EXEC_TIMEOUT = DEFAULT_EXEC_TIMEOUT
_DEFAULT_MAX_OUTPUT_BYTES = 100_000
_STANDARD_GIT_BASH_PATHS: tuple[str, ...] = (
    r"C:\Program Files\Git\usr\bin\bash.exe",
    r"C:\Program Files\Git\bin\bash.exe",
    r"C:\Program Files (x86)\Git\usr\bin\bash.exe",
    r"C:\Program Files (x86)\Git\bin\bash.exe",
)
_CANCEL_POLL_S = 0.05
_CANCEL_SHIELD_WAIT_S = 5.0


def _is_windows() -> bool:
    return os.name == "nt"


def _is_wsl_system32_bash(path_str: str) -> bool:
    norm = path_str.replace("\\", "/").lower()
    return norm.endswith("/windows/system32/bash.exe") or norm.endswith("/system32/bash.exe")


def _user_git_bash_candidates() -> tuple[str, ...]:
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if not local_app:
        return ()
    return (
        f"{local_app}\\Programs\\Git\\usr\\bin\\bash.exe",
        f"{local_app}\\Programs\\Git\\bin\\bash.exe",
    )


def resolve_git_bash() -> str | None:
    """Locate Git Bash on Windows while ignoring WSL's System32/bash.exe."""
    override = os.environ.get("MSRYZEN_BASH", "").strip()
    if override and os.path.isfile(override):
        return override
    for candidate in (*_STANDARD_GIT_BASH_PATHS, *_user_git_bash_candidates()):
        if os.path.isfile(candidate):
            return candidate
    found = shutil.which("bash")
    if found and not _is_wsl_system32_bash(found):
        return found
    return None


def _git_bash_env(ws_root: Path, git_bash: str) -> dict[str, str]:
    """Ensure Git Bash POSIX utilities and active Python precede Windows System32/Store stubs."""
    base = clean_shell_env(ws_root)
    bash_dir = Path(git_bash).parent
    git_root = bash_dir.parent.parent if bash_dir.name.lower() == "bin" and bash_dir.parent.name.lower() == "usr" else bash_dir.parent
    candidates = [Path(sys.executable).parent, bash_dir, git_root / "usr" / "bin", git_root / "mingw64" / "bin"]
    prepend: list[Path] = []
    seen: set[str] = set()
    for folder in candidates:
        key = str(folder).lower()
        if key not in seen and folder.is_dir():
            seen.add(key)
            prepend.append(folder)
    merged = merge_env(base, prepend_path=prepend or None, case_insensitive=_is_windows())
    merged["MSRYZEN_PYTHON"] = Path(sys.executable).as_posix()
    return merged


def _wrap_windows_bash_command(command: str) -> str:
    """Shadow Windows Store python3 stub inside Git Bash so python3 runs the active interpreter."""
    return f'python3() {{ "$MSRYZEN_PYTHON" "$@"; }}; export -f python3; {command}'


def _combine_shell_output(stdout: str | None, stderr: str | None, max_output_bytes: int) -> tuple[str, bool]:
    parts: list[str] = []
    if stdout:
        parts.append(stdout)
    if stderr:
        parts.extend(f"[stderr] {line}" for line in stderr.strip().split("\n"))
    output = "\n".join(parts) if parts else "<no output>"
    raw = output.encode("utf-8")
    if len(raw) > max_output_bytes:
        clipped = raw[:max_output_bytes].decode("utf-8", errors="ignore")
        return f"{clipped}\n\n... Output truncated at {max_output_bytes} bytes.", True
    return output, False


def _format_timeout_response(
    exc: subprocess.TimeoutExpired,
    effective_timeout: int,
    max_output_bytes: int,
) -> ExecuteResponse:
    msg = f"Error: Command timed out after {effective_timeout} seconds."
    raw_out = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
    raw_err = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
    truncated = False
    if raw_out or raw_err:
        partial, truncated = _combine_shell_output(raw_out, raw_err, max_output_bytes)
        msg = f"{msg}\n\nOutput before the timeout:\n{partial}"
    return ExecuteResponse(output=msg, exit_code=124, truncated=truncated)


def _drain_stream(stream: object, chunks: list[str]) -> None:
    read_fn = getattr(stream, "read", None)
    if callable(read_fn):
        data = read_fn()
        if isinstance(data, str) and data:
            chunks.append(data)


def _communicate_cancellable(
    proc: subprocess.Popen[str],
    timeout: int,
    cancel_event: threading.Event | None,
) -> tuple[str, str, bool, bool]:
    out_chunks: list[str] = []
    err_chunks: list[str] = []
    t_out = threading.Thread(target=_drain_stream, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain_stream, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    cancelled = False
    while proc.poll() is None:
        if cancel_event is not None and cancel_event.is_set():
            cancelled = True
            kill_process_tree(proc.pid)
            break
        if time.monotonic() >= deadline:
            timed_out = True
            kill_process_tree(proc.pid)
            break
        time.sleep(_CANCEL_POLL_S)
    try:
        proc.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass
    t_out.join(timeout=2)
    t_err.join(timeout=2)
    return "".join(out_chunks), "".join(err_chunks), timed_out, cancelled


def build_shell_argv_and_env(
    command: str,
    workspace: Path,
    *,
    extra_roots: Mapping[str, Path] | None = None,
) -> tuple[list[str], dict[str, str]]:
    """Build cross-platform shell argv and sanitized env matching WorkspaceCompositeBackend.execute."""
    ws_root = workspace.resolve()
    rewritten = rewrite_virtual_shell_paths(command, ws_root, extra_roots=extra_roots)
    if _is_windows():
        git_bash = resolve_git_bash()
        if git_bash is None:
            raise OSError("Git Bash not found. Install Git for Windows or set MSRYZEN_BASH.")
        return [git_bash, "-c", _wrap_windows_bash_command(rewritten)], _git_bash_env(ws_root, git_bash)
    shell_bin = shutil.which("bash") or "/bin/sh"
    return [shell_bin, "-c", rewritten], clean_shell_env(ws_root)


def _execute_via_git_bash(
    command: str,
    workspace: Path,
    *,
    timeout: int,
    max_output_bytes: int,
    cancel_event: threading.Event | None = None,
) -> ExecuteResponse:
    if not command or not isinstance(command, str):
        return ExecuteResponse(output="Error: Command must be a non-empty string.", exit_code=1, truncated=False)
    if timeout <= 0:
        raise ValueError(f"timeout must be positive, got {timeout}")
    git_bash = resolve_git_bash()
    if git_bash is None:
        return ExecuteResponse(
            output="Error: Git Bash not found. Install Git for Windows or set MSRYZEN_BASH.",
            exit_code=1,
            truncated=False,
        )
    ws_root = workspace.resolve()
    kwargs: dict[str, object] = {
        "cwd": str(ws_root),
        "env": _git_bash_env(ws_root, git_bash),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "shell": False,
    }
    if _is_windows():
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | _CREATE_NO_WINDOW
    wrapped_command = _wrap_windows_bash_command(command)
    try:
        proc = subprocess.Popen([git_bash, "-c", wrapped_command], **kwargs)  # type: ignore[call-overload]  # kwargs built dynamically for Windows flags
    except OSError as exc:
        return ExecuteResponse(output=f"Error executing command: {exc}", exit_code=1, truncated=False)
    stdout, stderr, timed_out, cancelled = _communicate_cancellable(proc, timeout, cancel_event)
    if cancelled:
        return ExecuteResponse(output="Error: Command cancelled.", exit_code=130, truncated=False)
    if timed_out:
        exc = subprocess.TimeoutExpired(cmd=[git_bash, "-c", command], timeout=timeout, output=stdout, stderr=stderr)
        return _format_timeout_response(exc, timeout, max_output_bytes)
    output, truncated = _combine_shell_output(stdout, stderr, max_output_bytes)
    if proc.returncode != 0:
        output = f"{output.rstrip()}\n\nExit code: {proc.returncode}"
    return ExecuteResponse(output=output, exit_code=proc.returncode, truncated=truncated)


def _dedupe_root_entries(result: LsResult) -> LsResult:
    if result.error or not result.entries:
        return result
    seen: set[str] = set()
    unique: list[FileInfo] = []
    for entry in result.entries:
        raw_path = entry.get("path", "")
        norm = raw_path.rstrip("/") or "/"
        if norm in seen:
            continue
        seen.add(norm)
        if entry.get("is_dir") and not raw_path.endswith("/"):
            entry = {**entry, "path": f"{raw_path}/"}
        unique.append(entry)
    unique.sort(key=lambda item: item.get("path", ""))
    return LsResult(entries=unique)


def _dedupe_glob_result(result: GlobResult) -> GlobResult:
    if result.error or not result.matches:
        return result
    seen: set[str] = set()
    unique: list[FileInfo] = []
    for entry in result.matches:
        path = entry.get("path", "")
        if path in seen:
            continue
        seen.add(path)
        unique.append(entry)
    return GlobResult(matches=unique)


def _dedupe_grep_result(result: GrepResult) -> GrepResult:
    if result.error or not result.matches:
        return result
    seen: set[tuple[str, int, str]] = set()
    unique: list[GrepMatch] = []
    for match in result.matches:
        key = (match.get("path", ""), int(match.get("line", 0)), match.get("text", ""))
        if key in seen:
            continue
        seen.add(key)
        unique.append(match)
    return GrepResult(matches=unique)


class WorkspaceCompositeBackend(CompositeBackend):
    """Wrap CompositeBackend with virtual path rewriting and Windows Git Bash execution."""

    def __init__(
        self,
        *,
        workspace: Path,
        default: BackendProtocol,
        routes: dict[str, BackendProtocol],
        extra_roots: Mapping[str, Path] | None = None,
        artifacts_root: str = "/.msryzen",
    ) -> None:
        super().__init__(default=default, routes=routes, artifacts_root=artifacts_root)
        self._workspace = workspace
        self._ws_root_str = workspace.resolve().as_posix().rstrip("/")
        self._extra_roots = dict(extra_roots) if extra_roots else None
        self._norm_extra = normalize_extra_roots(extra_roots)

    def _norm_read_path(self, path: str) -> str:
        norm, _ = normalize_host_virtual_path(path, self._ws_root_str, self._norm_extra, allow_extra=True)
        return norm

    def _norm_write_path(self, path: str) -> tuple[str, str | None]:
        norm, stripped = normalize_host_virtual_path(path, self._ws_root_str, self._norm_extra, allow_extra=False)
        if stripped and is_protected_write_path(norm):
            return norm, f"Permission denied: writes to protected path '{norm}' are not allowed."
        extra_norm, matched_extra = normalize_host_virtual_path(
            path, "", self._norm_extra, allow_extra=True
        )
        if matched_extra:
            return extra_norm, f"Permission denied: writes to read-only mounted path '{extra_norm}' are not allowed."
        return norm, None

    def _is_missing_runs_dir(self, path: str) -> bool:
        return path.rstrip("/") == "/runs" and not (self._workspace / "runs").exists()

    def ls(self, path: str) -> LsResult:
        norm = self._norm_read_path(path)
        if self._is_missing_runs_dir(norm):
            return LsResult(entries=[])
        res = super().ls(norm)
        return _dedupe_root_entries(res) if norm == "/" else res

    async def als(self, path: str) -> LsResult:
        norm = self._norm_read_path(path)
        if self._is_missing_runs_dir(norm):
            return LsResult(entries=[])
        res = await super().als(norm)
        return _dedupe_root_entries(res) if norm == "/" else res

    def read(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return super().read(self._norm_read_path(file_path), offset=offset, limit=limit)

    async def aread(self, file_path: str, offset: int = 0, limit: int = 2000) -> ReadResult:
        return await super().aread(self._norm_read_path(file_path), offset=offset, limit=limit)

    def write(self, file_path: str, content: str) -> WriteResult:
        norm, err = self._norm_write_path(file_path)
        return WriteResult(error=err) if err else super().write(norm, content)

    async def awrite(self, file_path: str, content: str) -> WriteResult:
        norm, err = self._norm_write_path(file_path)
        return WriteResult(error=err) if err else await super().awrite(norm, content)

    def edit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        norm, err = self._norm_write_path(file_path)
        return EditResult(error=err) if err else super().edit(norm, old_string, new_string, replace_all=replace_all)

    async def aedit(self, file_path: str, old_string: str, new_string: str, replace_all: bool = False) -> EditResult:
        norm, err = self._norm_write_path(file_path)
        return EditResult(error=err) if err else await super().aedit(norm, old_string, new_string, replace_all=replace_all)

    def delete(self, file_path: str) -> DeleteResult:
        norm, err = self._norm_write_path(file_path)
        return DeleteResult(error=err) if err else super().delete(norm)

    async def adelete(self, file_path: str) -> DeleteResult:
        norm, err = self._norm_write_path(file_path)
        return DeleteResult(error=err) if err else await super().adelete(norm)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        norm = self._norm_read_path(path) if path is not None else None
        return _dedupe_glob_result(super().glob(pattern, norm))

    async def aglob(self, pattern: str, path: str | None = None) -> GlobResult:
        norm = self._norm_read_path(path) if path is not None else None
        return _dedupe_glob_result(await super().aglob(pattern, norm))

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        ignore_case: bool = False,
    ) -> GrepResult:
        norm = self._norm_read_path(path) if path is not None else None
        res = super().grep(pattern, norm, glob, max_count=max_count, ignore_case=ignore_case)
        return _dedupe_grep_result(res)

    async def agrep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        ignore_case: bool = False,
    ) -> GrepResult:
        norm = self._norm_read_path(path) if path is not None else None
        res = await super().agrep(pattern, norm, glob, max_count=max_count, ignore_case=ignore_case)
        return _dedupe_grep_result(res)

    def _effective_timeout(self, timeout: int | None) -> int:
        if timeout is not None:
            return timeout
        default_timeout = getattr(self.default, "_default_timeout", _DEFAULT_EXEC_TIMEOUT)
        return int(default_timeout) if isinstance(default_timeout, int) else _DEFAULT_EXEC_TIMEOUT

    def _max_output_bytes(self) -> int:
        limit = getattr(self.default, "_max_output_bytes", _DEFAULT_MAX_OUTPUT_BYTES)
        return int(limit) if isinstance(limit, int) else _DEFAULT_MAX_OUTPUT_BYTES

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        if blocked := detect_unscoped_root_scan(command):
            return ExecuteResponse(output=blocked, exit_code=126, truncated=False)
        rewritten = rewrite_virtual_shell_paths(command, self._workspace, extra_roots=self._extra_roots)
        if _is_windows():
            return _execute_via_git_bash(
                rewritten,
                self._workspace,
                timeout=self._effective_timeout(timeout),
                max_output_bytes=self._max_output_bytes(),
            )
        return super().execute(rewritten, timeout=timeout)

    async def aexecute(
        self,
        command: str,
        *,
        timeout: int | None = None,
    ) -> ExecuteResponse:
        if blocked := detect_unscoped_root_scan(command):
            return ExecuteResponse(output=blocked, exit_code=126, truncated=False)
        rewritten = await asyncio.to_thread(
            rewrite_virtual_shell_paths,
            command,
            self._workspace,
            self._extra_roots,
        )
        if not _is_windows():
            return await super().aexecute(rewritten, timeout=timeout)
        cancel_event = threading.Event()
        task = asyncio.create_task(
            asyncio.to_thread(
                _execute_via_git_bash,
                rewritten,
                self._workspace,
                timeout=self._effective_timeout(timeout),
                max_output_bytes=self._max_output_bytes(),
                cancel_event=cancel_event,
            )
        )
        try:
            return await task
        except asyncio.CancelledError:
            cancel_event.set()
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=_CANCEL_SHIELD_WAIT_S)
            except (TimeoutError, asyncio.CancelledError):
                pass
            raise
