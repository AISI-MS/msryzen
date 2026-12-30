"""L2 persistence, locking, schema, parameter-prior union merge, Graveyard, and compaction for online RSI."""
from __future__ import annotations

import hashlib
import math
import re
import threading
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ...protocol import ProtocolError
from ...utils import now_iso, read_json, write_json_atomic
from ..settings import get_data_dir

# Hyperparameter registry with explicit provenance annotations.
MEMRL_LAMBDA = 0.5  # Paper value (MemRL arXiv:2601.03192 ablation optimal)
MEMRL_ALPHA = 0.3  # Paper reference value (MemRL arXiv:2601.03192)
MEMRL_Q_INIT = 0.5  # Project initial value
MEMRL_K1_COARSE = 20  # Project initial value
MEMRL_K2_TOP = 5  # Project initial value
MEMRL_PITFALL_MIN_SLOTS = 1  # Project initial value
SELM_SURPRISE_DELTA = 0.25  # Project initial value
SELM_RETIRE_Q_THRESHOLD = 0.25  # Project initial value
SELM_RETIRE_MIN_USES = 3  # Project initial value
SELM_MAX_ACTIVE_PER_TOOL = 20  # Project initial value

_LIBRARY_FILE = "search_library.json"
_SCHEMA_VERSION = 1
LIBRARY_LOCK = threading.Lock()
_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]")


class SearchRsiError(ProtocolError, ValueError):
    """Structured L2 error for online RSI library validation or operation failures."""


@dataclass(frozen=True)
class RsiApplyContext:
    """Deterministic verification context passed to AutoRefine Contract/Replay/Graveyard gates."""

    study_id: str
    validation_mode: str
    reward_r: float = 0.0
    verified_run_ids: tuple[str, ...] = ()
    failed_run_ids: tuple[str, ...] = ()
    locked_invariant_keys: tuple[str, ...] = ()
    refuted_card_ids: tuple[str, ...] = ()
    refuted_params: tuple[str, ...] = ()
    winning_card_checks: tuple[dict[str, Any], ...] = ()


class RsiOperationInput(BaseModel):
    """Strict schema for a single SELM CRUD rule operation proposed by reflection."""

    model_config = ConfigDict(extra="forbid")

    op: Literal["ADD", "EDIT", "DELETE"]
    artifact_type: str = "rule"
    id: str | None = None
    kind: Literal["prior", "pitfall", "strategy"] | None = None
    scope_tools: list[str] = Field(default_factory=list)
    tool_versions: dict[str, str] = Field(default_factory=dict)
    when: dict[str, Any] = Field(default_factory=dict)
    param_priors: dict[str, dict[str, Any]] = Field(default_factory=dict)
    content: str = ""
    evidence_run_ids: list[str] = Field(default_factory=list)
    reason: str = ""
    card_id: str | None = None
    cause: str = ""
    move: dict[str, Any] = Field(default_factory=dict)
    observable_status: Literal["confirmed", "refuted", "vacuous", "not_tested"] | None = None


def search_library_path(root: Path) -> Path:
    """Return the global user-level search_library.json path under MSRYZEN_DATA_DIR."""
    return get_data_dir(root) / _LIBRARY_FILE


def _empty_library() -> dict[str, Any]:
    return {"schema_version": _SCHEMA_VERSION, "active": [], "graveyard": []}


def _load_library_unlocked(root: Path) -> dict[str, Any]:
    raw = read_json(search_library_path(root))
    if not isinstance(raw, dict):
        return _empty_library()
    active = raw.get("active") if isinstance(raw.get("active"), list) else []
    graveyard = raw.get("graveyard") if isinstance(raw.get("graveyard"), list) else []
    return {
        "schema_version": int(raw.get("schema_version") or _SCHEMA_VERSION),
        "active": [dict(e) for e in active if isinstance(e, Mapping)],
        "graveyard": [dict(g) for g in graveyard if isinstance(g, Mapping)],
    }


def _save_library_unlocked(root: Path, doc: Mapping[str, Any]) -> None:
    write_json_atomic(search_library_path(root), dict(doc), mode=0o600)


def tokenize_text(text: str) -> list[str]:
    """Tokenize ASCII words and CJK characters for lexical similarity and signature hashing."""
    return _TOKEN_RE.findall(text.lower())


def normalize_signature(scope_tools: Sequence[str], content: str) -> str:
    """Compute canonical normalized fingerprint n(s) for Graveyard blocking and dedup."""
    tools_part = ",".join(sorted({str(t).strip().lower() for t in scope_tools if str(t).strip()}))
    body_part = " ".join(sorted(set(tokenize_text(content))))
    digest = hashlib.sha256(f"{tools_part}|{body_part}".encode("utf-8")).hexdigest()[:16]
    return f"{tools_part}|{digest}"


def entry_signature(entry: Mapping[str, Any]) -> str:
    """Return stored or freshly computed canonical signature for an experience entry."""
    existing = entry.get("signature")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()
    tools = entry.get("scope_tools") if isinstance(entry.get("scope_tools"), list) else []
    return normalize_signature(tools, str(entry.get("content") or ""))


def graveyard_record(entry: Mapping[str, Any], reason: str, ts: str) -> dict[str, Any]:
    """Build a graveyard tombstone record preserving fingerprint and retirement metadata."""
    return {
        "id": str(entry.get("id") or f"rule-{uuid.uuid4().hex[:8]}"),
        "scope_tools": list(entry.get("scope_tools") or []),
        "kind": str(entry.get("kind") or "prior"),
        "content": str(entry.get("content") or ""),
        "uses": int(entry.get("uses", 0)),
        "q_value": float(entry.get("q_value", 0.0)),
        "signature": entry_signature(entry),
        "retired_at": ts,
        "reason": reason,
    }


def _is_numeric_pair(raw: Any) -> bool:
    return (
        isinstance(raw, (list, tuple))
        and len(raw) == 2
        and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x)) for x in raw)
    )


def _merge_single_prior(existing: Mapping[str, Any] | None, incoming: Mapping[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(existing) if isinstance(existing, Mapping) else {}
    if incoming.get("direction") is not None:
        merged["direction"] = str(incoming["direction"]).strip()
    old_range, new_range = merged.get("observed_range"), incoming.get("observed_range")
    if _is_numeric_pair(old_range) and _is_numeric_pair(new_range):
        vals = (float(old_range[0]), float(old_range[1]), float(new_range[0]), float(new_range[1]))
        merged["observed_range"] = [min(vals), max(vals)]
    elif _is_numeric_pair(new_range):
        merged["observed_range"] = [min(float(new_range[0]), float(new_range[1])), max(float(new_range[0]), float(new_range[1]))]
    elif isinstance(new_range, list) and new_range:
        prev_vals = list(old_range) if isinstance(old_range, list) else []
        merged["observed_range"] = list(dict.fromkeys([*prev_vals, *new_range]))
    return merged


def merge_param_priors(existing: Mapping[str, Any] | None, incoming: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Merge structured param_priors using union on continuous observed_range so priors never narrow."""
    result: dict[str, dict[str, Any]] = {
        str(k): dict(v) for k, v in (existing or {}).items() if isinstance(v, Mapping) and str(k).strip()
    }
    for key, val in (incoming or {}).items():
        clean_key = str(key).strip()
        if clean_key and isinstance(val, Mapping):
            result[clean_key] = _merge_single_prior(result.get(clean_key), val)
    return result


def _compact_per_tool(active: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    by_tool: dict[str, list[dict[str, Any]]] = {}
    for entry in active:
        for tool in entry.get("scope_tools") or []:
            by_tool.setdefault(str(tool).strip().lower(), []).append(entry)
    drop_ids: set[str] = set()
    for entries in by_tool.values():
        if len(entries) <= SELM_MAX_ACTIVE_PER_TOOL:
            continue
        ordered = sorted(
            entries,
            key=lambda e: (float(e.get("q_value", 0.0)), int(e.get("confidence_v", 0)), int(e.get("uses", 0))),
            reverse=True,
        )
        seen_sigs: set[str] = set()
        kept = 0
        for entry in ordered:
            sig = entry_signature(entry)
            if sig in seen_sigs or kept >= SELM_MAX_ACTIVE_PER_TOOL:
                drop_ids.add(str(entry.get("id") or ""))
            else:
                seen_sigs.add(sig)
                kept += 1
    if not drop_ids:
        return active, []
    return [e for e in active if str(e.get("id") or "") not in drop_ids], sorted(drop_ids)


def retire_and_compact(root: Path) -> dict[str, list[str]]:
    """Retire low-Q/negative-confidence entries into graveyard and compact over-limit tools."""
    ts = now_iso()
    retired_ids: list[str] = []
    compacted_ids: list[str] = []
    with LIBRARY_LOCK:
        doc = _load_library_unlocked(root)
        survivors: list[dict[str, Any]] = []
        for entry in doc["active"]:
            uses = int(entry.get("uses", 0))
            q_val = float(entry.get("q_value", MEMRL_Q_INIT))
            conf_v = int(entry.get("confidence_v", 1))
            if (uses >= SELM_RETIRE_MIN_USES and q_val < SELM_RETIRE_Q_THRESHOLD) or conf_v < 0:
                reason = (
                    f"q_below_threshold ({q_val:.3f} < {SELM_RETIRE_Q_THRESHOLD} over {uses} uses)"
                    if conf_v >= 0
                    else f"negative_confidence ({conf_v})"
                )
                doc["graveyard"].append(graveyard_record(entry, reason, ts))
                retired_ids.append(str(entry.get("id") or ""))
            else:
                survivors.append(entry)
        survivors, compacted_ids = _compact_per_tool(survivors)
        if retired_ids or compacted_ids:
            doc["active"] = survivors
            _save_library_unlocked(root, doc)
    return {"retired": retired_ids, "compacted": compacted_ids}


def get_search_library_view(root: Path) -> dict[str, Any]:
    """Return the current active and graveyard entries without creating the file when absent."""
    with LIBRARY_LOCK:
        return _load_library_unlocked(root)


def delete_library_entry(root: Path, entry_id: str) -> bool:
    """Remove an entry by id from active or graveyard; returns True when removed."""
    target = str(entry_id or "").strip()
    if not target:
        return False
    with LIBRARY_LOCK:
        doc = _load_library_unlocked(root)
        before_active, before_grave = len(doc["active"]), len(doc["graveyard"])
        doc["active"] = [e for e in doc["active"] if str(e.get("id") or "") != target]
        doc["graveyard"] = [g for g in doc["graveyard"] if str(g.get("id") or "") != target]
        removed = (len(doc["active"]) != before_active) or (len(doc["graveyard"]) != before_grave)
        if removed:
            _save_library_unlocked(root, doc)
    return removed


def restore_graveyard_entry(root: Path, entry_id: str) -> dict[str, Any] | None:
    """Restore a retired graveyard entry back into active with reset Q and usage counters."""
    target = str(entry_id or "").strip()
    if not target:
        return None
    ts = now_iso()
    with LIBRARY_LOCK:
        doc = _load_library_unlocked(root)
        idx = next((i for i, g in enumerate(doc["graveyard"]) if str(g.get("id") or "") == target), None)
        if idx is None:
            return None
        grave = doc["graveyard"].pop(idx)
        restored: dict[str, Any] = {
            "id": str(grave.get("id") or target),
            "artifact_type": "rule",
            "kind": str(grave.get("kind") or "prior"),
            "scope_tools": list(grave.get("scope_tools") or []),
            "tool_versions": {},
            "when": {},
            "param_priors": {},
            "content": str(grave.get("content") or ""),
            "q_value": MEMRL_Q_INIT,
            "confidence_v": 1,
            "uses": 0,
            "evidence_studies": [],
            "signature": entry_signature(grave),
            "updated_at": ts,
        }
        doc["active"].append(restored)
        _save_library_unlocked(root, doc)
    return restored
