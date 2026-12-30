"""Unit tests for L1 protocol package (schema, compiler, discovery) and AST import isolation."""
from __future__ import annotations

import ast
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml

from msryzen.protocol import (
    CliSpec,
    CompileContext,
    DiscoveryError,
    FileType,
    InputSpec,
    ParamSpec,
    PlatformSpec,
    PluginRegistry,
    ProtocolError,
    ResolvedProgram,
    StageOp,
    ToolDef,
    build_staging_plan,
    compile_command,
    effective_platform,
    load_locations,
    load_registry,
    render_template,
    resolve_program,
    validate_params,
)

ROOT = Path(__file__).resolve().parents[2]
PROTOCOL_DIR = ROOT / "agent" / "msryzen" / "protocol"
FAKE_PLUGINS = Path(__file__).parent / "fake_plugins"

FORBIDDEN_L1_PREFIXES = (
    "subprocess",
    "msryzen.runtime",
    "msryzen.deepagents_ext",
    "msryzen.server",
    "msryzen.command",
    "msryzen.run_tool",
    "msryzen.jobs",
    "msryzen.job_worker",
    "runtime",
    "deepagents_ext",
    "server",
    "langchain",
    "langchain_core",
    "langchain_openai",
    "langgraph",
    "langgraph_api",
    "langgraph_sdk",
    "deepagents",
    "starlette",
)

BANNED_OS_MODULES = frozenset({
    "ctypes",
    "fcntl",
    "msvcrt",
    "winreg",
    "resource",
    "pty",
    "termios",
    "pwd",
    "grp",
})


def _collect_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


@pytest.mark.parametrize("py_file", sorted(PROTOCOL_DIR.glob("*.py")), ids=lambda p: p.name)
def test_l1_ast_isolation_has_zero_forbidden_imports(py_file: Path) -> None:
    for mod in _collect_imports(py_file):
        root_mod = mod.split(".")[0]
        assert root_mod not in BANNED_OS_MODULES, f"Banned OS import {mod} in {py_file.name}"
        assert not any(mod == prefix or mod.startswith(f"{prefix}.") for prefix in FORBIDDEN_L1_PREFIXES), (
            f"Forbidden L1 import {mod} in {py_file.name}"
        )


def _write_temp_plugin(
    root: Path,
    *,
    platform_cfg: dict[str, Any],
    extra_filetypes: dict[str, Any] | None = None,
    tool_overrides: dict[str, Any] | None = None,
) -> Path:
    plugins_dir = root / "plugins"
    shutil.copytree(FAKE_PLUGINS, plugins_dir)
    if extra_filetypes:
        ft_path = plugins_dir / "filetypes.yml"
        ft_data = yaml.safe_load(ft_path.read_text(encoding="utf-8"))
        ft_data["types"].update(extra_filetypes)
        ft_path.write_text(yaml.safe_dump(ft_data), encoding="utf-8")
    plugin_yml = plugins_dir / "fake-suite" / "plugin.yml"
    p_data = yaml.safe_load(plugin_yml.read_text(encoding="utf-8"))
    p_data["platforms"] = platform_cfg
    plugin_yml.write_text(yaml.safe_dump(p_data), encoding="utf-8")
    if tool_overrides:
        tool_yml = plugins_dir / "fake-suite" / "skills" / "fake" / "tool.yml"
        t_data = yaml.safe_load(tool_yml.read_text(encoding="utf-8"))
        t_data.update(tool_overrides)
        tool_yml.write_text(yaml.safe_dump(t_data), encoding="utf-8")
    return plugins_dir


@pytest.mark.parametrize(
    ("platform", "exe_suffix", "expected_exe_name"),
    [
        ("linux-64", "", "fakebin"),
        ("win-64", ".exe", "fakebin.exe"),
    ],
)
def test_golden_argv_compilation_linux_and_windows(
    tmp_path: Path,
    platform: str,
    exe_suffix: str,
    expected_exe_name: str,
) -> None:
    plugins_dir = _write_temp_plugin(
        tmp_path,
        platform_cfg={
            "linux-64": {"bin_dir": "bin", "lib_dir": "lib", "env": {"FAKE_HOME": "{install_root}"}},
            "win-64": {"bin_dir": "bin", "exe_suffix": ".exe", "env": {"FAKE_HOME": "{install_root}"}},
        },
    )
    install_dir = tmp_path / "install"
    bin_dir = install_dir / "bin"
    bin_dir.mkdir(parents=True)
    exe_file = bin_dir / expected_exe_name
    exe_file.write_text("#!/bin/sh\n", encoding="utf-8")
    if not exe_suffix:
        exe_file.chmod(0o755)

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "sample.txt").write_text("data", encoding="utf-8")
    (ws / "side.dat").write_text("side", encoding="utf-8")
    (ws / "extra.txt").write_text("extra", encoding="utf-8")
    run_dir = ws / "runs" / "r1"
    run_dir.mkdir(parents=True)

    registry = load_registry(plugins_dir, platform=platform)
    assert isinstance(registry, PluginRegistry)
    tool = registry.tools["fake"]
    assert isinstance(tool, ToolDef)
    assert effective_platform(tool.plugin, platform) == platform

    resolved = resolve_program(tool, platform, {"fake-suite": str(install_dir)}, tmp_path / ".tools")
    assert resolved.executable == exe_file
    assert resolved.platform == platform
    assert resolved.env["FAKE_HOME"] == str(install_dir)

    ctx = CompileContext.from_registry(registry, ws, run_dir, resolved)
    compiled = compile_command(
        tool,
        ctx,
        inputs={"main": "/sample.txt", "side": "/side.dat", "many": ["extra.txt"]},
        params={"level": 3, "ratio": 0.25, "verbose": True, "tags": ["a", "b"], "workers": 2},
    )
    assert compiled.cwd == run_dir
    assert compiled.command_script is None
    assert compiled.command_script_payload is None
    assert compiled.argv == [
        str(exe_file),
        "-l",
        "3",
        "--ratio=0.25",
        "-v",
        "--tag",
        "a",
        "--tag",
        "b",
        "-t",
        "2",
        "sample.txt",
        str(ws.resolve() / "extra.txt"),
    ]
    assert compiled.stage_ops == [
        StageOp(input_name="main", source=ws.resolve() / "sample.txt", destination=run_dir / "sample.txt", mode="link"),
        StageOp(input_name="side", source=ws.resolve() / "side.dat", destination=run_dir / "sample.dat", mode="link"),
    ]
    assert compiled.resolved_inputs["many"] == [ws.resolve() / "extra.txt"]


def test_compound_extension_stem_resolution_with_filetypes() -> None:
    filetypes = {
        "spectra": FileType(extensions=(".mzml", ".mzml.gz"), label="Spectra"),
        "archive": FileType(extensions=(".gz", ".tar.gz"), label="Archive"),
        "deconv": FileType(extensions=(".msalign",), label="Deconvolved"),
    }
    assert render_template("{input.s.stem}_out", {"s": [Path("/ws/sample.mzML.gz")]}, filetypes=filetypes) == "sample_out"
    assert render_template("{input.a.stem}_unpacked", {"a": [Path("/ws/bundle.tar.gz")]}, filetypes=filetypes) == "bundle_unpacked"
    assert render_template("{input.d.stem}_toppic", {"d": [Path("/ws/run1.msalign")]}, filetypes=filetypes) == "run1_toppic"
    assert render_template("{input.d.stem}_fallback", {"d": [Path("/ws/run1.msalign")]}) == "run1_fallback"


def test_multiple_path_and_scalar_params_and_staging_collision(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "dir1").mkdir(parents=True)
    (ws / "dir2").mkdir(parents=True)
    (ws / "dir1" / "dup.txt").write_text("1", encoding="utf-8")
    (ws / "dir2" / "dup.txt").write_text("2", encoding="utf-8")
    (ws / "ref1.txt").write_text("r1", encoding="utf-8")
    (ws / "ref2.txt").write_text("r2", encoding="utf-8")

    registry = load_registry(FAKE_PLUGINS, platform="linux-64")
    base_tool = registry.tools["fake"]
    extended_tool = base_tool.model_copy(
        update={
            "spec": base_tool.spec.model_copy(
                update={
                    "params": {
                        **base_tool.spec.params,
                        "refs": ParamSpec(type="path", multiple=True, cli=CliSpec(flag="--ref", style="repeat")),
                        "flags": ParamSpec(type="bool", multiple=True, cli=CliSpec(flag="--flag", style="separate")),
                        "tiers": ParamSpec(type="int", min=1, max=3, multiple=True, cli=CliSpec(flag="--tiers", style="equals")),
                    }
                }
            )
        }
    )

    params = validate_params(
        extended_tool,
        {"refs": ["ref1.txt", "/ref2.txt"], "flags": [True, False], "tiers": [1, 3]},
        ws,
    )
    assert params["refs"] == [str((ws / "ref1.txt").resolve()), str((ws / "ref2.txt").resolve())]
    assert params["flags"] == [True, False]
    assert params["tiers"] == [1, 3]

    ctx = CompileContext.from_registry(registry, ws, ws / "runs" / "r1", ["/usr/bin/fakebin"])
    compiled = compile_command(
        extended_tool,
        ctx,
        inputs={"main": "ref1.txt"},
        params={"refs": ["ref1.txt", "/ref2.txt"], "flags": [True, False], "tiers": [1, 3]},
    )
    assert "--ref" in compiled.argv
    assert "--tiers=1,3" in compiled.argv
    assert "--flag" in compiled.argv
    assert "true,false" in compiled.argv

    # Colliding staged basenames from different folders must fail with COMMAND_BUILD_FAILED.
    colliding_tool = base_tool.model_copy(
        update={
            "spec": base_tool.spec.model_copy(
                update={"inputs": (InputSpec(name="many", types=("txt",), multiple=True, stage="link"),)}
            )
        }
    )
    with pytest.raises(ProtocolError) as exc_info:
        build_staging_plan(
            colliding_tool,
            {"many": [ws / "dir1" / "dup.txt", ws / "dir2" / "dup.txt"]},
            ws / "runs" / "r1",
        )
    assert exc_info.value.code == "COMMAND_BUILD_FAILED"


def test_discovery_lib_dir_prepend_and_windows_case_insensitive_path(tmp_path: Path) -> None:
    registry = load_registry(FAKE_PLUGINS, platform="linux-64")
    base_tool = registry.tools["fake"]

    # Linux: lib_dir prepends LD_LIBRARY_PATH without overwriting existing pspec.env entry.
    linux_spec = PlatformSpec(bin_dir="bin", lib_dir="lib", env={"LD_LIBRARY_PATH": "/opt/custom/lib", "HOME": "{install_root}"})
    linux_plugin = base_tool.plugin.model_copy(update={"platforms": {"linux-64": linux_spec}})
    linux_tool = base_tool.model_copy(update={"plugin": linux_plugin})

    linux_resolved = resolve_program(
        linux_tool,
        "linux-64",
        {"fake-suite": str(FAKE_PLUGINS / "fake-suite")},
        tmp_path / ".tools",
    )
    expected_linux_lib = FAKE_PLUGINS / "fake-suite" / "lib"
    assert linux_resolved.lib_dirs == [expected_linux_lib]
    assert linux_resolved.env["LD_LIBRARY_PATH"] == f"{expected_linux_lib}:/opt/custom/lib"
    assert linux_resolved.env["HOME"] == str(FAKE_PLUGINS / "fake-suite")

    # Windows: Path and PATH merge case-insensitively with lib_dir prepended.
    win_root = tmp_path / "win-suite"
    (win_root / "bin").mkdir(parents=True)
    (win_root / "bin" / "fakebin.exe").write_text("mz", encoding="utf-8")
    win_spec = PlatformSpec(
        bin_dir="bin",
        lib_dir="lib",
        exe_suffix=".exe",
        env={"Path": r"C:\Base\bin", "PATH": r"C:\Override\bin"},
    )
    win_plugin = base_tool.plugin.model_copy(update={"platforms": {"win-64": win_spec}})
    win_tool = base_tool.model_copy(update={"plugin": win_plugin})

    win_resolved = resolve_program(win_tool, "win-64", {"fake-suite": str(win_root)}, tmp_path / ".tools")
    assert isinstance(win_resolved, ResolvedProgram)
    assert win_resolved.executable == win_root / "bin" / "fakebin.exe"
    assert sum(1 for k in win_resolved.env if k.upper() == "PATH") == 1
    assert win_resolved.env["PATH"] == f"{win_root / 'lib'};C:\\Override\\bin"


def test_discovery_path_fallback_locations_loader_and_reserved_hooks(tmp_path: Path) -> None:
    loc_file = tmp_path / "tool_locations.yml"
    loc_file.write_text("fake-suite: /opt/fake-suite\n", encoding="utf-8")
    assert load_locations(loc_file) == {"fake-suite": "/opt/fake-suite"}
    assert load_locations(tmp_path / "missing.yml") == {}

    registry = load_registry(FAKE_PLUGINS, platform="linux-64")
    tool = registry.tools["fake"]

    from msryzen.protocol import current_platform

    # Unconfigured tool falls back to PATH when not present in tools_root.
    host_platform = current_platform()
    host_tool = load_registry(FAKE_PLUGINS, platform=host_platform).tools["fake"]
    host_pspec = host_tool.plugin.platforms[host_platform]
    path_bin = tmp_path / "sysbin"
    path_bin.mkdir()
    exe = path_bin / f"fakebin{host_pspec.exe_suffix}"
    exe.write_text("@echo off\r\n" if host_platform == "win-64" else "#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)
    resolved = resolve_program(host_tool, host_platform, {}, tmp_path / ".tools", search_path=str(path_bin))
    assert resolved.executable is not None
    assert resolved.executable.resolve() == exe.resolve()

    # Reserved launcher/via hooks fail cleanly with TOOL_NOT_INSTALLED.
    java_plugin = tool.plugin.model_copy(
        update={"platforms": {"linux-64": PlatformSpec(launcher="java")}}
    )
    with pytest.raises(DiscoveryError) as exc_info:
        resolve_program(tool.model_copy(update={"plugin": java_plugin}), "linux-64", {}, tmp_path / ".tools")
    assert exc_info.value.code == "TOOL_NOT_INSTALLED"


def test_command_script_compilation_and_extra_args_guard(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "in.txt").write_text("hello", encoding="utf-8")
    run_dir = ws / "runs" / "r1"
    run_dir.mkdir(parents=True)

    registry = load_registry(FAKE_PLUGINS, platform="linux-64")
    script_tool = registry.tools["fakescript"]
    resolved = resolve_program(script_tool, "linux-64", {"fake-suite": str(FAKE_PLUGINS / "fake-suite")}, tmp_path / ".tools")
    ctx = CompileContext.from_registry(registry, ws, run_dir, resolved)

    compiled = compile_command(script_tool, ctx, inputs={"main": "in.txt"}, params={"broken": False})
    assert compiled.command_script == (FAKE_PLUGINS / "fake-suite" / "skills" / "fakescript" / "scripts" / "build.py").resolve()
    assert compiled.command_script_payload == {
        "protocol": 1,
        "platform": "linux-64",
        "program": [str(FAKE_PLUGINS / "fake-suite" / "bin" / "fakebin")],
        "run_dir": str(run_dir),
        "inputs": {"main": [str((ws / "in.txt").resolve())]},
        "params": {"broken": False},
        "extra_args": [],
    }

    with pytest.raises(ProtocolError) as exc_info:
        compile_command(script_tool, ctx, inputs={"main": "in.txt"}, extra_args=["--bad"])
    assert exc_info.value.code == "INVALID_PARAM"


@pytest.mark.parametrize("bad_path", ["/abs/bin", r"\abs\bin", r"C:\abs\bin", "C:rel/bin", "../escape"])
def test_schema_rejects_posix_and_windows_rooted_paths_on_every_os(bad_path: str) -> None:
    from pydantic import ValidationError

    from msryzen.protocol.schema import OutputSpec

    with pytest.raises(ValidationError):
        PlatformSpec(bin_dir=bad_path)
    with pytest.raises(ValidationError):
        OutputSpec(name="o", type="tsv", pattern=bad_path)
