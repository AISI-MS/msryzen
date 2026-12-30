"""Build FLASHDeconv argv from .command_request.json inside the staged run directory."""
from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath
from typing import Any

_BOOL_OUTPUTS: tuple[tuple[str, str, str, bool], ...] = (
    ("write_msalign1", "-out_msalign1", "_ms1.msalign", True),
    ("write_msalign2", "-out_msalign2", "_ms2.msalign", True),
    ("write_feature1", "-out_feature1", "_ms1.feature", True),
    ("write_feature2", "-out_feature2", "_ms2.feature", True),
)

_SCALAR_FLAGS: tuple[tuple[str, str], ...] = (
    ("threads", "-threads"),
    ("sd_min_mass", "-SD:min_mass"),
    ("sd_max_mass", "-SD:max_mass"),
    ("sd_min_charge", "-SD:min_charge"),
    ("sd_max_charge", "-SD:max_charge"),
    ("min_rt", "-min_rt"),
    ("max_rt", "-max_rt"),
    ("min_mz", "-min_mz"),
    ("max_mz", "-max_mz"),
    ("max_ms_level", "-max_ms_level"),
)

_LIST_FLAGS: tuple[tuple[str, str], ...] = (
    ("sd_tol", "-SD:tol"),
    ("sd_min_snr", "-SD:min_snr"),
)


def _basename(raw_path: str) -> str:
    return PureWindowsPath(raw_path).name if "\\" in raw_path else Path(raw_path).name


def _mzml_stem(filename: str) -> str:
    lowered = filename.lower()
    for ext in (".mzml", ".mzxml"):
        if lowered.endswith(ext) and len(filename) > len(ext):
            return filename[: -len(ext)]
    return Path(filename).stem


def build_argv(payload: dict[str, Any]) -> list[str]:
    """Assemble FLASHDeconv CLI argv using relative paths inside run_dir."""
    argv = [str(x) for x in (payload.get("program") or [])]
    spec_name = _basename(payload["inputs"]["spectra"][0])
    stem = _mzml_stem(spec_name)
    params = payload.get("params") or {}

    argv.extend(["-in", spec_name, "-out", f"{stem}.tsv"])
    for key, flag, suffix, default in _BOOL_OUTPUTS:
        if params.get(key, default):
            argv.extend([flag, f"{stem}{suffix}"])
    for key, flag in _SCALAR_FLAGS:
        val = params.get(key)
        if val is not None:
            argv.extend([flag, str(val)])
    for key, flag in _LIST_FLAGS:
        raw = params.get(key)
        if raw is not None:
            parts = [item.strip() for item in str(raw).split(",") if item.strip()]
            if parts:
                argv.extend([flag, *parts])
    if params.get("fd_report_fdr", False):
        argv.append("-FD:report_FDR")
    argv.extend(str(arg) for arg in (payload.get("extra_args") or []))
    return argv


def main() -> None:
    """Read command request JSON from argv[1] and write argv JSON to argv[2]."""
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    Path(sys.argv[2]).write_text(json.dumps({"argv": build_argv(payload)}), encoding="utf-8")


if __name__ == "__main__":
    main()
