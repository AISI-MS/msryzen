"""L2 append-only user plugin installation, validation, and removal."""
from __future__ import annotations

import re
import shutil
import tempfile
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, ValidationError

from ..models import _JsonModel
from ..protocol import (
    CompileContext,
    FileType,
    FileTypes,
    PluginSpec,
    ProtocolError,
    ResolvedProgram,
    Strict,
    Tool,
    ToolSpec,
    compile_command,
    current_platform,
    is_valid_plugin_id,
    load_locations,
    load_registry,
    platform_spec,
    resolve_program,
)
from ..utils import write_text_atomic
from .settings import (
    load_user_tool_locations,
    notify_settings_changed,
    user_locations_path,
)

_PARAM_TOKEN_RE = re.compile(r"^\{param:([A-Za-z0-9_.-]+)\}$")
_INPUT_TOKEN_RE = re.compile(r"\{input:([A-Za-z0-9_.-]+)\}")
_STEM_REF_RE = re.compile(r"\{input\.(\w+)\.stem\}")


class UserPluginError(ProtocolError):
    """Structured L2 error for user plugin validation, installation, or deletion."""


def resolve_data_dir(root: Path) -> Path:
    """Return MSRYZEN_DATA_DIR when configured, falling back to <root>/.state."""
    from .settings import get_data_dir

    return get_data_dir(root)


def user_plugins_dir(root: Path) -> Path:
    """Return the writable append-only user_plugins directory."""
    return resolve_data_dir(root) / "user_plugins"


class UserPluginInstallRequest(Strict):
    """Strict schema for registering an append-only declarative user plugin."""

    plugin_id: str
    plugin_yaml: str
    tool_yaml: str
    skill_md: str
    tool_id: str | None = None
    tool_location: str | None = None
    extra_filetypes_yaml: str | None = None
    replace_existing: bool = False


class UserPluginInstallResult(_JsonModel):
    """Typed receipt returned after an atomic user plugin installation."""

    plugin_id: str
    tool_id: str
    version: str
    plugin_dir: str
    skill_path: str
    resolved_executable: str | None = None


class UserPluginValidationResult(_JsonModel):
    """Typed receipt returned after read-only dry-run validation of a user plugin."""

    valid: bool = True
    plugin_id: str
    tool_id: str
    version: str
    resolved_executable: str | None = None
    dry_run_argv: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class UserPluginPaths:
    """Resolved directories and location files used for user plugin validation and persistence."""

    root: Path
    plugins_dir: Path
    user_plugins_root: Path
    tools_root: Path
    config_locations_path: Path
    user_locations_path: Path

    @classmethod
    def from_root(
        cls,
        root: Path,
        *,
        plugins_dir: Path | None = None,
        user_plugins_root: Path | None = None,
        tools_root: Path | None = None,
        config_locations_path: Path | None = None,
        user_loc_path: Path | None = None,
    ) -> UserPluginPaths:
        """Build resolved paths from root with optional overrides for tests."""
        resolved_root = root.resolve()
        return cls(
            root=resolved_root,
            plugins_dir=(plugins_dir or (resolved_root / "plugins")).resolve(),
            user_plugins_root=(user_plugins_root or user_plugins_dir(resolved_root)).resolve(),
            tools_root=(tools_root or (resolve_data_dir(resolved_root) / "tools")).resolve(),
            config_locations_path=(config_locations_path or (resolved_root / "config" / "tool_locations.yml")).resolve(),
            user_locations_path=(user_loc_path or user_locations_path(resolved_root)).resolve(),
        )


def _format_validation_error(exc: ValidationError) -> str:
    parts = [f"{'.'.join(str(loc) for loc in err.get('loc', ()))}: {err.get('msg', 'invalid')}" for err in exc.errors()]
    return "; ".join(parts) or str(exc)


def _parse_yaml_doc(raw: str, label: str) -> Any:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ProtocolError("INVALID_PLUGIN_SCHEMA", f"{label} must be a non-empty YAML string.", f"Provide valid {label}.")
    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ProtocolError("INVALID_PLUGIN_SCHEMA", f"{label} is not valid YAML: {exc}", f"Fix YAML syntax in {label}.") from None
    if not isinstance(parsed, dict):
        raise ProtocolError("INVALID_PLUGIN_SCHEMA", f"{label} must be a YAML mapping.", f"Fix structure in {label}.")
    return parsed


def _validate_skill_md(skill_md: str, tool_id: str) -> None:
    if not isinstance(skill_md, str) or not skill_md.strip() or "\x00" in skill_md:
        raise ProtocolError("INVALID_SKILL_MD", "SKILL.md must be non-empty UTF-8 text.", "Provide a valid SKILL.md.")
    if not skill_md.lstrip().startswith("---"):
        raise ProtocolError("INVALID_SKILL_MD", "SKILL.md must start with YAML frontmatter delimited by '---'.", "Add frontmatter.")
    parts = skill_md.split("---", 2)
    if len(parts) < 3:
        raise ProtocolError("INVALID_SKILL_MD", "SKILL.md is missing closing '---' frontmatter delimiter.", "Close frontmatter.")
    try:
        frontmatter = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError as exc:
        raise ProtocolError("INVALID_SKILL_MD", f"SKILL.md frontmatter is invalid YAML: {exc}", "Fix SKILL.md frontmatter.") from None
    if not isinstance(frontmatter, dict) or frontmatter.get("name") != tool_id:
        raise ProtocolError(
            "INVALID_SKILL_MD",
            f"SKILL.md frontmatter name must match tool id {tool_id!r}.",
            f"Set `name: {tool_id}` in SKILL.md frontmatter.",
        )
    desc = frontmatter.get("description")
    if not isinstance(desc, str) or not desc.strip():
        raise ProtocolError(
            "INVALID_SKILL_MD",
            "SKILL.md frontmatter must include a non-empty description.",
            "Add a `description` field to SKILL.md frontmatter.",
        )


def _validate_command_templates(tool_spec: ToolSpec) -> None:
    if tool_spec.command.script is not None or tool_spec.command.args is None:
        raise ProtocolError(
            "SCRIPT_COMMAND_FORBIDDEN",
            "User plugins must use declarative command.args; command.script is forbidden.",
            "Replace command.script with a declarative command.args token list.",
        )
    input_names = {inp.name for inp in tool_spec.inputs}
    param_names = set(tool_spec.params.keys())
    for token in tool_spec.command.args:
        if param_match := _PARAM_TOKEN_RE.match(token):
            name = param_match.group(1)
            if name not in param_names:
                raise ProtocolError(
                    "INVALID_PLUGIN_SCHEMA",
                    f"command.args references undeclared parameter {name!r}.",
                    "Declare the parameter under params or fix the placeholder.",
                )
        for input_match in _INPUT_TOKEN_RE.finditer(token):
            name = input_match.group(1)
            if name not in input_names:
                raise ProtocolError(
                    "INVALID_PLUGIN_SCHEMA",
                    f"command.args references undeclared input {name!r}.",
                    "Declare the input under inputs or fix the placeholder.",
                )
        for stem_match in _STEM_REF_RE.finditer(token):
            name = stem_match.group(1)
            if name not in input_names:
                raise ProtocolError(
                    "INVALID_PLUGIN_SCHEMA",
                    f"command.args stem template references undeclared input {name!r}.",
                    "Declare the input under inputs or fix the template.",
                )


def _collect_builtin_metadata(plugins_dir: Path) -> tuple[set[str], set[str], dict[str, FileType]]:
    builtin_ft = FileTypes.model_validate(yaml.safe_load((plugins_dir / "filetypes.yml").read_text(encoding="utf-8"))).types
    builtin_plugin_ids: set[str] = set()
    builtin_tool_ids: set[str] = set()
    for plugin_yml in sorted(plugins_dir.glob("*/plugin.yml")):
        builtin_plugin_ids.add(plugin_yml.parent.name)
        for tool_yml in sorted((plugin_yml.parent / "skills").glob("*/tool.yml")):
            builtin_tool_ids.add(tool_yml.parent.name)
    return builtin_plugin_ids, builtin_tool_ids, builtin_ft


def _load_existing_user_filetypes(user_dir: Path) -> dict[str, FileType]:
    existing_path = user_dir / "filetypes.yml"
    if not existing_path.is_file():
        return {}
    try:
        return FileTypes.model_validate(yaml.safe_load(existing_path.read_text(encoding="utf-8"))).types
    except (ValueError, yaml.YAMLError, OSError):
        return {}


def _merge_extra_filetypes(
    extra_yaml: str | None,
    builtin_ft: Mapping[str, FileType],
    user_dir: Path,
) -> tuple[dict[str, FileType], dict[str, FileType] | None]:
    merged = dict(builtin_ft)
    existing_user = _load_existing_user_filetypes(user_dir)
    for name, ft in existing_user.items():
        if name not in merged:
            merged[name] = ft
    if not extra_yaml or not extra_yaml.strip():
        return merged, None
    try:
        added = FileTypes.model_validate(_parse_yaml_doc(extra_yaml, "extra_filetypes_yaml")).types
    except ValidationError as exc:
        raise UserPluginError(
            "INVALID_PLUGIN_SCHEMA",
            f"extra_filetypes_yaml failed schema validation: {_format_validation_error(exc)}",
            "Fix extra_filetypes_yaml to match protocol v1 FileTypes.",
        ) from None
    colliding = sorted(set(added.keys()) & set(builtin_ft.keys()))
    if colliding:
        raise UserPluginError(
            "FILETYPE_COLLISION",
            f"Cannot override builtin filetypes: {colliding}.",
            "Reuse builtin filetype names or choose distinct names for new filetypes.",
        )
    updated_user = {**existing_user, **added}
    merged.update(added)
    return merged, updated_user


def _normalize_tool_location(raw: str | None, plugin_id: str) -> str | None:
    if raw is None or not raw.strip():
        return None
    if any(ch in raw for ch in ("\x00", "\r", "\n")):
        raise ProtocolError("INVALID_LOCATION", f"Invalid tool_location for {plugin_id!r}.", "Provide a clean host path.")
    candidate = Path(raw.strip()).expanduser()
    if not candidate.exists():
        raise ProtocolError(
            "INVALID_LOCATION",
            f"Configured tool_location does not exist: {raw.strip()}",
            "Verify the executable or install directory path on disk.",
        )
    return str(candidate.resolve())


def _dry_run_compile(
    tool: Tool,
    filetypes: Mapping[str, FileType],
    platform: str,
    resolved: ResolvedProgram,
) -> list[str]:
    with tempfile.TemporaryDirectory(prefix="msryzen-plugin-check-") as tmp:
        ws = Path(tmp) / "ws"
        data_dir = ws / "data"
        run_dir = ws / "runs" / "dryrun"
        data_dir.mkdir(parents=True)
        run_dir.mkdir(parents=True)
        dummy_inputs: dict[str, str | list[str]] = {}
        for inp in tool.spec.inputs:
            exts = sorted({ext for ft_name in inp.types for ext in filetypes[ft_name].extensions})
            suffix = exts[0] if exts else ""
            sample = data_dir / f"sample_{inp.name}{suffix}"
            sample.write_text("dryrun", encoding="utf-8")
            vpath = f"/data/{sample.name}"
            dummy_inputs[inp.name] = [vpath] if inp.multiple else vpath
        default_params = {
            name: spec.default
            for name, spec in tool.spec.params.items()
            if spec.default is not None and spec.type != "path"
        }
        ctx = CompileContext(
            workspace=ws,
            run_dir=run_dir,
            filetypes=filetypes,
            platform=platform,
            program=resolved,
        )
        compiled = compile_command(tool, ctx, dummy_inputs, params=default_params)
        return list(compiled.argv)


def _check_collisions_and_filetypes(
    req: UserPluginInstallRequest,
    tool_id: str,
    tool_spec: ToolSpec,
    paths: UserPluginPaths,
) -> tuple[dict[str, FileType], dict[str, FileType] | None]:
    builtin_plugins, builtin_tools, builtin_ft = _collect_builtin_metadata(paths.plugins_dir)
    if (
        req.plugin_id in builtin_plugins
        or req.plugin_id in builtin_tools
        or tool_id in builtin_tools
        or tool_id in builtin_plugins
    ):
        raise UserPluginError(
            "BUILTIN_COLLISION",
            f"Plugin {req.plugin_id!r} or tool {tool_id!r} collides with a builtin plugin/tool.",
            "Choose a distinct versioned ID (e.g. 'tool-v2') instead of shadowing a builtin.",
        )
    final_dir = (paths.user_plugins_root / req.plugin_id).resolve()
    if final_dir.parent != paths.user_plugins_root:
        raise UserPluginError("INVALID_PLUGIN_ID", "Plugin destination escapes user_plugins directory.", "Use a plain plugin_id.")
    if final_dir.exists() and not req.replace_existing:
        raise UserPluginError(
            "USER_PLUGIN_EXISTS",
            f"User plugin {req.plugin_id!r} already exists.",
            "Pass replace_existing=true to update this user plugin, or choose a new versioned plugin_id.",
        )
    existing_registry = load_registry(paths.plugins_dir, user_plugins_dir=paths.user_plugins_root)
    existing_tool = existing_registry.tools.get(tool_id)
    if existing_tool is not None and not (req.replace_existing and existing_tool.is_user and existing_tool.plugin.id == req.plugin_id):
        raise UserPluginError("TOOL_ID_COLLISION", f"Tool id {tool_id!r} is already registered.", "Choose a unique tool_id.")

    merged_ft, updated_user_ft = _merge_extra_filetypes(req.extra_filetypes_yaml, builtin_ft, paths.user_plugins_root)
    used_ft = {t for inp in tool_spec.inputs for t in inp.types} | {out.type for out in tool_spec.outputs}
    unknown_ft = sorted(used_ft - merged_ft.keys())
    if unknown_ft:
        raise UserPluginError(
            "UNKNOWN_FILETYPE",
            f"Tool {tool_id!r} references unknown filetypes: {unknown_ft}.",
            "Use filetypes from /plugins/filetypes.yml or declare them in extra_filetypes_yaml.",
        )
    return merged_ft, updated_user_ft


def _validate_and_parse_specs(
    req: UserPluginInstallRequest,
    paths: UserPluginPaths,
) -> tuple[str, PluginSpec, ToolSpec, dict[str, FileType], dict[str, FileType] | None]:
    if not is_valid_plugin_id(req.plugin_id):
        raise UserPluginError(
            "INVALID_PLUGIN_ID",
            f"Invalid plugin_id {req.plugin_id!r}.",
            "Use lowercase ASCII letters, digits, '.', '_', or '-' without path separators or '..'.",
        )
    tool_id = req.tool_id or req.plugin_id
    if not is_valid_plugin_id(tool_id):
        raise UserPluginError(
            "INVALID_TOOL_ID",
            f"Invalid tool_id {tool_id!r}.",
            "Use lowercase ASCII letters, digits, '.', '_', or '-' without path separators or '..'.",
        )
    try:
        plugin_spec = PluginSpec.model_validate(_parse_yaml_doc(req.plugin_yaml, "plugin_yaml"))
        tool_spec = ToolSpec.model_validate(_parse_yaml_doc(req.tool_yaml, "tool_yaml"))
    except ValidationError as exc:
        raise UserPluginError(
            "INVALID_PLUGIN_SCHEMA",
            f"Plugin or tool YAML failed strict validation: {_format_validation_error(exc)}",
            "Fix the listed schema errors; unknown keys are forbidden.",
        ) from None
    if plugin_spec.id != req.plugin_id:
        raise UserPluginError("INVALID_PLUGIN_ID", f"plugin_yaml id {plugin_spec.id!r} must equal plugin_id {req.plugin_id!r}.", "Match plugin_id and plugin.yml id.")
    if tool_spec.id != tool_id:
        raise UserPluginError("INVALID_TOOL_ID", f"tool_yaml id {tool_spec.id!r} must equal tool_id {tool_id!r}.", "Match tool_id and tool.yml id.")

    _validate_command_templates(tool_spec)
    _validate_skill_md(req.skill_md, tool_id)
    merged_ft, updated_user_ft = _check_collisions_and_filetypes(req, tool_id, tool_spec, paths)
    return tool_id, plugin_spec, tool_spec, merged_ft, updated_user_ft


def _atomic_write_user_plugin(
    user_plugins_root: Path,
    plugin_id: str,
    tool_id: str,
    req: UserPluginInstallRequest,
) -> Path:
    user_plugins_root.mkdir(parents=True, exist_ok=True)
    final_dir = (user_plugins_root / plugin_id).resolve()
    staging_dir = user_plugins_root / f".staging-{plugin_id}-{uuid.uuid4().hex[:8]}"
    backup_dir: Path | None = None
    try:
        skill_dir = staging_dir / "skills" / tool_id
        skill_dir.mkdir(parents=True, exist_ok=False)
        (staging_dir / "plugin.yml").write_text(req.plugin_yaml.rstrip() + "\n", encoding="utf-8")
        (skill_dir / "tool.yml").write_text(req.tool_yaml.rstrip() + "\n", encoding="utf-8")
        (skill_dir / "SKILL.md").write_text(req.skill_md.rstrip() + "\n", encoding="utf-8")
        if final_dir.exists():
            if not req.replace_existing:
                raise ProtocolError(
                    "USER_PLUGIN_EXISTS",
                    f"User plugin {plugin_id!r} already exists.",
                    "Pass replace_existing=true to update this user plugin, or choose a new versioned plugin_id.",
                )
            backup_dir = user_plugins_root / f".backup-{plugin_id}-{uuid.uuid4().hex[:8]}"
            final_dir.rename(backup_dir)
        staging_dir.rename(final_dir)
    except BaseException:
        if backup_dir is not None and backup_dir.exists() and not final_dir.exists():
            backup_dir.rename(final_dir)
        raise
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        if backup_dir is not None and backup_dir.exists() and final_dir.exists():
            shutil.rmtree(backup_dir, ignore_errors=True)
    return final_dir


def _persist_extra_filetypes(user_plugins_root: Path, updated_user_ft: Mapping[str, FileType]) -> None:
    payload = {
        "protocol": 1,
        "types": {name: ft.model_dump(mode="json") for name, ft in sorted(updated_user_ft.items())},
    }
    write_text_atomic(
        user_plugins_root / "filetypes.yml",
        yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
    )


def _persist_tool_location(locations_path: Path, plugin_id: str, normalized_loc: str) -> None:
    existing_locs = load_locations(locations_path)
    existing_locs[plugin_id] = normalized_loc
    write_text_atomic(locations_path, yaml.safe_dump(existing_locs, sort_keys=True, allow_unicode=True))


def _prepare_validated_plugin(
    request: UserPluginInstallRequest,
    *,
    paths: UserPluginPaths,
) -> tuple[str, PluginSpec, dict[str, FileType] | None, str | None, ResolvedProgram, list[str]]:
    tool_id, plugin_spec, tool_spec, merged_ft, updated_user_ft = _validate_and_parse_specs(request, paths)
    platform = current_platform()
    if platform_spec(plugin_spec, platform) is None:
        raise UserPluginError(
            "UNSUPPORTED_PLATFORM",
            f"Plugin {request.plugin_id!r} does not declare support for host platform {platform!r}.",
            f"Add a '{platform}' or 'any' section under platforms in plugin.yml.",
        )

    normalized_loc = _normalize_tool_location(request.tool_location, request.plugin_id)
    user_locs = load_locations(paths.user_locations_path)
    if normalized_loc is not None:
        user_locs = {**user_locs, request.plugin_id: normalized_loc}
    config_locs = load_locations(paths.config_locations_path)

    dummy_tool = Tool(
        spec=tool_spec,
        plugin=plugin_spec,
        skill_dir=paths.user_plugins_root / request.plugin_id / "skills" / tool_id,
        is_user=True,
    )
    resolved = resolve_program(
        dummy_tool, platform, config_locs, paths.tools_root, user_locations=user_locs, use_cache=False
    )
    dry_run_argv = _dry_run_compile(dummy_tool, merged_ft, platform, resolved)
    return tool_id, plugin_spec, updated_user_ft, normalized_loc, resolved, dry_run_argv


def validate_user_plugin(
    request: UserPluginInstallRequest,
    *,
    paths: UserPluginPaths,
) -> UserPluginValidationResult:
    """Validate protocol v1 YAML, executable discovery, and dry-run compilation without writing to disk."""
    tool_id, plugin_spec, _, _, resolved, dry_run_argv = _prepare_validated_plugin(request, paths=paths)
    return UserPluginValidationResult(
        valid=True,
        plugin_id=request.plugin_id,
        tool_id=tool_id,
        version=plugin_spec.version,
        resolved_executable=str(resolved.executable) if resolved.executable is not None else None,
        dry_run_argv=dry_run_argv,
    )


def install_user_plugin(
    request: UserPluginInstallRequest,
    *,
    paths: UserPluginPaths,
    on_invalidate: Callable[[], Any] | None = None,
) -> UserPluginInstallResult:
    """Validate, dry-run compile, atomically write, and activate a new append-only user plugin."""
    tool_id, plugin_spec, updated_user_ft, normalized_loc, resolved, _ = _prepare_validated_plugin(request, paths=paths)

    final_dir = _atomic_write_user_plugin(paths.user_plugins_root, request.plugin_id, tool_id, request)
    if updated_user_ft is not None:
        _persist_extra_filetypes(paths.user_plugins_root, updated_user_ft)
    if normalized_loc is not None:
        _persist_tool_location(paths.user_locations_path, request.plugin_id, normalized_loc)

    notify_settings_changed()
    if on_invalidate is not None:
        on_invalidate()
    return UserPluginInstallResult(
        plugin_id=request.plugin_id,
        tool_id=tool_id,
        version=plugin_spec.version,
        plugin_dir=str(final_dir),
        skill_path=f"/user_plugins/{request.plugin_id}/skills/{tool_id}/SKILL.md",
        resolved_executable=str(resolved.executable) if resolved.executable is not None else None,
    )


def delete_user_plugin(
    root: Path,
    plugin_id: str,
    *,
    plugins_dir: Path | None = None,
    user_plugins_root: Path | None = None,
    on_invalidate: Callable[[], Any] | None = None,
) -> bool:
    """Remove a user-installed plugin directory and invalidate cached registries and graphs."""
    if not is_valid_plugin_id(plugin_id):
        raise UserPluginError(
            "INVALID_PLUGIN_ID",
            f"Invalid plugin_id {plugin_id!r}.",
            "Provide a valid user plugin identifier.",
        )
    resolved_root = root.resolve()
    p_dir = (plugins_dir or (resolved_root / "plugins")).resolve()
    if (p_dir / plugin_id).exists():
        raise UserPluginError(
            "BUILTIN_PLUGIN_PROTECTED",
            f"Builtin plugin {plugin_id!r} cannot be deleted.",
            "Only custom plugins under user_plugins/ can be removed.",
        )
    u_dir = (user_plugins_root or user_plugins_dir(resolved_root)).resolve()
    candidate = u_dir / plugin_id
    if candidate.is_symlink():
        raise UserPluginError(
            "INVALID_PLUGIN_ID",
            f"Refusing to follow symlink for user plugin {plugin_id!r}.",
            "Remove the symlink manually.",
        )
    target = candidate.resolve()
    if target.parent != u_dir or not target.is_dir():
        return False

    shutil.rmtree(target)
    try:
        existing_locs = load_user_tool_locations(resolved_root)
        if plugin_id in existing_locs:
            existing_locs.pop(plugin_id, None)
            payload = yaml.safe_dump(existing_locs, sort_keys=True, allow_unicode=True) if existing_locs else "{}\n"
            write_text_atomic(user_locations_path(resolved_root), payload)
    finally:
        notify_settings_changed()
        if on_invalidate is not None:
            on_invalidate()
    return True
