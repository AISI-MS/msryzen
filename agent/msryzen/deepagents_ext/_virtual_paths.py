"""L3 pure virtual path rewriting, resolution, and host-prefix normalization helpers."""
from __future__ import annotations

import shlex
from collections.abc import Mapping
from pathlib import Path

_SHELL_DELIMITERS: frozenset[str] = frozenset(" \t\n\r;|&<>()")
_FLAG_NAME_CHARS: frozenset[str] = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)
_UNSAFE_GLOB_TOKENS: tuple[str, ...] = ("[^", "[:", "[.", "[=")
_GLOB_CHARS: frozenset[str] = frozenset("*?[")

# Standard Unix FHS top-level directories stay host paths even if a workspace has a matching folder name.
_HOST_SYSTEM_ROOTS: frozenset[str] = frozenset({
    "bin",
    "boot",
    "dev",
    "etc",
    "home",
    "lib",
    "lib64",
    "media",
    "mnt",
    "opt",
    "proc",
    "root",
    "run",
    "sbin",
    "srv",
    "sys",
    "tmp",
    "usr",
    "var",
})

_PROTECTED_VIRTUAL_PREFIXES: tuple[str, ...] = (
    "/plugins",
    "/user_plugins",
    "/skills",
    "/user_skills",
    "/studies",
)
_PROTECTED_RUN_FILES: frozenset[str] = frozenset({"run.json", "batch.json"})


def normalize_extra_roots(extra_roots: Mapping[str, Path] | None) -> tuple[tuple[str, Path], ...]:
    """Normalize virtual mount prefixes (longest first) to resolved filesystem paths."""
    if not extra_roots:
        return ()
    pairs: list[tuple[str, Path]] = []
    for raw_prefix, root in extra_roots.items():
        prefix = raw_prefix.replace("\\", "/").strip("/")
        if prefix:
            pairs.append((prefix, Path(root).resolve()))
    pairs.sort(key=lambda item: len(item[0]), reverse=True)
    return tuple(pairs)


def _match_extra_root(rel_path: str, roots: tuple[tuple[str, Path], ...]) -> tuple[Path, str] | None:
    for prefix, root in roots:
        if rel_path == prefix:
            return root, ""
        if rel_path.startswith(f"{prefix}/"):
            tail = rel_path[len(prefix) + 1 :]
            return None if tail.startswith("/") else (root, tail)
    return None


def walk_components_in_root(base: Path, parts: list[str], root: Path) -> Path | None:
    """Walk path components under base, failing closed if any intermediate symlink escapes root."""
    cur = base
    for part in parts:
        cur = cur / part
        if not cur.resolve().is_relative_to(root):
            return None
    return cur.resolve()


def _glob_matches_contained(static_dir: Path, glob_parts: list[str], root: Path) -> bool:
    if not static_dir.is_dir():
        return True
    for end in range(1, len(glob_parts) + 1):
        sub_pattern = "/".join(glob_parts[:end])
        if any(not match.resolve().is_relative_to(root) for match in static_dir.glob(sub_pattern)):
            return False
    return True


def _glob_is_contained(base: Path, rel_path: str, root: Path) -> Path | None:
    """Verify a globbed path stays inside root and no matching symlink escapes root."""
    if any(tok in rel_path for tok in _UNSAFE_GLOB_TOKENS):
        return None
    parts = [p for p in rel_path.replace("\\", "/").split("/") if p and p != "."]
    if not parts or ".." in parts:
        return None
    glob_start = next(i for i, p in enumerate(parts) if any(ch in p for ch in _GLOB_CHARS))
    static_dir = walk_components_in_root(base, parts[:glob_start], root)
    if static_dir is None or not static_dir.is_relative_to(root):
        return None
    if not _glob_matches_contained(static_dir, parts[glob_start:], root):
        return None
    resolved = base.joinpath(*parts).resolve()
    return resolved if resolved.is_relative_to(root) else None


def _resolve_rooted(
    base: Path,
    rel: str,
    root: Path,
    extra_check_roots: tuple[Path, ...] = (),
) -> Path | None:
    if any(ch in rel for ch in _GLOB_CHARS):
        return _glob_is_contained(base, rel, root)
    resolved = (base / rel if rel else base).resolve()
    if resolved.is_relative_to(root):
        return resolved
    for alt in extra_check_roots:
        if resolved.is_relative_to(alt):
            return resolved
    return None


def _is_already_host_path(
    rest: str,
    ws_path: Path,
    ws_root: str,
    norm_extra: tuple[tuple[str, Path], ...],
) -> bool:
    """Return True when /<rest> is already an absolute host path rather than a virtual workspace path."""
    raw_abs = f"/{rest}"
    if ws_root and (raw_abs == ws_root or raw_abs.startswith(f"{ws_root}/")):
        return True
    for _, root in norm_extra:
        root_str = root.as_posix().rstrip("/")
        if root_str and (raw_abs == root_str or raw_abs.startswith(f"{root_str}/")):
            return True
    if "/" in rest:
        first, tail = rest.split("/", 1)
        second = tail.split("/", 1)[0]
        if second and not (ws_path / first / second).exists() and Path(raw_abs).exists():
            return True
    return False


def resolve_virtual_path(
    raw: str,
    workspace: Path,
    *,
    cwd: Path | None = None,
    extra_roots: Mapping[str, Path] | None = None,
) -> Path | None:
    """Resolve a shell path operand using the same virtual mapping as rewrite_virtual_shell_paths."""
    if not raw or "\x00" in raw or raw.startswith("~"):
        return None
    ws_root = workspace.resolve()
    ws_str = ws_root.as_posix().rstrip("/")
    base_dir = ws_root if cwd is None else cwd.resolve()
    if not base_dir.is_relative_to(ws_root):
        return None
    norm_extra = normalize_extra_roots(extra_roots)
    if not raw.startswith("/"):
        return _resolve_rooted(base_dir, raw, ws_root)
    if raw.startswith("//") or len(raw) == 1:
        return None
    rel = raw[1:]
    if matched := _match_extra_root(rel, norm_extra):
        extra_root, rest = matched
        return _resolve_rooted(extra_root, rest, extra_root)
    first = rel.split("/", 1)[0]
    if first in (".", ".."):
        return None
    if (
        first not in _HOST_SYSTEM_ROOTS
        and not _is_already_host_path(rel, ws_root, ws_str, norm_extra)
        and ((ws_root / first).exists() or (ws_root / first).is_symlink())
    ):
        return _resolve_rooted(ws_root, rel, ws_root)
    # Unrewritten absolute paths refer to the host; allow only if they still resolve inside an allowed root.
    extra_paths = tuple(root for _, root in norm_extra)
    return _resolve_rooted(Path("/"), rel, ws_root, extra_paths)


def _format_root(root: str, quote: str) -> str:
    if not quote:
        return shlex.quote(root)
    if quote == "'":
        return root.replace("'", "'\\''")
    escaped = root
    for ch in ("\\", '"', "$", "`"):
        escaped = escaped.replace(ch, f"\\{ch}")
    return escaped


def _advance_quoted(ch: str, quote: str, escaped: bool) -> tuple[str | None, bool]:
    if quote == "'":
        return (None if ch == "'" else "'"), False
    if escaped:
        return '"', False
    if ch == "\\":
        return '"', True
    return (None if ch == '"' else '"'), False


def _scan_shell_word(command: str, start: int) -> tuple[int, bool]:
    """Scan a single shell word respecting quotes and backslash escapes; returns (end_idx, complete)."""
    quote: str | None = None
    escaped = False
    i = start
    while i < len(command):
        ch = command[i]
        if quote is not None:
            quote, escaped = _advance_quoted(ch, quote, escaped)
        elif escaped:
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch in ("'", '"'):
            quote = ch
        elif ch in _SHELL_DELIMITERS:
            break
        i += 1
    return i, quote is None and not escaped


def split_raw_shell_words(segment: str) -> list[str] | None:
    """Split a single shell command segment into raw words while preserving quotes and escapes."""
    words: list[str] = []
    i = 0
    n = len(segment)
    while i < n:
        if segment[i] in " \t":
            i += 1
            continue
        if segment[i] in _SHELL_DELIMITERS:
            return None
        end, complete = _scan_shell_word(segment, i)
        if not complete:
            return None
        words.append(segment[i:end])
        i = end
    return words


def _unwrap_quoted_token(token: str) -> tuple[str, str] | None:
    """Return (quote, inner) only when token is a single complete '...' or \"...\" literal."""
    if len(token) < 2 or token[0] != token[-1]:
        return None
    if token[0] == "'":
        return ("'", token[1:-1]) if token.find("'", 1) == len(token) - 1 else None
    if token[0] != '"':
        return None
    i = 1
    last = len(token) - 1
    while i < last:
        if token[i] == "\\":
            i += 2
            continue
        if token[i] == '"':
            return None
        i += 1
    return ('"', token[1:-1]) if i == last else None


def is_canonical_virtual_path_token(raw_token: str) -> bool:
    """Return True only for canonical /... shell tokens that rewrite_virtual_shell_paths handles identically."""
    if unwrapped := _unwrap_quoted_token(raw_token):
        _, inner = unwrapped
        return inner.startswith("/") and not inner.startswith("//")
    if not raw_token.startswith("/") or raw_token.startswith("//"):
        return False
    return not any(ch in raw_token for ch in ("'", '"', "\\"))


def _parse_virtual_path_token(token: str) -> tuple[str, str] | None:
    if unwrapped := _unwrap_quoted_token(token):
        quote, inner = unwrapped
        if not inner.startswith("/") or inner.startswith("//") or len(inner) == 1:
            return None
        return quote, inner[1:]
    if not token.startswith("/") or token.startswith("//") or len(token) == 1:
        return None
    return "", token[1:]


def _rewrite_path_token(
    token: str,
    ws_path: Path,
    ws_root: str,
    norm_extra: tuple[tuple[str, Path], ...],
) -> str:
    parsed = _parse_virtual_path_token(token)
    if parsed is None:
        return token
    quote, rest = parsed
    if matched := _match_extra_root(rest, norm_extra):
        extra_root, tail = matched
        root_str = extra_root.as_posix().rstrip("/")
        if not root_str:
            return token
        formatted = _format_root(root_str, quote)
        suffix = f"/{tail}" if tail else ("/" if rest.endswith("/") else "")
        return f"{quote}{formatted}{suffix}{quote}"
    first = rest.split("/", 1)[0]
    if not ws_root or first in (".", "..") or first in _HOST_SYSTEM_ROOTS:
        return token
    if _is_already_host_path(rest, ws_path, ws_root, norm_extra):
        return token
    candidate = ws_path / first
    if not (candidate.exists() or candidate.is_symlink()):
        return token
    formatted = _format_root(ws_root, quote)
    return f"{quote}{formatted}/{rest}{quote}"


def _rewrite_word(
    word: str,
    ws_path: Path,
    ws_root: str,
    norm_extra: tuple[tuple[str, Path], ...],
) -> str:
    if word.startswith("--") and "=" in word:
        flag, value = word.split("=", 1)
        if len(flag) > 2 and all(ch in _FLAG_NAME_CHARS for ch in flag[2:]):
            return f"{flag}={_rewrite_path_token(value, ws_path, ws_root, norm_extra)}"
    return _rewrite_path_token(word, ws_path, ws_root, norm_extra)


def rewrite_virtual_shell_paths(
    command: str,
    workspace: Path,
    extra_roots: Mapping[str, Path] | None = None,
) -> str:
    """Resolve virtual `/<first>` and mounted extra-root paths so commands stay valid even after `cd`."""
    ws_path = workspace.resolve()
    ws_root = ws_path.as_posix().rstrip("/")
    norm_extra = normalize_extra_roots(extra_roots)
    out: list[str] = []
    i = 0
    n = len(command)
    while i < n:
        if command[i] in _SHELL_DELIMITERS:
            out.append(command[i])
            i += 1
            continue
        end, complete = _scan_shell_word(command, i)
        word = command[i:end]
        out.append(_rewrite_word(word, ws_path, ws_root, norm_extra) if complete else word)
        i = end
    return "".join(out)


def is_protected_write_path(vpath: str) -> bool:
    """Return True when a normalized virtual path falls under a write-protected root or run receipt."""
    norm = vpath.rstrip("/") or "/"
    if any(norm == p or norm.startswith(f"{p}/") for p in _PROTECTED_VIRTUAL_PREFIXES):
        return True
    parts = [p for p in norm.split("/") if p]
    return len(parts) == 3 and parts[0] == "runs" and parts[2] in _PROTECTED_RUN_FILES


def _strip_root_prefix(cleaned: str, root_str: str) -> str | None:
    """Return the suffix after root_str (empty string on exact match), tolerating Windows drive-letter case."""
    if not root_str:
        return None
    is_win_drive = len(root_str) >= 2 and root_str[1] == ":" and root_str[0].isalpha()
    if not is_win_drive:
        if cleaned == root_str or cleaned == f"{root_str}/":
            return ""
        return cleaned[len(root_str) + 1:] if cleaned.startswith(f"{root_str}/") else None
    prefix_len = len(root_str)
    if len(cleaned) < prefix_len or cleaned[:prefix_len].lower() != root_str.lower():
        return None
    rest = cleaned[prefix_len:]
    if rest in ("", "/"):
        return ""
    return rest[1:] if rest.startswith("/") else None


def normalize_host_virtual_path(
    raw_path: str,
    ws_root: str,
    norm_extra: tuple[tuple[str, Path], ...],
    *,
    allow_extra: bool,
) -> tuple[str, bool]:
    """Strip an accidental host workspace (or mounted read-only root) prefix into a virtual path."""
    cleaned = raw_path.replace("\\", "/")
    ws_rel = _strip_root_prefix(cleaned, ws_root)
    if ws_rel is not None:
        return (f"/{ws_rel}" if ws_rel else "/"), True
    if allow_extra:
        for prefix, root in norm_extra:
            root_rel = _strip_root_prefix(cleaned, root.as_posix().rstrip("/"))
            if root_rel is not None:
                return (f"/{prefix}/{root_rel}" if root_rel else f"/{prefix}"), True
    return raw_path, False


_GREP_VALUE_FLAGS: frozenset[str] = frozenset({
    "-e", "--regexp", "-f", "--file", "-m", "--max-count", "-A", "-B", "-C",
    "-g", "--glob", "-t", "--type", "-T", "--type-not", "--max-depth", "-j",
})
_FD_VALUE_FLAGS: frozenset[str] = frozenset({
    "-e", "--extension", "-t", "--type", "-d", "--max-depth", "-E", "--exclude", "-j", "--threads",
})
_TREE_DU_VALUE_FLAGS: frozenset[str] = frozenset({
    "-L", "-P", "-I", "-d", "--max-depth", "-B", "--block-size", "-t", "--threshold", "-X", "--exclude-from", "--exclude",
})
_SHELL_WRAPPER_CMDS: frozenset[str] = frozenset({"command", "nohup", "time", "nice", "env"})


def _is_root_scan_target(token: str) -> bool:
    if token in {"/", "/*"}:
        return True
    return token.startswith("/") and not token.strip("/")


def _split_unquoted_segments(command: str) -> list[str]:
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    escaped = False
    for ch in command:
        if quote is not None:
            buf.append(ch)
            quote, escaped = _advance_quoted(ch, quote, escaped)
            continue
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\":
            buf.append(ch)
            escaped = True
            continue
        if ch in ("'", '"'):
            buf.append(ch)
            quote = ch
            continue
        if ch in ";|\n&":
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf.clear()
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _strip_shell_wrappers(tokens: list[str]) -> list[str]:
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx]
        if "=" in tok and not tok.startswith(("-", "/")) and tok.split("=", 1)[0].isidentifier():
            idx += 1
            continue
        base = Path(tok).name.lower()
        if base in _SHELL_WRAPPER_CMDS:
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                idx += 1
            continue
        if base == "timeout":
            idx += 1
            while idx < len(tokens) and tokens[idx].startswith("-"):
                idx += 2 if tokens[idx] in {"-k", "-s", "--kill-after", "--signal"} else 1
            idx += 1  # skip duration argument
            continue
        break
    return tokens[idx:]


def _find_has_root_target(args: list[str]) -> bool:
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in {"-H", "-L", "-P"} or tok.startswith("-O"):
            idx += 1
            continue
        if tok == "-D":
            idx += 2
            continue
        if tok.startswith("-") or tok in {"(", "!"}:
            break
        if _is_root_scan_target(tok):
            return True
        idx += 1
    return False


def _fd_has_root_target(args: list[str]) -> bool:
    positionals: list[str] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok in {"--search-path", "--base-directory"} and idx + 1 < len(args):
            if _is_root_scan_target(args[idx + 1]):
                return True
            idx += 2
            continue
        if tok in _FD_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        positionals.append(tok)
        idx += 1
    return any(_is_root_scan_target(tok) for tok in positionals[1:])


def _grep_has_root_target(prog: str, args: list[str]) -> bool:
    recursive = prog in {"rg", "ag"}
    has_explicit_pattern = False
    positionals: list[str] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            positionals.extend(args[idx + 1 :])
            break
        if tok in {"-e", "--regexp", "-f", "--file"}:
            has_explicit_pattern = True
            idx += 2
            continue
        if tok in _GREP_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-"):
            if tok in {"--recursive", "--dereference-recursive"} or (
                not tok.startswith("--") and ("r" in tok[1:] or "R" in tok[1:])
            ):
                recursive = True
            idx += 1
            continue
        positionals.append(tok)
        idx += 1
    if not recursive:
        return False
    path_operands = positionals if has_explicit_pattern else positionals[1:]
    return any(_is_root_scan_target(tok) for tok in path_operands)


def _positional_operands(args: list[str], value_flags: frozenset[str]) -> list[str]:
    operands: list[str] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            operands.extend(args[idx + 1 :])
            break
        if tok in value_flags:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        operands.append(tok)
        idx += 1
    return operands


def _ls_has_recursive_root(args: list[str]) -> bool:
    recursive = any(
        tok == "--recursive" or (tok.startswith("-") and not tok.startswith("--") and "R" in tok[1:])
        for tok in args
        if tok != "--"
    )
    if not recursive:
        return False
    return any(_is_root_scan_target(tok) for tok in _positional_operands(args, frozenset({"-I", "-w", "-T"})))


def _segment_unscoped_root_prog(segment: str) -> str | None:
    try:
        tokens = _strip_shell_wrappers(shlex.split(segment, posix=True))
    except ValueError:
        return None
    if not tokens:
        return None
    prog = Path(tokens[0]).name.lower()
    args = tokens[1:]
    if prog == "find" and _find_has_root_target(args):
        return prog
    if prog in {"fd", "fdfind"} and _fd_has_root_target(args):
        return prog
    if prog in {"grep", "egrep", "fgrep", "rg", "ag"} and _grep_has_root_target(prog, args):
        return prog
    if prog in {"tree", "du"} and any(_is_root_scan_target(tok) for tok in _positional_operands(args, _TREE_DU_VALUE_FLAGS)):
        return prog
    if prog == "ls" and _ls_has_recursive_root(args):
        return prog
    return None


def detect_unscoped_root_scan(command: str) -> str | None:
    """Return an error message if command performs an unscoped recursive scan of host root '/'."""
    if not isinstance(command, str) or "/" not in command:
        return None
    for segment in _split_unquoted_segments(command):
        prog = _segment_unscoped_root_prog(segment)
        if prog is not None:
            return (
                f"Error: Unscoped recursive scan of host root '/' via `{prog}` is blocked "
                "(traverses /proc, /sys, and shared mounts). Search within the workspace ('.'), "
                "specific subdirectories (e.g. 'data/', 'runs/'), or use glob/grep/which; "
                "if an external path is missing from a delegated task, return and ask the caller for the exact path."
            )
    return None
