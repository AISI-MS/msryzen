"""L2 open-source plugin installer (SHA256-verified, traversal-safe) and probe CLI."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from ..models import PluginProbeStatus
from ..protocol import (
    DiscoveryError,
    PlatformSpec,
    PluginSpec,
    ProtocolError,
    Registry,
    current_platform,
    invalidate_probe_cache,
    is_valid_plugin_id,
    is_valid_sha256,
    load_locations,
    load_registry,
    platform_spec,
    probe_all_plugins,
    resolve_program,
)
from .settings import managed_tools_dir, notify_settings_changed
from .settings import user_locations_path as default_user_locations_path

_CHUNK_BYTES = 65_536
_PROGRESS_INTERVAL_S = 0.12
_DOWNLOAD_TIMEOUT_S = 120.0
DEFAULT_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024
_ALLOWED_SCHEMES: frozenset[str] = frozenset({"https", "http", "file"})
_REMOTE_ONLY_SCHEMES: frozenset[str] = frozenset({"https"})


InstallPhase = Literal["downloading", "verifying", "extracting", "done", "error"]


@dataclass(frozen=True)
class InstallProgressEvent:
    """Structured progress snapshot emitted during plugin download, verification, and extraction."""

    phase: InstallPhase
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    percent: float | None = None
    message: str = ""
    error_code: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize progress snapshot to a JSON-compatible dictionary."""
        return {
            "phase": self.phase,
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "percent": self.percent,
            "message": self.message,
            "error_code": self.error_code,
        }


@dataclass(frozen=True)
class DownloadOptions:
    """Policy and progress callback options for archive downloads."""

    allowed_schemes: frozenset[str] = _ALLOWED_SCHEMES
    plugin_id: str = ""
    max_bytes: int | None = None
    on_progress: Callable[[InstallProgressEvent], object] | None = None
_TAR_SUFFIXES: tuple[str, ...] = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tar")
_MANUAL_NEXT_STEP = (
    "Please install this software manually and configure its path in Settings (or add it to system PATH)."
)


class ToolkitError(ProtocolError):
    """Structured fail-closed error for open-source plugin download, verification, or extraction."""

    def __init__(self, code: str, message: str, next_step: str = "") -> None:
        super().__init__(code, message, next_step)


def _validate_download_url(url: str, allowed_schemes: frozenset[str], plugin_id: str) -> str:
    parsed = urllib.parse.urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in allowed_schemes:
        allowed_txt = ", ".join(sorted(allowed_schemes))
        raise ToolkitError(
            "INVALID_URL",
            f"Unsupported download URL scheme {scheme!r} for {plugin_id}.",
            f"Use one of the allowed download URL schemes: {allowed_txt}.",
        )
    if scheme in {"http", "https"} and (not parsed.hostname or parsed.username or parsed.password):
        raise ToolkitError(
            "INVALID_URL",
            f"Invalid download URL for {plugin_id}.",
            "Use a credential-free URL with a valid host.",
        )
    return url


def _require_acquire_spec(
    plugin: PluginSpec,
    platform: str,
    *,
    allowed_schemes: frozenset[str] = _ALLOWED_SCHEMES,
    require_redistributable: bool = False,
) -> tuple[PlatformSpec, str, str]:
    if require_redistributable and plugin.license.get("redistributable") is not True:
        raise ToolkitError(
            "NON_REDISTRIBUTABLE",
            f"{plugin.id} cannot be automatically downloaded due to its license policy.",
            _MANUAL_NEXT_STEP,
        )
    pspec = platform_spec(plugin, platform)
    if pspec is None:
        raise ToolkitError(
            "UNSUPPORTED_PLATFORM",
            f"{plugin.id} does not support platform {platform!r}.",
            "Select a platform declared in plugin.yml.",
        )
    acquire = pspec.acquire
    source = str(acquire.get("source") or "").strip().lower()
    raw_url = acquire.get("url")
    raw_sha = acquire.get("sha256")
    if source in {"manual", "build"} or not isinstance(raw_url, str) or not isinstance(raw_sha, str):
        kind = "source build" if source == "build" else "manual installation"
        raise ToolkitError(
            "MANUAL_INSTALL_REQUIRED",
            f"{plugin.id} requires {kind} on {platform}.",
            _MANUAL_NEXT_STEP,
        )
    url = raw_url.strip()
    sha256 = raw_sha.strip().lower()
    if not url or not sha256:
        raise ToolkitError(
            "MANUAL_INSTALL_REQUIRED",
            f"{plugin.id} requires manual installation on {platform}.",
            _MANUAL_NEXT_STEP,
        )
    _validate_download_url(url, allowed_schemes, plugin.id)
    if not is_valid_sha256(sha256):
        raise ToolkitError(
            "INVALID_CHECKSUM",
            f"Invalid SHA256 checksum configured for {plugin.id}.",
            "Provide a 64-character hex SHA256 digest in plugin.yml.",
        )
    return pspec, url, sha256


def _archive_format_and_suffix(url: str, pspec: PlatformSpec) -> tuple[str, str]:
    explicit = pspec.acquire.get("format")
    if isinstance(explicit, str) and explicit.strip().lower() in ("zip", "tar"):
        fmt = explicit.strip().lower()
        return fmt, ".zip" if fmt == "zip" else ".tar.gz"
    lower_path = urllib.parse.urlparse(url).path.lower()
    if lower_path.endswith(".zip"):
        return "zip", ".zip"
    for suffix in _TAR_SUFFIXES:
        if lower_path.endswith(suffix):
            return "tar", suffix
    raise ToolkitError(
        "UNSUPPORTED_ARCHIVE",
        f"Unsupported archive format for URL: {url}",
        "Use a .zip, .tar.gz, .tgz, or .tar.xz archive.",
    )


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirects that downgrade schemes or embed credentials."""

    def __init__(self, allowed_schemes: frozenset[str], plugin_id: str) -> None:
        super().__init__()
        self._allowed_schemes = allowed_schemes
        self._plugin_id = plugin_id

    def redirect_request(  # mirrors urllib.request.HTTPRedirectHandler contract
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> urllib.request.Request | None:
        _validate_download_url(newurl, self._allowed_schemes, self._plugin_id)
        return super().redirect_request(req, fp, code, msg, headers, newurl)  # type: ignore[arg-type]: stdlib handler signature


def _parse_content_length(headers: object) -> int | None:
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return None
    raw = getter("Content-Length")
    if raw is None:
        return None
    try:
        parsed = int(str(raw).strip())
    except ValueError:
        return None
    return parsed if parsed > 0 else None


def _emit_progress(
    callback: Callable[[InstallProgressEvent], object] | None,
    phase: InstallPhase,
    *,
    downloaded_bytes: int = 0,
    total_bytes: int | None = None,
    percent: float | None = None,
    message: str = "",
) -> None:
    if callback is None:
        return
    computed_pct = (
        percent
        if percent is not None
        else (round(min(100.0, downloaded_bytes * 100.0 / total_bytes), 1) if total_bytes else None)
    )
    callback(
        InstallProgressEvent(
            phase=phase,
            downloaded_bytes=downloaded_bytes,
            total_bytes=total_bytes,
            percent=computed_pct,
            message=message,
        )
    )


def _stream_download_sha256(
    url: str,
    dest: Path,
    *,
    options: DownloadOptions | None = None,
) -> str:
    opts = options or DownloadOptions()
    opener = urllib.request.build_opener(_SafeRedirectHandler(opts.allowed_schemes, opts.plugin_id))
    digest = hashlib.sha256()
    downloaded = 0
    last_emit = 0.0
    with opener.open(url, timeout=_DOWNLOAD_TIMEOUT_S) as resp, dest.open("wb") as out_fh:
        total_bytes = _parse_content_length(getattr(resp, "headers", None))
        _emit_progress(opts.on_progress, "downloading", downloaded_bytes=0, total_bytes=total_bytes)
        for chunk in iter(lambda: resp.read(_CHUNK_BYTES), b""):
            downloaded += len(chunk)
            if opts.max_bytes is not None and downloaded > opts.max_bytes:
                raise ToolkitError(
                    "DOWNLOAD_TOO_LARGE",
                    f"Download for {opts.plugin_id or 'plugin'} exceeded {opts.max_bytes} bytes.",
                    "Download and install the software manually, then register its path in Settings.",
                )
            out_fh.write(chunk)
            digest.update(chunk)
            now = time.monotonic()
            if (now - last_emit) >= _PROGRESS_INTERVAL_S:
                _emit_progress(opts.on_progress, "downloading", downloaded_bytes=downloaded, total_bytes=total_bytes)
                last_emit = now
        _emit_progress(opts.on_progress, "downloading", downloaded_bytes=downloaded, total_bytes=total_bytes)
    return digest.hexdigest().lower()


def _download_and_verify(
    url: str,
    expected_sha256: str,
    tmp_dir: Path,
    suffix: str,
    *,
    options: DownloadOptions | None = None,
) -> Path:
    opts = options or DownloadOptions()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    archive_path = tmp_dir / f"pkg-{uuid.uuid4().hex}{suffix}"
    try:
        actual_sha256 = _stream_download_sha256(url, archive_path, options=opts)
    except ToolkitError:
        _safe_unlink(archive_path)
        raise
    except (urllib.error.URLError, OSError, ValueError) as exc:
        _safe_unlink(archive_path)
        raise ToolkitError(
            "DOWNLOAD_FAILED",
            f"Failed to download {url}: {exc}",
            "Check network connectivity and the plugin download URL.",
        ) from None

    _emit_progress(opts.on_progress, "verifying", percent=100.0)
    if actual_sha256 != expected_sha256:
        _safe_unlink(archive_path)
        raise ToolkitError(
            "CHECKSUM_MISMATCH",
            f"SHA256 mismatch: expected {expected_sha256}, got {actual_sha256}.",
            "Verify the archive source and sha256 checksum in plugin.yml.",
        )
    return archive_path


def _is_unsafe_raw_path(raw_name: str) -> bool:
    if not raw_name or "\x00" in raw_name or raw_name.startswith(("/", "\\")):
        return True
    win = PureWindowsPath(raw_name)
    posix = PurePosixPath(raw_name.replace("\\", "/"))
    return win.is_absolute() or bool(win.drive) or bool(win.root) or posix.is_absolute() or ".." in posix.parts


def _validate_member_target(raw_name: str, extract_root: Path) -> Path:
    if _is_unsafe_raw_path(raw_name):
        raise ToolkitError(
            "UNSAFE_ARCHIVE",
            f"Archive member escapes install directory: {raw_name!r}.",
            "Inspect the archive for path traversal entries.",
        )
    resolved_root = extract_root.resolve()
    target = (resolved_root / raw_name.replace("\\", "/")).resolve()
    if target != resolved_root and not target.is_relative_to(resolved_root):
        raise ToolkitError(
            "UNSAFE_ARCHIVE",
            f"Archive member escapes install directory: {raw_name!r}.",
            "Inspect the archive for path traversal entries.",
        )
    return target


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    return ((info.external_attr >> 16) & 0o170000) == 0o120000


def _restore_zip_exec_mode(info: zipfile.ZipInfo, target: Path) -> None:
    if os.name == "nt" or info.is_dir():
        return
    unix_mode = (info.external_attr >> 16) & 0o777
    if unix_mode & 0o111:
        target.chmod(unix_mode)


def _validate_zip_info(info: zipfile.ZipInfo, extract_root: Path) -> Path:
    if _is_zip_symlink(info):
        raise ToolkitError(
            "UNSAFE_ARCHIVE",
            f"Zip archive contains disallowed symlink entry: {info.filename!r}.",
            "Repackage the archive without symlinks.",
        )
    return _validate_member_target(info.filename, extract_root)


def _extract_zip_safely(archive_path: Path, extract_root: Path) -> None:
    try:
        with zipfile.ZipFile(archive_path) as zf:
            targets = [(info, _validate_zip_info(info, extract_root)) for info in zf.infolist()]
            for info, target in targets:
                zf.extract(info, extract_root)
                _restore_zip_exec_mode(info, target)
    except zipfile.BadZipFile as exc:
        raise ToolkitError("CORRUPT_ARCHIVE", f"Invalid zip archive: {exc}", "Verify the download archive.") from None


def _validate_tar_member(member: tarfile.TarInfo, extract_root: Path) -> None:
    target = _validate_member_target(member.name, extract_root)
    if member.isdev():
        raise ToolkitError(
            "UNSAFE_ARCHIVE",
            f"Tar archive contains disallowed device/special entry: {member.name!r}.",
            "Inspect the archive contents.",
        )
    if not (member.issym() or member.islnk()):
        return
    if _is_unsafe_raw_path(member.linkname):
        raise ToolkitError(
            "UNSAFE_ARCHIVE",
            f"Tar link target escapes install directory: {member.name!r} -> {member.linkname!r}.",
            "Inspect the archive contents.",
        )
    resolved_root = extract_root.resolve()
    base = resolved_root if member.islnk() else target.parent
    link_target = (base / member.linkname.replace("\\", "/")).resolve()
    if link_target != resolved_root and not link_target.is_relative_to(resolved_root):
        raise ToolkitError(
            "UNSAFE_ARCHIVE",
            f"Tar link target escapes install directory: {member.name!r} -> {member.linkname!r}.",
            "Inspect the archive contents.",
        )


def _extract_tar_safely(archive_path: Path, extract_root: Path) -> None:
    try:
        with tarfile.open(archive_path, mode="r:*") as tf:
            members = tf.getmembers()
            for member in members:
                _validate_tar_member(member, extract_root)
            tf.extractall(extract_root, members=members, filter="data")
    except (tarfile.TarError, OSError) as exc:
        raise ToolkitError("CORRUPT_ARCHIVE", f"Invalid tar archive: {exc}", "Verify the download archive.") from None


def _select_extracted_source(stage_dir: Path, pspec: PlatformSpec) -> Path:
    if pspec.acquire.get("strip_components") == 1:
        entries = list(stage_dir.iterdir())
        if len(entries) == 1 and entries[0].is_dir():
            return entries[0]
    return stage_dir


def _atomic_replace_dir(source_dir: Path, target_dir: Path) -> None:
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    backup_dir: Path | None = None
    if target_dir.exists():
        backup_dir = target_dir.parent / f".backup-{target_dir.name}-{uuid.uuid4().hex}"
        os.replace(target_dir, backup_dir)
    try:
        os.replace(source_dir, target_dir)
    except OSError:
        if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
            os.replace(backup_dir, target_dir)
        raise
    if backup_dir is not None:
        shutil.rmtree(backup_dir, ignore_errors=True)


def _verify_installed_plugin(plugin: PluginSpec, platform: str, tools_root: Path, registry: Registry) -> None:
    plugin_tools = [t for t in registry.tools.values() if t.plugin.id == plugin.id]
    if not plugin_tools:
        return
    for tool in plugin_tools:
        try:
            resolved = resolve_program(tool, platform, {}, tools_root, search_path="", use_cache=False)
        except DiscoveryError as exc:
            raise ToolkitError("INSTALL_VERIFICATION_FAILED", exc.message, exc.next_step) from exc
        if resolved.installed_via != "managed":
            raise ToolkitError(
                "INSTALL_VERIFICATION_FAILED",
                f"{tool.id} resolved via {resolved.installed_via} instead of {tools_root}.",
                "Verify the downloaded archive contains the expected binary layout.",
            )


def install_plugin(
    plugin: PluginSpec,
    platform: str,
    tools_root: Path,
    *,
    registry: Registry | None = None,
    remote_only: bool = False,
    on_progress: Callable[[InstallProgressEvent], object] | None = None,
) -> Path:
    """Download, SHA256-verify, safely extract, and verify an open-source plugin package."""
    allowed_schemes = _REMOTE_ONLY_SCHEMES if remote_only else _ALLOWED_SCHEMES
    max_bytes = DEFAULT_MAX_DOWNLOAD_BYTES if remote_only else None
    pspec, url, expected_sha256 = _require_acquire_spec(
        plugin,
        platform,
        allowed_schemes=allowed_schemes,
        require_redistributable=remote_only,
    )
    archive_fmt, suffix = _archive_format_and_suffix(url, pspec)
    tmp_dir = tools_root / ".tmp"
    dl_opts = DownloadOptions(
        allowed_schemes=allowed_schemes,
        plugin_id=plugin.id,
        max_bytes=max_bytes,
        on_progress=on_progress,
    )
    archive_path = _download_and_verify(url, expected_sha256, tmp_dir, suffix, options=dl_opts)
    target_dir = tools_root / plugin.id / plugin.version / platform
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = target_dir.parent / f".stage-{platform}-{uuid.uuid4().hex}"
    stage_dir.mkdir(parents=True, exist_ok=True)
    _emit_progress(on_progress, "extracting", percent=100.0)
    try:
        if archive_fmt == "zip":
            _extract_zip_safely(archive_path, stage_dir)
        else:
            _extract_tar_safely(archive_path, stage_dir)
        source_dir = _select_extracted_source(stage_dir, pspec)
        _atomic_replace_dir(source_dir, target_dir)
    finally:
        _safe_unlink(archive_path)
        shutil.rmtree(stage_dir, ignore_errors=True)

    invalidate_probe_cache(plugin.id)
    if registry is not None:
        _verify_installed_plugin(plugin, platform, tools_root, registry)
    return target_dir


def install_registered_plugin(
    root: Path,
    plugin_id: str,
    *,
    platform: str | None = None,
    on_invalidate: Callable[[], object] | None = None,
    remote_only: bool = True,
    on_progress: Callable[[InstallProgressEvent], object] | None = None,
) -> tuple[PluginSpec, Path]:
    """Install a built-in redistributable plugin by ID, invalidate caches, and verify discovery."""
    cleaned = plugin_id.strip()
    if not is_valid_plugin_id(cleaned):
        raise ToolkitError(
            "INVALID_PLUGIN_ID",
            f"Invalid plugin id: {plugin_id!r}.",
            "Pass a lowercase built-in plugin identifier.",
        )
    resolved_root = root.resolve()
    target_platform = platform or current_platform()
    # Restrict automated downloads strictly to built-in plugin manifests.
    registry = load_registry(resolved_root / "plugins", platform=target_platform)
    plugins_by_id = {tool.plugin.id: tool.plugin for tool in registry.tools.values()}
    plugin = plugins_by_id.get(cleaned)
    if plugin is None:
        raise ToolkitError(
            "UNKNOWN_PLUGIN",
            f"Built-in plugin {cleaned!r} was not found for platform {target_platform}.",
            "Check available tool IDs in Settings -> Tools.",
        )
    installed_dir = install_plugin(
        plugin,
        target_platform,
        managed_tools_dir(resolved_root),
        registry=registry,
        remote_only=remote_only,
        on_progress=on_progress,
    )
    notify_settings_changed()
    if on_invalidate is not None:
        on_invalidate()
    return plugin, installed_dir


def warmup_plugin_probes(
    root: Path,
    *,
    plugins_dir: Path | None = None,
    tools_root: Path | None = None,
    user_locations_path: Path | None = None,
    config_locations_path: Path | None = None,
    timeout_s: float = 2.0,
) -> list[PluginProbeStatus]:
    """Load registry and tool locations from root, then run concurrent cold-path plugin probes."""
    from .user_plugins import user_plugins_dir

    resolved_root = root.resolve()
    p_dir = (plugins_dir or (resolved_root / "plugins")).resolve()
    t_root = (tools_root or managed_tools_dir(resolved_root)).resolve()
    u_loc = load_locations((user_locations_path or default_user_locations_path(resolved_root)).resolve())
    c_loc = load_locations((config_locations_path or (resolved_root / "config" / "tool_locations.yml")).resolve())
    registry = load_registry(p_dir, user_plugins_dir=user_plugins_dir(resolved_root))
    return probe_all_plugins(
        registry,
        user_locations=u_loc,
        config_locations=c_loc,
        tools_root=t_root,
        timeout_s=timeout_s,
    )


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _cmd_status(root: Path, platform: str | None, *, as_json: bool) -> int:
    from .user_plugins import user_plugins_dir

    resolved_root = root.resolve()
    registry = load_registry(
        resolved_root / "plugins",
        platform=platform,
        user_plugins_dir=user_plugins_dir(resolved_root),
    )
    statuses = probe_all_plugins(
        registry,
        user_locations=load_locations(default_user_locations_path(resolved_root)),
        config_locations=load_locations(resolved_root / "config" / "tool_locations.yml"),
        tools_root=managed_tools_dir(resolved_root),
    )
    if as_json:
        print(json.dumps([s.to_json_dict() for s in statuses], ensure_ascii=False, indent=2))
        return 0
    for item in statuses:
        loc = item.location or item.detail or "-"
        print(f"{item.plugin_id:24s} {item.version:10s} {item.status:8s} {item.installed_via:16s} {loc}")
    return 0


def _cmd_install(root: Path, plugin_id: str, platform: str | None) -> int:
    resolved_root = root.resolve()
    target_platform = platform or current_platform()
    registry = load_registry(resolved_root / "plugins", platform=target_platform)
    plugins_by_id = {tool.plugin.id: tool.plugin for tool in registry.tools.values()}
    plugin = plugins_by_id.get(plugin_id)
    if plugin is None:
        print(f"Unknown plugin {plugin_id!r} for platform {target_platform}.", file=sys.stderr)
        return 1
    try:
        installed = install_plugin(plugin, target_platform, managed_tools_dir(resolved_root), registry=registry)
    except ToolkitError as exc:
        print(f"{exc.code}: {exc.message}", file=sys.stderr)
        if exc.next_step:
            print(exc.next_step, file=sys.stderr)
        return 1
    print(f"Installed {plugin.id} {plugin.version} -> {installed}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `python -m msryzen.runtime.toolkit status|install`."""
    parser = argparse.ArgumentParser(prog="python -m msryzen.runtime.toolkit")
    parser.add_argument("--root", type=Path, default=_default_repo_root(), help="Repository root directory.")
    parser.add_argument("--platform", type=str, default=None, help="Target platform key (linux-64 or win-64).")
    sub = parser.add_subparsers(dest="command", required=True)

    status_p = sub.add_parser("status", help="Probe all registered plugins and print availability.")
    status_p.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output.")

    install_p = sub.add_parser("install", help="Install an open-source plugin into .state/tools/.")
    install_p.add_argument("plugin_id", help="Plugin identifier to install.")

    args = parser.parse_args(argv)
    if args.command == "status":
        return _cmd_status(args.root, args.platform, as_json=args.as_json)
    return _cmd_install(args.root, args.plugin_id, args.platform)


if __name__ == "__main__":
    raise SystemExit(main())
