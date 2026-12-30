"""Strict mechanical gates: AST layer boundaries, size/nesting limits, suppression reasons, and UI isolation."""
from __future__ import annotations

import ast
import io
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
AGENT_ROOT = ROOT / "agent"
MSRYZEN_DIR = AGENT_ROOT / "msryzen"
UI_MSRYZEN_DIR = ROOT / "ui" / "src" / "msryzen"
PROD_FILES = sorted([*MSRYZEN_DIR.rglob("*.py"), AGENT_ROOT / "agent.py", AGENT_ROOT / "webapp.py"])
TEST_FILES = sorted([p for p in (AGENT_ROOT / "tests").rglob("*.py") if "fake_plugins" not in p.parts])
CONTROL_NODES = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.TryStar, ast.Match)

_FRAMEWORK_PREFIXES = ("langchain", "langgraph", "deepagents", "starlette")
_LAYER_FORBIDDEN_EXACT: dict[str, tuple[str, ...]] = {
    "L0": ("protocol", "runtime", "deepagents_ext", "server", "msryzen.protocol", "msryzen.runtime", "msryzen.deepagents_ext", "msryzen.server"),
    "L1": ("subprocess", "runtime", "deepagents_ext", "server", "msryzen.runtime", "msryzen.deepagents_ext", "msryzen.server"),
    "L2": ("deepagents_ext", "server", "msryzen.deepagents_ext", "msryzen.server"),
    "L3": ("server", "msryzen.server"),
    "L4_SERVER": ("protocol", "deepagents_ext", "msryzen.protocol", "msryzen.deepagents_ext"),
    "L4_WEBAPP": ("protocol", "deepagents_ext", "msryzen.protocol", "msryzen.deepagents_ext", "langgraph", "langgraph_api"),
}
_LAYER_FORBIDDEN_STARTSWITH: dict[str, tuple[str, ...]] = {
    "L0": _FRAMEWORK_PREFIXES,
    "L1": _FRAMEWORK_PREFIXES,
    "L2": _FRAMEWORK_PREFIXES,
    "L3": ("starlette",),
    "L4_SERVER": ("deepagents", "langchain", "langgraph"),
    "L4_WEBAPP": ("deepagents", "langchain"),
}
_NOQA_RE = re.compile(r"^#\s*(?:ruff:\s*)?noqa\b")
_NOQA_VALID_RE = re.compile(r"^#\s*noqa:\s*[A-Z0-9,\s]+\s+#\s*\S+")
_TYPE_IGNORE_RE = re.compile(r"^#\s*type:\s*ignore\b")
_TYPE_IGNORE_VALID_RE = re.compile(r"^#\s*type:\s*ignore(?:\[[^\]]+\])?\s*(?::|#)\s*\S+")
_UI_FORBIDDEN_IMPORT_RE = re.compile(r"""(?:from\s+|import\s*\(\s*|import\s+)["'](?:@/app/|../app/|../../app/|@/providers/)""")


def _layer_for(path: Path) -> str | None:
    rel = path.relative_to(AGENT_ROOT).as_posix()
    if rel in ("msryzen/models.py", "msryzen/utils.py"):
        return "L0"
    if rel.startswith("msryzen/protocol/"):
        return "L1"
    if rel.startswith("msryzen/runtime/"):
        return "L2"
    if rel.startswith("msryzen/deepagents_ext/") or rel == "agent.py":
        return "L3"
    if rel.startswith("msryzen/server/"):
        return "L4_SERVER"
    if rel == "webapp.py":
        return "L4_WEBAPP"
    return None


def _resolve_imports(text: str, rel_parts: tuple[str, ...]) -> list[str]:
    tree = ast.parse(text)
    modules: list[str] = []
    pkg_parts = rel_parts[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = pkg_parts[: len(pkg_parts) - (node.level - 1)] if node.level > 0 else ()
            prefix = ".".join(base)
            if node.module:
                modules.append(f"{prefix}.{node.module}" if prefix else node.module)
            elif prefix:
                modules.extend(f"{prefix}.{alias.name}" for alias in node.names)
    return modules


def _is_forbidden_import(layer: str, mod: str) -> bool:
    exact = _LAYER_FORBIDDEN_EXACT[layer]
    prefixes = _LAYER_FORBIDDEN_STARTSWITH[layer]
    return any(mod == p or mod.startswith(f"{p}.") for p in exact) or mod.startswith(prefixes)


def _stmt_depth(node: ast.AST, depth: int = 0) -> int:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return depth
    if isinstance(node, ast.If):
        best = max((_stmt_depth(s, depth + 1) for s in node.body), default=depth + 1)
        cur = node
        while len(cur.orelse) == 1 and isinstance(cur.orelse[0], ast.If):
            cur = cur.orelse[0]
            best = max(best, max((_stmt_depth(s, depth + 1) for s in cur.body), default=depth + 1))
        return max(best, max((_stmt_depth(s, depth + 1) for s in cur.orelse), default=depth))
    next_depth = depth + 1 if isinstance(node, CONTROL_NODES) else depth
    children = [
        c for c in ast.iter_child_nodes(node) if isinstance(c, (ast.stmt, ast.ExceptHandler, ast.match_case))
    ]
    return max([next_depth, *(_stmt_depth(c, next_depth) for c in children)])


def _find_missing_suppression_reasons(text: str) -> list[str]:
    bad: list[str] = []
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type != tokenize.COMMENT:
            continue
        comment = tok.string
        if _NOQA_RE.match(comment) and not _NOQA_VALID_RE.match(comment):
            bad.append(f"L{tok.start[0]}: {comment}")
        elif _TYPE_IGNORE_RE.match(comment) and not _TYPE_IGNORE_VALID_RE.match(comment):
            bad.append(f"L{tok.start[0]}: {comment}")
    return bad


def test_backend_layer_boundaries() -> None:
    violations: list[str] = []
    for py_file in PROD_FILES:
        layer = _layer_for(py_file)
        if layer is None:
            continue
        rel = py_file.relative_to(AGENT_ROOT)
        for mod in _resolve_imports(py_file.read_text(encoding="utf-8"), rel.parts):
            if _is_forbidden_import(layer, mod):
                violations.append(f"{layer} {rel.as_posix()}: forbidden import {mod}")
    assert not violations, violations
    assert _is_forbidden_import("L1", "msryzen.runtime.jobs")
    assert _is_forbidden_import("L4_SERVER", "langgraph_sdk")


def test_no_forbidden_os_strings_in_prod() -> None:
    for py_file in PROD_FILES:
        text = py_file.read_text(encoding="utf-8")
        rel = py_file.relative_to(AGENT_ROOT).as_posix()
        assert "taskkill" not in text.lower(), f"taskkill found in {rel}"
        assert "/proc/" not in text, f"/proc/ found in {rel}"


@pytest.mark.parametrize(("files", "max_lines", "max_fn_lines"), [(PROD_FILES, 800, 60), (TEST_FILES, 1000, 80)])
def test_size_and_nesting_limits(files: list[Path], max_lines: int, max_fn_lines: int) -> None:
    violations: list[str] = []
    for py_file in files:
        text = py_file.read_text(encoding="utf-8")
        rel = py_file.relative_to(AGENT_ROOT).as_posix()
        if len(text.splitlines()) > max_lines:
            violations.append(f"{rel}: file exceeds {max_lines} lines")
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            fn_len = (node.end_lineno or node.lineno) - node.lineno + 1
            depth = max((_stmt_depth(s, 0) for s in node.body), default=0)
            if fn_len > max_fn_lines:
                violations.append(f"{rel}:{node.lineno} {node.name} len={fn_len} > {max_fn_lines}")
            if depth > 3:
                violations.append(f"{rel}:{node.lineno} {node.name} depth={depth} > 3")
    assert not violations, violations
    bad_fn = ast.parse("def f(x):\n if x:\n  for i in x:\n   if i:\n    while i:\n     pass\n").body[0]
    assert isinstance(bad_fn, ast.FunctionDef)
    assert max(_stmt_depth(s, 0) for s in bad_fn.body) == 4


def test_inline_suppressions_require_reasons() -> None:
    violations = [
        f"{p.relative_to(AGENT_ROOT).as_posix()} {hit}"
        for p in sorted([*PROD_FILES, *TEST_FILES])
        for hit in _find_missing_suppression_reasons(p.read_text(encoding="utf-8"))
    ]
    assert not violations, violations
    assert _find_missing_suppression_reasons("x = 1  # noqa\ny = 2  # type: ignore[arg-type]\n") != []


def test_frontend_msryzen_has_no_app_or_provider_imports() -> None:
    ts_files = sorted([*UI_MSRYZEN_DIR.rglob("*.ts"), *UI_MSRYZEN_DIR.rglob("*.tsx")])
    assert ts_files, "Expected TypeScript files under ui/src/msryzen"
    hits = [
        f"{p.relative_to(ROOT).as_posix()}:{idx}"
        for p in ts_files
        for idx, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _UI_FORBIDDEN_IMPORT_RE.search(line)
    ]
    assert not hits, hits


def test_lightweight_entrypoints_do_not_import_heavy_frameworks() -> None:
    """Guard cold-start CLI/worker modules against eager LangChain/DeepAgents/FastMCP imports."""
    script = (
        "import sys, msryzen.runtime.launch, msryzen.runtime.worker; "
        "heavy = [m for m in ('langchain', 'deepagents', 'langgraph', 'fastmcp') if m in sys.modules]; "
        "assert not heavy, heavy"
    )
    env = {**os.environ, "PYTHONPATH": str(AGENT_ROOT)}
    proc = subprocess.run(
        [sys.executable, "-B", "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
