"""Pure-function protocol compiler: input/param validation, staging plan, and shell-free argv assembly."""
from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr, ValidationError, create_model

from .discovery import ResolvedProgram
from .schema import PROTOCOL, FileType, ParamSpec, ProtocolError, Registry, Tool

_STEM_RE = re.compile(r"\{input\.(\w+)\.stem\}")

StageMode = Literal["as_is", "link", "copy"]


@dataclass(frozen=True)
class StageOp:
    """Single input staging operation from workspace source to run directory."""

    input_name: str
    source: Path
    destination: Path
    mode: StageMode


@dataclass(frozen=True)
class CompileContext:
    """Target workspace, run directory, registry metadata, and resolved program."""

    workspace: Path
    run_dir: Path
    filetypes: Mapping[str, FileType] = field(default_factory=dict)
    platform: str = "linux-64"
    program: ResolvedProgram | Sequence[str] | None = None

    @classmethod
    def from_registry(
        cls,
        registry: Registry,
        workspace: Path,
        run_dir: Path,
        program: ResolvedProgram | Sequence[str] | None = None,
    ) -> CompileContext:
        """Build a compilation context from a loaded plugin registry."""
        return cls(
            workspace=workspace,
            run_dir=run_dir,
            filetypes=registry.filetypes,
            platform=registry.platform,
            program=program,
        )


@dataclass(frozen=True)
class CompiledCommand:
    """Deterministic, shell-free compilation output ready for L2 execution."""

    argv: list[str]
    cwd: Path
    stage_ops: list[StageOp]
    resolved_inputs: dict[str, list[Path]]
    resolved_params: dict[str, Any]
    command_script: Path | None = None
    command_script_payload: dict[str, Any] | None = None


def to_virtual(path: Path, workspace: Path) -> str:
    """Convert a real path under workspace into the virtual '/' root view."""
    return "/" + path.relative_to(workspace).as_posix()


def posix_to_wine_path(path: Path | str) -> str:
    """Convert a POSIX absolute path (/a/b) to a Wine Z: drive path (Z:\\a\\b)."""
    raw = str(path)
    if not raw.startswith("/"):
        return raw
    return "Z:" + raw.replace("/", "\\")


def _matches_extensions(path: Path, exts: set[str]) -> bool:
    lowered = path.name.lower()
    return any(lowered.endswith(ext.lower()) for ext in exts)


def _workspace_file(raw: Any, workspace: Path, what: str, code: str = "INVALID_INPUT") -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ProtocolError(code, f"{what} path is invalid: {raw!r}.", "Provide a valid path inside the workspace.")
    root = workspace.resolve()
    path = (root / raw.replace("\\", "/").lstrip("/")).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ProtocolError(
            code,
            f"{what} must be a file or subfolder inside the workspace: {raw}.",
            "Use a path inside the workspace, e.g. /data/file.",
        )
    if not path.exists():
        raise ProtocolError(
            code,
            f"{what} does not exist: {raw}.",
            "Check the path with ls; '/' is the workspace root.",
        )
    return path


def validate_inputs(
    tool: Tool,
    given: Mapping[str, str | list[str]],
    workspace: Path,
    filetypes: Mapping[str, FileType],
) -> dict[str, list[Path]]:
    """Validate declared input slots, workspace bounds, multiplicity, and extensions."""
    specs = {i.name: i for i in tool.spec.inputs}
    unknown = set(given) - specs.keys()
    if unknown:
        raise ProtocolError("INVALID_INPUT", f"Unknown inputs {sorted(unknown)}.", f"Declared inputs: {list(specs)}.")
    result: dict[str, list[Path]] = {}
    for name, spec in specs.items():
        raw = given.get(name)
        if raw is None or raw == []:
            if spec.required:
                raise ProtocolError(
                    "INVALID_INPUT",
                    f"Input '{name}' is required.",
                    f"Provide a {'/'.join(spec.types)} file.",
                )
            continue
        if not isinstance(raw, (str, list)):
            raise ProtocolError(
                "INVALID_INPUT",
                f"Input '{name}' must be a path or list of paths.",
                "Pass valid string path(s).",
            )
        items = raw if isinstance(raw, list) else [raw]
        if len(items) > 1 and not spec.multiple:
            raise ProtocolError("INVALID_INPUT", f"Input '{name}' takes a single file.", "Pass one path.")
        exts = {e for t in spec.types for e in filetypes[t].extensions}
        paths = [_workspace_file(p, workspace, f"Input '{name}'") for p in items]
        for p in paths:
            if exts and not _matches_extensions(p, exts):
                raise ProtocolError(
                    "INVALID_INPUT",
                    f"Input '{name}' must be one of {sorted(exts)}: {p.name}.",
                    "Pass a file of the declared type.",
                )
        result[name] = paths
    return result


def _param_type(spec: ParamSpec) -> Any:
    base: Any
    if spec.type == "bool":
        base = StrictBool
    elif spec.type == "enum":
        base = Literal[tuple(spec.values or ())]  # type: ignore[misc]  # dynamic Literal from validated YAML tuple
    elif spec.type in ("str", "path"):
        base = StrictStr
    else:
        bounds = {
            ("gt" if spec.exclusive_min else "ge"): spec.min,
            ("lt" if spec.exclusive_max else "le"): spec.max,
        }
        number = StrictInt if spec.type == "int" else StrictFloat | StrictInt
        base = Annotated[number, Field(**{k: v for k, v in bounds.items() if v is not None})]
    return list[base] if spec.multiple else base


def _validate_filename_only(value: Any, param_name: str) -> None:
    items = value if isinstance(value, list) else [value]
    for item in items:
        s = str(item)
        if not s or not s.strip() or "\x00" in s or ":" in s or "/" in s or "\\" in s or s.startswith("."):
            raise ProtocolError(
                "INVALID_PARAM",
                f"Parameter '{param_name}' must be a plain filename inside run_dir: {item!r}",
                "Pass a plain filename without directory separators or '..'.",
            )


def _default_threads(spec: ParamSpec) -> int:
    value = max(1, (os.cpu_count() or 2) // 2)
    if spec.min is not None:
        lo = int(spec.min) + (1 if spec.exclusive_min else 0)
        value = max(lo, value)
    if spec.max is not None:
        hi = int(spec.max) - (1 if spec.exclusive_max else 0)
        value = min(hi, value)
    return max(1, value)


def validate_params(tool: Tool, given: Mapping[str, Any], workspace: Path) -> dict[str, Any]:
    """Validate tool parameters strictly against declared types, bounds, and workspace path rules."""
    fields = {name: (_param_type(spec) | None, None) for name, spec in tool.spec.params.items()}
    model = create_model(f"{tool.spec.id}_params", __config__={"extra": "forbid"}, **fields)  # type: ignore[call-overload]  # dynamic Pydantic model from YAML param specs
    try:
        values = model.model_validate(dict(given)).model_dump(exclude_none=True)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ProtocolError("INVALID_PARAM", problems, "Fix the listed parameters; see the tool's SKILL.md.") from None
    for name, spec in tool.spec.params.items():
        if spec.type == "path" and name in values:
            raw_val = values[name]
            if isinstance(raw_val, list):
                values[name] = [
                    str(_workspace_file(v, workspace, f"Parameter '{name}'", "INVALID_PARAM"))
                    for v in raw_val
                ]
            else:
                values[name] = str(_workspace_file(raw_val, workspace, f"Parameter '{name}'", "INVALID_PARAM"))
        if spec.filename_only and name in values:
            _validate_filename_only(values[name], name)
        if spec.resource == "threads" and name not in values:
            values[name] = _default_threads(spec)
    return values


def _known_extensions(
    input_name: str,
    tool: Tool | None,
    filetypes: Mapping[str, FileType] | None,
) -> tuple[str, ...]:
    if not filetypes:
        return ()
    if tool is not None:
        spec = next((i for i in tool.spec.inputs if i.name == input_name), None)
        if spec is not None:
            exts = {ext for t in spec.types if t in filetypes for ext in filetypes[t].extensions}
            return tuple(sorted(exts, key=len, reverse=True))
    exts = {ext for ft in filetypes.values() for ext in ft.extensions}
    return tuple(sorted(exts, key=len, reverse=True))


def _strip_stem(path: Path, known_exts: tuple[str, ...]) -> str:
    name = path.name
    lowered = name.lower()
    for ext in known_exts:
        if ext and lowered.endswith(ext.lower()) and len(name) > len(ext):
            return name[: -len(ext)]
    return path.stem


def render_template(
    template: str,
    staged: Mapping[str, list[Path]],
    filetypes: Mapping[str, FileType] | None = None,
    tool: Tool | None = None,
) -> str:
    """Expand `{input.<name>.stem}` placeholders using longest matching declared extensions."""

    def _stem(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in staged or not staged[key]:
            raise ProtocolError(
                "COMMAND_BUILD_FAILED",
                f"Template refers to missing input '{key}'.",
                "Provide that input.",
            )
        return _strip_stem(staged[key][0], _known_extensions(key, tool, filetypes))

    return _STEM_RE.sub(_stem, template)


render = render_template


def _collision_key(dst: Path, platform: str) -> str:
    norm = os.path.normpath(dst)
    return norm.lower() if platform == "win-64" else norm


def _ensure_within_run_dir(dst: Path, run_dir: Path, raw_name: str) -> None:
    norm_run = Path(os.path.normpath(run_dir))
    norm_dst = Path(os.path.normpath(dst))
    if not norm_dst.is_relative_to(norm_run) or norm_dst == norm_run:
        raise ProtocolError(
            "COMMAND_BUILD_FAILED",
            f"Staged destination escapes run directory: {raw_name!r}.",
            "Keep staged input rename templates relative to run_dir.",
        )


def build_staging_plan(
    tool: Tool,
    inputs: Mapping[str, list[Path]],
    run_dir: Path,
    filetypes: Mapping[str, FileType] | None = None,
    *,
    platform: str = "linux-64",
) -> tuple[list[StageOp], dict[str, list[Path]]]:
    """Build deterministic staging operations and resolved input paths, rejecting destination collisions."""
    stage_ops: list[StageOp] = []
    resolved_inputs: dict[str, list[Path]] = {}
    seen: set[str] = set()
    for spec in tool.spec.inputs:
        if spec.name not in inputs:
            continue
        if spec.stage == "as_is":
            resolved_inputs[spec.name] = list(inputs[spec.name])
            continue
        dst_paths: list[Path] = []
        for src in inputs[spec.name]:
            name = render_template(spec.rename, inputs, filetypes=filetypes, tool=tool) if spec.rename else src.name
            dst = run_dir / name
            _ensure_within_run_dir(dst, run_dir, name)
            key = _collision_key(dst, platform)
            if key in seen:
                raise ProtocolError(
                    "COMMAND_BUILD_FAILED",
                    f"Multiple staged inputs map to the same destination {dst.name}.",
                    "Use distinct input file names or avoid a colliding rename template.",
                )
            seen.add(key)
            stage_ops.append(StageOp(input_name=spec.name, source=src, destination=dst, mode=spec.stage))
            dst_paths.append(dst)
        resolved_inputs[spec.name] = dst_paths
    return stage_ops, resolved_inputs


def _format_scalar(value: Any) -> str:
    return str(value).lower() if isinstance(value, bool) else str(value)


def param_tokens(spec: ParamSpec, value: Any) -> list[str]:
    """Render a validated parameter value into CLI argv tokens according to CliSpec."""
    cli = spec.cli
    if cli.style == "switch":
        return [cli.flag] if value and cli.flag else []
    values = value if isinstance(value, list) else [value]
    if not values:
        return []
    if cli.style == "positional" or cli.flag is None:
        return [_format_scalar(v) for v in values]
    if cli.style == "equals":
        return [f"{cli.flag}={','.join(_format_scalar(v) for v in values)}"]
    if cli.style == "attached":
        return [f"{cli.flag}{','.join(_format_scalar(v) for v in values)}"]
    if cli.style == "repeat":
        return [tok for v in values for tok in (cli.flag, _format_scalar(v))]
    return [cli.flag, ",".join(_format_scalar(v) for v in values)]


def _is_wine_context(context: CompileContext) -> bool:
    return isinstance(context.program, ResolvedProgram) and context.program.via == "wine"


def _format_param_for_cli(spec: ParamSpec, value: Any, *, wine_paths: bool) -> Any:
    if not wine_paths or spec.type != "path":
        return value
    if isinstance(value, list):
        return [posix_to_wine_path(item) for item in value]
    return posix_to_wine_path(value)


def _format_host_path(path: Path, *, wine_paths: bool) -> str:
    return posix_to_wine_path(path) if wine_paths else str(path)


def _format_staged_input(path: Path, run_dir: Path, *, wine_paths: bool) -> str:
    """Use run_dir-relative filenames for native staged inputs (cwd=run_dir) to avoid fixed-buffer/MAX_PATH limits."""
    if not wine_paths and path.is_relative_to(run_dir):
        return path.relative_to(run_dir).as_posix()
    return _format_host_path(path, wine_paths=wine_paths)


_EMBEDDED_INPUT_RE = re.compile(r"\{input:([A-Za-z0-9_.-]+)\}")


def _expand_embedded_input(
    token: str,
    tool: Tool,
    staged: Mapping[str, list[Path]],
    context: CompileContext,
    *,
    wine_paths: bool,
) -> list[str] | None:
    match = _EMBEDDED_INPUT_RE.search(token)
    if match is None:
        return None
    name = match.group(1)
    paths = staged.get(name, [])
    if not paths:
        return []
    out: list[str] = []
    for path in paths:
        formatted = _format_staged_input(path, context.run_dir, wine_paths=wine_paths)
        expanded = token[: match.start()] + formatted + token[match.end() :]
        rendered = render_template(expanded, staged, filetypes=context.filetypes, tool=tool)
        if "{run_dir}" in rendered:
            rendered = rendered.replace("{run_dir}", _format_host_path(context.run_dir, wine_paths=wine_paths))
        out.append(rendered)
    return out


def _expand_all_params(
    specs: Mapping[str, ParamSpec],
    params: Mapping[str, Any],
    *,
    wine_paths: bool,
) -> list[str]:
    tokens: list[str] = []
    for name, spec in specs.items():
        if name in params and spec.cli.style != "positional":
            tokens.extend(param_tokens(spec, _format_param_for_cli(spec, params[name], wine_paths=wine_paths)))
    return tokens


def _expand_token(
    token: str,
    tool: Tool,
    resolved: tuple[Mapping[str, list[Path]], Mapping[str, Any], Sequence[str]],
    context: CompileContext,
) -> list[str]:
    staged, params, extra_args = resolved
    specs = tool.spec.params
    wine_paths = _is_wine_context(context)
    if token == "{params}":
        return _expand_all_params(specs, params, wine_paths=wine_paths)
    if token.startswith("{param:") and token.endswith("}"):
        name = token[7:-1]
        if name not in params:
            return []
        spec = specs[name]
        return param_tokens(spec, _format_param_for_cli(spec, params[name], wine_paths=wine_paths))
    if token.startswith("{input:") and token.endswith("}"):
        return [_format_staged_input(p, context.run_dir, wine_paths=wine_paths) for p in staged.get(token[7:-1], [])]
    if token == "{run_dir}":
        return [_format_host_path(context.run_dir, wine_paths=wine_paths)]
    if token == "{extra_args}":
        return [str(arg) for arg in extra_args]
    embedded = _expand_embedded_input(token, tool, staged, context, wine_paths=wine_paths)
    if embedded is not None:
        return embedded
    rendered = render_template(token, staged, filetypes=context.filetypes, tool=tool)
    if "{run_dir}" in rendered:
        rendered = rendered.replace("{run_dir}", _format_host_path(context.run_dir, wine_paths=wine_paths))
    return [rendered]


def _program_prefix(program: ResolvedProgram | Sequence[str] | None) -> list[str]:
    if program is None:
        return []
    if isinstance(program, ResolvedProgram):
        return program.argv_prefix
    return [str(part) for part in program]


def build_argv(
    tool: Tool,
    resolved_inputs: Mapping[str, list[Path]],
    resolved_params: Mapping[str, Any],
    context: CompileContext,
    extra_args: Sequence[str] = (),
) -> list[str]:
    """Assemble the final shell-free argv list for declarative command.args tools."""
    argv = _program_prefix(context.program)
    arg_templates = tool.spec.command.args or ()
    resolved = (resolved_inputs, resolved_params, extra_args)
    for token in arg_templates:
        argv.extend(_expand_token(token, tool, resolved, context))
    if extra_args and "{extra_args}" not in arg_templates:
        argv.extend(str(arg) for arg in extra_args)
    return argv


def _build_script_command(
    tool: Tool,
    context: CompileContext,
    stage_ops: list[StageOp],
    resolved: tuple[dict[str, list[Path]], dict[str, Any], Sequence[str]],
) -> CompiledCommand:
    resolved_inputs, validated_params, extra_args = resolved
    script_rel = tool.spec.command.script or ""
    script_path = (tool.skill_dir / script_rel).resolve()
    if not script_path.is_relative_to(tool.skill_dir.resolve()) or not script_path.is_file():
        raise ProtocolError(
            "COMMAND_BUILD_FAILED",
            f"Command script {script_rel!r} missing or outside skill directory.",
            "Fix the plugin's command.script path.",
        )
    program_argv = _program_prefix(context.program)
    payload: dict[str, Any] = {
        "protocol": PROTOCOL,
        "platform": context.platform,
        "program": program_argv,
        "run_dir": str(context.run_dir),
        "inputs": {name: [str(p) for p in paths] for name, paths in resolved_inputs.items()},
        "params": dict(validated_params),
        "extra_args": [str(arg) for arg in extra_args],
    }
    if _is_wine_context(context):
        payload["via"] = "wine"
        payload["wine_run_dir"] = posix_to_wine_path(context.run_dir)
        payload["wine_inputs"] = {
            name: [posix_to_wine_path(p) for p in paths] for name, paths in resolved_inputs.items()
        }
    return CompiledCommand(
        argv=program_argv,
        cwd=context.run_dir,
        stage_ops=stage_ops,
        resolved_inputs=resolved_inputs,
        resolved_params=validated_params,
        command_script=script_path,
        command_script_payload=payload,
    )


def compile_command(
    tool: Tool,
    context: CompileContext,
    inputs: Mapping[str, str | list[str]],
    params: Mapping[str, Any] | None = None,
    extra_args: Sequence[str] = (),
) -> CompiledCommand:
    """Validate inputs/params, plan staging, and compile argv or command_script payload."""
    if extra_args and not tool.spec.allow_extra_args:
        raise ProtocolError(
            "INVALID_PARAM",
            f"Tool '{tool.spec.id}' does not allow extra_args.",
            "Remove extra_args or use declared params.",
        )
    validated_inputs = validate_inputs(tool, inputs, context.workspace, context.filetypes)
    validated_params = validate_params(tool, params or {}, context.workspace)
    stage_ops, resolved_inputs = build_staging_plan(
        tool,
        validated_inputs,
        context.run_dir,
        context.filetypes,
        platform=context.platform,
    )
    if tool.spec.command.script is not None:
        return _build_script_command(tool, context, stage_ops, (resolved_inputs, validated_params, extra_args))
    argv = build_argv(tool, resolved_inputs, validated_params, context, extra_args)
    return CompiledCommand(
        argv=argv,
        cwd=context.run_dir,
        stage_ops=stage_ops,
        resolved_inputs=resolved_inputs,
        resolved_params=validated_params,
    )
