"""Build ProMex argv using staged relative paths inside run_dir."""
from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath
from typing import Any

_SCALAR_FLAGS: tuple[tuple[str, str], ...] = (
    ("min_charge", "-MinCharge"),
    ("max_charge", "-MaxCharge"),
    ("min_mass", "-MinMass"),
    ("max_mass", "-MaxMass"),
    ("threads", "-MaxThreads"),
    ("bin_res_ppm", "-BinResPPM"),
    ("score_threshold", "-ScoreThreshold"),
)


def _basename(raw_path: str) -> str:
    return PureWindowsPath(raw_path).name if "\\" in raw_path else Path(raw_path).name


def _resolve_staged_name(slot: str, payload: dict[str, Any]) -> str:
    if payload.get("via") == "wine":
        wine_list = (payload.get("wine_inputs") or {}).get(slot) or []
        if wine_list:
            return _basename(str(wine_list[0]))
    return _basename(payload["inputs"][slot][0])


def build_argv(payload: dict[str, Any]) -> list[str]:
    """Assemble ProMex CLI argv, always passing -FeatureMap explicitly to prevent Wine crashes."""
    argv = [str(x) for x in (payload.get("program") or [])]
    spec_name = _resolve_staged_name("spectra", payload)
    params = payload.get("params") or {}

    argv.extend([f"-i={spec_name}", "-o=."])
    for key, flag in _SCALAR_FLAGS:
        val = params.get(key)
        if val is not None:
            argv.extend([flag, str(val)])

    # Explicitly disable OxyPlot PNG rendering by default because it crashes under headless Wine.
    feature_map = "true" if params.get("feature_map", False) else "false"
    write_csv = "true" if params.get("write_csv", False) else "false"
    argv.extend([f"-FeatureMap:{feature_map}", f"-csv:{write_csv}"])
    argv.extend(str(arg) for arg in (payload.get("extra_args") or []))
    return argv


def main() -> None:
    """Read command request JSON from argv[1] and write argv JSON to argv[2]."""
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    Path(sys.argv[2]).write_text(json.dumps({"argv": build_argv(payload)}), encoding="utf-8")


if __name__ == "__main__":
    main()
