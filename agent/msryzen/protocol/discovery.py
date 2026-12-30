"""Local binary discovery, launcher adaptation, and positive-only probe cache (L1, zero subprocesses)."""
from __future__ import annotations

import os
import shutil
import threading
import time
import urllib.parse
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import psutil
import yaml

from ..models import PluginProbeStatus
from ..utils import merge_env
from .schema import PlatformSpec, PluginSpec, ProtocolError, Registry, Tool, current_platform, platform_spec

InstalledVia = Literal["user_location", "config_location", "managed", "path"]
CacheKey = tuple[str, str, str, str, str, str]

_POSIX_DOTNET_FALLBACK = Path("/opt/dotnet8/dotnet")
_MANUAL_INSTALL_NEXT_STEP = (
    "Please install this software manually and configure its path in Settings (or add it to system PATH)."
)


class DiscoveryError(ProtocolError):
    """Raised when a plugin executable or required launcher runtime cannot be resolved."""


@dataclass(frozen=True)
class ResolvedProgram:
    """Resolved binary path, launcher argv prefix, merged environment, and library directories."""

    executable: Path | None
    env: dict[str, str]
    lib_dirs: list[Path]
    platform: str
    launcher_argv: tuple[str, ...] = ()
    via: str | None = None
    installed_via: InstalledVia = "managed"

    @property
    def argv_prefix(self) -> list[str]:
        """Return launcher tokens followed by executable path when configured."""
        prefix = list(self.launcher_argv)
        if self.executable is not None:
            prefix.append(str(self.executable))
        return prefix


@dataclass(frozen=True)
class _LocateSpec:
    exe_name: str
    bin_dir: str
    require_exec: bool
    is_wine: bool
    platform: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class _DiscoveryTiers:
    user_locations: Mapping[str, str]
    config_locations: Mapping[str, str]
    tools_root: Path
    search_path: str | None


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:
        return False


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _is_cached_program_valid(program: ResolvedProgram) -> bool:
    if program.executable is not None and not _safe_is_file(program.executable):
        return False
    if program.launcher_argv and not _safe_is_file(Path(program.launcher_argv[0])):
        return False
    return True


class ProbeCache:
    """Thread-safe positive-only cache; hits are validated via fast is_file() checks, misses are never cached."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[CacheKey, ResolvedProgram] = {}

    def get(self, key: CacheKey) -> ResolvedProgram | None:
        """Return a cached hit only if its executable and launcher binaries still exist on disk."""
        with self._lock:
            cached = self._entries.get(key)
        if cached is None:
            return None
        if not _is_cached_program_valid(cached):
            with self._lock:
                self._entries.pop(key, None)
            return None
        return cached

    def put(self, key: CacheKey, resolved: ResolvedProgram) -> None:
        """Store a verified positive discovery result."""
        with self._lock:
            self._entries[key] = resolved

    def invalidate(self, plugin_id: str | None = None) -> None:
        """Clear all entries or only entries belonging to plugin_id."""
        with self._lock:
            if plugin_id is None:
                self._entries.clear()
                return
            for key in [k for k in self._entries if k[0] == plugin_id]:
                del self._entries[key]


_PROBE_CACHE = ProbeCache()


def invalidate_probe_cache(plugin_id: str | None = None) -> None:
    """Evict positive probe cache entries globally or for a single plugin."""
    _PROBE_CACHE.invalidate(plugin_id)


def load_locations(path: Path) -> dict[str, str]:
    """Load plugin_id -> path mappings from a tool_locations YAML file if present."""
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: tool_locations must be a mapping of plugin id to path")
    return {str(k): str(v) for k, v in raw.items() if v is not None and str(v).strip()}


def load_merged_locations(
    user_path: Path | None = None,
    config_path: Path | None = None,
) -> dict[str, str]:
    """Load and merge tool locations with user_path taking precedence over config_path."""
    merged = load_locations(config_path) if config_path is not None else {}
    if user_path is not None:
        merged.update(load_locations(user_path))
    return merged


def install_root(
    plugin: PluginSpec,
    platform: str,
    locations: Mapping[str, str],
    tools_root: Path,
) -> Path:
    """Resolve configured install root first, falling back to managed tools_root."""
    if plugin.id in locations:
        return Path(os.path.expanduser(locations[plugin.id]))
    return tools_root / plugin.id / plugin.version / platform


def _is_valid_program_file(candidate: Path, *, require_exec: bool) -> bool:
    if not _safe_is_file(candidate):
        return False
    try:
        return (not require_exec) or os.access(candidate, os.X_OK)
    except OSError:
        return False


def _effective_bin_and_suffix(plugin: PluginSpec, pspec: PlatformSpec) -> tuple[str, str]:
    target_pspec = plugin.platforms.get(pspec.target) if pspec.target else None
    exe_suffix = pspec.exe_suffix or (target_pspec.exe_suffix if target_pspec is not None else "")
    bin_dir = pspec.bin_dir
    if "bin_dir" not in pspec.model_fields_set and target_pspec is not None:
        bin_dir = target_pspec.bin_dir
    return bin_dir, exe_suffix


def _candidate_paths_in_dir(root: Path, spec: _LocateSpec) -> list[Path]:
    names = [spec.exe_name, *spec.aliases]
    if spec.is_wine:
        names.extend(f"{n}.exe" for n in list(names) if not n.lower().endswith(".exe"))
    candidates: list[Path] = []
    for name in names:
        candidates.append(root / spec.bin_dir / name)
        if spec.bin_dir != ".":
            candidates.append(root / name)
    return candidates


def _locate_in_dir(root: Path, spec: _LocateSpec) -> Path | None:
    if not _safe_is_dir(root):
        return None
    for candidate in _candidate_paths_in_dir(root, spec):
        if _is_valid_program_file(candidate, require_exec=spec.require_exec):
            return candidate
    return None


def _locate_from_configured_path(raw_path: str, spec: _LocateSpec) -> tuple[Path, Path] | None:
    entry = Path(os.path.expanduser(raw_path))
    if _is_valid_program_file(entry, require_exec=spec.require_exec):
        return entry, entry.parent
    found = _locate_in_dir(entry, spec)
    return (found, entry) if found is not None else None


def _find_on_path(exe_name: str, platform: str, search_path: str | None) -> Path | None:
    if search_path is None and platform != current_platform():
        return None
    found = shutil.which(exe_name, path=search_path)
    if found is not None:
        return Path(found)
    if search_path is not None and platform != current_platform():
        return _find_file_in_search_path(exe_name, search_path)
    return None


def _find_file_in_search_path(exe_name: str, search_path: str) -> Path | None:
    for entry in search_path.split(os.pathsep):
        if not entry:
            continue
        candidate = Path(entry) / exe_name
        if candidate.is_file():
            return candidate
    return None


def _find_runtime_binary(name: str, platform: str, search_path: str | None) -> Path | None:
    exe_name = f"{name}.exe" if platform == "win-64" else name
    return _find_on_path(exe_name, platform, search_path)


def _is_valid_java_home(java_home: Path, platform: str) -> bool:
    exe_name = "java.exe" if platform == "win-64" else "java"
    return _is_valid_program_file(java_home / "bin" / exe_name, require_exec=(platform != "win-64"))


def _bundled_java_env(
    root: Path,
    platform: str,
    raw_env: Mapping[str, str],
) -> tuple[dict[str, str], list[Path]]:
    """Auto-inject a plugin's bundled jre/ or jdk/ when JAVA_HOME is not explicitly valid."""
    if any(k.upper() == "JAVA_HOME" for k in raw_env):
        return {}, []
    host_java_home = os.environ.get("JAVA_HOME", "").strip()
    if host_java_home and _is_valid_java_home(Path(host_java_home), platform):
        return {}, []
    for subdir in ("jre", "jdk"):
        candidate = root / subdir
        if _is_valid_java_home(candidate, platform):
            return {"JAVA_HOME": str(candidate)}, [candidate / "bin"]
    return {}, []


def _find_java_bin(platform: str, search_path: str | None) -> Path | None:
    exe_name = "java.exe" if platform == "win-64" else "java"
    java_home = os.environ.get("JAVA_HOME", "").strip()
    if java_home:
        candidate = Path(java_home) / "bin" / exe_name
        if _is_valid_program_file(candidate, require_exec=(platform != "win-64")):
            return candidate
    return _find_runtime_binary("java", platform, search_path)


def _find_dotnet_bin(platform: str, search_path: str | None) -> Path | None:
    exe_name = "dotnet.exe" if platform == "win-64" else "dotnet"
    dotnet_root = os.environ.get("DOTNET_ROOT", "").strip()
    if dotnet_root:
        candidate = Path(dotnet_root) / exe_name
        if _is_valid_program_file(candidate, require_exec=(platform != "win-64")):
            return candidate
    found = _find_runtime_binary("dotnet", platform, search_path)
    if found is not None:
        return found
    if platform != "win-64" and search_path is None and _is_valid_program_file(_POSIX_DOTNET_FALLBACK, require_exec=True):
        return _POSIX_DOTNET_FALLBACK
    return None


def _jvm_args_from_acquire(pspec: PlatformSpec) -> list[str]:
    raw = pspec.acquire.get("jvm_args") if isinstance(pspec.acquire, Mapping) else None
    if isinstance(raw, (list, tuple)):
        return [str(arg) for arg in raw if str(arg).strip()]
    if isinstance(raw, str) and raw.strip():
        return raw.split()
    return []


def _has_explicit_xmx(tool: Tool, pspec: PlatformSpec) -> bool:
    if any("-Xmx" in val for val in pspec.env.values()):
        return True
    if any("-Xmx" in str(arg) for arg in (tool.spec.command.args or ())):
        return True
    return any("-Xmx" in arg for arg in _jvm_args_from_acquire(pspec))


def _compute_java_xmx_gb(tool: Tool) -> int:
    avail_gb = max(1, int(psutil.virtual_memory().available * 0.75 // (1024**3)))
    requested = tool.spec.resources.memory_gb
    if requested is not None and requested > 0:
        return max(1, min(int(requested), avail_gb))
    return avail_gb


def _resolve_launcher(
    tool: Tool,
    pspec: PlatformSpec,
    platform: str,
    search_path: str | None,
) -> tuple[tuple[str, ...], str | None, dict[str, str]]:
    if pspec.launcher == "java":
        java_bin = _find_java_bin(platform, search_path)
        if java_bin is None:
            raise DiscoveryError(
                "TOOL_NOT_INSTALLED",
                f"Java runtime not found for {tool.plugin.id}.",
                "Install Java (JDK/JRE) and set JAVA_HOME or add java to PATH.",
            )
        extra_jvm = _jvm_args_from_acquire(pspec)
        if _has_explicit_xmx(tool, pspec):
            return (str(java_bin), *extra_jvm, "-jar"), None, {}
        return (str(java_bin), *extra_jvm, f"-Xmx{_compute_java_xmx_gb(tool)}G", "-jar"), None, {}

    if pspec.launcher == "dotnet":
        dotnet_bin = _find_dotnet_bin(platform, search_path)
        if dotnet_bin is None:
            raise DiscoveryError(
                "TOOL_NOT_INSTALLED",
                f".NET runtime not found for {tool.plugin.id}.",
                "Install the .NET runtime and set DOTNET_ROOT or add dotnet to PATH.",
            )
        return (str(dotnet_bin),), None, {}

    if pspec.via == "wine" and platform != "win-64":
        wine_bin = _find_runtime_binary("wine", platform, search_path)
        if wine_bin is None:
            raise DiscoveryError(
                "TOOL_NOT_INSTALLED",
                f"Wine runtime not found for {tool.plugin.id}.",
                "Install Wine and ensure wine is available on PATH.",
            )
        # Preserve host WINEPREFIX so clean_shell_env's HOME=workspace never forces a fresh prefix.
        wine_prefix = os.environ.get("WINEPREFIX") or str(Path.home() / ".wine")
        return (str(wine_bin),), "wine", {"WINEPREFIX": wine_prefix, "WINEDEBUG": "-all"}

    return (), None, {}


def _locate_across_tiers(
    plugin: PluginSpec,
    spec: _LocateSpec,
    tiers: _DiscoveryTiers,
) -> tuple[Path | None, Path, InstalledVia]:
    if plugin.id in tiers.user_locations:
        hit = _locate_from_configured_path(tiers.user_locations[plugin.id], spec)
        if hit is not None:
            return hit[0], hit[1], "user_location"

    if plugin.id in tiers.config_locations:
        hit = _locate_from_configured_path(tiers.config_locations[plugin.id], spec)
        if hit is not None:
            return hit[0], hit[1], "config_location"

    managed_root = tiers.tools_root / plugin.id / plugin.version / spec.platform
    managed_hit = _locate_in_dir(managed_root, spec)
    if managed_hit is not None:
        return managed_hit, managed_root, "managed"

    for candidate_name in (spec.exe_name, *spec.aliases):
        path_hit = _find_on_path(candidate_name, spec.platform, tiers.search_path)
        if path_hit is not None:
            return path_hit, path_hit.parent, "path"

    return None, managed_root, "managed"


def _root_without_program(plugin: PluginSpec, platform: str, tiers: _DiscoveryTiers) -> tuple[Path, InstalledVia]:
    if plugin.id in tiers.user_locations:
        return Path(os.path.expanduser(tiers.user_locations[plugin.id])), "user_location"
    if plugin.id in tiers.config_locations:
        cfg_root = Path(os.path.expanduser(tiers.config_locations[plugin.id]))
        if cfg_root.exists():
            return cfg_root, "config_location"
    return tiers.tools_root / plugin.id / plugin.version / platform, "managed"


def _missing_next_step(plugin: PluginSpec, pspec: PlatformSpec, platform: str) -> str:
    if is_plugin_installable(plugin, platform):
        return (
            f"Call install_tool(plugin_id={plugin.id!r}) to download, verify SHA256, and install it, "
            "or click Install in Settings -> Tools."
        )
    dl_url = plugin_download_url(plugin, platform)
    if dl_url:
        return (
            f"Install {plugin.id} manually from {dl_url} and configure its path in Settings -> Tools "
            "(or add it to system PATH)."
        )
    if pspec.acquire.get("source") == "manual":
        return _MANUAL_INSTALL_NEXT_STEP
    return "Install the plugin or configure its location in tool_locations.yml."


def _locations_fingerprint(
    user_locations: Mapping[str, str] | None,
    config_locations: Mapping[str, str],
    search_path: str | None,
) -> str:
    u_items = tuple(sorted((str(k), str(v)) for k, v in (user_locations or {}).items()))
    c_items = tuple(sorted((str(k), str(v)) for k, v in config_locations.items()))
    return repr((u_items, c_items, search_path))


def _resolve_target_binary(
    tool: Tool,
    pspec: PlatformSpec,
    platform: str,
    tiers: _DiscoveryTiers,
) -> tuple[Path | None, Path, InstalledVia]:
    if tool.spec.program is None:
        root, installed_via = _root_without_program(tool.plugin, platform, tiers)
        return None, root, installed_via

    is_wine = pspec.via == "wine" and platform != "win-64"
    bin_dir, exe_suffix = _effective_bin_and_suffix(tool.plugin, pspec)
    target_platform = pspec.target or platform
    require_exec = (pspec.launcher is None) and (not is_wine) and (target_platform != "win-64")
    locate_spec = _LocateSpec(
        exe_name=f"{tool.spec.program}{exe_suffix}",
        bin_dir=bin_dir,
        require_exec=require_exec,
        is_wine=is_wine,
        platform=platform,
        aliases=tuple(f"{alias}{exe_suffix}" for alias in pspec.program_aliases),
    )
    executable, root, installed_via = _locate_across_tiers(tool.plugin, locate_spec, tiers)
    if executable is None:
        if tool.plugin.id in tiers.user_locations:
            configured = tiers.user_locations[tool.plugin.id]
            raise DiscoveryError(
                "TOOL_NOT_INSTALLED",
                f"{tool.plugin.id} executable {locate_spec.exe_name!r} was not found in configured path {configured!r}.",
                "Verify the selected folder contains the tool executable (or clear the custom path in Settings -> Tools).",
            )
        expected = root / bin_dir / locate_spec.exe_name
        raise DiscoveryError(
            "TOOL_NOT_INSTALLED",
            f"{tool.plugin.id} {tool.plugin.version} is not installed (expected {expected}).",
            _missing_next_step(tool.plugin, pspec, platform),
        )
    return executable, root, installed_via


def _build_resolved_env(
    root: Path,
    pspec: PlatformSpec,
    platform: str,
    launcher_env: Mapping[str, str],
    lib_dirs: list[Path],
) -> dict[str, str]:
    raw_env = {**launcher_env, **{k: v.replace("{install_root}", str(root)) for k, v in pspec.env.items()}}
    bundled_java_env, bundled_java_bins = _bundled_java_env(root, platform, raw_env)
    if bundled_java_env:
        raw_env = {**raw_env, **bundled_java_env}
    return merge_env(
        raw_env,
        prepend_path=bundled_java_bins or None,
        prepend_lib_dir=lib_dirs,
        case_insensitive=(platform == "win-64"),
    )


def resolve_program(  # noqa: PLR0913  # backward-compatible discovery API with optional tier/cache overrides
    tool: Tool,
    platform: str,
    locations: Mapping[str, str],
    tools_root: Path,
    *,
    user_locations: Mapping[str, str] | None = None,
    search_path: str | None = None,
    use_cache: bool = True,
) -> ResolvedProgram:
    """Resolve local executable, launcher prefix, and environment across all 4 discovery tiers."""
    cache_key: CacheKey = (
        tool.plugin.id,
        tool.plugin.version,
        tool.spec.id,
        platform,
        _locations_fingerprint(user_locations, locations, search_path),
        str(tools_root),
    )
    if use_cache:
        cached = _PROBE_CACHE.get(cache_key)
        if cached is not None:
            return cached

    pspec = platform_spec(tool.plugin, platform)
    if pspec is None:
        raise DiscoveryError(
            "TOOL_NOT_INSTALLED",
            f"{tool.plugin.id} does not support platform {platform!r}.",
            "Use a plugin build that supports this platform.",
        )

    tiers = _DiscoveryTiers(
        user_locations=user_locations or {},
        config_locations=locations,
        tools_root=tools_root,
        search_path=search_path,
    )
    executable, root, installed_via = _resolve_target_binary(tool, pspec, platform, tiers)
    launcher_argv, via, launcher_env = _resolve_launcher(tool, pspec, platform, search_path)
    lib_dirs = [root / pspec.lib_dir] if pspec.lib_dir else []
    env = _build_resolved_env(root, pspec, platform, launcher_env, lib_dirs)
    resolved = ResolvedProgram(
        executable=executable,
        env=env,
        lib_dirs=lib_dirs,
        platform=platform,
        launcher_argv=launcher_argv,
        via=via,
        installed_via=installed_via,
    )
    if use_cache:
        _PROBE_CACHE.put(cache_key, resolved)
    return resolved


def is_valid_sha256(value: str) -> bool:
    """Return True when value is a 64-character lowercase hexadecimal SHA256 digest."""
    return len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def is_safe_http_url(raw: object, *, allow_http: bool = True) -> str | None:
    """Return cleaned URL when it is a credential-free http(s) URL, else None."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        return None
    parsed = urllib.parse.urlparse(cleaned)
    allowed = ("https", "http") if allow_http else ("https",)
    if parsed.scheme.lower() not in allowed or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    return cleaned


def _has_supported_archive_format(url: str, pspec: PlatformSpec) -> bool:
    explicit = pspec.acquire.get("format")
    if isinstance(explicit, str) and explicit.strip().lower() in ("zip", "tar"):
        return True
    lower_path = urllib.parse.urlparse(url).path.lower()
    return lower_path.endswith((".zip", ".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tar"))


def plugin_download_url(plugin: PluginSpec, platform: str) -> str | None:
    """Return the validated official download/docs URL declared for plugin on platform."""
    pspec = platform_spec(plugin, platform)
    if pspec is None:
        return None
    return is_safe_http_url(pspec.acquire.get("url"), allow_http=True)


def is_plugin_installable(plugin: PluginSpec, platform: str, *, is_user_plugin: bool = False) -> bool:
    """Return True only for built-in redistributable plugins with pinned HTTPS archive and SHA256."""
    if is_user_plugin or plugin.license.get("redistributable") is not True:
        return False
    pspec = platform_spec(plugin, platform)
    if pspec is None:
        return False
    source = str(pspec.acquire.get("source") or "").strip().lower()
    if source in {"manual", "build"}:
        return False
    url = is_safe_http_url(pspec.acquire.get("url"), allow_http=False)
    raw_sha = pspec.acquire.get("sha256")
    if url is None or not isinstance(raw_sha, str):
        return False
    return is_valid_sha256(raw_sha.strip().lower()) and _has_supported_archive_format(url, pspec)


def _plugin_source_type(plugin: PluginSpec, platform: str) -> str:
    pspec = platform_spec(plugin, platform)
    if pspec is None:
        return "manual"
    raw = pspec.acquire.get("source")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "url" if pspec.acquire.get("url") else "manual"


def _probe_plugin_group(
    plugin_tools: list[Tool],
    platform: str,
    tiers: _DiscoveryTiers,
    *,
    is_user_plugin: bool = False,
) -> PluginProbeStatus:
    plugin = plugin_tools[0].plugin
    source_type = _plugin_source_type(plugin, platform)
    dl_url = plugin_download_url(plugin, platform)
    installable = is_plugin_installable(plugin, platform, is_user_plugin=is_user_plugin)
    representative: ResolvedProgram | None = None
    for tool in plugin_tools:
        try:
            resolved = resolve_program(
                tool,
                platform,
                tiers.config_locations,
                tiers.tools_root,
                user_locations=tiers.user_locations,
                search_path=tiers.search_path,
                use_cache=True,
            )
        except (DiscoveryError, OSError) as exc:
            detail = exc.message if isinstance(exc, DiscoveryError) else str(exc)
            return PluginProbeStatus(
                plugin_id=plugin.id,
                version=plugin.version,
                status="missing",
                installed_via="missing",
                location=None,
                source_type=source_type,
                detail=detail,
                is_user_plugin=is_user_plugin,
                download_url=dl_url,
                installable=installable,
            )
        if representative is None or (representative.executable is None and resolved.executable is not None):
            representative = resolved

    assert representative is not None
    return PluginProbeStatus(
        plugin_id=plugin.id,
        version=plugin.version,
        status="ready",
        installed_via=representative.installed_via,
        location=str(representative.executable) if representative.executable is not None else None,
        source_type=source_type,
        is_user_plugin=is_user_plugin,
        download_url=dl_url,
        installable=installable,
    )


def _group_tools_by_plugin(registry: Registry) -> list[tuple[str, list[Tool]]]:
    grouped: dict[str, list[Tool]] = {}
    for tool in registry.tools.values():
        grouped.setdefault(tool.plugin.id, []).append(tool)
    return sorted(grouped.items(), key=lambda pair: pair[0])


def _collect_probe_future(
    future: Future[PluginProbeStatus],
    plugin: PluginSpec,
    platform: str,
    timeout_s: float,
    remaining_s: float,
    *,
    is_user_plugin: bool = False,
) -> PluginProbeStatus:
    try:
        return future.result(timeout=remaining_s)
    except TimeoutError:
        future.cancel()
        return PluginProbeStatus(
            plugin_id=plugin.id,
            version=plugin.version,
            status="missing",
            installed_via="missing",
            source_type=_plugin_source_type(plugin, platform),
            detail=f"Probe timed out after {timeout_s:.1f}s.",
            is_user_plugin=is_user_plugin,
            download_url=plugin_download_url(plugin, platform),
            installable=is_plugin_installable(plugin, platform, is_user_plugin=is_user_plugin),
        )


def probe_all_plugins(
    registry: Registry,
    *,
    user_locations: Mapping[str, str] | None = None,
    config_locations: Mapping[str, str] | None = None,
    tools_root: Path,
    timeout_s: float = 2.0,
    search_path: str | None = None,
) -> list[PluginProbeStatus]:
    """Probe all registered plugins concurrently with a timeout guard against stalled drives."""
    groups = _group_tools_by_plugin(registry)
    if not groups:
        return []
    tiers = _DiscoveryTiers(
        user_locations=user_locations or {},
        config_locations=config_locations or {},
        tools_root=tools_root,
        search_path=search_path,
    )
    pool = ThreadPoolExecutor(max_workers=min(len(groups), 8))
    try:
        futures = {
            plugin_id: pool.submit(
                _probe_plugin_group,
                plugin_tools,
                registry.platform,
                tiers,
                is_user_plugin=(plugin_id in registry.user_plugin_ids),
            )
            for plugin_id, plugin_tools in groups
        }
        deadline = time.monotonic() + max(0.01, timeout_s)
        return [
            _collect_probe_future(
                futures[plugin_id],
                plugin_tools[0].plugin,
                registry.platform,
                timeout_s,
                max(0.0, deadline - time.monotonic()),
                is_user_plugin=(plugin_id in registry.user_plugin_ids),
            )
            for plugin_id, plugin_tools in groups
        ]
    finally:
        # Never block caller waiting on stalled OS/network-drive probes.
        pool.shutdown(wait=False, cancel_futures=True)
