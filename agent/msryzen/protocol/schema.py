"""Plugin protocol v1 schema models and registry loader (L1, zero execution)."""
from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

PROTOCOL = 1
PlatformKey = Literal["linux-64", "win-64", "any"]
ToolCategory = Literal["convert", "deconv", "search", "quant", "analysis"]
_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
logger = logging.getLogger(__name__)


def is_valid_plugin_id(value: str) -> bool:
    """Return True when value is a portable, traversal-safe plugin or tool identifier."""
    if not isinstance(value, str) or not _PLUGIN_ID_RE.fullmatch(value):
        return False
    return ".." not in value and not value.endswith(".")


class ProtocolError(Exception):
    """Structured L1 protocol, validation, compilation, or discovery failure."""

    def __init__(self, code: str, message: str, next_step: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.next_step = next_step


class Strict(BaseModel):
    """Base protocol model rejecting undeclared keys to catch YAML typos early."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class FileType(Strict):
    """Declared file extension group and frontend preview hint."""

    extensions: tuple[str, ...]
    label: str
    preview: Literal["table", "text", "none"] = "none"


class FileTypes(Strict):
    """Top-level schema for filetypes.yml."""

    protocol: Literal[1]
    types: dict[str, FileType]


def _is_any_absolute(value: str) -> bool:
    """Reject POSIX, Windows drive/UNC, and drive-relative rooted paths on every OS."""
    win = PureWindowsPath(value)
    return (
        value.startswith(("/", "\\"))
        or PurePosixPath(value).is_absolute()
        or win.is_absolute()
        or bool(win.drive)
        or bool(win.root)
    )


class PlatformSpec(Strict):
    """Per-platform install layout, environment overrides, and launch adapter metadata."""

    acquire: dict[str, Any] = Field(default_factory=dict)
    bin_dir: str = "."
    lib_dir: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    exe_suffix: str = ""
    program_aliases: tuple[str, ...] = ()
    # Reserved by the protocol; implemented together with the first tool that needs them.
    launcher: Literal["java", "dotnet"] | None = None
    via: Literal["wine"] | None = None
    target: PlatformKey | None = None

    @model_validator(mode="after")
    def _relative_dirs(self) -> PlatformSpec:
        for d in (self.bin_dir, self.lib_dir):
            if d is None:
                continue
            p = PurePosixPath(d.replace("\\", "/"))
            if _is_any_absolute(d) or ".." in p.parts:
                raise ValueError(f"plugin directories must be relative to the install root: {d}")
        return self


class VersionProbeSpec(Strict):
    """Optional declarative command used by L2 to inspect a local executable's version."""

    args: tuple[str, ...] = ("--version",)
    regex: str = r"(\d+\.\d+(?:\.\d+)?)"
    tool_id: str | None = None
    expected_version: str | None = None

    @model_validator(mode="after")
    def _validate_probe(self) -> VersionProbeSpec:
        re.compile(self.regex)
        if self.tool_id is not None and not is_valid_plugin_id(self.tool_id):
            raise ValueError(f"invalid version_probe tool_id: {self.tool_id!r}")
        if not self.args:
            raise ValueError("version_probe.args must not be empty")
        return self


class PluginSpec(Strict):
    """Top-level schema for plugin.yml."""

    protocol: Literal[1]
    id: str
    version: str
    license: dict[str, Any] = Field(default_factory=dict)
    platforms: dict[PlatformKey, PlatformSpec]
    version_probe: VersionProbeSpec | None = None


class InputSpec(Strict):
    """Declared tool input slot with extension types and staging strategy."""

    name: str
    types: tuple[str, ...]
    required: bool = False
    multiple: bool = False
    stage: Literal["as_is", "link", "copy"] = "as_is"
    rename: str | None = None


class CliSpec(Strict):
    """CLI flag rendering rule for a parameter."""

    flag: str | None = None
    style: Literal["separate", "equals", "attached", "switch", "repeat", "positional"] = "separate"


class ParamSpec(Strict):
    """Declared tool parameter with type bounds, defaults, and CLI formatting."""

    type: Literal["bool", "int", "float", "str", "enum", "path"]
    default: Any = None
    min: float | None = None
    max: float | None = None
    exclusive_min: bool = False
    exclusive_max: bool = False
    values: tuple[Any, ...] | None = None
    multiple: bool = False
    filename_only: bool = False
    cli: CliSpec = CliSpec()
    resource: Literal["threads"] | None = None
    description: str = ""


class CommandSpec(Strict):
    """Command specification requiring either declarative args or a Python builder script."""

    args: tuple[str, ...] | None = None
    script: str | None = None

    @model_validator(mode="after")
    def _exactly_one(self) -> CommandSpec:
        if (self.args is None) == (self.script is None):
            raise ValueError("command needs exactly one of args / script")
        return self


_RESERVED_RUN_FILES: frozenset[str] = frozenset({
    "run.log",
    "run.json",
    "batch.json",
    ".job_spec.json",
    ".worker.json",
    ".cancel",
    ".notified",
    ".notify.lock",
    ".command_request.json",
    ".command.json",
})


def _validate_rel_run_path(value: str, field_name: str) -> str:
    if not value or not value.strip() or "\x00" in value or ":" in value:
        raise ValueError(f"{field_name} must be a non-empty relative path inside run_dir: {value!r}")
    if _is_any_absolute(value):
        raise ValueError(f"{field_name} must stay within run_dir: {value!r}")
    p = PurePosixPath(value.replace("\\", "/"))
    if ".." in p.parts or p.parts in ((), (".",)):
        raise ValueError(f"{field_name} must stay within run_dir: {value!r}")
    return value


class OutputSpec(Strict):
    """Declared output glob pattern scoped inside the run directory."""

    pattern: str
    type: str
    required: bool = False

    @model_validator(mode="after")
    def _pattern_within_run_dir(self) -> OutputSpec:
        _validate_rel_run_path(self.pattern, "output pattern")
        return self


class SuccessSpec(Strict):
    """Process exit-code success criteria."""

    exit_codes: tuple[int, ...] = (0,)


class ResourceSpec(Strict):
    """Execution timeout and memory footprint hints for scheduling."""

    timeout_s: int = 3600
    memory_gb: float | None = None


class ToolSpec(Strict):
    """Top-level schema for tool.yml."""

    protocol: Literal[1]
    id: str
    program: str | None = None
    category: ToolCategory | None = None
    inputs: tuple[InputSpec, ...] = ()
    params: dict[str, ParamSpec] = Field(default_factory=dict)
    command: CommandSpec
    outputs: tuple[OutputSpec, ...] = ()
    success: SuccessSpec = SuccessSpec()
    resources: ResourceSpec = ResourceSpec()
    stdout: str | None = None
    allow_extra_args: bool = False

    @model_validator(mode="after")
    def _stdout_within_run_dir(self) -> ToolSpec:
        if self.stdout is None:
            return self
        _validate_rel_run_path(self.stdout, "stdout")
        normalized = Path(self.stdout.replace("\\", "/")).as_posix()
        if normalized in _RESERVED_RUN_FILES:
            raise ValueError(f"stdout cannot overwrite reserved runtime file: {self.stdout!r}")
        return self


class Tool(BaseModel):
    """Loaded tool definition bound to its parent plugin and skill directory."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    spec: ToolSpec
    plugin: PluginSpec
    skill_dir: Path
    is_user: bool = False


ToolDef = Tool


class Registry(BaseModel):
    """Loaded plugin protocol registry for a target platform."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)
    platform: str
    filetypes: dict[str, FileType]
    tools: dict[str, Tool]
    skill_sources: tuple[str, ...]
    user_plugin_ids: frozenset[str] = Field(default_factory=frozenset)


PluginRegistry = Registry


def current_platform() -> str:
    """Return the normalized protocol platform key for the host OS."""
    return "win-64" if sys.platform == "win32" else "linux-64"


def _read_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def platform_spec(plugin: PluginSpec, platform: str) -> PlatformSpec | None:
    """Return the platform entry matching `platform`, falling back to `any`."""
    platforms: Mapping[str, PlatformSpec] = plugin.platforms
    return platforms.get(platform) or platforms.get("any")


def effective_platform(plugin: PluginSpec, platform: str | None = None) -> str | None:
    """Return the execution target platform (e.g. win-64 under Wine), or None if unsupported."""
    host = platform or current_platform()
    pspec = platform_spec(plugin, host)
    if pspec is None:
        return None
    return pspec.target or host


def _check_tool(spec: ToolSpec, skill_dir: Path, filetypes: dict[str, FileType]) -> None:
    if spec.id != skill_dir.name:
        raise ValueError(f"tool id {spec.id!r} must equal its skill directory name")
    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        raise ValueError(f"{skill_dir}: SKILL.md missing")
    raw_skill = skill_md.read_text(encoding="utf-8")
    if not raw_skill.lstrip().startswith("---"):
        raise ValueError(f"{skill_md}: missing YAML frontmatter delimited by '---'")
    parts = raw_skill.split("---")
    if len(parts) < 3:
        raise ValueError(f"{skill_md}: missing YAML frontmatter delimited by '---'")
    frontmatter = yaml.safe_load(parts[1]) or {}
    if not isinstance(frontmatter, dict) or frontmatter.get("name") != spec.id:
        raise ValueError(f"{skill_md}: frontmatter must be a mapping with name {spec.id!r}")
    used = {t for i in spec.inputs for t in i.types} | {o.type for o in spec.outputs}
    unknown = used - filetypes.keys()
    if unknown:
        raise ValueError(f"{spec.id}: unknown file types {sorted(unknown)}")
    if spec.command.script:
        script_path = (skill_dir / spec.command.script).resolve()
        if not script_path.is_relative_to(skill_dir.resolve()) or not script_path.is_file():
            raise ValueError(f"{spec.id}: command script {spec.command.script} missing or outside skill dir")


def _merge_user_filetypes(
    base: dict[str, FileType],
    user_plugins_dir: Path,
) -> dict[str, FileType]:
    merged = dict(base)
    user_ft_path = user_plugins_dir / "filetypes.yml"
    if not user_ft_path.is_file():
        return merged
    try:
        extra = FileTypes.model_validate(_read_yaml(user_ft_path)).types
    except (ValueError, yaml.YAMLError, OSError) as exc:
        logger.warning("Skipping invalid user filetypes.yml (%s): %s", user_ft_path, exc)
        return merged
    for name, spec in extra.items():
        if name in merged:
            logger.warning("Ignoring user filetype %r because it collides with a builtin filetype.", name)
            continue
        merged[name] = spec
    return merged


def _assert_inside_dir(path: Path, root: Path, label: str) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"user plugin {label} escapes user_plugins directory: {path}")
    return resolved


def _load_single_user_plugin(
    plugin_yml: Path,
    resolved_user_dir: Path,
    platform: str,
    filetypes: dict[str, FileType],
    builtin_ids: tuple[set[str], set[str]],
    taken_tool_ids: set[str],
) -> tuple[PluginSpec, dict[str, Tool], str] | None:
    builtin_plugin_ids, builtin_tool_ids = builtin_ids
    _assert_inside_dir(plugin_yml, resolved_user_dir, "plugin.yml")
    plugin = PluginSpec.model_validate(_read_yaml(plugin_yml))
    if not is_valid_plugin_id(plugin.id) or plugin.id != plugin_yml.parent.name:
        raise ValueError(f"user plugin id {plugin.id!r} is invalid or does not match directory {plugin_yml.parent.name!r}")
    if plugin.id in builtin_plugin_ids or plugin.id in builtin_tool_ids:
        raise ValueError(f"user plugin id {plugin.id!r} collides with a builtin plugin/tool")
    if platform_spec(plugin, platform) is None:
        return None
    skills_dir = _assert_inside_dir(plugin_yml.parent / "skills", resolved_user_dir, "skills/")
    if not skills_dir.is_dir():
        raise ValueError(f"user plugin {plugin.id!r} has no skills/ directory")
    plugin_tools: dict[str, Tool] = {}
    for tool_yml in sorted(skills_dir.glob("*/tool.yml")):
        _assert_inside_dir(tool_yml, resolved_user_dir, "tool.yml")
        _assert_inside_dir(tool_yml.parent / "SKILL.md", resolved_user_dir, "SKILL.md")
        spec = ToolSpec.model_validate(_read_yaml(tool_yml))
        if not is_valid_plugin_id(spec.id):
            raise ValueError(f"user tool id {spec.id!r} is invalid")
        if spec.command.script is not None:
            raise ValueError(f"user tool {spec.id!r} must use declarative command.args; command.script is forbidden")
        _check_tool(spec, tool_yml.parent, filetypes)
        if spec.id in taken_tool_ids or spec.id in builtin_plugin_ids or spec.id in plugin_tools:
            raise ValueError(f"user tool id {spec.id!r} collides with an existing plugin/tool")
        plugin_tools[spec.id] = Tool(spec=spec, plugin=plugin, skill_dir=tool_yml.parent, is_user=True)
    if not plugin_tools:
        raise ValueError(f"user plugin {plugin.id!r} defines no tools under skills/")
    return plugin, plugin_tools, skills_dir.as_posix()


def _load_builtin_plugins(
    plugins_dir: Path,
    platform: str,
    filetypes: dict[str, FileType],
) -> tuple[dict[str, Tool], list[str], set[str], set[str]]:
    tools: dict[str, Tool] = {}
    sources: list[str] = []
    builtin_plugin_ids: set[str] = set()
    builtin_tool_ids: set[str] = set()
    for plugin_yml in sorted(plugins_dir.glob("*/plugin.yml")):
        plugin = PluginSpec.model_validate(_read_yaml(plugin_yml))
        if plugin.id != plugin_yml.parent.name:
            raise ValueError(f"plugin id {plugin.id!r} must equal its directory name")
        builtin_plugin_ids.add(plugin.id)
        skills_dir = plugin_yml.parent / "skills"
        for tool_yml in sorted(skills_dir.glob("*/tool.yml")):
            builtin_tool_ids.add(tool_yml.parent.name)
        if platform_spec(plugin, platform) is None:
            continue
        for tool_yml in sorted(skills_dir.glob("*/tool.yml")):
            spec = ToolSpec.model_validate(_read_yaml(tool_yml))
            _check_tool(spec, tool_yml.parent, filetypes)
            if spec.id in tools:
                raise ValueError(f"duplicate tool id {spec.id!r}")
            tools[spec.id] = Tool(spec=spec, plugin=plugin, skill_dir=tool_yml.parent)
        if skills_dir.is_dir():
            sources.append(skills_dir.as_posix())
    return tools, sources, builtin_plugin_ids, builtin_tool_ids


def _load_user_plugins(
    user_plugins_dir: Path,
    platform: str,
    filetypes: dict[str, FileType],
    builtin_ids: tuple[set[str], set[str]],
    tools: dict[str, Tool],
) -> tuple[dict[str, FileType], list[str], frozenset[str]]:
    resolved_user_dir = user_plugins_dir.resolve()
    if not resolved_user_dir.is_dir():
        return filetypes, [], frozenset()
    builtin_plugin_ids, builtin_tool_ids = builtin_ids
    merged_ft = _merge_user_filetypes(filetypes, resolved_user_dir)
    taken_tool_ids = set(builtin_tool_ids) | set(tools.keys())
    extra_sources: list[str] = []
    user_plugin_ids: set[str] = set()
    for plugin_yml in sorted(resolved_user_dir.glob("*/plugin.yml")):
        try:
            loaded = _load_single_user_plugin(
                plugin_yml, resolved_user_dir, platform, merged_ft, builtin_ids, taken_tool_ids
            )
        except (ValueError, yaml.YAMLError, OSError) as exc:
            logger.warning("Skipping broken or colliding user plugin (%s): %s", plugin_yml.parent.name, exc)
            continue
        if loaded is None:
            continue
        plugin, plugin_tools, skill_src = loaded
        tools.update(plugin_tools)
        taken_tool_ids.update(plugin_tools.keys())
        user_plugin_ids.add(plugin.id)
        extra_sources.append(skill_src)
    return merged_ft, extra_sources, frozenset(user_plugin_ids)


def load_registry(
    plugins_dir: Path,
    platform: str | None = None,
    *,
    user_plugins_dir: Path | None = None,
) -> Registry:
    """Load builtin plugins fail-closed, then append isolated user plugins without builtin collisions."""
    plugins_dir = plugins_dir.resolve()
    platform = platform or current_platform()
    filetypes = FileTypes.model_validate(_read_yaml(plugins_dir / "filetypes.yml")).types
    tools, sources, builtin_plugin_ids, builtin_tool_ids = _load_builtin_plugins(plugins_dir, platform, filetypes)
    user_plugin_ids: frozenset[str] = frozenset()
    if user_plugins_dir is not None:
        filetypes, extra_sources, user_plugin_ids = _load_user_plugins(
            user_plugins_dir,
            platform,
            filetypes,
            (builtin_plugin_ids, builtin_tool_ids),
            tools,
        )
        sources.extend(extra_sources)
    return Registry(
        platform=platform,
        filetypes=filetypes,
        tools=tools,
        skill_sources=tuple(sources),
        user_plugin_ids=user_plugin_ids,
    )
