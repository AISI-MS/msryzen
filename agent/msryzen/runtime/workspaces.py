"""L2 local workspace validation, folder browsing, containment checks, and bounded file previews."""
from __future__ import annotations

import base64
import binascii
import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..models import DirectoryTreeNode, FilePreviewResponse, FolderListing, ToolError, WorkspaceRegistration
from ..protocol import ProtocolError
from ..utils import list_directory_entries, now_iso
from .settings import user_plugins_dir
from .user_skills import get_user_skills_dir

_DEFAULT_PREVIEW_BYTES = 200_000
_MAX_PREVIEW_BYTES = 512_000
_HTML_PREVIEW_MIME: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
}


class WorkspaceError(ProtocolError, ValueError):
    """Structured workspace validation or path containment error."""

    def __init__(
        self,
        code: str,
        message: str,
        next_step: str,
        *,
        record: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code, message, next_step)
        self.record: dict[str, Any] = dict(record) if record is not None else {}

    def to_tool_error(self) -> ToolError:
        """Convert to L0 ToolError contract."""
        return ToolError(error_code=self.code, message=self.message, next_step=self.next_step)


def validate_new_workspace(
    path_str: str,
    *,
    name: str | None = None,
    existing: Sequence[Mapping[str, Any]] | None = None,
    created_at: str | None = None,
) -> WorkspaceRegistration:
    """Validate a workspace folder (rejecting NUL, missing dirs, and filesystem roots) with deterministic ID."""
    if not isinstance(path_str, str) or not path_str or "\x00" in path_str:
        raise WorkspaceError(
            "INVALID_WORKSPACE",
            f"Not an existing folder: {path_str}.",
            "Choose an existing folder by its absolute path.",
        )
    candidate = Path(path_str).expanduser()
    if not candidate.is_absolute() or not candidate.is_dir():
        raise WorkspaceError(
            "INVALID_WORKSPACE",
            f"Not an existing folder: {path_str}.",
            "Choose an existing folder by its absolute path.",
        )
    resolved = candidate.resolve()
    if resolved == resolved.parent:
        raise WorkspaceError(
            "INVALID_WORKSPACE",
            f"Filesystem root cannot be registered: {path_str}.",
            "Choose a project subfolder.",
        )
    real = str(resolved)
    if existing:
        clash = next((item for item in existing if item.get("path") == real), None)
        if clash is not None:
            raise WorkspaceError(
                "WORKSPACE_EXISTS",
                f"This folder is already the workspace '{clash.get('name', '')}'.",
                "Open that workspace instead.",
                record={"id": clash.get("id")},
            )
    ws_id = hashlib.sha256(real.encode("utf-8")).hexdigest()[:12]
    ws_name = (name.strip() if isinstance(name, str) else "") or resolved.name
    return WorkspaceRegistration(id=ws_id, name=ws_name, path=real, created_at=created_at or now_iso())


def default_mounted_roots(root: Path) -> dict[str, Path]:
    """Return the default read-only virtual preview roots mounted alongside workspaces."""
    resolved = root.resolve()
    return {
        "skills": resolved / "skills",
        "plugins": resolved / "plugins",
        "user_plugins": user_plugins_dir(resolved),
        "user_skills": get_user_skills_dir(resolved, create=False),
    }


def list_folders(path: str | None = None) -> FolderListing:
    """List browsable subdirectories via L0 cross-platform directory lister."""
    return list_directory_entries(path)


def _normalize_virtual_rel(raw_path: str, *, empty_code: str, empty_message: str) -> str:
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        raise WorkspaceError(
            "INVALID_PATH",
            f"Invalid file path: {raw_path!r}.",
            "Provide a relative or virtual '/' path inside the workspace or mounted read-only roots.",
        )
    rel = raw_path.strip().replace("\\", "/").lstrip("/")
    if not rel:
        raise WorkspaceError(
            empty_code,
            empty_message,
            "Provide a file path inside the workspace or mounted read-only roots.",
        )
    return rel


def _match_mounted_root(
    rel: str,
    mounted_roots: Mapping[str, Path] | None,
) -> tuple[str, Path, str] | None:
    if not mounted_roots:
        return None
    head, _, tail = rel.partition("/")
    for raw_name, root_dir in mounted_roots.items():
        name = raw_name.strip("/")
        if name and head == name:
            if not tail:
                raise WorkspaceError(
                    "NOT_A_FILE",
                    f"Mounted root '/{name}' is a directory, not a file.",
                    f"Provide a file path inside '/{name}/'.",
                )
            return f"/{name}", root_dir, tail
    return None


def _resolve_contained_path(root: Path, rel: str, display_path: str) -> tuple[Path, Path]:
    resolved_root = root.resolve()
    candidate = (resolved_root / rel).resolve()
    if not candidate.is_relative_to(resolved_root) or candidate == resolved_root:
        raise WorkspaceError(
            "PATH_OUTSIDE_WORKSPACE",
            f"Path escapes allowed root: {display_path}.",
            "Provide a file inside the workspace or mounted read-only roots.",
        )
    return resolved_root, candidate


def parse_memory_subpath(raw_path: str) -> str | None:
    """Return normalized subpath under /memories/ when matched, None otherwise; reject traversal."""
    if not isinstance(raw_path, str) or "\x00" in raw_path:
        raise WorkspaceError(
            "INVALID_PATH",
            f"Invalid file path: {raw_path!r}.",
            "Provide a valid virtual '/' path.",
        )
    cleaned = raw_path.strip().replace("\\", "/").lstrip("/")
    head, _, tail = cleaned.partition("/")
    if head != "memories":
        return None
    segments = [part for part in tail.split("/") if part]
    if ".." in segments:
        raise WorkspaceError(
            "PATH_OUTSIDE_WORKSPACE",
            f"Path escapes /memories/ root: {raw_path}.",
            "Provide a file path inside /memories/.",
        )
    clean_parts = [part for part in segments if part != "."]
    if not clean_parts:
        raise WorkspaceError(
            "NOT_A_FILE",
            "Memory root '/memories' is a directory, not a file.",
            "Provide a file path inside /memories/.",
        )
    return "/".join(clean_parts)


def decode_store_file_bytes(value: Mapping[str, Any]) -> tuple[bytes, bool]:
    """Decode a StoreBackend FileData payload into (raw_bytes, force_binary)."""
    raw_content = value.get("content")
    encoding = value.get("encoding", "utf-8")
    if encoding == "base64" and isinstance(raw_content, str):
        try:
            return base64.standard_b64decode(raw_content), True
        except (ValueError, binascii.Error) as exc:
            raise FileNotFoundError("Memory item contains invalid base64 content.") from exc
    if isinstance(raw_content, list) and all(isinstance(line, str) for line in raw_content):
        return "\n".join(raw_content).encode("utf-8"), False
    if isinstance(raw_content, str):
        return raw_content.encode("utf-8"), False
    raise FileNotFoundError("Memory item does not contain readable file content.")


def encode_store_file_data(content: str, *, created_at: str | None = None) -> dict[str, str]:
    """Encode UTF-8 text into the StoreBackend FileData payload shape."""
    now = now_iso()
    return {
        "content": content,
        "encoding": "utf-8",
        "created_at": created_at or now,
        "modified_at": now,
    }


def resolve_readable_file(
    workspace_root: Path,
    virtual_path: str,
    *,
    mounted_roots: Mapping[str, Path] | None = None,
) -> tuple[Path, str]:
    """Resolve a workspace or mounted read-only virtual file, rejecting traversal and symlink escapes."""
    rel = _normalize_virtual_rel(
        virtual_path,
        empty_code="NOT_A_FILE",
        empty_message="Workspace root is a directory, not a file.",
    )
    mounted = _match_mounted_root(rel, mounted_roots)
    if mounted is not None:
        prefix, mount_root, subpath = mounted
        resolved_root, candidate = _resolve_contained_path(mount_root, subpath, virtual_path)
    else:
        prefix = ""
        resolved_root, candidate = _resolve_contained_path(workspace_root, rel, virtual_path)
    if not candidate.exists():
        raise FileNotFoundError(f"File not found: {virtual_path}")
    if not candidate.is_file():
        raise WorkspaceError(
            "NOT_A_FILE",
            f"Path is not a regular file: {virtual_path}.",
            "Choose a file inside the workspace or mounted read-only roots.",
        )
    rel_posix = candidate.relative_to(resolved_root).as_posix()
    canonical = f"{prefix}/{rel_posix}" if prefix else f"/{rel_posix}"
    return candidate, canonical


def resolve_workspace_file(
    workspace_root: Path,
    virtual_path: str,
    *,
    mounted_roots: Mapping[str, Path] | None = None,
) -> Path:
    """Resolve a virtual '/' workspace (or mounted read-only) file path, rejecting traversal and escaping symlinks."""
    resolved, _ = resolve_readable_file(workspace_root, virtual_path, mounted_roots=mounted_roots)
    return resolved


def preview_bytes(
    raw_bytes: bytes,
    virtual_path: str,
    *,
    max_bytes: int = _DEFAULT_PREVIEW_BYTES,
    total_bytes: int | None = None,
    force_binary: bool = False,
) -> FilePreviewResponse:
    """Build a bounded UTF-8 FilePreviewResponse from raw bytes with NUL-byte binary sniffing."""
    clamped = min(max(1, int(max_bytes)), _MAX_PREVIEW_BYTES)
    chunk = raw_bytes[:clamped]
    size = len(raw_bytes) if total_bytes is None else total_bytes
    is_binary = force_binary or (b"\x00" in chunk)
    returned_bytes = 0 if is_binary else len(chunk)
    content = "" if is_binary else chunk.decode("utf-8", errors="replace")
    return FilePreviewResponse(
        path=virtual_path,
        content=content,
        truncated=(not is_binary and size > returned_bytes),
        total_bytes=size,
        returned_bytes=returned_bytes,
        is_binary=is_binary,
    )


def preview_workspace_file(
    file_path: Path,
    virtual_path: str,
    *,
    max_bytes: int = _DEFAULT_PREVIEW_BYTES,
) -> FilePreviewResponse:
    """Read a bounded UTF-8 preview of a workspace file with NUL-byte binary sniffing."""
    clamped = min(max(1, int(max_bytes)), _MAX_PREVIEW_BYTES)
    total_bytes = file_path.stat().st_size
    with file_path.open("rb") as fh:
        raw_bytes = fh.read(clamped)
    return preview_bytes(raw_bytes, virtual_path, max_bytes=clamped, total_bytes=total_bytes)


def _should_skip_tree_entry(name: str) -> bool:
    return name.startswith(".") or name.endswith(".tmp")


def _build_tree_node(entry: Path, parent_dir: Path, root: Path) -> DirectoryTreeNode | None:
    if _should_skip_tree_entry(entry.name):
        return None
    try:
        resolved = entry.resolve()
        if not resolved.is_relative_to(root):
            return None
        st = resolved.stat()
        is_dir = resolved.is_dir()
    except OSError:
        return None
    vpath = f"/{(parent_dir / entry.name).relative_to(root).as_posix()}"
    return DirectoryTreeNode(name=entry.name, path=vpath, is_dir=is_dir, size=None if is_dir else st.st_size)


def list_workspace_tree(workspace_root: Path, virtual_path: str = "/") -> list[DirectoryTreeNode]:
    """List workspace directory entries (dirs first, sorted) with strict workspace containment."""
    if not isinstance(virtual_path, str) or "\x00" in virtual_path:
        raise WorkspaceError(
            "INVALID_PATH",
            f"Invalid workspace directory path: {virtual_path!r}.",
            "Provide a valid virtual '/' directory path inside the workspace.",
        )
    rel = virtual_path.strip().replace("\\", "/").lstrip("/")
    root = workspace_root.resolve()
    target = (root / rel).resolve() if rel else root
    if not target.is_relative_to(root):
        raise WorkspaceError(
            "PATH_OUTSIDE_WORKSPACE",
            f"Path escapes workspace root: {virtual_path}.",
            "Browse directories inside the workspace.",
        )
    if not target.exists():
        raise FileNotFoundError(f"Workspace directory not found: {virtual_path}")
    if not target.is_dir():
        raise WorkspaceError(
            "NOT_A_DIRECTORY",
            f"Path is not a directory: {virtual_path}.",
            "Provide a directory path inside the workspace.",
        )
    nodes = [
        node
        for entry in target.iterdir()
        if (node := _build_tree_node(entry, target, root)) is not None
    ]
    nodes.sort(key=lambda item: (not item.is_dir, item.name.lower(), item.name))
    return nodes


def _is_contained_file(path: Path, root: Path) -> Path | None:
    try:
        resolved = path.resolve()
        if resolved.is_relative_to(root) and resolved.is_file():
            return resolved
    except OSError:
        return None
    return None


def _locate_html_entry_in_dir(directory: Path, root: Path) -> Path | None:
    for index_name in ("index.html", "index.htm"):
        found = _is_contained_file(directory / index_name, root)
        if found is not None:
            return found
    direct_html = sorted(
        (p for p in directory.iterdir() if p.suffix.lower() in {".html", ".htm"}),
        key=lambda p: p.name.lower(),
    )
    for item in direct_html:
        found = _is_contained_file(item, root)
        if found is not None:
            return found
    nested_html = sorted(
        (p for p in directory.rglob("*.htm*") if p.suffix.lower() in {".html", ".htm"}),
        key=lambda p: (len(p.relative_to(directory).parts), p.name.lower() != "index.html", p.as_posix().lower()),
    )
    for item in nested_html:
        found = _is_contained_file(item, root)
        if found is not None:
            return found
    return None


def resolve_html_preview_target(
    workspace_root: Path,
    rel_path: str,
    *,
    mounted_roots: Mapping[str, Path] | None = None,
) -> tuple[Path, str, str]:
    """Resolve an HTML report file (or *_html directory entry) across workspace and mounted read-only roots."""
    rel = _normalize_virtual_rel(
        rel_path,
        empty_code="INVALID_PATH",
        empty_message="HTML preview path cannot be empty.",
    )
    mounted = _match_mounted_root(rel, mounted_roots)
    if mounted is not None:
        prefix, mount_root, subpath = mounted
        root, candidate = _resolve_contained_path(mount_root, subpath, rel_path)
    else:
        prefix = ""
        root, candidate = _resolve_contained_path(workspace_root, rel, rel_path)
    if not candidate.exists():
        raise FileNotFoundError(f"Path not found: {rel_path}")
    target: Path | None = _locate_html_entry_in_dir(candidate, root) if candidate.is_dir() else candidate
    if target is None:
        raise FileNotFoundError(f"No HTML entry file found inside directory: {rel_path}")
    if not target.is_file():
        raise WorkspaceError(
            "NOT_A_FILE",
            f"Path is not a regular file: {rel_path}.",
            "Provide an HTML report asset inside the workspace or mounted read-only roots.",
        )
    mime = _HTML_PREVIEW_MIME.get(target.suffix.lower())
    if mime is None:
        raise WorkspaceError(
            "DISALLOWED_PREVIEW_TYPE",
            f"File type {target.suffix!r} is not allowed for HTML sandbox preview.",
            "Only whitelisted static HTML report assets (.html/.js/.css/.svg/.png/.jpg/.json/.woff2) are served.",
        )
    rel_posix = target.relative_to(root).as_posix()
    entry_rel = f"{prefix.lstrip('/')}/{rel_posix}" if prefix else rel_posix
    return target, mime, entry_rel


def resolve_html_preview_file(
    workspace_root: Path,
    rel_path: str,
    *,
    mounted_roots: Mapping[str, Path] | None = None,
) -> tuple[Path, str]:
    """Resolve an HTML report file (or *_html directory entry) with strict containment and MIME allowlist."""
    target, mime, _ = resolve_html_preview_target(workspace_root, rel_path, mounted_roots=mounted_roots)
    return target, mime
