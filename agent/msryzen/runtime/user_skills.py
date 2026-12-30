"""L2 user custom skills directory scanning, validation, fingerprinting, and safe deletion."""
from __future__ import annotations

import hashlib
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml

from ..models import _JsonModel
from ..protocol import ProtocolError
from .settings import get_data_dir, notify_settings_changed, user_plugins_dir

SkillSourceKind = Literal["user_skill", "user_plugin", "plugin", "builtin"]
SkillStatusKind = Literal["ready", "invalid"]

_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_FRONTMATTER_RE = re.compile(r"^---\s*\r?\n(.*?)\r?\n---(?:\s*\r?\n|\s*$)", re.DOTALL)
_MAX_SKILL_BYTES = 2 * 1024 * 1024


class UserSkillError(ProtocolError, ValueError):
    """Structured L2 error for user skill name validation or protected skill deletion."""


class SkillEntryView(_JsonModel):
    """Unified skill metadata entry returned by /extensions/skills."""

    name: str
    description: str = ""
    path: str
    source: SkillSourceKind
    status: SkillStatusKind = "ready"
    error: str | None = None

    def to_json_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Keep error=None explicit for predictable UI rendering."""
        return self.model_dump(mode="json", exclude_none=exclude_none)


def is_valid_user_skill_name(name: str) -> bool:
    """Return True when name matches the strict lowercase alphanumeric/hyphen skill identifier rule."""
    return isinstance(name, str) and bool(_SKILL_NAME_RE.fullmatch(name))


def get_user_skills_dir(root: Path, *, create: bool = True) -> Path:
    """Return the writable user_skills directory under MSRYZEN_DATA_DIR, creating it on demand."""
    target = get_data_dir(root) / "user_skills"
    if create:
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return target


def _parse_frontmatter(raw_text: str) -> tuple[str, str]:
    if "\x00" in raw_text:
        raise ValueError("SKILL.md contains NUL bytes.")
    match = _FRONTMATTER_RE.match(raw_text)
    if match is None:
        raise ValueError("SKILL.md must begin with YAML frontmatter delimited by '---'.")
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML frontmatter: {exc}") from None
    if not isinstance(parsed, dict):
        raise ValueError("YAML frontmatter must be a mapping.")
    raw_name = parsed.get("name")
    raw_desc = parsed.get("description")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise ValueError("YAML frontmatter must contain a non-empty string 'name'.")
    if not isinstance(raw_desc, str) or not raw_desc.strip():
        raise ValueError("YAML frontmatter must contain a non-empty string 'description'.")
    return raw_name.strip(), raw_desc.strip()


def _read_skill_text(skill_md: Path) -> str:
    size = skill_md.stat().st_size
    if size > _MAX_SKILL_BYTES:
        raise ValueError(f"SKILL.md exceeds maximum allowed size ({_MAX_SKILL_BYTES} bytes).")
    try:
        return skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Unable to read SKILL.md as UTF-8: {exc}") from None


def _invalid_user_skill(dir_name: str, error: str) -> SkillEntryView:
    return SkillEntryView(
        name=dir_name,
        description="",
        path=f"/user_skills/{dir_name}/SKILL.md",
        source="user_skill",
        status="invalid",
        error=error,
    )


def _resolve_user_skill_md(entry: Path, resolved_root: Path) -> Path:
    dir_name = entry.name
    if not is_valid_user_skill_name(dir_name):
        raise ValueError("Skill directory name must match ^[a-z0-9][a-z0-9-]{0,63}$.")
    try:
        resolved_dir = entry.resolve()
    except OSError as exc:
        raise ValueError(f"Cannot resolve skill directory: {exc}") from None
    if not resolved_dir.is_relative_to(resolved_root) or resolved_dir == resolved_root:
        raise ValueError("Skill directory symlink escapes user_skills root.")
    if not resolved_dir.is_dir():
        raise ValueError("Skill entry is not a directory.")
    skill_md = entry / "SKILL.md"
    if not skill_md.exists() and not skill_md.is_symlink():
        raise ValueError("Missing SKILL.md file.")
    try:
        resolved_md = skill_md.resolve()
    except OSError as exc:
        raise ValueError(f"Cannot resolve SKILL.md: {exc}") from None
    if not resolved_md.is_relative_to(resolved_root) or not resolved_md.is_relative_to(resolved_dir):
        raise ValueError("SKILL.md symlink escapes user_skills root.")
    if not resolved_md.is_file():
        raise ValueError("SKILL.md is not a regular file.")
    return resolved_md


def _inspect_user_skill_dir(entry: Path, resolved_root: Path) -> tuple[str, SkillEntryView, bytes | None]:
    dir_name = entry.name
    try:
        resolved_md = _resolve_user_skill_md(entry, resolved_root)
        text = _read_skill_text(resolved_md)
        fm_name, desc = _parse_frontmatter(text)
    except ValueError as exc:
        return dir_name, _invalid_user_skill(dir_name, str(exc)), None
    if fm_name != dir_name:
        return (
            dir_name,
            _invalid_user_skill(dir_name, f"Frontmatter name {fm_name!r} must match directory name {dir_name!r}."),
            None,
        )
    view = SkillEntryView(
        name=fm_name,
        description=desc,
        path=f"/user_skills/{dir_name}/SKILL.md",
        source="user_skill",
        status="ready",
        error=None,
    )
    return dir_name, view, text.encode("utf-8")


def _scan_user_skill_records(root: Path) -> tuple[Path, list[tuple[str, SkillEntryView, bytes | None]]]:
    u_dir = get_user_skills_dir(root, create=True)
    resolved_root = u_dir.resolve()
    if not resolved_root.is_dir():
        return resolved_root, []
    records: list[tuple[str, SkillEntryView, bytes | None]] = []
    for entry in sorted(resolved_root.iterdir(), key=lambda p: p.name.lower()):
        if entry.name.startswith("."):
            continue
        if not entry.is_dir() and not entry.is_symlink():
            continue
        records.append(_inspect_user_skill_dir(entry, resolved_root))
    return resolved_root, records


def valid_user_skill_names(root: Path) -> list[str]:
    """Return sorted directory names of valid user skills ready for SkillsMiddleware mounting."""
    _, records = _scan_user_skill_records(root)
    return [dir_name for dir_name, view, _ in records if view.status == "ready"]


def user_skills_fingerprint(root: Path) -> str:
    """Return a deterministic content digest over valid user skills for hot-reload invalidation."""
    _, records = _scan_user_skill_records(root)
    hasher = hashlib.sha256()
    for dir_name, view, raw_bytes in records:
        if view.status != "ready" or raw_bytes is None:
            continue
        hasher.update(dir_name.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(raw_bytes)
        hasher.update(b"\x00")
    return hasher.hexdigest()[:16]


def _scan_static_skill_md(skill_md: Path, virtual_path: str, source: SkillSourceKind) -> SkillEntryView:
    try:
        name, desc = _parse_frontmatter(_read_skill_text(skill_md))
        return SkillEntryView(name=name, description=desc, path=virtual_path, source=source, status="ready", error=None)
    except (OSError, ValueError) as exc:
        return SkillEntryView(
            name=skill_md.parent.name,
            description="",
            path=virtual_path,
            source=source,
            status="invalid",
            error=str(exc),
        )


def _scan_plugin_skills(base_dir: Path, prefix: str, source: SkillSourceKind) -> list[SkillEntryView]:
    if not base_dir.is_dir():
        return []
    resolved_base = base_dir.resolve()
    entries: list[SkillEntryView] = []
    for skill_md in sorted(resolved_base.glob("*/skills/*/SKILL.md")):
        resolved_md = skill_md.resolve()
        if not resolved_md.is_relative_to(resolved_base) or not resolved_md.is_file():
            continue
        rel = resolved_md.relative_to(resolved_base).as_posix()
        entries.append(_scan_static_skill_md(resolved_md, f"{prefix}/{rel}", source))
    return entries


def _scan_builtin_skills(skills_dir: Path) -> list[SkillEntryView]:
    if not skills_dir.is_dir():
        return []
    resolved_base = skills_dir.resolve()
    entries: list[SkillEntryView] = []
    for skill_md in sorted(resolved_base.glob("*/SKILL.md")):
        resolved_md = skill_md.resolve()
        if not resolved_md.is_relative_to(resolved_base) or not resolved_md.is_file():
            continue
        rel = resolved_md.relative_to(resolved_base).as_posix()
        entries.append(_scan_static_skill_md(resolved_md, f"/skills/{rel}", "builtin"))
    return entries


def list_all_skills(root: Path) -> tuple[Path, list[SkillEntryView]]:
    """Aggregate skills across user_skills, user_plugins, built-in plugins, and built-in skills."""
    resolved_root = root.resolve()
    u_dir, user_records = _scan_user_skill_records(resolved_root)
    skills: list[SkillEntryView] = [view for _, view, _ in user_records]
    skills.extend(_scan_plugin_skills(user_plugins_dir(resolved_root), "/user_plugins", "user_plugin"))
    skills.extend(_scan_plugin_skills(resolved_root / "plugins", "/plugins", "plugin"))
    skills.extend(_scan_builtin_skills(resolved_root / "skills"))
    return u_dir, skills


def _protected_skill_names(root: Path) -> set[str]:
    resolved_root = root.resolve()
    names: set[str] = set()
    for entry in (
        *_scan_plugin_skills(user_plugins_dir(resolved_root), "/user_plugins", "user_plugin"),
        *_scan_plugin_skills(resolved_root / "plugins", "/plugins", "plugin"),
        *_scan_builtin_skills(resolved_root / "skills"),
    ):
        names.add(entry.name)
        parts = entry.path.strip("/").split("/")
        if len(parts) >= 2:
            names.add(parts[-2])
    return names


def delete_user_skill(
    root: Path,
    name: str,
    *,
    on_invalidate: Callable[[], Any] | None = None,
) -> bool:
    """Delete a user custom skill strictly inside user_skills/, refusing built-in and plugin skills."""
    if not is_valid_user_skill_name(name):
        raise UserSkillError(
            "INVALID_SKILL_NAME",
            f"Invalid skill name {name!r}.",
            "Use lowercase letters, digits, and hyphens matching ^[a-z0-9][a-z0-9-]{0,63}$.",
        )
    resolved_root = root.resolve()
    u_dir = get_user_skills_dir(resolved_root, create=False).resolve()
    candidate = u_dir / name
    if candidate.is_symlink():
        raise UserSkillError(
            "INVALID_SKILL_NAME",
            f"Refusing to follow symlink for user skill {name!r}.",
            "Remove the symlink manually from the user_skills folder.",
        )
    if candidate.exists():
        target = candidate.resolve()
        if target.parent != u_dir or not target.is_dir():
            raise UserSkillError(
                "INVALID_SKILL_NAME",
                f"Skill path escapes user_skills directory: {name!r}.",
                "Only direct subdirectories inside user_skills/ can be removed.",
            )
        shutil.rmtree(target)
        notify_settings_changed()
        if on_invalidate is not None:
            on_invalidate()
        return True
    if name in _protected_skill_names(resolved_root):
        raise UserSkillError(
            "PROTECTED_SKILL",
            f"Skill {name!r} is a built-in or plugin skill and cannot be deleted.",
            "Only custom skills under user_skills/ can be removed here.",
        )
    return False
