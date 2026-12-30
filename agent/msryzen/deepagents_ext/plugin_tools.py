"""L3 controlled plugin/skill installation tools and SkillsReloadMiddleware for hot reloads."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, NotRequired

import yaml
from langchain.agents.middleware.types import AgentMiddleware, AgentState, ContextT, PrivateStateAttr, ResponseT
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool
from langgraph.runtime import Runtime
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..protocol import ProtocolError
from ..runtime import (
    StudyError,
    UserPluginInstallRequest,
    UserPluginPaths,
    extract_locked_invariant_keys,
    get_study,
    get_user_skills_dir,
    install_registered_plugin,
    install_user_plugin,
    is_valid_user_skill_name,
    list_all_skills,
    notify_settings_changed,
    validate_contract_content,
    validate_user_plugin,
)
from ..utils import write_text_atomic


class InstallUserPluginInput(BaseModel):
    """Strict schema for the install_user_plugin StructuredTool."""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(
        description="Unique lowercase plugin directory ID (must not collide with any builtin plugin).",
    )
    plugin_yaml: str = Field(
        description="Full YAML content for plugin.yml matching protocol v1 PluginSpec.",
    )
    tool_yaml: str = Field(
        description="Full YAML content for tool.yml matching protocol v1 ToolSpec (declarative command.args only; command.script is forbidden).",
    )
    skill_md: str = Field(
        description="Full Markdown content for SKILL.md with YAML frontmatter (name matching tool_id and non-empty description).",
    )
    tool_id: str | None = Field(
        default=None,
        description="Optional tool ID; defaults to plugin_id when omitted.",
    )
    tool_location: str | None = Field(
        default=None,
        description="Optional host executable or install directory path to validate and persist in tool_locations.yml.",
    )
    extra_filetypes_yaml: str | None = Field(
        default=None,
        description="Optional protocol v1 FileTypes YAML extending user_plugins/filetypes.yml with non-colliding file types.",
    )
    replace_existing: bool = Field(
        default=False,
        description="Set true to atomically update an existing custom plugin under user_plugins/<plugin_id> (never replaces built-ins).",
    )
    tool_call_id: Annotated[str, InjectedToolCallId]


class ProposeUserSkillInput(BaseModel):
    """Strict input schema for HITL-gated promotion of a reusable workflow into user_skills/."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Lowercase alphanumeric/hyphen skill name matching ^[a-z0-9][a-z0-9-]{0,63}$.")
    description: str = Field(description="Concise skill description for YAML frontmatter.")
    body: str = Field(description="Markdown instructions body for SKILL.md.")
    study_id: str | None = Field(default=None, description="Optional originating study_id for invariant checks.")
    tool_call_id: Annotated[str, InjectedToolCallId]


@dataclass(frozen=True)
class UserPluginInstallerConfig:
    """Dependencies bound into the controlled install_user_plugin tool."""

    paths: UserPluginPaths
    on_invalidate: Callable[[], Any] | None = None


def _error_tool_message(name: str, tool_call_id: str, error_code: str, message: str, next_step: str) -> ToolMessage:
    err = {"ok": False, "error_code": error_code, "message": message, "next_step": next_step}
    return ToolMessage(
        json.dumps(err, ensure_ascii=False),
        name=name,
        tool_call_id=tool_call_id,
        status="error",
    )


def _ok_tool_message(name: str, tool_call_id: str, payload: Mapping[str, Any]) -> ToolMessage:
    return ToolMessage(
        json.dumps({"ok": True, **payload}, ensure_ascii=False),
        name=name,
        tool_call_id=tool_call_id,
        status="success",
    )


def _build_user_plugin_request(parsed: InstallUserPluginInput) -> UserPluginInstallRequest:
    return UserPluginInstallRequest(
        plugin_id=parsed.plugin_id,
        plugin_yaml=parsed.plugin_yaml,
        tool_yaml=parsed.tool_yaml,
        skill_md=parsed.skill_md,
        tool_id=parsed.tool_id,
        tool_location=parsed.tool_location,
        extra_filetypes_yaml=parsed.extra_filetypes_yaml,
        replace_existing=parsed.replace_existing,
    )


async def _execute_validate_user_plugin(
    config: UserPluginInstallerConfig,
    kwargs: Mapping[str, Any],
) -> ToolMessage:
    tool_call_id = str(kwargs.get("tool_call_id") or "")
    try:
        parsed = InstallUserPluginInput.model_validate(kwargs)
        result = await asyncio.to_thread(
            validate_user_plugin,
            _build_user_plugin_request(parsed),
            paths=config.paths,
        )
    except ProtocolError as exc:
        return _error_tool_message("validate_user_plugin", tool_call_id, exc.code, exc.message, exc.next_step)
    except ValidationError as exc:
        return _error_tool_message(
            "validate_user_plugin", tool_call_id, "INVALID_PLUGIN_SCHEMA", str(exc), "Fix the validate_user_plugin arguments."
        )
    return _ok_tool_message("validate_user_plugin", parsed.tool_call_id, result.to_json_dict())


def make_validate_user_plugin_tool(config: UserPluginInstallerConfig) -> BaseTool:
    """Create the read-only validate_user_plugin tool for side-effect-free dry-run checks."""
    description = (
        "Read-only dry-run validator for protocol v1 user plugins. Checks plugin_yaml, tool_yaml, "
        "SKILL.md frontmatter, filetypes, executable discovery, and command compilation without "
        "writing files or mutating the registry; returns the compiled dry-run argv preview."
    )

    async def _validate_user_plugin(**kwargs: Any) -> ToolMessage:
        return await _execute_validate_user_plugin(config, kwargs)

    return StructuredTool.from_function(
        name="validate_user_plugin",
        description=description,
        coroutine=_validate_user_plugin,
        args_schema=InstallUserPluginInput,
    )


async def _execute_install_user_plugin(
    config: UserPluginInstallerConfig,
    kwargs: Mapping[str, Any],
) -> ToolMessage | Command[Any]:
    tool_call_id = str(kwargs.get("tool_call_id") or "")
    try:
        parsed = InstallUserPluginInput.model_validate(kwargs)
        result = await asyncio.to_thread(
            install_user_plugin,
            _build_user_plugin_request(parsed),
            paths=config.paths,
            on_invalidate=config.on_invalidate,
        )
    except ProtocolError as exc:
        return _error_tool_message("install_user_plugin", tool_call_id, exc.code, exc.message, exc.next_step)
    except ValidationError as exc:
        return _error_tool_message(
            "install_user_plugin", tool_call_id, "INVALID_PLUGIN_SCHEMA", str(exc), "Fix the install_user_plugin arguments."
        )

    msg = _ok_tool_message("install_user_plugin", parsed.tool_call_id, result.to_json_dict())
    # Clear skills_metadata so SkillsMiddleware reloads newly installed plugin skills on the next turn.
    return Command(update={"skills_metadata": None, "messages": [msg]})


def make_install_user_plugin_tool(config: UserPluginInstallerConfig) -> BaseTool:
    """Create the controlled install_user_plugin tool enforcing strict validation and skill reload."""
    description = (
        "Validate and atomically register a new append-only user plugin under user_plugins/<plugin_id>/. "
        "Requires strict protocol v1 plugin_yaml, tool_yaml (declarative command.args only; no command.script), "
        "and SKILL.md frontmatter. Verifies binary discovery and dry-run command compilation before writing."
    )

    async def _install_user_plugin(**kwargs: Any) -> ToolMessage | Command[Any]:
        return await _execute_install_user_plugin(config, kwargs)

    return StructuredTool.from_function(
        name="install_user_plugin",
        description=description,
        coroutine=_install_user_plugin,
        args_schema=InstallUserPluginInput,
    )


def _resolve_skill_dest_safe(root: Path, name: str) -> Path:
    user_skills_dir = get_user_skills_dir(root, create=True)
    if user_skills_dir.is_symlink():
        raise ValueError("user_skills directory cannot be a symlink.")
    skill_dir = user_skills_dir / name
    dest = skill_dir / "SKILL.md"
    if skill_dir.is_symlink() or dest.is_symlink():
        raise ValueError(f"Refusing to write skill through symlink at '{name}'.")
    resolved_root = user_skills_dir.resolve()
    if not skill_dir.resolve().is_relative_to(resolved_root) or not dest.resolve().is_relative_to(resolved_root):
        raise ValueError(f"Skill path escapes user_skills directory: '{name}'.")
    return dest


def _install_proposed_skill(
    workspace_root: Path,
    root: Path,
    parsed: ProposeUserSkillInput,
    on_invalidate: Callable[[], Any] | None,
) -> dict[str, Any]:
    if not is_valid_user_skill_name(parsed.name):
        raise ValueError(f"Invalid skill name '{parsed.name}': use lowercase letters, digits, and hyphens.")
    if any(ch in parsed.description for ch in ("\x00", "\r", "\n")):
        raise ValueError("description must be a single line without NUL or newline characters.")
    desc = parsed.description.strip()
    if not desc or len(desc) > 500:
        raise ValueError("description must be between 1 and 500 characters.")
    locked_keys: tuple[str, ...] = ()
    sid = (parsed.study_id or "").strip()
    if sid:
        study = get_study(workspace_root, sid)
        if study is None:
            raise StudyError("STUDY_NOT_FOUND", f"Study not found: {sid}.", "Provide a valid study_id or omit study_id.")
        locked_keys = extract_locked_invariant_keys(study.get("invariants"))
    desc_errors = validate_contract_content(desc, locked_invariant_keys=locked_keys, min_len=1, max_len=500)
    if desc_errors:
        raise ValueError(f"Contract Gate rejected skill description: {'; '.join(desc_errors)}")
    body_errors = validate_contract_content(parsed.body, locked_invariant_keys=locked_keys, min_len=20, max_len=8000)
    if body_errors:
        raise ValueError(f"Contract Gate rejected skill body: {'; '.join(body_errors)}")
    _, existing = list_all_skills(root)
    protected = {entry.name for entry in existing if entry.source != "user_skill"}
    if parsed.name in protected:
        raise ValueError(f"Skill name '{parsed.name}' collides with a protected built-in or plugin skill.")
    dest = _resolve_skill_dest_safe(root, parsed.name)
    fm = yaml.safe_dump({"name": parsed.name, "description": desc}, sort_keys=False, allow_unicode=True).strip()
    skill_text = f"---\n{fm}\n---\n\n{parsed.body.strip()}\n"
    write_text_atomic(dest, skill_text)
    notify_settings_changed()
    if on_invalidate is not None:
        on_invalidate()
    return {"name": parsed.name, "path": f"/user_skills/{parsed.name}/SKILL.md"}


def make_propose_user_skill_tool(
    workspace_root: Path,
    root: Path,
    *,
    on_invalidate: Callable[[], Any] | None = None,
) -> BaseTool:
    """Create the HITL-gated propose_user_skill tool with Contract Gate validation and hot reload."""
    resolved_ws = workspace_root.resolve()
    resolved_root = root.resolve()

    async def _propose_user_skill(**kwargs: Any) -> ToolMessage | Command[Any]:
        call_id = str(kwargs.get("tool_call_id") or "")
        try:
            parsed = ProposeUserSkillInput.model_validate(kwargs)
            installed = await asyncio.to_thread(_install_proposed_skill, resolved_ws, resolved_root, parsed, on_invalidate)
        except ProtocolError as exc:
            return _error_tool_message("propose_user_skill", call_id, exc.code, exc.message, exc.next_step)
        except (ValidationError, ValueError) as exc:
            return _error_tool_message(
                "propose_user_skill", call_id, "INVALID_USER_SKILL", str(exc), "Fix skill frontmatter or body."
            )
        msg = _ok_tool_message("propose_user_skill", parsed.tool_call_id, installed)
        return Command(update={"skills_metadata": None, "messages": [msg]})

    return StructuredTool.from_function(
        name="propose_user_skill",
        description=(
            "Promote a validated multi-step procedure into MSRYZEN_DATA_DIR/user_skills/<name>/SKILL.md "
            "after Contract Gate validation and mandatory human approval."
        ),
        coroutine=_propose_user_skill,
        args_schema=ProposeUserSkillInput,
    )


class InstallToolInput(BaseModel):
    """Strict input schema for installing a built-in redistributable plugin."""

    model_config = ConfigDict(extra="forbid")

    plugin_id: str = Field(
        description="Built-in plugin ID declared with redistributable=true and a pinned HTTPS SHA256 archive.",
    )
    tool_call_id: Annotated[str, InjectedToolCallId]


def make_install_tool(
    root: Path,
    *,
    on_invalidate: Callable[[], Any] | None = None,
) -> BaseTool:
    """Create the protocol-driven install_tool that downloads and verifies built-in open-source plugins."""
    resolved_root = root.resolve()

    async def _install_tool(**kwargs: Any) -> ToolMessage | Command[Any]:
        call_id = str(kwargs.get("tool_call_id") or "")
        try:
            parsed = InstallToolInput.model_validate(kwargs)
            plugin, installed_dir = await asyncio.to_thread(
                install_registered_plugin,
                resolved_root,
                parsed.plugin_id,
                on_invalidate=on_invalidate,
                remote_only=True,
            )
        except ProtocolError as exc:
            return _error_tool_message("install_tool", call_id, exc.code, exc.message, exc.next_step)
        except ValidationError as exc:
            return _error_tool_message(
                "install_tool", call_id, "INVALID_PLUGIN_ID", str(exc), "Provide a valid built-in plugin_id."
            )
        payload = {
            "plugin_id": plugin.id,
            "version": plugin.version,
            "install_dir": str(installed_dir),
            "installed_via": "managed",
        }
        msg = _ok_tool_message("install_tool", parsed.tool_call_id, payload)
        return Command(update={"skills_metadata": None, "messages": [msg]})

    return StructuredTool.from_function(
        name="install_tool",
        description=(
            "Download, SHA256-verify, and install a built-in redistributable open-source plugin declared "
            "in plugin.yml into MSRYZEN_DATA_DIR/tools/. Fails closed for manual, build-only, or non-redistributable tools."
        ),
        coroutine=_install_tool,
        args_schema=InstallToolInput,
    )


class _SkillsReloadState(AgentState[ResponseT]):
    """Private state channel tracking which AgentFactory version/fingerprint loaded skills_metadata."""

    _skills_registry_version: NotRequired[Annotated[int | str, PrivateStateAttr]]


class SkillsReloadMiddleware(AgentMiddleware[_SkillsReloadState[ResponseT], ContextT, ResponseT]):
    """Reset skills_metadata whenever AgentFactory invalidates or skill sources change across restarts."""

    state_schema = _SkillsReloadState  # type: ignore[assignment]  # extends AgentState with private registry version

    def __init__(self, registry_version: int | str) -> None:
        super().__init__()
        self._registry_version = registry_version

    def _sync(self, state: Mapping[str, Any]) -> dict[str, Any] | None:
        if state.get("_skills_registry_version") == self._registry_version:
            return None
        return {"skills_metadata": None, "_skills_registry_version": self._registry_version}

    def before_agent(
        self,
        state: _SkillsReloadState[ResponseT],
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        _ = runtime
        return self._sync(state)

    async def abefore_agent(
        self,
        state: _SkillsReloadState[ResponseT],
        runtime: Runtime[ContextT],
    ) -> dict[str, Any] | None:
        _ = runtime
        return self._sync(state)
