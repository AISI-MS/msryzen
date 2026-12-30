"""Assemble a self-contained, compact Windows 11 MSRyzen desktop directory and portable .zip."""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import marshal
import shutil
import struct
import zipfile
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

_RUNTIME_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", "*.pyi")

_EMPTY_WIN_TOOL_LOCATIONS = (
    "# Optional machine-specific tool install directories (Windows).\n"
    "# Prefer configuring tool paths in Settings -> Tools, which saves to your user data directory.\n"
    "{}\n"
)

_TOP_LEVEL_DOCS = (
    ("README.md", "README.md"),
    ("docs/INSTALL_GUIDE.md", "INSTALL_GUIDE.md"),
    ("desktop/LICENSE_NOTICE.md", "LICENSE_NOTICE.md"),
)

_PRUNE_STDLIB_DIRS = (
    "ensurepip",
    "pydoc_data",
    "lib2to3",
    "idlelib",
    "tkinter",
    "turtledemo",
    "test",
)
_PRUNE_BUILD_TOOL_PREFIXES = ("pip", "setuptools", "wheel", "pkg_resources", "_distutils_hack")
_PRUNE_SITE_DEAD_DIRS = ("pythonwin", "win32comext", "isapi", "adodbapi")
_PRUNE_SITE_DEAD_SUBDIRS = ("win32/Demos", "win32com/demos", "win32com/HTML", "win32com/test")
_PRUNE_DIST_INFO_FILES = frozenset({"RECORD", "INSTALLER", "WHEEL", "REQUESTED", "direct_url.json"})
_PRUNE_NUMPY_EXTS = frozenset({".h", ".c", ".cpp", ".pxd", ".build", ".a", ".lib"})
_PURE_PYTHON_EXTS = frozenset({".py", ".typed", ".md"})
_KEEP_STDLIB_ON_DISK = frozenset({"site-packages", "venv", "encodings"})
_PRECOMPRESSED_EXTS = frozenset({".zip", ".gz", ".png", ".jpg", ".jpeg", ".webp", ".woff2", ".pak"})


def _copy_tree_clean(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=_IGNORE_PATTERNS)


def _copy_runtime_tree(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=_RUNTIME_IGNORE)


def _prune_dist_info_receipts(site_packages: Path) -> None:
    for dist_info in site_packages.glob("*.dist-info"):
        if not dist_info.is_dir():
            continue
        for fname in _PRUNE_DIST_INFO_FILES:
            target = dist_info / fname
            if target.is_file():
                target.unlink()


def _prune_site_packages_bloat(site_packages: Path) -> None:
    for child in list(site_packages.iterdir()):
        lower = child.name.lower()
        if lower == "distutils-precedence.pth":
            child.unlink(missing_ok=True)
            continue
        if any(
            lower == pref or lower.startswith((f"{pref}-", f"{pref}_"))
            for pref in _PRUNE_BUILD_TOOL_PREFIXES
        ):
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink(missing_ok=True)

    for dead_dir in _PRUNE_SITE_DEAD_DIRS:
        target = site_packages / dead_dir
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
    for dead_sub in _PRUNE_SITE_DEAD_SUBDIRS:
        target = site_packages / dead_sub
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)

    for test_dir in sorted(site_packages.rglob("*"), reverse=True):
        if test_dir.is_dir() and test_dir.name in ("tests", "testing"):
            shutil.rmtree(test_dir, ignore_errors=True)

    numpy_dir = site_packages / "numpy"
    if numpy_dir.is_dir():
        for f in list(numpy_dir.rglob("*")):
            if f.is_file() and f.suffix.lower() in _PRUNE_NUMPY_EXTS:
                f.unlink(missing_ok=True)

    _prune_dist_info_receipts(site_packages)


def _is_pure_python_package(pkg_dir: Path, *, allow_namespace: bool = False) -> bool:
    if not pkg_dir.is_dir() or pkg_dir.name.endswith((".dist-info", ".egg-info")):
        return False
    if not allow_namespace and not (pkg_dir / "__init__.py").is_file():
        return False
    has_py = False
    for f in pkg_dir.rglob("*"):
        if not f.is_file():
            continue
        ext = f.suffix.lower()
        if ext == ".py":
            has_py = True
        elif ext not in _PURE_PYTHON_EXTS and ext != "":
            return False
    return has_py


def _compile_unchecked_hash_pyc(src_bytes: bytes, arcname: str) -> bytes | None:
    """Compile Python source bytes in-memory into a PEP 552 unchecked-hash .pyc blob."""
    try:
        code = compile(src_bytes, arcname, "exec", dont_inherit=True)
    except (SyntaxError, ValueError):
        return None
    # PEP 552 header: 4-byte magic + 4-byte bitfield (1 = hash-based unchecked) + 8-byte source hash.
    return (
        importlib.util.MAGIC_NUMBER
        + struct.pack("<I", 1)
        + importlib.util.source_hash(src_bytes)
        + marshal.dumps(code)
    )


def _write_zip_with_dir_entries(
    zf: zipfile.ZipFile,
    files: list[tuple[Path, str]],
    *,
    precompile: bool = True,
) -> None:
    """Write .py plus in-memory PEP 552 .pyc and explicit directory entries for fast zipimport."""
    seen_dirs: set[str] = set()
    for src, arcname in files:
        parts = arcname.split("/")[:-1]
        for depth in range(1, len(parts) + 1):
            dir_arc = "/".join(parts[:depth]) + "/"
            if dir_arc not in seen_dirs:
                seen_dirs.add(dir_arc)
                zf.writestr(dir_arc, b"")
        if precompile and arcname.endswith(".py"):
            src_bytes = src.read_bytes()
            zf.writestr(arcname, src_bytes)
            pyc_bytes = _compile_unchecked_hash_pyc(src_bytes, arcname)
            if pyc_bytes is not None:
                zf.writestr(f"{arcname}c", pyc_bytes)
        else:
            zf.write(src, arcname)


def _bundle_pure_python_site_packages(site_packages: Path) -> int:
    """Pack pure-Python packages (including PEP 420 namespaces) into _site_bundle.zip."""
    candidates = [
        d
        for d in sorted(site_packages.iterdir())
        if _is_pure_python_package(d, allow_namespace=True)
    ]
    if not candidates:
        return 0
    bundle_zip = site_packages / "_site_bundle.zip"
    entries = [
        (py_file, py_file.relative_to(site_packages).as_posix())
        for pkg_dir in candidates
        for py_file in sorted(pkg_dir.rglob("*.py"))
    ]
    with zipfile.ZipFile(
        bundle_zip,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
        strict_timestamps=False,
    ) as zf:
        _write_zip_with_dir_entries(zf, entries)
    for pkg_dir in candidates:
        shutil.rmtree(pkg_dir)
    (site_packages / "_msryzen_bundle.pth").write_text("_site_bundle.zip\n", encoding="utf-8")
    return len(entries)


def _bundle_pure_python_stdlib(py_root: Path) -> int:
    """Pack pure-Python stdlib modules into python312.zip (native sys.path entry on Windows)."""
    lib_dir = py_root / "Lib"
    if not lib_dir.is_dir():
        return 0
    stdlib_zip = py_root / "python312.zip"
    entries: list[tuple[Path, str]] = []
    to_remove: list[Path] = []
    for child in sorted(lib_dir.iterdir()):
        if child.name in _KEEP_STDLIB_ON_DISK or child.name == "site.py":
            continue
        if child.is_file() and child.suffix == ".py":
            entries.append((child, child.name))
            to_remove.append(child)
        elif _is_pure_python_package(child):
            for py_file in sorted(child.rglob("*.py")):
                entries.append((py_file, py_file.relative_to(lib_dir).as_posix()))
            to_remove.append(child)
    if not entries:
        return 0
    with zipfile.ZipFile(
        stdlib_zip,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
        strict_timestamps=False,
    ) as zf:
        _write_zip_with_dir_entries(zf, entries)
    for item in to_remove:
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink(missing_ok=True)
    return len(entries)


def optimize_python_runtime(py_root: Path) -> dict[str, int]:
    """Prune non-runtime bloat and pack pure-Python libraries into PEP 273 zip bundles."""
    lib_dir = py_root / "Lib"
    for name in _PRUNE_STDLIB_DIRS:
        target = lib_dir / name
        if target.is_dir():
            shutil.rmtree(target)
    libs_dir = py_root / "libs"
    if libs_dir.is_dir():
        shutil.rmtree(libs_dir)

    site_packages = lib_dir / "site-packages"
    bundled_site = 0
    if site_packages.is_dir():
        _prune_site_packages_bloat(site_packages)
        bundled_site = _bundle_pure_python_site_packages(site_packages)
    bundled_stdlib = _bundle_pure_python_stdlib(py_root)
    return {"bundled_site_py": bundled_site, "bundled_stdlib_py": bundled_stdlib}


def _pack_payload_archive(payload_root: Path) -> Path:
    """Pack app/ and runtime/ into a single payload.zip + payload.sha256 for fast Windows extraction."""
    archive_path = payload_root / "payload.zip"
    if archive_path.exists():
        archive_path.unlink()
    subdirs = [payload_root / name for name in ("app", "runtime") if (payload_root / name).is_dir()]
    with zipfile.ZipFile(
        archive_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
        strict_timestamps=False,
    ) as zf:
        for subdir in subdirs:
            for file_path in sorted(subdir.rglob("*")):
                if file_path.is_dir():
                    continue
                arcname = file_path.relative_to(payload_root).as_posix()
                compress_type = (
                    zipfile.ZIP_STORED
                    if file_path.suffix.lower() in _PRECOMPRESSED_EXTS
                    else zipfile.ZIP_DEFLATED
                )
                zf.write(file_path, arcname, compress_type=compress_type)

    digest = hashlib.sha256()
    with archive_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    (payload_root / "payload.sha256").write_text(f"{digest.hexdigest()}\n", encoding="utf-8")

    for subdir in subdirs:
        shutil.rmtree(subdir)
    return archive_path


def _zip_directory(src_dir: Path, zip_path: Path) -> None:
    if zip_path.exists():
        zip_path.unlink()
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    # strict_timestamps=False clamps pre-1980 mtimes shipped by PortableGit / python-build-standalone.
    with zipfile.ZipFile(
        zip_path,
        "w",
        compression=zipfile.ZIP_DEFLATED,
        compresslevel=6,
        strict_timestamps=False,
    ) as zf:
        for file_path in sorted(src_dir.rglob("*")):
            if file_path.is_dir():
                continue
            arcname = f"{src_dir.name}/{file_path.relative_to(src_dir).as_posix()}"
            compress_type = (
                zipfile.ZIP_STORED if file_path.suffix.lower() in _PRECOMPRESSED_EXTS else zipfile.ZIP_DEFLATED
            )
            zf.write(file_path, arcname, compress_type=compress_type)


def assemble(
    *,
    repo_root: Path,
    electron_unpacked: Path,
    runtime_dir: Path,
    ui_out: Path,
    output_dir: Path,
    zip_output: Path | None,
    pack_payload: bool = False,
) -> Path:
    """Copy Electron shell, app payload, and compact relocatable runtime into output_dir (and optional zip)."""
    if not (electron_unpacked / "MSRyzen.exe").is_file():
        raise FileNotFoundError(f"MSRyzen.exe missing in {electron_unpacked}")
    if not (ui_out / "index.html").is_file():
        raise FileNotFoundError(f"Exported UI index.html missing in {ui_out}")
    if not (runtime_dir / "python" / "python.exe").is_file():
        raise FileNotFoundError(f"Relocatable python.exe missing in {runtime_dir / 'python'}")
    if not (runtime_dir / "git" / "usr" / "bin" / "bash.exe").is_file():
        raise FileNotFoundError(f"Portable Git bash.exe missing in {runtime_dir / 'git'}")

    if output_dir.exists():
        shutil.rmtree(output_dir)
    shutil.copytree(electron_unpacked, output_dir)

    payload_root = output_dir / "resources" / "payload"
    # Wipe any stale staged files carried over from desktop/payload before assembling.
    if payload_root.exists():
        shutil.rmtree(payload_root)
    app_dst = payload_root / "app"
    for name in ("agent", "plugins", "skills", "config"):
        _copy_tree_clean(repo_root / name, app_dst / name)
    # Never ship Linux developer paths (/opt/...) inside the Windows standalone package.
    win_locations = app_dst / "config" / "tool_locations.yml"
    win_locations.parent.mkdir(parents=True, exist_ok=True)
    win_locations.write_text(_EMPTY_WIN_TOOL_LOCATIONS, encoding="utf-8")
    _copy_tree_clean(ui_out, app_dst / "ui-out")

    for src_rel, dst_name in _TOP_LEVEL_DOCS:
        doc_src = repo_root / src_rel
        if doc_src.is_file():
            shutil.copy2(doc_src, output_dir / dst_name)

    py_dst = payload_root / "runtime" / "python"
    _copy_runtime_tree(runtime_dir / "python", py_dst)
    stats = optimize_python_runtime(py_dst)
    print(f"PYTHON_OPTIMIZED={stats}")
    _copy_runtime_tree(runtime_dir / "git", payload_root / "runtime" / "git")

    check_ps1 = repo_root / "desktop" / "scripts" / "check-upgrade-lock.ps1"
    if check_ps1.is_file():
        shutil.copy2(check_ps1, payload_root / "check-upgrade-lock.ps1")

    if pack_payload:
        packed = _pack_payload_archive(payload_root)
        print(f"PAYLOAD_ARCHIVE={packed} ({packed.stat().st_size} bytes)")

    if zip_output is not None:
        _zip_directory(output_dir, zip_output)
    return output_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Assemble Windows 11 MSRyzen Electron standalone package.")
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--electron-unpacked", type=Path, required=True)
    parser.add_argument("--runtime-dir", type=Path, required=True)
    parser.add_argument("--ui-out", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--zip-output", type=Path, default=None)
    parser.add_argument(
        "--pack-payload",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Pack resources/payload/{app,runtime} into payload.zip for fast Windows Explorer unzip (defaults to true when --zip-output is set).",
    )
    args = parser.parse_args()
    should_pack = args.pack_payload if args.pack_payload is not None else args.zip_output is not None

    out = assemble(
        repo_root=args.repo_root.resolve(),
        electron_unpacked=args.electron_unpacked.resolve(),
        runtime_dir=args.runtime_dir.resolve(),
        ui_out=args.ui_out.resolve(),
        output_dir=args.output_dir.resolve(),
        zip_output=args.zip_output.resolve() if args.zip_output else None,
        pack_payload=should_pack,
    )
    print(f"ASSEMBLED_DIR={out}")
    if args.zip_output:
        resolved_zip = args.zip_output.resolve()
        print(f"ASSEMBLED_ZIP={resolved_zip} ({resolved_zip.stat().st_size} bytes)")


if __name__ == "__main__":
    raise SystemExit(main())
