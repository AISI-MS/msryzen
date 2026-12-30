"""L3 three-tier HITL approval policy and workspace-confined read-only shell classifier."""
from __future__ import annotations

import shlex
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal, cast

from langchain.agents.middleware import InterruptOnConfig
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.tools import BaseTool

from .backend import (
    _HOST_SYSTEM_ROOTS,
    _UNSAFE_GLOB_TOKENS,
    is_canonical_virtual_path_token,
    normalize_extra_roots,
    resolve_virtual_path,
    split_raw_shell_words,
    walk_components_in_root,
)
from .mcp_tools import extract_mcp_annotations
from .memory_policy import is_memory_write_path

ApprovalMode = Literal["ask", "auto", "yolo"]
DEFAULT_APPROVAL_MODE: ApprovalMode = "auto"

_VALID_MODES: frozenset[str] = frozenset({"ask", "auto", "yolo"})

READ_ONLY_COMMANDS: frozenset[str] = frozenset({
    "basename", "cat", "cd", "cut", "df", "diff", "dirname", "du", "echo", "file",
    "find", "grep", "head", "ls", "md5sum", "pwd", "readlink", "realpath", "rg",
    "sha256sum", "sort", "stat", "tail", "tr", "tree", "uniq", "wc", "which",
})

# Reject unquoted `~` so tilde expansion cannot silently read outside the workspace.
_UNQUOTED_FORBIDDEN: frozenset[str] = frozenset("<>()`${}~\n\r\x00")
_DOUBLE_QUOTED_FORBIDDEN: frozenset[str] = frozenset("`$\n\r\x00")
_SINGLE_QUOTED_FORBIDDEN: frozenset[str] = frozenset("\n\r\x00")
_OPERATOR_BOUNDARIES: frozenset[str] = frozenset(" \t;|&")
_BENIGN_REDIRECTS: tuple[str, ...] = ("2>/dev/null", "2>&1")

_FIND_FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "-delete", "-exec", "-ok", "-fprint", "-fls", "-follow", "-files0-from",
)
_NON_PATH_COMMANDS: frozenset[str] = frozenset({"basename", "dirname", "echo", "pwd", "tr"})
_GREP_BOOL_SHORT_FLAGS: frozenset[str] = frozenset("EFGPIaivwxcLlhHnboqrsuZz")
_RG_BOOL_SHORT_FLAGS: frozenset[str] = frozenset("FHPQSabcilnopqsuvwxz")
# Only include required-argument flags here; optional-argument flags never consume the next token.
_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "cut": frozenset({
        "-b", "-c", "-d", "-f", "--bytes", "--characters", "--delimiter", "--fields", "--output-delimiter",
    }),
    "df": frozenset({"-B", "--block-size", "-t", "--type", "-x", "--exclude-type"}),
    "diff": frozenset({"-U", "-C", "-I", "-x", "--ignore-matching-lines", "--exclude"}),
    "du": frozenset({"-d", "--max-depth", "-B", "--block-size", "--exclude"}),
    "grep": frozenset({
        "-e", "--regexp", "-A", "-B", "-C", "-m",
        "--max-count", "--after-context", "--before-context", "--context",
    }),
    "head": frozenset({"-n", "-c", "--lines", "--bytes"}),
    "ls": frozenset({
        "-I", "--ignore", "-w", "--width", "--sort", "--time",
        "--time-style", "--format", "--block-size",
    }),
    "rg": frozenset({
        "-e", "--regexp", "-r", "--replace", "-A", "-B", "-C", "-m",
        "--max-count", "--after-context", "--before-context", "--context",
        "-g", "--glob", "-t", "--type", "-T", "--type-not", "--max-depth", "-j",
    }),
    "sort": frozenset({"-k", "-t", "-S", "--key", "--field-separator", "--buffer-size"}),
    "stat": frozenset({"-c", "--format", "--printf"}),
    "tail": frozenset({"-n", "-c", "--lines", "--bytes"}),
    "tree": frozenset({"-L", "-P", "-I"}),
    "uniq": frozenset({"-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"}),
}


@dataclass(frozen=True)
class ShellSegment:
    """Single command segment and the chain operator following it."""

    text: str
    next_op: str | None


@dataclass(frozen=True)
class _PathContext:
    workspace: Path | None
    cwds: tuple[Path, ...]
    chain_entry_cwds: tuple[Path, ...]
    virtual_cwd: PurePosixPath
    extra_roots: Mapping[str, Path] | None
    prev_op: str | None = None


def _benign_redirect_len(command: str, idx: int) -> int:
    if idx > 0 and command[idx - 1] not in _OPERATOR_BOUNDARIES:
        return 0
    for token in _BENIGN_REDIRECTS:
        end = idx + len(token)
        if command.startswith(token, idx) and (end == len(command) or command[end] in _OPERATOR_BOUNDARIES):
            return len(token)
    return 0


def _operator_len(command: str, idx: int) -> int:
    ch = command[idx]
    if ch == ";":
        return 1
    if ch == "|":
        if command.startswith("|&", idx):
            return -1
        return 2 if command.startswith("||", idx) else 1
    if ch == "&":
        return 2 if command.startswith("&&", idx) else -1
    return 0


def _consume_quoted(ch: str, quote: str, escaped: bool) -> tuple[str | None, bool, bool]:
    if escaped:
        return quote, False, ch not in _SINGLE_QUOTED_FORBIDDEN
    if quote == "'":
        if ch in _SINGLE_QUOTED_FORBIDDEN:
            return quote, False, False
        return (None if ch == "'" else quote), False, True
    if ch in _DOUBLE_QUOTED_FORBIDDEN:
        return quote, False, False
    if ch == "\\":
        return quote, True, True
    return (None if ch == '"' else quote), False, True


def _consume_unquoted(
    command: str,
    idx: int,
    buf: list[str],
    segments: list[ShellSegment],
) -> tuple[int, str | None, bool, bool]:
    if redir_len := _benign_redirect_len(command, idx):
        buf.append(" ")
        return idx + redir_len, None, False, True
    if op_len := _operator_len(command, idx):
        part = "".join(buf).strip()
        if op_len < 0 or not part:
            return idx, None, False, False
        segments.append(ShellSegment(part, command[idx : idx + op_len]))
        buf.clear()
        return idx + op_len, None, False, True
    ch = command[idx]
    if ch in _UNQUOTED_FORBIDDEN:
        return idx, None, False, False
    buf.append(ch)
    quote = ch if ch in ("'", '"') else None
    return idx + 1, quote, ch == "\\", True


def split_shell_segments(command: str) -> list[ShellSegment] | None:
    """Split a shell line on unquoted |, &&, ||, ; while preserving chain operators and rejecting redirects."""
    segments: list[ShellSegment] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    i = 0

    while i < len(command):
        ch = command[i]
        if quote is not None:
            quote, escaped, ok = _consume_quoted(ch, quote, escaped)
            if not ok:
                return None
            buf.append(ch)
            i += 1
        elif escaped:
            if ch in _SINGLE_QUOTED_FORBIDDEN:
                return None
            buf.append(ch)
            escaped = False
            i += 1
        else:
            i, quote, escaped, ok = _consume_unquoted(command, i, buf, segments)
            if not ok:
                return None

    tail = "".join(buf).strip()
    if quote is not None or escaped or not tail:
        return None
    segments.append(ShellSegment(tail, None))
    return segments


def _options_before_double_dash(args: list[str]) -> list[str]:
    return args[: args.index("--")] if "--" in args else args


def _matches_forbidden_long_flag(
    arg: str,
    forbidden: tuple[str, ...],
    *,
    allowed_exact: frozenset[str] = frozenset(),
) -> bool:
    """Match exact or GNU getopt_long prefix abbreviations of forbidden long options."""
    if not arg.startswith("--"):
        return False
    opt = arg.split("=", 1)[0]
    if len(opt) < 3 or opt in allowed_exact:
        return False
    return any(name.startswith(opt) for name in forbidden)


def _has_flag(
    arg: str,
    *,
    short: tuple[str, ...] = (),
    long: tuple[str, ...] = (),
    allowed_exact: frozenset[str] = frozenset(),
) -> bool:
    if arg.startswith("--"):
        return _matches_forbidden_long_flag(arg, long, allowed_exact=allowed_exact)
    if arg.startswith("-") and len(arg) > 1:
        return any(flag in arg[1:] for flag in short)
    return False


def _find_paths_start(args: list[str]) -> int | None:
    idx = 0
    while idx < len(args) and args[idx] == "-P":
        idx += 1
    if idx < len(args) and args[idx] == "--":
        idx += 1
    if idx < len(args) and (args[idx].startswith("-") or args[idx] in ("(", "!", ",")):
        return None
    return idx


def _is_find_read_only(args: list[str]) -> bool:
    if _find_paths_start(args) is None:
        return False
    for arg in args:
        if arg.startswith(_FIND_FORBIDDEN_PREFIXES):
            return False
        if (
            arg.startswith("-")
            and len(arg) > 1
            and set(arg[1:]).issubset({"H", "L", "P"})
            and ("L" in arg or "H" in arg)
        ):
            return False
    return True


def _is_rg_read_only(args: list[str]) -> bool:
    long_bad = ("--pre", "--follow", "--ignore-file", "--file")
    return not any(_has_flag(arg, short=("L", "f"), long=long_bad) for arg in _options_before_double_dash(args))


def _is_grep_read_only(args: list[str]) -> bool:
    long_bad = ("--file", "--exclude-from", "--dereference-recursive", "--dereference")
    allowed = frozenset({"--exclude"})
    return not any(
        _has_flag(arg, short=("f", "R"), long=long_bad, allowed_exact=allowed)
        for arg in _options_before_double_dash(args)
    )


def _is_file_read_only(args: list[str]) -> bool:
    long_bad = ("--files-from", "--magic-file", "--dereference")
    return not any(_has_flag(arg, short=("f", "m", "L"), long=long_bad) for arg in _options_before_double_dash(args))


def _is_tree_read_only(args: list[str]) -> bool:
    return not any(_has_flag(arg, short=("o", "l"), long=("--fromfile",)) for arg in _options_before_double_dash(args))


def _is_sort_read_only(args: list[str]) -> bool:
    long_bad = ("--output", "--compress-program", "--files0-from", "--random-source")
    return not any(_has_flag(arg, short=("o",), long=long_bad) for arg in _options_before_double_dash(args))


def _is_du_read_only(args: list[str]) -> bool:
    long_bad = ("--files0-from", "--dereference", "--dereference-args", "--exclude-from")
    allowed = frozenset({"--exclude"})
    return not any(
        _has_flag(arg, short=("L", "H", "D", "X"), long=long_bad, allowed_exact=allowed)
        for arg in _options_before_double_dash(args)
    )


def _is_wc_read_only(args: list[str]) -> bool:
    long_bad = ("--files0-from", "--dereference")
    return not any(_has_flag(arg, long=long_bad) for arg in _options_before_double_dash(args))


def _is_checksum_read_only(args: list[str]) -> bool:
    return not any(_has_flag(arg, short=("c",), long=("--check",)) for arg in _options_before_double_dash(args))


def _is_deref_free(args: list[str]) -> bool:
    long_bad = ("--dereference", "--dereference-command-line", "--dereference-command-line-symlink-to-dir")
    return not any(_has_flag(arg, short=("L", "H"), long=long_bad) for arg in _options_before_double_dash(args))


def _is_diff_read_only(args: list[str]) -> bool:
    long_bad = ("--from-file", "--to-file", "--exclude-from", "--recursive")
    allowed = frozenset({"--exclude"})
    return not any(
        _has_flag(arg, short=("X", "r"), long=long_bad, allowed_exact=allowed)
        for arg in _options_before_double_dash(args)
    )


def _is_uniq_read_only(args: list[str]) -> bool:
    """Reject uniq invocations with an output file (second positional argument)."""
    positionals = 0
    skip_next = False
    after_double_dash = False
    value_flags = _VALUE_FLAGS["uniq"]
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if after_double_dash or not arg.startswith("-") or arg == "-":
            positionals += 1
            if positionals > 1:
                return False
            continue
        if arg == "--":
            after_double_dash = True
        elif arg in value_flags:
            skip_next = True
    return True


_ARG_VALIDATORS: dict[str, Callable[[list[str]], bool]] = {
    "diff": _is_diff_read_only,
    "du": _is_du_read_only,
    "file": _is_file_read_only,
    "find": _is_find_read_only,
    "grep": _is_grep_read_only,
    "ls": _is_deref_free,
    "md5sum": _is_checksum_read_only,
    "rg": _is_rg_read_only,
    "sha256sum": _is_checksum_read_only,
    "sort": _is_sort_read_only,
    "stat": _is_deref_free,
    "tree": _is_tree_read_only,
    "uniq": _is_uniq_read_only,
    "wc": _is_wc_read_only,
}


def _extract_positional_paths(
    arg_pairs: list[tuple[str, str]],
    value_flags: frozenset[str],
) -> list[tuple[str, str]]:
    paths: list[tuple[str, str]] = []
    skip_next = False
    after_double_dash = False
    for raw, arg in arg_pairs:
        if skip_next:
            skip_next = False
            continue
        if not after_double_dash and arg == "--":
            after_double_dash = True
            continue
        if not after_double_dash and arg.startswith("-"):
            skip_next = arg in value_flags
            continue
        if arg != "-":
            paths.append((raw, arg))
    return paths


def _classify_grep_flag(cmd: str, arg: str, value_flags: frozenset[str]) -> tuple[bool, bool]:
    if arg.startswith("--"):
        opt = arg.split("=", 1)[0]
        if cmd == "rg" and len(opt) >= 3 and "--files".startswith(opt):
            return True, False
        if len(opt) >= 3 and "--regexp".startswith(opt):
            return True, arg == "--regexp"
        return False, arg in value_flags
    bool_flags = _RG_BOOL_SHORT_FLAGS if cmd == "rg" else _GREP_BOOL_SHORT_FLAGS
    short_chars = arg[1:]
    for idx, ch in enumerate(short_chars):
        if ch == "e":
            return True, idx == len(short_chars) - 1
        if ch not in bool_flags:
            break
    return False, arg in value_flags


def _extract_grep_paths(
    cmd: str,
    arg_pairs: list[tuple[str, str]],
    value_flags: frozenset[str],
) -> list[tuple[str, str]]:
    positionals: list[tuple[str, str]] = []
    all_paths = False
    skip_next = False
    after_double_dash = False
    for raw, arg in arg_pairs:
        if skip_next:
            skip_next = False
            continue
        if not after_double_dash and arg == "--":
            after_double_dash = True
            continue
        if not after_double_dash and arg.startswith("-"):
            explicit, skip_next = _classify_grep_flag(cmd, arg, value_flags)
            all_paths = all_paths or explicit
            continue
        positionals.append((raw, arg))
    raw_paths = positionals if all_paths else positionals[1:]
    return [(raw, val) for raw, val in raw_paths if val != "-"]


def _extract_find_paths(arg_pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    start = _find_paths_start([val for _, val in arg_pairs])
    if start is None:
        return []
    paths: list[tuple[str, str]] = []
    for raw, arg in arg_pairs[start:]:
        if arg.startswith("-") or arg in ("(", "!", ","):
            break
        paths.append((raw, arg))
    return paths


def _segment_path_operands(cmd: str, arg_pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    if cmd in _NON_PATH_COMMANDS:
        return []
    if cmd == "find":
        return _extract_find_paths(arg_pairs)
    if cmd in ("grep", "rg"):
        return _extract_grep_paths(cmd, arg_pairs, _VALUE_FLAGS[cmd])
    if cmd == "which":
        return [
            (raw, val)
            for raw, val in arg_pairs
            if not val.startswith("-") and (val.startswith(("/", "~")) or ".." in val.replace("\\", "/").split("/"))
        ]
    return _extract_positional_paths(arg_pairs, _VALUE_FLAGS.get(cmd, frozenset()))


def _walk_virtual_segments(parts: list[str], initial: list[str]) -> PurePosixPath | None:
    stack = list(initial)
    for part in parts:
        if not part or part == ".":
            continue
        if part == "..":
            if not stack:
                return None
            stack.pop()
            continue
        stack.append(part)
    return PurePosixPath("/", *stack)


def _match_prefix(rel: str, prefixes: tuple[str, ...]) -> str | None:
    for prefix in prefixes:
        if rel == prefix:
            return ""
        if rel.startswith(f"{prefix}/"):
            tail = rel[len(prefix) + 1 :]
            return None if tail.startswith("/") else tail
    return None


def _resolve_lexical_virtual_path(
    raw: str,
    virtual_cwd: PurePosixPath,
    extra_prefixes: tuple[str, ...],
) -> PurePosixPath | None:
    if not raw or "\x00" in raw or raw.startswith("~") or any(tok in raw for tok in _UNSAFE_GLOB_TOKENS):
        return None
    norm_raw = raw.replace("\\", "/")
    if norm_raw.startswith("/"):
        if norm_raw.startswith("//") or len(norm_raw) == 1:
            return None
        rel = norm_raw[1:]
        matched_tail = _match_prefix(rel, extra_prefixes)
        if matched_tail is not None:
            return _walk_virtual_segments(matched_tail.split("/"), [])
        first = rel.split("/", 1)[0]
        if first in (".", "..") or first in _HOST_SYSTEM_ROOTS:
            return None
        return _walk_virtual_segments(rel.split("/"), [])
    base_parts = [p for p in virtual_cwd.parts if p != "/"]
    return _walk_virtual_segments(norm_raw.split("/"), base_parts)


def _resolve_absolute_cd_target(target: str, norm: str, ws_root: Path, cwd: Path) -> Path | None:
    if norm.startswith("//") or len(norm) == 1:
        return None
    rel = norm[1:]
    first = rel.split("/", 1)[0]
    if first in (".", ".."):
        return None
    if first not in _HOST_SYSTEM_ROOTS and ((ws_root / first).exists() or (ws_root / first).is_symlink()):
        parts = [p for p in rel.split("/") if p and p != "."]
        return walk_components_in_root(ws_root, parts, ws_root)
    resolved = resolve_virtual_path(target, ws_root, cwd=cwd)
    if resolved is not None and Path(target).is_relative_to(ws_root):
        tail_parts = list(Path(target).relative_to(ws_root).parts)
        return walk_components_in_root(ws_root, tail_parts, ws_root)
    return resolved


def _resolve_cd_target(target: str, ws_root: Path, cwd: Path) -> Path | None:
    norm = target.replace("\\", "/")
    if norm.startswith("/"):
        resolved = _resolve_absolute_cd_target(target, norm, ws_root, cwd)
    else:
        parts = [p for p in norm.split("/") if p and p != "."]
        resolved = walk_components_in_root(cwd, parts, ws_root)
    if resolved is None or not resolved.is_relative_to(ws_root) or not resolved.is_dir():
        return None
    return resolved


def _validate_cd(
    arg_pairs: list[tuple[str, str]],
    seg: ShellSegment,
    ctx: _PathContext,
) -> _PathContext | None:
    # Require a concrete workspace, `&&` chaining, no subshell/or-fallback entry, and real directories inside workspace.
    if ctx.workspace is None or seg.next_op != "&&" or ctx.prev_op in ("|", "||") or len(arg_pairs) != 1:
        return None
    raw, target = arg_pairs[0]
    if (
        target.startswith(("-", "~"))
        or ".." in target.replace("\\", "/").split("/")
        or any(ch in target for ch in "*?[")
    ):
        return None
    if target.startswith("/") and not is_canonical_virtual_path_token(raw):
        return None
    next_list: list[Path] = []
    for cwd in ctx.cwds:
        resolved = _resolve_cd_target(target, ctx.workspace, cwd)
        if resolved is None:
            return None
        if resolved not in next_list:
            next_list.append(resolved)
    # Keep pre-cd chain_entry_cwds so subsequent `;`/`||` commands stay validated if `cd` fails at runtime.
    return _PathContext(
        ctx.workspace,
        tuple(next_list),
        ctx.chain_entry_cwds,
        ctx.virtual_cwd,
        ctx.extra_roots,
        prev_op=seg.next_op,
    )


def _operand_in_bounds(raw: str, operand: str, ctx: _PathContext) -> bool:
    if operand.startswith("/") and not is_canonical_virtual_path_token(raw):
        return False
    if any(tok in operand for tok in _UNSAFE_GLOB_TOKENS):
        return False
    if ctx.workspace is not None:
        return all(
            resolve_virtual_path(operand, ctx.workspace, cwd=cwd, extra_roots=ctx.extra_roots) is not None
            for cwd in ctx.cwds
        )
    extra_prefixes = tuple(prefix for prefix, _ in normalize_extra_roots(ctx.extra_roots))
    return _resolve_lexical_virtual_path(operand, ctx.virtual_cwd, extra_prefixes) is not None


def _tokenize_segment(segment: str) -> list[tuple[str, str]] | None:
    raw_words = split_raw_shell_words(segment)
    if not raw_words:
        return None
    pairs: list[tuple[str, str]] = []
    for raw in raw_words:
        try:
            unquoted = shlex.split(raw, posix=True)
        except ValueError:
            return None
        if len(unquoted) != 1:
            return None
        pairs.append((raw, unquoted[0]))
    return pairs


def _advance_read_only_segment(seg: ShellSegment, ctx: _PathContext) -> _PathContext | None:
    pairs = _tokenize_segment(seg.text)
    if not pairs or pairs[0][1] not in READ_ONLY_COMMANDS:
        return None
    cmd, arg_pairs = pairs[0][1], pairs[1:]
    validator = _ARG_VALIDATORS.get(cmd)
    if validator is not None and not validator([val for _, val in arg_pairs]):
        return None
    if cmd == "cd":
        return _validate_cd(arg_pairs, seg, ctx)
    if not all(_operand_in_bounds(raw, val, ctx) for raw, val in _segment_path_operands(cmd, arg_pairs)):
        return None
    if seg.next_op in (";", "||"):
        merged = tuple(dict.fromkeys((*ctx.cwds, *ctx.chain_entry_cwds)))
        return _PathContext(ctx.workspace, merged, merged, ctx.virtual_cwd, ctx.extra_roots, prev_op=seg.next_op)
    return _PathContext(ctx.workspace, ctx.cwds, ctx.chain_entry_cwds, ctx.virtual_cwd, ctx.extra_roots, prev_op=seg.next_op)


def is_read_only_shell(
    command: str,
    workspace: Path | None = None,
    *,
    extra_roots: Mapping[str, Path] | None = None,
) -> bool:
    """Return True only when every segment of command is read-only and stays inside workspace bounds."""
    if not isinstance(command, str) or not command.strip():
        return False
    segments = split_shell_segments(command)
    if not segments:
        return False
    resolved_ws = workspace.resolve() if workspace is not None else None
    initial_cwds = (resolved_ws,) if resolved_ws is not None else ()
    ctx: _PathContext | None = _PathContext(
        resolved_ws,
        initial_cwds,
        initial_cwds,
        PurePosixPath("/"),
        extra_roots,
        prev_op=None,
    )
    for seg in segments:
        if ctx is None:
            return False
        ctx = _advance_read_only_segment(seg, ctx)
    return ctx is not None


def read_approval_mode(
    config: Mapping[str, Any] | None,
    *,
    default_mode: ApprovalMode = DEFAULT_APPROVAL_MODE,
) -> ApprovalMode:
    """Resolve approval_mode from RunnableConfig, failing closed to 'ask' on invalid values."""
    if not isinstance(config, Mapping):
        return default_mode
    configurable = config.get("configurable")
    raw = configurable.get("approval_mode") if isinstance(configurable, Mapping) else None
    if raw is None:
        metadata = config.get("metadata")
        raw = metadata.get("approval_mode") if isinstance(metadata, Mapping) else None
    if raw is None:
        return default_mode
    if isinstance(raw, str) and raw in _VALID_MODES:
        return cast("ApprovalMode", raw)
    # Fail closed so a typo or unrecognized mode never silently loosens approval.
    return "ask"


def should_interrupt_execute(
    request: ToolCallRequest,
    *,
    workspace: Path | None = None,
    extra_roots: Mapping[str, Path] | None = None,
    skip_execute: Callable[[ToolCallRequest], bool] | None = None,
    default_mode: ApprovalMode = DEFAULT_APPROVAL_MODE,
) -> bool:
    """HITL predicate for the execute tool with optional injected skip predicate."""
    if skip_execute is not None and skip_execute(request):
        return False
    args = request.tool_call.get("args")
    command = args.get("command") if isinstance(args, Mapping) else None
    mode = read_approval_mode(request.runtime.config, default_mode=default_mode)
    if mode == "yolo":
        return False
    if mode == "ask":
        return True
    return not (isinstance(command, str) and is_read_only_shell(command, workspace=workspace, extra_roots=extra_roots))


def should_interrupt_run_tool(
    request: ToolCallRequest,
    *,
    default_mode: ApprovalMode = DEFAULT_APPROVAL_MODE,
) -> bool:
    """HITL predicate for run_tool (workspace-confined inputs and isolated runs/ output)."""
    return read_approval_mode(request.runtime.config, default_mode=default_mode) == "ask"


def should_interrupt_install_user_plugin(request: ToolCallRequest) -> bool:
    """Always require explicit human approval before registering a persistent user plugin."""
    return bool(request) or True


def should_interrupt_install_tool(
    request: ToolCallRequest,
    *,
    default_mode: ApprovalMode = DEFAULT_APPROVAL_MODE,
) -> bool:
    """Require approval in ask/auto modes before downloading a built-in plugin archive."""
    return read_approval_mode(request.runtime.config, default_mode=default_mode) != "yolo"


def should_interrupt_propose_user_skill(request: ToolCallRequest) -> bool:
    """Always require explicit human approval before promoting a persistent user skill."""
    return bool(request) or True


def should_interrupt_memory_write(
    request: ToolCallRequest,
    *,
    default_mode: ApprovalMode = DEFAULT_APPROVAL_MODE,
) -> bool:
    """Require approval in ask/auto modes before mutating global /memories/ preferences."""
    args = request.tool_call.get("args")
    raw_path = (args.get("file_path") or args.get("path")) if isinstance(args, Mapping) else None
    if not is_memory_write_path(raw_path):
        return False
    return read_approval_mode(request.runtime.config, default_mode=default_mode) != "yolo"


def should_interrupt_mcp_tool(
    request: ToolCallRequest, *, read_only_hint: bool | None, destructive_hint: bool | None, default_mode: ApprovalMode = DEFAULT_APPROVAL_MODE,
) -> bool:
    """HITL predicate for external MCP tools enforcing fail-closed three-tier approval."""
    mode = read_approval_mode(request.runtime.config, default_mode=default_mode)
    if mode == "yolo":
        return False
    if mode == "ask":
        return True
    # Fail closed in auto mode unless the tool explicitly declares read-only and non-destructive.
    return not (read_only_hint is True and destructive_hint is not True)


def _make_mcp_interrupt_rule(
    tool: BaseTool,
    default_mode: ApprovalMode,
    existing: InterruptOnConfig | None = None,
) -> InterruptOnConfig:
    ro_hint, dest_hint = extract_mcp_annotations(tool)
    prev_when = existing.get("when") if existing is not None else None

    def _when_mcp(request: ToolCallRequest) -> bool:
        prev = bool(prev_when(request)) if callable(prev_when) else (existing is not None)
        return prev or should_interrupt_mcp_tool(
            request,
            read_only_hint=ro_hint,
            destructive_hint=dest_hint,
            default_mode=default_mode,
        )

    return {"allowed_decisions": ["approve", "edit", "reject"], "when": _when_mcp}


def build_interrupt_on(
    mode: ApprovalMode = DEFAULT_APPROVAL_MODE,
    *,
    workspace: Path | None = None,
    extra_roots: Mapping[str, Path] | None = None,
    skip_execute: Callable[[ToolCallRequest], bool] | None = None,
    mcp_tools: Sequence[BaseTool] = (),
) -> dict[str, InterruptOnConfig]:
    """Build HumanInTheLoopMiddleware interrupt_on rules decoupled from middleware state."""
    resolved_default: ApprovalMode = mode if mode in _VALID_MODES else "ask"

    def _when_execute(request: ToolCallRequest) -> bool:
        return should_interrupt_execute(
            request, workspace=workspace, extra_roots=extra_roots, skip_execute=skip_execute, default_mode=resolved_default
        )

    def _when_run_tool(request: ToolCallRequest) -> bool:
        return should_interrupt_run_tool(request, default_mode=resolved_default)

    def _when_memory_write(request: ToolCallRequest) -> bool:
        return should_interrupt_memory_write(request, default_mode=resolved_default)

    def _when_install_tool(request: ToolCallRequest) -> bool:
        return should_interrupt_install_tool(request, default_mode=resolved_default)

    rules: dict[str, InterruptOnConfig] = {
        "execute": {"allowed_decisions": ["approve", "edit", "reject"], "when": _when_execute},
        "run_background_command": {"allowed_decisions": ["approve", "edit", "reject"], "when": _when_execute},
        "run_tool": {"allowed_decisions": ["approve", "edit", "reject"], "when": _when_run_tool},
        "install_tool": {"allowed_decisions": ["approve", "edit", "reject"], "when": _when_install_tool},
        "write_file": {"allowed_decisions": ["approve", "edit", "reject"], "when": _when_memory_write},
        "edit_file": {"allowed_decisions": ["approve", "edit", "reject"], "when": _when_memory_write},
        "install_user_plugin": {"allowed_decisions": ["approve", "edit", "reject"], "when": should_interrupt_install_user_plugin},
        "propose_user_skill": {"allowed_decisions": ["approve", "edit", "reject"], "when": should_interrupt_propose_user_skill},
    }
    for tool in mcp_tools:
        # Merge duplicate tool names fail-closed so an earlier permissive rule never shadows a later write tool.
        rules[tool.name] = _make_mcp_interrupt_rule(tool, resolved_default, rules.get(tool.name))
    return rules
