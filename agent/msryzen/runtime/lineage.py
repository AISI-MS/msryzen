"""L2 read-only provenance lineage builder with live dead-worker reconciliation."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ..models import LineageEdge, LineageGraph, LineageNode, ToolSource
from ..protocol import load_registry
from ..utils import read_json
from .jobs import reconcile_record
from .runner import RUNS_DIR
from .settings import user_plugins_dir

logger = logging.getLogger(__name__)
_ToolMeta = dict[str, tuple[str | None, ToolSource]]


def _reconcile_if_active(
    workspace_root: Path,
    run_dir: Path,
    raw_run: dict[str, Any],
    reconciled_batches: set[str],
) -> dict[str, Any]:
    if raw_run.get("status") not in ("running", "pending"):
        return raw_run
    batch_id = raw_run.get("batch_id")
    if isinstance(batch_id, str) and batch_id and batch_id not in reconciled_batches:
        reconciled_batches.add(batch_id)
        runs_root = (workspace_root / RUNS_DIR).resolve()
        candidate = (runs_root / batch_id).resolve()
        if candidate.parent == runs_root and candidate.is_dir():
            reconcile_record(candidate, workspace_root=workspace_root, include_log_tail=False)
    reconciled = reconcile_record(run_dir, workspace_root=workspace_root, include_log_tail=False)
    return reconciled if reconciled is not None else raw_run


def _load_tool_metadata(root: Path | None) -> _ToolMeta:
    if root is None:
        return {}
    plugins_dir = root.resolve() / "plugins"
    if not plugins_dir.is_dir():
        return {}
    try:
        registry = load_registry(plugins_dir, user_plugins_dir=user_plugins_dir(root))
    except (ValueError, OSError) as exc:
        logger.warning("Skipping plugin metadata enrichment for lineage: %s", exc)
        return {}
    return {
        tool_id: (tool.spec.category, "user" if tool.is_user else "builtin")
        for tool_id, tool in registry.tools.items()
    }


def _to_lineage_node(raw_run: dict[str, Any], run_dir: Path, tool_meta: _ToolMeta) -> LineageNode:
    normalized = dict(raw_run)
    normalized.setdefault("run_id", run_dir.name)
    normalized.setdefault("tool", "")
    meta = tool_meta.get(str(normalized["tool"]))
    if meta is not None:
        declared_category, source = meta
        if not normalized.get("category") and declared_category:
            normalized["category"] = declared_category
        if not normalized.get("tool_source"):
            normalized["tool_source"] = source
    return LineageNode.model_validate(normalized)


def _iter_input_parents(inputs: Mapping[str, Any]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for input_name, value in inputs.items():
        items = value if isinstance(value, list) else [value]
        for entry in items:
            if not isinstance(entry, Mapping):
                continue
            parent = entry.get("parent_run")
            if isinstance(parent, str) and parent:
                pairs.append((parent, input_name))
    return pairs


def _append_edge(
    edges: list[LineageEdge],
    seen: set[tuple[str, str, str]],
    source: str,
    target: str,
    input_name: str,
) -> None:
    key = (source, target, input_name)
    if key not in seen:
        seen.add(key)
        edges.append(LineageEdge(source=source, target=target, input=input_name))


def _build_edges(nodes: list[LineageNode]) -> list[LineageEdge]:
    node_ids = {node.run_id for node in nodes}
    edges: list[LineageEdge] = []
    seen: set[tuple[str, str, str]] = set()
    for node in nodes:
        input_parents: set[str] = set()
        for source, input_name in _iter_input_parents(node.inputs):
            if source not in node_ids:
                continue
            input_parents.add(source)
            _append_edge(edges, seen, source, node.run_id, input_name)
        if node.parent_run and node.parent_run in node_ids and node.parent_run not in input_parents:
            _append_edge(edges, seen, node.parent_run, node.run_id, "parent_run")
    return edges


def build_lineage(
    workspace_root: Path,
    *,
    thread_id: str | None = None,
    root: Path | None = None,
) -> LineageGraph:
    """Scan runs/*/run.json, reconcile non-terminal runs, and construct the provenance graph."""
    runs_root = workspace_root / RUNS_DIR
    if not runs_root.is_dir():
        return LineageGraph()
    tool_meta = _load_tool_metadata(root)
    nodes: list[LineageNode] = []
    reconciled_batches: set[str] = set()
    for run_json in sorted(runs_root.glob("*/run.json")):
        raw = read_json(run_json)
        if raw is None:
            continue
        if thread_id is not None and raw.get("thread_id") != thread_id:
            continue
        updated = _reconcile_if_active(workspace_root, run_json.parent, raw, reconciled_batches)
        try:
            nodes.append(_to_lineage_node(updated, run_json.parent, tool_meta))
        except ValidationError as exc:
            logger.warning("Skipping malformed lineage run record %s: %s", run_json, exc)
    return LineageGraph(nodes=nodes, edges=_build_edges(nodes))
