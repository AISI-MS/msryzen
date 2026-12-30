"""Assemble a self-contained, zero-Node Linux release directory and .tar.gz archive."""
from __future__ import annotations

import argparse
import hashlib
import shutil
import stat
import tarfile
from pathlib import Path

_IGNORE_PATTERNS = shutil.ignore_patterns(
    "__pycache__",
    "*.pyc",
    "*.pyo",
    ".pytest_cache",
    ".langgraph_api",
    ".state",
    "*.egg-info",
    "tests",
    ".git",
    "node_modules",
)

_EMPTY_LINUX_TOOL_LOCATIONS = (
    "# Optional machine-specific tool install directories (Linux).\n"
    "# Prefer configuring tool paths in Settings -> Tools, which saves to your user data directory.\n"
    "{}\n"
)

_TOP_LEVEL_DOCS = (
    ("README.md", "README.md"),
    ("docs/INSTALL_GUIDE.md", "INSTALL_GUIDE.md"),
    ("desktop/LICENSE_NOTICE.md", "LICENSE_NOTICE.md"),
)

_INSTALL_LINUX_SH = """#!/usr/bin/env bash
# Creates a local Python 3.12+ virtual environment (.venv) and installs MSRyzen backend dependencies.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_BIN="${MSRYZEN_PYTHON:-}"
if [ -z "${PYTHON_BIN}" ]; then
  if command -v python3.12 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3.12)"
  elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
  else
    echo "Error: Python 3.12+ is required but was not found on PATH." >&2
    exit 1
  fi
fi

"${PYTHON_BIN}" -c 'import sys; assert sys.version_info >= (3, 12), f"Python 3.12+ required, got {sys.version}"'

if [ ! -x "${ROOT}/.venv/bin/python" ]; then
  "${PYTHON_BIN}" -m venv "${ROOT}/.venv"
fi

if command -v uv >/dev/null 2>&1; then
  uv pip install --python "${ROOT}/.venv/bin/python" "${ROOT}/agent"
else
  "${ROOT}/.venv/bin/python" -m pip install --upgrade pip
  "${ROOT}/.venv/bin/pip" install "${ROOT}/agent"
fi

echo ""
echo "MSRyzen Linux environment is ready."
echo "Start with: ./start-prod.sh"
echo "(Override bind address/port via MSRYZEN_HOST=0.0.0.0 MSRYZEN_PORT=18980)"
"""


def _copy_tree_clean(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=_IGNORE_PATTERNS)


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8", newline="\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _tar_directory(src_dir: Path, tar_path: Path) -> str:
    if tar_path.exists():
        tar_path.unlink()
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(tar_path, "w:gz", compresslevel=6) as tf:
        for file_path in sorted(src_dir.rglob("*")):
            if file_path.is_dir():
                continue
            arcname = f"{src_dir.name}/{file_path.relative_to(src_dir).as_posix()}"
            tf.add(file_path, arcname=arcname, recursive=False)
    digest = hashlib.sha256()
    with tar_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def assemble(
    *,
    repo_root: Path,
    ui_out: Path,
    output_dir: Path,
    tar_output: Path | None,
) -> Path:
    """Assemble a clean Linux release bundle with prebuilt static UI (zero Node.js required)."""
    if not (ui_out / "index.html").is_file():
        raise FileNotFoundError(f"Exported UI index.html missing in {ui_out}")
    start_prod = repo_root / "start-prod.sh"
    if not start_prod.is_file():
        raise FileNotFoundError(f"start-prod.sh missing in {repo_root}")

    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    for name in ("agent", "plugins", "skills", "config"):
        _copy_tree_clean(repo_root / name, output_dir / name)

    # Never ship host developer paths (/opt/...) inside the Linux release archive.
    linux_locations = output_dir / "config" / "tool_locations.yml"
    linux_locations.parent.mkdir(parents=True, exist_ok=True)
    linux_locations.write_text(_EMPTY_LINUX_TOOL_LOCATIONS, encoding="utf-8")

    _copy_tree_clean(ui_out, output_dir / "ui" / "out")

    start_dst = output_dir / "start-prod.sh"
    shutil.copy2(start_prod, start_dst)
    start_dst.chmod(start_dst.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    _write_executable(output_dir / "install-linux.sh", _INSTALL_LINUX_SH)

    for src_rel, dst_name in _TOP_LEVEL_DOCS:
        doc_src = repo_root / src_rel
        if doc_src.is_file():
            shutil.copy2(doc_src, output_dir / dst_name)

    if tar_output is not None:
        sha256 = _tar_directory(output_dir, tar_output)
        print(f"ASSEMBLED_TAR={tar_output} ({tar_output.stat().st_size} bytes)")
        print(f"TAR_SHA256={sha256}")
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble Linux MSRyzen standalone release bundle.")
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--ui-out", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--tar-output", type=Path, default=None)
    args = parser.parse_args()

    out = assemble(
        repo_root=args.repo_root.resolve(),
        ui_out=args.ui_out.resolve(),
        output_dir=args.output_dir.resolve(),
        tar_output=args.tar_output.resolve() if args.tar_output else None,
    )
    print(f"ASSEMBLED_DIR={out}")


if __name__ == "__main__":
    raise SystemExit(main())
