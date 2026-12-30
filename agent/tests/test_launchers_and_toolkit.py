"""Tests for L1 java/dotnet/wine launchers, 4-tier discovery cache, L2 toolkit installer, and L4 warmup."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from starlette.testclient import TestClient

import msryzen.protocol.discovery as discovery_mod
import msryzen.runtime.toolkit as toolkit_mod
import msryzen.server.lifespan as lifespan_mod
from msryzen.models import PluginProbeStatus
from msryzen.protocol import (
    CliSpec,
    CommandSpec,
    CompileContext,
    DiscoveryError,
    FileType,
    InputSpec,
    ParamSpec,
    PlatformSpec,
    PluginSpec,
    ProtocolError,
    Registry,
    ResourceSpec,
    Tool,
    ToolSpec,
    compile_command,
    current_platform,
    invalidate_probe_cache,
    load_merged_locations,
    load_registry,
    posix_to_wine_path,
    probe_all_plugins,
    resolve_program,
)
from msryzen.runtime import ToolkitError, install_plugin
from msryzen.server import create_app


@pytest.fixture(autouse=True)
def _reset_probe_cache() -> Any:
    invalidate_probe_cache()
    yield
    invalidate_probe_cache()


def _make_exec_file(path: Path, *, executable: bool = True, content: str = "#!/bin/sh\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755 if executable else 0o644)
    return path


def _make_tool(
    tmp_path: Path,
    *,
    plugin_id: str = "demo-pkg",
    tool_id: str = "demo-tool",
    program: str = "demo",
    platforms: dict[str, PlatformSpec],
    spec_overrides: dict[str, Any] | None = None,
) -> Tool:
    skill_dir = tmp_path / "skills" / tool_id
    skill_dir.mkdir(parents=True, exist_ok=True)
    plugin = PluginSpec(protocol=1, id=plugin_id, version="1.0", platforms=platforms)  # type: ignore[arg-type]  # test platform mapping
    base_spec: dict[str, Any] = {
        "protocol": 1,
        "id": tool_id,
        "program": program,
        "inputs": (InputSpec(name="raw", types=("txt",), required=True, stage="as_is"),),
        "params": {},
        "command": CommandSpec(args=("{params}", "{input:raw}", "{run_dir}")),
        "resources": ResourceSpec(),
    }
    if spec_overrides:
        base_spec.update(spec_overrides)
    return Tool(spec=ToolSpec(**base_spec), plugin=plugin, skill_dir=skill_dir)


def _registry_for(tools: list[Tool], platform: str = "linux-64") -> Registry:
    return Registry(
        platform=platform,
        filetypes={"txt": FileType(extensions=(".txt",), label="Text")},
        tools={t.spec.id: t for t in tools},
        skill_sources=(),
    )


def test_java_launcher_emits_clamped_xmx_before_jar_without_exec_bit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    java_home = tmp_path / "jdk"
    java_bin = _make_exec_file(java_home / "bin" / "java", executable=True)
    install_dir = tmp_path / "java-pkg"
    jar_file = _make_exec_file(install_dir / "lib" / "runner.jar", executable=False, content="jar-bytes")

    monkeypatch.setenv("JAVA_HOME", str(java_home))
    # Simulate 8 GiB available RAM -> 75% cap is 6 GiB.
    monkeypatch.setattr(discovery_mod.psutil, "virtual_memory", lambda: SimpleNamespace(available=8 * 1024**3))

    tool_capped = _make_tool(
        tmp_path,
        plugin_id="java-suite",
        tool_id="java-capped",
        program="runner",
        platforms={"linux-64": PlatformSpec(bin_dir="lib", exe_suffix=".jar", launcher="java")},
        spec_overrides={"resources": ResourceSpec(memory_gb=32.0)},
    )
    resolved_capped = resolve_program(
        tool_capped, "linux-64", {"java-suite": str(install_dir)}, tmp_path / ".tools", search_path=""
    )
    assert resolved_capped.executable == jar_file
    assert resolved_capped.argv_prefix == [str(java_bin), "-Xmx6G", "-jar", str(jar_file)]

    # Smaller requested memory_gb takes precedence over the 75% RAM cap.
    tool_small = _make_tool(
        tmp_path,
        plugin_id="java-suite",
        tool_id="java-small",
        program="runner",
        platforms={"linux-64": PlatformSpec(bin_dir="lib", exe_suffix=".jar", launcher="java")},
        spec_overrides={"resources": ResourceSpec(memory_gb=2.0)},
    )
    resolved_small = resolve_program(
        tool_small, "linux-64", {"java-suite": str(install_dir)}, tmp_path / ".tools", search_path=""
    )
    assert resolved_small.argv_prefix == [str(java_bin), "-Xmx2G", "-jar", str(jar_file)]

    # Explicit -Xmx in plugin env suppresses duplicate -Xmx flag.
    tool_custom_xmx = _make_tool(
        tmp_path,
        plugin_id="java-suite",
        tool_id="java-custom",
        program="runner",
        platforms={
            "linux-64": PlatformSpec(
                bin_dir="lib", exe_suffix=".jar", launcher="java", env={"JAVA_TOOL_OPTIONS": "-Xmx3G"}
            )
        },
        spec_overrides={"resources": ResourceSpec(memory_gb=4.0)},
    )
    resolved_custom = resolve_program(
        tool_custom_xmx, "linux-64", {"java-suite": str(install_dir)}, tmp_path / ".tools", search_path=""
    )
    assert resolved_custom.argv_prefix == [str(java_bin), "-jar", str(jar_file)]


def test_resolve_program_auto_injects_bundled_jre_when_java_home_missing_or_broken(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_dir = tmp_path / "bundled-app"
    _make_exec_file(install_dir / "bin" / "app", executable=True, content="#!/bin/sh\necho ok\n")
    _make_exec_file(install_dir / "jre" / "bin" / "java", executable=True, content="#!/bin/sh\necho java\n")

    tool = _make_tool(
        tmp_path,
        plugin_id="bundled-suite",
        tool_id="bundled-app",
        program="app",
        platforms={"linux-64": PlatformSpec(bin_dir="bin")},
    )
    monkeypatch.setenv("JAVA_HOME", str(tmp_path / "missing-jdk"))
    resolved = resolve_program(
        tool, "linux-64", {"bundled-suite": str(install_dir)}, tmp_path / ".tools", search_path="", use_cache=False
    )
    assert resolved.env["JAVA_HOME"] == str(install_dir / "jre")
    assert resolved.env["PATH"] == str(install_dir / "jre" / "bin")

    # Explicit valid host JAVA_HOME takes precedence over bundled jre/.
    host_jdk = tmp_path / "host-jdk"
    _make_exec_file(host_jdk / "bin" / "java", executable=True, content="#!/bin/sh\necho host\n")
    monkeypatch.setenv("JAVA_HOME", str(host_jdk))
    resolved_host = resolve_program(
        tool, "linux-64", {"bundled-suite": str(install_dir)}, tmp_path / ".tools", search_path="", use_cache=False
    )
    assert "JAVA_HOME" not in resolved_host.env

    # Plugin env JAVA_HOME override also takes precedence.
    custom_jdk = tmp_path / "custom-jdk"
    tool_override = _make_tool(
        tmp_path,
        plugin_id="bundled-suite",
        tool_id="bundled-override",
        program="app",
        platforms={"linux-64": PlatformSpec(bin_dir="bin", env={"JAVA_HOME": str(custom_jdk)})},
    )
    monkeypatch.delenv("JAVA_HOME", raising=False)
    resolved_override = resolve_program(
        tool_override, "linux-64", {"bundled-suite": str(install_dir)}, tmp_path / ".tools", search_path="", use_cache=False
    )
    assert resolved_override.env["JAVA_HOME"] == str(custom_jdk)


def test_dotnet_launcher_resolves_dll_without_exec_bit_and_supports_fallbacks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dotnet_root = tmp_path / "dotnet-sdk"
    dotnet_bin = _make_exec_file(dotnet_root / "dotnet", executable=True)
    install_dir = tmp_path / "dotnet-pkg"
    dll_file = _make_exec_file(install_dir / "App.dll", executable=False, content="dll-bytes")

    tool = _make_tool(
        tmp_path,
        plugin_id="dotnet-suite",
        tool_id="dotnet-tool",
        program="App",
        platforms={"linux-64": PlatformSpec(bin_dir=".", exe_suffix=".dll", launcher="dotnet")},
    )

    monkeypatch.setenv("DOTNET_ROOT", str(dotnet_root))
    resolved = resolve_program(tool, "linux-64", {"dotnet-suite": str(install_dir)}, tmp_path / ".tools", search_path="")
    assert resolved.executable == dll_file
    assert resolved.argv_prefix == [str(dotnet_bin), str(dll_file)]

    # Verify POSIX /opt/dotnet8/dotnet fallback when DOTNET_ROOT and PATH lack dotnet.
    invalidate_probe_cache()
    monkeypatch.delenv("DOTNET_ROOT", raising=False)
    fallback_bin = _make_exec_file(tmp_path / "opt-dotnet8" / "dotnet", executable=True)
    monkeypatch.setattr(discovery_mod, "_POSIX_DOTNET_FALLBACK", fallback_bin)
    monkeypatch.setattr(discovery_mod.shutil, "which", lambda *_args, **_kwargs: None)
    resolved_fb = resolve_program(tool, "linux-64", {"dotnet-suite": str(install_dir)}, tmp_path / ".tools")
    assert resolved_fb.argv_prefix == [str(fallback_bin), str(dll_file)]


def test_wine_launcher_argv_and_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert posix_to_wine_path("/a/b/c") == r"Z:\a\b\c"
    assert posix_to_wine_path("relative/file.txt") == "relative/file.txt"
    assert posix_to_wine_path(r"C:\data\sample.txt") == r"C:\data\sample.txt"

    fake_bin = tmp_path / "winebin"
    wine_bin = _make_exec_file(fake_bin / "wine", executable=True)
    install_dir = tmp_path / "win-app"
    exe_file = _make_exec_file(install_dir / "Conv.exe", executable=False, content="MZ")

    monkeypatch.setenv("WINEPREFIX", "/home/tester/.custom-wine")
    ws = tmp_path / "ws"
    ws.mkdir()
    in_file = ws / "in.txt"
    ref_file = ws / "ref.txt"
    in_file.write_text("data", encoding="utf-8")
    ref_file.write_text("ref", encoding="utf-8")
    run_dir = ws / "runs" / "r1"
    run_dir.mkdir(parents=True)

    platforms = {
        "linux-64": PlatformSpec(via="wine", target="win-64", bin_dir="."),
        "win-64": PlatformSpec(bin_dir=".", exe_suffix=".exe"),
    }
    tool = _make_tool(
        tmp_path,
        plugin_id="wine-suite",
        tool_id="wine-conv",
        program="Conv",
        platforms=platforms,
        spec_overrides={
            "params": {
                "ref": ParamSpec(type="path", cli=CliSpec(flag="-r", style="equals")),
                "filters": ParamSpec(type="str", multiple=True, cli=CliSpec(flag="--filter", style="repeat")),
            },
            "command": CommandSpec(args=("{params}", "{input:raw}", "-o", "{run_dir}")),
        },
    )

    resolved = resolve_program(
        tool, "linux-64", {"wine-suite": str(install_dir)}, tmp_path / ".tools", search_path=str(fake_bin)
    )
    assert resolved.via == "wine"
    assert resolved.argv_prefix == [str(wine_bin), str(exe_file)]
    assert resolved.env["WINEPREFIX"] == "/home/tester/.custom-wine"
    assert resolved.env["WINEDEBUG"] == "-all"

    reg = _registry_for([tool], platform="linux-64")
    ctx = CompileContext.from_registry(reg, ws, run_dir, resolved)
    compiled = compile_command(
        tool, ctx, inputs={"raw": "/in.txt"}, params={"ref": "/ref.txt", "filters": ["f1", "f2"]}
    )
    assert compiled.argv == [
        str(wine_bin),
        str(exe_file),
        f"-r={posix_to_wine_path(ref_file.resolve())}",
        "--filter",
        "f1",
        "--filter",
        "f2",
        posix_to_wine_path(in_file.resolve()),
        "-o",
        posix_to_wine_path(run_dir),
    ]


def test_wine_script_payload_and_windows_native_passthrough(tmp_path: Path) -> None:
    fake_bin = tmp_path / "winebin"
    _make_exec_file(fake_bin / "wine", executable=True)
    install_dir = tmp_path / "win-app"
    exe_file = _make_exec_file(install_dir / "Conv.exe", executable=False, content="MZ")

    ws = tmp_path / "ws"
    ws.mkdir()
    in_file = ws / "in.txt"
    in_file.write_text("data", encoding="utf-8")
    run_dir = ws / "runs" / "r1"
    run_dir.mkdir(parents=True)

    platforms = {
        "linux-64": PlatformSpec(via="wine", target="win-64", bin_dir="."),
        "win-64": PlatformSpec(via="wine", bin_dir=".", exe_suffix=".exe"),
    }
    tool = _make_tool(
        tmp_path,
        plugin_id="wine-suite",
        tool_id="wine-script",
        program="Conv",
        platforms=platforms,
        spec_overrides={"command": CommandSpec(script="build.py")},
    )
    (tool.skill_dir / "build.py").write_text("print('{}')\n", encoding="utf-8")

    resolved = resolve_program(
        tool, "linux-64", {"wine-suite": str(install_dir)}, tmp_path / ".tools", search_path=str(fake_bin)
    )
    ctx = CompileContext.from_registry(_registry_for([tool], platform="linux-64"), ws, run_dir, resolved)
    payload = compile_command(tool, ctx, inputs={"raw": "/in.txt"}).command_script_payload
    assert payload is not None
    assert payload["run_dir"] == str(run_dir)
    assert payload["inputs"] == {"raw": [str(in_file.resolve())]}
    assert payload["via"] == "wine"
    assert payload["wine_run_dir"] == posix_to_wine_path(run_dir)
    assert payload["wine_inputs"] == {"raw": [posix_to_wine_path(in_file.resolve())]}

    # On Windows host, via="wine" runs natively without Wine wrapper.
    win_resolved = resolve_program(
        tool, "win-64", {"wine-suite": str(install_dir)}, tmp_path / ".tools", search_path=""
    )
    assert win_resolved.via is None
    assert win_resolved.argv_prefix == [str(exe_file)]


def test_four_tier_discovery_priority_and_cross_platform_config_fallthrough(tmp_path: Path) -> None:
    host_platform = current_platform()
    suffix = ".exe" if host_platform == "win-64" else ""
    tool = _make_tool(
        tmp_path,
        plugin_id="tier-suite",
        tool_id="tier-tool",
        program="tierbin",
        platforms={host_platform: PlatformSpec(bin_dir="bin", exe_suffix=suffix, acquire={"source": "manual"})},
    )

    tools_root = tmp_path / ".tools"
    tier1_dir = tmp_path / "t1"
    tier2_dir = tmp_path / "t2"
    tier3_dir = tools_root / "tier-suite" / "1.0" / host_platform
    tier4_dir = tmp_path / "t4"

    b1 = _make_exec_file(tier1_dir / "bin" / f"tierbin{suffix}")
    b2 = _make_exec_file(tier2_dir / "bin" / f"tierbin{suffix}")
    b3 = _make_exec_file(tier3_dir / "bin" / f"tierbin{suffix}")
    b4 = _make_exec_file(tier4_dir / f"tierbin{suffix}")

    # Tier 1 wins over Tier 2, 3, 4 (directory form).
    r1 = resolve_program(
        tool, host_platform, {"tier-suite": str(tier2_dir)}, tools_root,
        user_locations={"tier-suite": str(tier1_dir)}, search_path=str(tier4_dir),
    )
    assert r1.executable == b1 and r1.installed_via == "user_location"

    # Tier 1 also accepts a direct path to the executable file itself.
    direct_bin = _make_exec_file(tmp_path / "custom" / f"custom_exec{suffix}")
    r1_direct = resolve_program(
        tool, host_platform, {"tier-suite": str(tier2_dir)}, tools_root,
        user_locations={"tier-suite": str(direct_bin)}, search_path=str(tier4_dir),
    )
    assert r1_direct.executable == direct_bin and r1_direct.installed_via == "user_location"

    # Tier 2 wins over Tier 3 and 4 when Tier 1 is unset.
    r2 = resolve_program(
        tool, host_platform, {"tier-suite": str(tier2_dir)}, tools_root, search_path=str(tier4_dir)
    )
    assert r2.executable == b2 and r2.installed_via == "config_location"

    # Non-existent config_locations path falls through cleanly to Tier 3 (.state/tools).
    r3 = resolve_program(
        tool, host_platform, {"tier-suite": "/nonexistent/other-os-path"}, tools_root, search_path=str(tier4_dir)
    )
    assert r3.executable == b3 and r3.installed_via == "managed"

    # Non-existent config_locations and absent managed dir fall through cleanly to Tier 4 (PATH).
    b3.unlink()
    r4 = resolve_program(
        tool, host_platform, {"tier-suite": "/nonexistent/other-os-path"}, tools_root, search_path=str(tier4_dir)
    )
    assert r4.executable is not None and r4.executable.resolve() == b4.resolve() and r4.installed_via == "path"

    # When missing across all 4 tiers, source="manual" gives Settings guidance.
    with pytest.raises(DiscoveryError) as exc_info:
        resolve_program(
            tool, host_platform, {"tier-suite": "/nonexistent/other-os-path"}, tools_root, search_path=""
        )
    assert exc_info.value.code == "TOOL_NOT_INSTALLED"
    assert "Settings" in exc_info.value.next_step

    # load_merged_locations merges config and user files with user winning.
    cfg_yml = tmp_path / "config.yml"
    usr_yml = tmp_path / "user.yml"
    cfg_yml.write_text(yaml.safe_dump({"a": "/cfg/a", "b": "/cfg/b"}), encoding="utf-8")
    usr_yml.write_text(yaml.safe_dump({"b": "/usr/b", "c": "/usr/c"}), encoding="utf-8")
    assert load_merged_locations(usr_yml, cfg_yml) == {"a": "/cfg/a", "b": "/usr/b", "c": "/usr/c"}


def test_positive_only_probe_cache_hit_eviction_and_no_negative_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool = _make_tool(
        tmp_path,
        plugin_id="cache-suite",
        tool_id="cache-tool",
        program="cachebin",
        platforms={"linux-64": PlatformSpec(bin_dir="bin")},
    )
    tools_root = tmp_path / ".tools"
    managed_bin = tools_root / "cache-suite" / "1.0" / "linux-64" / "bin" / "cachebin"

    # Miss is NOT cached: creating the file makes the next call succeed immediately.
    with pytest.raises(DiscoveryError):
        resolve_program(tool, "linux-64", {}, tools_root, search_path="", use_cache=True)

    _make_exec_file(managed_bin)

    calls = 0
    orig_locate = discovery_mod._locate_across_tiers

    def _counting_locate(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return orig_locate(*args, **kwargs)

    monkeypatch.setattr(discovery_mod, "_locate_across_tiers", _counting_locate)

    first = resolve_program(tool, "linux-64", {}, tools_root, search_path="", use_cache=True)
    second = resolve_program(tool, "linux-64", {}, tools_root, search_path="", use_cache=True)
    assert first == second
    assert calls == 1

    # Deleting the executable auto-evicts the cache entry and triggers a fresh re-probe.
    managed_bin.unlink()
    with pytest.raises(DiscoveryError):
        resolve_program(tool, "linux-64", {}, tools_root, search_path="", use_cache=True)
    assert calls == 2

    # Explicit invalidate_probe_cache forces a fresh probe even while file exists.
    _make_exec_file(managed_bin)
    resolve_program(tool, "linux-64", {}, tools_root, search_path="", use_cache=True)
    assert calls == 3
    invalidate_probe_cache("cache-suite")
    resolve_program(tool, "linux-64", {}, tools_root, search_path="", use_cache=True)
    assert calls == 4


def test_probe_all_plugins_isolates_hanging_probe_with_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fast_tool = _make_tool(
        tmp_path,
        plugin_id="alpha-fast",
        tool_id="alpha-run",
        program="alphabin",
        platforms={"linux-64": PlatformSpec(bin_dir="bin")},
    )
    hang_tool = _make_tool(
        tmp_path,
        plugin_id="zeta-hang",
        tool_id="zeta-run",
        program="zetabin",
        platforms={"linux-64": PlatformSpec(bin_dir="bin")},
    )
    tools_root = tmp_path / ".tools"
    _make_exec_file(tools_root / "alpha-fast" / "1.0" / "linux-64" / "bin" / "alphabin")

    release = threading.Event()
    orig_resolve = discovery_mod.resolve_program

    def _slow_for_zeta(tool: Tool, *args: Any, **kwargs: Any) -> Any:
        if tool.plugin.id == "zeta-hang":
            release.wait(timeout=5.0)
        return orig_resolve(tool, *args, **kwargs)

    monkeypatch.setattr(discovery_mod, "resolve_program", _slow_for_zeta)
    try:
        statuses = probe_all_plugins(
            _registry_for([fast_tool, hang_tool], platform="linux-64"),
            user_locations={},
            config_locations={},
            tools_root=tools_root,
            timeout_s=0.15,
            search_path="",
        )
    finally:
        release.set()

    by_id = {s.plugin_id: s for s in statuses}
    assert isinstance(by_id["alpha-fast"], PluginProbeStatus)
    assert by_id["alpha-fast"].status == "ready"
    assert by_id["alpha-fast"].installed_via == "managed"
    assert by_id["zeta-hang"].status == "missing"
    assert by_id["zeta-hang"].installed_via == "missing"
    assert "timed out" in (by_id["zeta-hang"].detail or "").lower()


def _build_zip_bytes(entries: dict[str, tuple[bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, (data, mode) in entries.items():
            info = zipfile.ZipInfo(name)
            info.external_attr = (mode & 0xFFFF) << 16
            zf.writestr(info, data)
    return buf.getvalue()


def _build_tar_gz_bytes(entries: dict[str, tuple[bytes, int]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, (data, mode) in entries.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = mode
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_toolkit_install_valid_zip_and_tar_gz(tmp_path: Path) -> None:
    tools_root = tmp_path / ".state" / "tools"

    zip_file = tmp_path / "pkg.zip"
    zip_data = _build_zip_bytes({"bin/mytool": (b"#!/bin/sh\necho ok\n", 0o100755)})
    zip_file.write_bytes(zip_data)
    zip_sha = hashlib.sha256(zip_data).hexdigest()

    zip_tool = _make_tool(
        tmp_path,
        plugin_id="zip-pkg",
        tool_id="zip-tool",
        program="mytool",
        platforms={
            "linux-64": PlatformSpec(
                bin_dir="bin",
                acquire={"source": "direct", "url": zip_file.as_uri(), "sha256": zip_sha},
            )
        },
    )
    installed_zip = install_plugin(
        zip_tool.plugin, "linux-64", tools_root, registry=_registry_for([zip_tool], platform="linux-64")
    )
    assert (installed_zip / "bin" / "mytool").is_file()
    if os.name != "nt":
        assert os.access(installed_zip / "bin" / "mytool", os.X_OK)

    tar_file = tmp_path / "pkg.tar.gz"
    tar_data = _build_tar_gz_bytes({"bin/tartool": (b"#!/bin/sh\necho tar\n", 0o755)})
    tar_file.write_bytes(tar_data)
    tar_sha = hashlib.sha256(tar_data).hexdigest()

    tar_tool = _make_tool(
        tmp_path,
        plugin_id="tar-pkg",
        tool_id="tar-tool",
        program="tartool",
        platforms={
            "linux-64": PlatformSpec(
                bin_dir="bin",
                acquire={"source": "direct", "url": tar_file.as_uri(), "sha256": tar_sha},
            )
        },
    )
    installed_tar = install_plugin(
        tar_tool.plugin, "linux-64", tools_root, registry=_registry_for([tar_tool], platform="linux-64")
    )
    assert (installed_tar / "bin" / "tartool").is_file()


def test_toolkit_install_fails_closed_on_manual_bad_sha_and_traversal(tmp_path: Path) -> None:
    tools_root = tmp_path / ".state" / "tools"

    # Manual plugin fails closed with MANUAL_INSTALL_REQUIRED.
    manual_plugin = PluginSpec(
        protocol=1, id="manual-app", version="1.0",
        platforms={"linux-64": PlatformSpec(acquire={"source": "manual"})},
    )
    with pytest.raises(ToolkitError) as manual_err:
        install_plugin(manual_plugin, "linux-64", tools_root)
    assert manual_err.value.code == "MANUAL_INSTALL_REQUIRED"
    assert "Settings" in manual_err.value.next_step

    # Bad SHA256 deletes temp file immediately and raises CHECKSUM_MISMATCH.
    good_zip = tmp_path / "good.zip"
    good_zip.write_bytes(_build_zip_bytes({"bin/app": (b"ok", 0o100755)}))
    bad_plugin = PluginSpec(
        protocol=1, id="bad-sha", version="1.0",
        platforms={
            "linux-64": PlatformSpec(
                bin_dir="bin",
                acquire={"source": "direct", "url": good_zip.as_uri(), "sha256": "0" * 64},
            )
        },
    )
    with pytest.raises(ToolkitError) as sha_err:
        install_plugin(bad_plugin, "linux-64", tools_root)
    assert sha_err.value.code == "CHECKSUM_MISMATCH"
    assert list((tools_root / ".tmp").glob("*")) == []

    # Zip-slip (../evil) fails closed without writing outside tools_root.
    evil_zip = tmp_path / "evil.zip"
    evil_data = _build_zip_bytes({"../evil.txt": (b"pwn", 0o100644)})
    evil_zip.write_bytes(evil_data)
    evil_plugin = PluginSpec(
        protocol=1, id="evil-pkg", version="1.0",
        platforms={
            "linux-64": PlatformSpec(
                acquire={"source": "direct", "url": evil_zip.as_uri(), "sha256": hashlib.sha256(evil_data).hexdigest()}
            )
        },
    )
    with pytest.raises(ToolkitError) as slip_err:
        install_plugin(evil_plugin, "linux-64", tools_root)
    assert slip_err.value.code == "UNSAFE_ARCHIVE"
    assert not (tools_root / "evil-pkg" / "1.0" / "evil.txt").exists()

    # Tar-slip (../evil) also fails closed.
    evil_tar = tmp_path / "evil.tar.gz"
    evil_tar_data = _build_tar_gz_bytes({"../evil_tar.txt": (b"pwn", 0o644)})
    evil_tar.write_bytes(evil_tar_data)
    evil_tar_plugin = PluginSpec(
        protocol=1, id="evil-tar", version="1.0",
        platforms={
            "linux-64": PlatformSpec(
                acquire={
                    "source": "direct",
                    "url": evil_tar.as_uri(),
                    "sha256": hashlib.sha256(evil_tar_data).hexdigest(),
                }
            )
        },
    )
    with pytest.raises(ToolkitError) as tar_slip_err:
        install_plugin(evil_tar_plugin, "linux-64", tools_root)
    assert tar_slip_err.value.code == "UNSAFE_ARCHIVE"
    assert not (tools_root / "evil-tar" / "1.0" / "evil_tar.txt").exists()


def test_toolkit_cli_status_and_lifespan_nonblocking_warmup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    rc = toolkit_mod.main(["--root", str(repo_root), "status", "--json"])
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert isinstance(parsed, list) and len(parsed) >= 1

    # Lifespan warm-up is non-blocking and fail-open even when warm-up raises.
    called = threading.Event()

    def _failing_warmup(_root: Path, *, timeout_s: float = 2.0) -> list[PluginProbeStatus]:
        called.set()
        raise RuntimeError("simulated warmup failure")

    monkeypatch.setattr(lifespan_mod, "warmup_plugin_probes", _failing_warmup)

    class _StubClient:
        store = SimpleNamespace(search_items=lambda *_a, **_k: None)

    app = create_app(client_factory=lambda: _StubClient(), root=tmp_path)
    with TestClient(app) as client:
        assert called.wait(timeout=2.0)
        res = client.get("/folders", params={"path": str(tmp_path)})
        assert res.status_code == 200


def test_filename_only_rejects_traversal_and_toolkit_rejects_build(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    registry = load_registry(repo_root / "plugins", platform="linux-64")
    ws = tmp_path / "ws"
    (ws / "data").mkdir(parents=True)
    (ws / "data" / "a.raw").write_text("x", encoding="utf-8")

    msconvert = registry.tools["msconvert"]
    ctx = CompileContext.from_registry(registry, ws, ws / "runs" / "r1", ["msconvert"])
    with pytest.raises(ProtocolError) as err:
        compile_command(msconvert, ctx, {"spectra": "/data/a.raw"}, params={"outfile": "../escape.mzML"})
    assert err.value.code == "INVALID_PARAM"

    build_plugin = registry.tools["topfd"].plugin
    with pytest.raises(ToolkitError) as build_err:
        install_plugin(build_plugin, "linux-64", tmp_path / "tools", registry=registry)
    assert build_err.value.code == "MANUAL_INSTALL_REQUIRED"


def test_toolkit_module_invocation_has_no_runtime_warning() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, "-W", "error", "-m", "msryzen.runtime.toolkit", "--root", str(repo_root), "status"],
        cwd=repo_root / "agent",
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
