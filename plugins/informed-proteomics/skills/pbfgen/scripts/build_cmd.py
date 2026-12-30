"""Build PbfGen argv using staged relative paths inside run_dir."""
from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath
from typing import Any


def _basename(raw_path: str) -> str:
    return PureWindowsPath(raw_path).name if "\\" in raw_path else Path(raw_path).name


def _resolve_staged_name(slot: str, payload: dict[str, Any]) -> str:
    if payload.get("via") == "wine":
        wine_list = (payload.get("wine_inputs") or {}).get(slot) or []
        if wine_list:
            return _basename(str(wine_list[0]))
    return _basename(payload["inputs"][slot][0])


def build_argv(payload: dict[str, Any]) -> list[str]:
    """Assemble PbfGen CLI argv using equals-form paths inside run_dir."""
    argv = [str(x) for x in (payload.get("program") or [])]
    spec_name = _resolve_staged_name("spectra", payload)
    params = payload.get("params") or {}

    # Use relative basename with key=value so PRISM never parses a leading '/' as a flag.
    argv.extend([f"-i={spec_name}", "-o=."])
    if params.get("start_scan") is not None:
        argv.extend(["-start", str(params["start_scan"])])
    if params.get("end_scan") is not None:
        argv.extend(["-end", str(params["end_scan"])])
    argv.extend(str(arg) for arg in (payload.get("extra_args") or []))
    return argv


def main() -> None:
    """Read command request JSON from argv[1] and write argv JSON to argv[2]."""
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    Path(sys.argv[2]).write_text(json.dumps({"argv": build_argv(payload)}), encoding="utf-8")


if __name__ == "__main__":
    main()
