"""Build msconvert argv using staged relative paths inside run_dir."""
from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath
from typing import Any

_BOOL_FLAGS: tuple[tuple[str, str, bool], ...] = (
    ("verbose", "-v", True),
    ("gzip", "--gzip", False),
    ("noindex", "--noindex", False),
    ("merge", "--merge", False),
    ("single_threaded", "--singleThreaded", False),
)


def _basename(raw_path: str) -> str:
    return PureWindowsPath(raw_path).name if "\\" in raw_path else Path(raw_path).name


def _staged_basenames(payload: dict[str, Any]) -> list[str]:
    if payload.get("via") == "wine":
        wine_list = (payload.get("wine_inputs") or {}).get("spectra") or []
        if wine_list:
            return [_basename(str(p)) for p in wine_list]
    return [_basename(str(p)) for p in payload["inputs"]["spectra"]]


def build_argv(payload: dict[str, Any]) -> list[str]:
    """Assemble ProteoWizard msconvert CLI argv writing into run_dir/out."""
    argv = [str(x) for x in (payload.get("program") or [])]
    names = _staged_basenames(payload)
    params = payload.get("params") or {}

    output_format = str(params.get("output_format", "mzML"))
    precision = params.get("precision", 64)
    zlib = params.get("zlib", True)
    filters = params.get("filters", ["peakPicking true 1-"])

    argv.extend(names)
    argv.extend([f"--{output_format}", "-o", "out"])
    argv.append("--32" if precision == 32 else "--64")
    argv.append("-z" if zlib else "--zlib=off")
    for flt in filters:
        argv.extend(["--filter", str(flt)])

    explicit = params.get("outfile")
    if explicit:
        argv.extend(["--outfile", str(explicit)])

    for key, flag, default in _BOOL_FLAGS:
        if params.get(key, default):
            argv.append(flag)

    argv.extend(str(arg) for arg in (payload.get("extra_args") or []))
    return argv


def main() -> None:
    """Create out/ inside run_dir, read request JSON from argv[1], and write argv JSON to argv[2]."""
    out_json = Path(sys.argv[2])
    (out_json.parent / "out").mkdir(exist_ok=True)
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out_json.write_text(json.dumps({"argv": build_argv(payload)}), encoding="utf-8")


if __name__ == "__main__":
    main()
