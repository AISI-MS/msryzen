"""L2 generic multi-stage pipeline content-addressed cache and diagnostic merger."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ...utils import read_json, write_json_atomic
from .cards import flatten_trial_diagnostics
from .metrics import extract_effective_params, normalize_param_value

DEFAULT_SHA_PREFIX_BYTES = 65536

__all__ = [
    "DEFAULT_SHA_PREFIX_BYTES",
    "StageCacheEntry",
    "lookup_stage_cache",
    "merge_stage_diagnostics",
    "stage_cache_key",
    "store_stage_cache",
]


@dataclass(frozen=True)
class StageCacheEntry:
    """Content-addressed cache record for one completed pipeline stage."""

    cache_key: str
    stage_id: str
    artifact_paths: tuple[str, ...]
    diagnostics: dict[str, float]
    metadata: dict[str, Any]


def _fingerprint_input_path(raw_path: str | Path, sha_prefix_bytes: int) -> dict[str, Any]:
    path = Path(raw_path)
    if not path.is_file():
        return {"name": path.name, "resolved": str(path), "exists": False}
    resolved = path.resolve()
    stat = resolved.stat()
    hasher = hashlib.sha256()
    with resolved.open("rb") as fh:
        hasher.update(fh.read(sha_prefix_bytes))
    return {
        "name": resolved.name,
        "resolved": str(resolved),
        "exists": True,
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
        "sha_prefix": hasher.hexdigest(),
    }


def _normalize_input_fingerprints(
    input_paths: Sequence[str | Path] | Mapping[str, str | Path], sha_prefix_bytes: int
) -> list[dict[str, Any]]:
    if isinstance(input_paths, Mapping):
        return [
            {"input_key": str(k), **_fingerprint_input_path(v, sha_prefix_bytes)}
            for k, v in sorted(input_paths.items(), key=lambda pair: str(pair[0]))
        ]
    fps = [_fingerprint_input_path(p, sha_prefix_bytes) for p in input_paths]
    fps.sort(key=lambda item: (str(item["resolved"]), str(item["name"])))
    return fps


def stage_cache_key(
    stage_id: str,
    input_paths: Sequence[str | Path] | Mapping[str, str | Path],
    stage_params: Mapping[str, Any],
    *,
    sha_prefix_bytes: int = DEFAULT_SHA_PREFIX_BYTES,
) -> str:
    """Compute a deterministic SHA-256 content-addressed cache key for one pipeline stage."""
    cleaned_id = str(stage_id or "").strip()
    if not cleaned_id:
        raise ValueError("stage_id must be a non-empty string")
    if isinstance(sha_prefix_bytes, bool) or not isinstance(sha_prefix_bytes, int) or sha_prefix_bytes <= 0:
        raise ValueError("sha_prefix_bytes must be a positive integer")
    payload = {
        "schema_version": 1,
        "stage_id": cleaned_id,
        "inputs": _normalize_input_fingerprints(input_paths, sha_prefix_bytes),
        "params": normalize_param_value(extract_effective_params(stage_params)),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return f"sha256:{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


def merge_stage_diagnostics(
    stage1_diag: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    stage2_diag: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
    *,
    stage1_prefix: str = "stage1_",
) -> dict[str, float]:
    """Merge upstream and downstream stage diagnostics into one flat dict for joint surrogate modeling."""
    prefix = str(stage1_prefix or "")
    flat1 = flatten_trial_diagnostics(stage1_diag)
    flat2 = flatten_trial_diagnostics(stage2_diag)
    merged: dict[str, float] = {}
    for key, val in flat1.items():
        prefixed = key if (not prefix or key.startswith(prefix)) else f"{prefix}{key}"
        merged[prefixed] = val
    for key, val in flat2.items():
        merged[key] = val
    return dict(sorted(merged.items()))


def _cache_entry_path(cache_dir: Path, cache_key: str) -> Path:
    digest = cache_key.split(":", 1)[-1].strip()
    if not digest or any(ch not in "0123456789abcdef" for ch in digest.lower()):
        raise ValueError(f"Invalid cache_key format: {cache_key!r}")
    return cache_dir.resolve() / f"{digest}.json"


def store_stage_cache(cache_dir: Path, entry: StageCacheEntry) -> Path:
    """Persist a StageCacheEntry atomically under cache_dir keyed by its content-addressed hash."""
    target = _cache_entry_path(cache_dir, entry.cache_key)
    payload = {
        "cache_key": entry.cache_key,
        "stage_id": entry.stage_id,
        "artifact_paths": list(entry.artifact_paths),
        "diagnostics": dict(entry.diagnostics),
        "metadata": dict(entry.metadata),
    }
    write_json_atomic(target, payload)
    return target


def lookup_stage_cache(cache_dir: Path, cache_key: str, *, require_artifacts: bool = True) -> StageCacheEntry | None:
    """Return a cached StageCacheEntry iff present on disk and all recorded artifacts still exist."""
    target = _cache_entry_path(cache_dir, cache_key)
    raw = read_json(target)
    if not isinstance(raw, Mapping) or str(raw.get("cache_key") or "") != cache_key:
        return None
    artifacts = tuple(str(p) for p in (raw.get("artifact_paths") or ()) if str(p).strip())
    if require_artifacts and any(not Path(p).exists() for p in artifacts):
        return None
    diags = flatten_trial_diagnostics(raw.get("diagnostics") if isinstance(raw.get("diagnostics"), Mapping) else {})
    meta = dict(raw["metadata"]) if isinstance(raw.get("metadata"), Mapping) else {}
    return StageCacheEntry(
        cache_key=cache_key,
        stage_id=str(raw.get("stage_id") or ""),
        artifact_paths=artifacts,
        diagnostics=diags,
        metadata=meta,
    )
