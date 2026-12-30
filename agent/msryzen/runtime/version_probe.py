"""L2 bounded, cached version-banner probe for locally resolved plugin executables."""
from __future__ import annotations

import logging
import os
import re
import subprocess
import threading
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from ..models import PluginProbeStatus
from ..protocol import DiscoveryError, Registry, Tool, resolve_program

logger = logging.getLogger(__name__)

VersionStatus = Literal["match", "mismatch", "unknown"]
_VersionCacheKey = tuple[str, str, int, int]
_CACHE_LOCK = threading.Lock()
_VERSION_CACHE: dict[_VersionCacheKey, tuple[str | None, VersionStatus]] = {}
_PROBE_TIMEOUT_S = 3.0


def invalidate_version_cache(plugin_id: str | None = None) -> None:
    """Evict cached version probe results for one plugin or all plugins."""
    with _CACHE_LOCK:
        if plugin_id is None:
            _VERSION_CACHE.clear()
            return
        for key in [k for k in _VERSION_CACHE if k[0] == plugin_id]:
            _VERSION_CACHE.pop(key, None)


def compare_versions(expected: str, detected: str | None) -> VersionStatus:
    """Compare declared plugin version against detected banner version."""
    if not detected:
        return "unknown"
    exp = expected.strip().lstrip("vV")
    det = detected.strip().lstrip("vV")
    if not exp or not det:
        return "unknown"
    if exp == det:
        return "match"
    exp_parts = exp.split(".")
    det_parts = det.split(".")
    if len(det_parts) == 2 and len(exp_parts) >= 2 and det_parts == exp_parts[:2]:
        return "match"
    return "mismatch"


def _select_probe_tool(plugin_tools: Sequence[Tool], tool_id: str | None) -> Tool | None:
    if tool_id:
        for tool in plugin_tools:
            if tool.spec.id == tool_id:
                return tool
        return None
    return next((t for t in plugin_tools if t.spec.program is not None), None)


def _stat_signature(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _run_version_command(argv: list[str], env: Mapping[str, str], timeout_s: float) -> str:
    merged_env = {**os.environ, **env}
    proc = subprocess.run(
        argv,
        env=merged_env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout_s,
        check=False,
    )
    return f"{proc.stdout or ''}\n{proc.stderr or ''}"


def _probe_single_status(
    status: PluginProbeStatus,
    plugin_tools: Sequence[Tool],
    registry: Registry,
    tiers: tuple[Mapping[str, str], Mapping[str, str], Path],
    timeout_s: float,
) -> PluginProbeStatus:
    if status.status != "ready":
        return status
    plugin = plugin_tools[0].plugin
    probe = plugin.version_probe
    if probe is None:
        return status
    target_tool = _select_probe_tool(plugin_tools, probe.tool_id)
    if target_tool is None:
        return status
    user_locs, config_locs, tools_root = tiers
    try:
        resolved = resolve_program(
            target_tool,
            registry.platform,
            config_locs,
            tools_root,
            user_locations=user_locs,
            use_cache=True,
        )
    except (DiscoveryError, OSError):
        return status
    if resolved.executable is None:
        return status
    sig = _stat_signature(resolved.executable)
    cache_key: _VersionCacheKey | None = (
        (plugin.id, str(resolved.executable), sig[0], sig[1]) if sig is not None else None
    )
    if cache_key is not None:
        with _CACHE_LOCK:
            cached = _VERSION_CACHE.get(cache_key)
        if cached is not None:
            return status.model_copy(update={"detected_version": cached[0], "version_status": cached[1]})

    argv = [*resolved.launcher_argv, str(resolved.executable), *probe.args]
    try:
        output = _run_version_command(argv, resolved.env, timeout_s)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Version probe failed for %s: %s", plugin.id, exc)
        return status
    match = re.search(probe.regex, output, flags=re.IGNORECASE)
    detected = match.group(1) if match else None
    v_status = compare_versions(probe.expected_version or plugin.version, detected)
    if cache_key is not None:
        with _CACHE_LOCK:
            _VERSION_CACHE[cache_key] = (detected, v_status)
    return status.model_copy(update={"detected_version": detected, "version_status": v_status})


def enrich_statuses_with_versions(
    statuses: list[PluginProbeStatus],
    registry: Registry,
    *,
    user_locations: Mapping[str, str],
    config_locations: Mapping[str, str],
    tools_root: Path,
    timeout_s: float = _PROBE_TIMEOUT_S,
) -> list[PluginProbeStatus]:
    """Attach detected_version and version_status to ready plugins declaring version_probe."""
    grouped: dict[str, list[Tool]] = {}
    for tool in registry.tools.values():
        grouped.setdefault(tool.plugin.id, []).append(tool)
    tiers = (user_locations, config_locations, tools_root)
    if not statuses:
        return statuses
    targets = [
        idx
        for idx, st in enumerate(statuses)
        if st.status == "ready" and st.plugin_id in grouped and grouped[st.plugin_id][0].plugin.version_probe is not None
    ]
    if not targets:
        return statuses
    results = list(statuses)
    with ThreadPoolExecutor(max_workers=min(len(targets), 4)) as pool:
        futures = {
            idx: pool.submit(
                _probe_single_status,
                statuses[idx],
                grouped[statuses[idx].plugin_id],
                registry,
                tiers,
                timeout_s,
            )
            for idx in targets
        }
        for idx, fut in futures.items():
            try:
                results[idx] = fut.result(timeout=timeout_s + 1.0)
            except TimeoutError:
                fut.cancel()
    return results
