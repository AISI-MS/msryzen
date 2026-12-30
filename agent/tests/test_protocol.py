"""Plugin schema, cross-platform golden command lines, and high-signal domain leakage gates."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from msryzen.protocol import CompileContext, build_argv, build_staging_plan, load_registry, posix_to_wine_path

ROOT = Path(__file__).resolve().parents[2]
PLUGINS = ROOT / "plugins"
FAKE = Path(__file__).parent / "fake_plugins"
_GENERIC_EXTENSIONS = frozenset({
    ".txt",
    ".tsv",
    ".xml",
    ".csv",
    ".json",
    ".html",
    ".htm",
    ".md",
    ".log",
    ".dat",
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
})

# Platform code: all backend subpackages, entrypoints, and frontend msryzen modules.
PLATFORM_CODE = sorted({
    *(ROOT / "agent" / "msryzen").rglob("*.py"),
    ROOT / "agent" / "agent.py",
    ROOT / "agent" / "webapp.py",
    *(ROOT / "ui" / "src" / "msryzen").rglob("*.ts"),
    *(ROOT / "ui" / "src" / "msryzen").rglob("*.tsx"),
})


@pytest.mark.parametrize("platform", ["linux-64", "win-64"])
def test_real_plugins_load(platform: str) -> None:
    registry = load_registry(PLUGINS, platform=platform)
    assert registry.tools and all(t.skill_dir.name == tid for tid, t in registry.tools.items())


@pytest.mark.parametrize(
    ("file", "patch"),
    [
        ("fake-suite/plugin.yml", lambda d: d | {"unknown_field": 1}),
        ("fake-suite/plugin.yml", lambda d: d | {"platforms": {"linux-64": {"bin_dir": "/abs/bin"}}}),
        ("fake-suite/skills/fake/tool.yml", lambda d: d | {"id": "renamed"}),
        ("fake-suite/skills/fake/tool.yml", lambda d: d | {"outputs": [{"pattern": "x", "type": "undeclared"}]}),
        ("fake-suite/skills/fake/tool.yml", lambda d: d | {"command": {"args": ["x"], "script": "s.py"}}),
    ],
)
def test_protocol_violations_fail_loading(tmp_path: Path, file: str, patch) -> None:
    shutil.copytree(FAKE, tmp_path / "p")
    target = tmp_path / "p" / file
    target.write_text(yaml.safe_dump(patch(yaml.safe_load(target.read_text(encoding="utf-8")))), encoding="utf-8")
    with pytest.raises(ValueError):
        load_registry(tmp_path / "p", platform="linux-64")


def _golden_cases() -> list[tuple[str, Path]]:
    return [(p.parent.parent.name, p) for p in sorted(PLUGINS.glob("*/skills/*/tests/*.yml"))]


def _run_script_golden(
    tool,
    staged: dict[str, list[Path]],
    params: dict[str, object],
    run_dir: Path,
    platform: str,
) -> list[str]:
    run_dir.mkdir(parents=True, exist_ok=True)
    script_path = (tool.skill_dir / (tool.spec.command.script or "")).resolve()
    payload: dict[str, object] = {
        "protocol": 1,
        "platform": platform,
        "program": ["PROGRAM"],
        "run_dir": str(run_dir),
        "inputs": {k: [str(p) for p in paths] for k, paths in staged.items()},
        "params": params,
        "extra_args": [],
    }
    pspec = tool.plugin.platforms.get(platform)
    if pspec is not None and pspec.via == "wine" and platform != "win-64":
        payload["via"] = "wine"
        payload["wine_run_dir"] = posix_to_wine_path(run_dir)
        payload["wine_inputs"] = {k: [posix_to_wine_path(p) for p in paths] for k, paths in staged.items()}
    req_file = run_dir / ".command_request.json"
    out_file = run_dir / ".command.json"
    req_file.write_text(json.dumps(payload), encoding="utf-8")
    subprocess.run([sys.executable, str(script_path), str(req_file), str(out_file)], check=True)
    return [str(arg) for arg in json.loads(out_file.read_text(encoding="utf-8"))["argv"]]


@pytest.mark.parametrize("platform", ["linux-64", "win-64"])
@pytest.mark.parametrize(("tool_id", "case"), _golden_cases(), ids=lambda v: v if isinstance(v, str) else v.stem)
def test_golden_command(tmp_path: Path, platform: str, tool_id: str, case: Path) -> None:
    registry = load_registry(PLUGINS, platform=platform)
    tool = registry.tools[tool_id]
    data = yaml.safe_load(case.read_text(encoding="utf-8"))
    is_script = tool.spec.command.script is not None
    run_dir = (tmp_path / "RUN") if is_script else Path("/RUN")
    inputs = {k: [Path(v) for v in (vs if isinstance(vs, list) else [vs])] for k, vs in data["inputs"].items()}
    _, staged = build_staging_plan(tool, inputs, run_dir, filetypes=registry.filetypes, platform=platform)
    params = data.get("params", {})
    if is_script:
        got = _run_script_golden(tool, staged, params, run_dir, platform)
    else:
        ctx = CompileContext.from_registry(registry, Path("/"), run_dir, ["PROGRAM"])
        got = build_argv(tool, staged, params, ctx, [])
    normalized = [arg.replace("\\", "/") for arg in got]
    expected = data.get(f"{platform}_argv", data["argv"])
    assert normalized == expected


def test_every_tool_has_golden_case() -> None:
    tools = {p.parent.name for p in PLUGINS.glob("*/skills/*/tool.yml")}
    assert tools == {tid for tid, _ in _golden_cases()}


def _domain_identifiers(plugins: Path) -> tuple[set[str], set[str]]:
    """Collect high-signal identifiers (plugin/tool IDs, binary names) and domain extensions."""
    ids_and_bins: set[str] = set()
    for plugin_yml in plugins.glob("*/plugin.yml"):
        ids_and_bins.add(yaml.safe_load(plugin_yml.read_text(encoding="utf-8"))["id"])
    for tool_yml in plugins.glob("*/skills/*/tool.yml"):
        spec = yaml.safe_load(tool_yml.read_text(encoding="utf-8"))
        prog = spec.get("program") or spec["id"]
        ids_and_bins |= {spec["id"], prog, Path(prog).name}
    exts: set[str] = set()
    ft_file = plugins / "filetypes.yml"
    if ft_file.is_file():
        ft_data = yaml.safe_load(ft_file.read_text(encoding="utf-8")) or {}
        exts = {
            ext.lower()
            for spec in (ft_data.get("types") or {}).values()
            for ext in spec.get("extensions", [])
            if ext.lower() not in _GENERIC_EXTENSIONS
        }
    return ids_and_bins, exts


def _find_leaks(text: str, ids_and_bins: set[str], exts: set[str]) -> list[str]:
    hits = [n for n in sorted(ids_and_bins) if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", text)]
    hits.extend(
        ext for ext in sorted(exts) if re.search(rf"(?<![\w-]){re.escape(ext)}(?![\w-])", text, re.IGNORECASE)
    )
    return hits


def test_platform_code_names_no_tool() -> None:
    assert any("msryzen/protocol/" in str(f.relative_to(ROOT)).replace("\\", "/") for f in PLATFORM_CODE)
    assert any("msryzen/runtime/" in str(f.relative_to(ROOT)).replace("\\", "/") for f in PLATFORM_CODE)
    assert any("msryzen/deepagents_ext/" in str(f.relative_to(ROOT)).replace("\\", "/") for f in PLATFORM_CODE)
    assert any("msryzen/server/" in str(f.relative_to(ROOT)).replace("\\", "/") for f in PLATFORM_CODE)

    ids_and_bins, exts = _domain_identifiers(PLUGINS)
    hits = [
        f"{f.relative_to(ROOT)}: {leak}"
        for f in PLATFORM_CODE
        for leak in _find_leaks(f.read_text(encoding="utf-8"), ids_and_bins, exts)
    ]
    assert not hits, hits


def test_no_tool_names_check_catches_a_leak(tmp_path: Path) -> None:
    ids_and_bins, _ = _domain_identifiers(FAKE)
    _, real_exts = _domain_identifiers(PLUGINS)
    leaked_id = tmp_path / "leak.py"
    leaked_id.write_text("if tool == 'fake': pass\n", encoding="utf-8")
    assert _find_leaks(leaked_id.read_text(encoding="utf-8"), ids_and_bins, real_exts) == ["fake"]

    leaked_ext = tmp_path / "leak_ext.py"
    leaked_ext.write_text("if path.endswith('.mzML'): pass\n", encoding="utf-8")
    assert _find_leaks(leaked_ext.read_text(encoding="utf-8"), ids_and_bins, real_exts) == [".mzml"]

    generic_param = tmp_path / "generic_param.py"
    generic_param.write_text("def run(spectra: str, feature: str, database: str) -> None:\n    pass\n", encoding="utf-8")
    real_ids, _ = _domain_identifiers(PLUGINS)
    assert _find_leaks(generic_param.read_text(encoding="utf-8"), real_ids, real_exts) == []
