"""L3 LangChain MCP tool adapter with collision-proof namespacing and annotation extraction."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langchain_core._api import suppress_langchain_beta_warning
from langchain_core.tools import BaseTool

from ..runtime import assign_namespaced_names, register_mcp_tool_builder
from .study_tools import STUDY_TOOL_NAMES

with suppress_langchain_beta_warning():
    from langchain.mcp import as_langchain_tool

BUILTIN_RESERVED_TOOL_NAMES: frozenset[str] = (
    frozenset({
        "run_tool",
        "run_background_command",
        "execute",
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "glob",
        "grep",
        "task",
        "write_todos",
        "validate_user_plugin",
        "install_user_plugin",
        "propose_user_skill",
        "check_run",
        "cancel_run",
    })
    | STUDY_TOOL_NAMES
)


def _bool_hint(mapping: Mapping[str, Any], snake: str, camel: str) -> bool | None:
    raw = mapping.get(snake) if snake in mapping else mapping.get(camel)
    return raw if isinstance(raw, bool) else None


def _annotations_from_raw_tool(raw_tool: Any) -> tuple[bool | None, bool | None]:
    annotations = getattr(raw_tool, "annotations", None)
    if annotations is None:
        return None, None
    if isinstance(annotations, Mapping):
        return _bool_hint(annotations, "read_only_hint", "readOnlyHint"), _bool_hint(
            annotations, "destructive_hint", "destructiveHint"
        )
    ro = getattr(annotations, "read_only_hint", None)
    if ro is None:
        ro = getattr(annotations, "readOnlyHint", None)
    dest = getattr(annotations, "destructive_hint", None)
    if dest is None:
        dest = getattr(annotations, "destructiveHint", None)
    return (ro if isinstance(ro, bool) else None), (dest if isinstance(dest, bool) else None)


def extract_mcp_annotations(tool: BaseTool) -> tuple[bool | None, bool | None]:
    """Extract normalized (read_only_hint, destructive_hint) booleans from an adapted MCP tool."""
    meta = tool.metadata
    if not isinstance(meta, Mapping):
        return None, None
    normalized = meta.get("msryzen_mcp")
    if isinstance(normalized, Mapping):
        ro = normalized.get("read_only_hint")
        dest = normalized.get("destructive_hint")
        if isinstance(ro, bool) or isinstance(dest, bool):
            return (ro if isinstance(ro, bool) else None), (dest if isinstance(dest, bool) else None)
    mcp_meta = meta.get("mcp")
    tool_meta = mcp_meta.get("tool") if isinstance(mcp_meta, Mapping) else None
    annotations = tool_meta.get("annotations") if isinstance(tool_meta, Mapping) else None
    if not isinstance(annotations, Mapping):
        return None, None
    return _bool_hint(annotations, "read_only_hint", "readOnlyHint"), _bool_hint(
        annotations, "destructive_hint", "destructiveHint"
    )


def _safe_namespaced_name(candidate: str) -> str:
    if candidate in BUILTIN_RESERVED_TOOL_NAMES:
        return f"mcp_ext__{candidate}"
    return candidate


async def build_langchain_mcp_tools(
    server_name: str,
    client: Any,
    raw_tools: Sequence[Any],
) -> list[BaseTool]:
    """Adapt FastMCP tools via official langchain.mcp.as_langchain_tool with prefix isolation."""
    namespaced = assign_namespaced_names(server_name, [str(getattr(t, "name", "")) for t in raw_tools])
    adapted: list[BaseTool] = []
    for raw_tool, ns_name in zip(raw_tools, namespaced, strict=True):
        lc_tool = await as_langchain_tool(raw_tool, client)
        ro_hint, dest_hint = extract_mcp_annotations(lc_tool)
        if ro_hint is None and dest_hint is None:
            ro_hint, dest_hint = _annotations_from_raw_tool(raw_tool)
        safe_name = _safe_namespaced_name(ns_name)
        raw_desc = (lc_tool.description or "").strip()
        prefixed_desc = f"[MCP: {server_name}] {raw_desc}" if raw_desc else f"[MCP: {server_name}]"
        base_meta = dict(lc_tool.metadata) if isinstance(lc_tool.metadata, Mapping) else {}
        base_meta["msryzen_mcp"] = {
            "server": server_name,
            "original_name": str(getattr(raw_tool, "name", "")),
            "read_only_hint": ro_hint,
            "destructive_hint": dest_hint,
        }
        adapted.append(
            lc_tool.model_copy(
                update={
                    "name": safe_name,
                    "description": prefixed_desc,
                    "metadata": base_meta,
                }
            )
        )
    return adapted


def ensure_mcp_tool_builder_registered() -> None:
    """Register the official LangChain MCP tool builder with the L2 McpManager."""
    register_mcp_tool_builder(build_langchain_mcp_tools)


ensure_mcp_tool_builder_registered()
