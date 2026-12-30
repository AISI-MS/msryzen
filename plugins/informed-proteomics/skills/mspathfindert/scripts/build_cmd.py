"""Build MSPathFinderT argv using staged relative paths inside run_dir."""
from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath
from typing import Any

_DEFAULT_SCALARS: tuple[tuple[str, str, Any], ...] = (
    ("tda", "-tda", 1),
    ("pm_tolerance", "-PMTolerance", 10.0),
    ("frag_tolerance", "-FragTolerance", 10.0),
    ("min_length", "-MinLength", 21),
    ("max_length", "-MaxLength", 500),
    ("min_mass", "-MinMass", 3000.0),
    ("max_mass", "-MaxMass", 50000.0),
    ("min_charge", "-MinCharge", 2),
    ("max_charge", "-MaxCharge", 50),
)

_OPTIONAL_SCALARS: tuple[tuple[str, str], ...] = (
    ("ic_mode", "-ic"),
    ("activation", "-ActivationMethod"),
    ("threads", "-ThreadCount"),
)


def _basename(raw_path: str) -> str:
    return PureWindowsPath(raw_path).name if "\\" in raw_path else Path(raw_path).name


def _resolve_staged_name(slot: str, payload: dict[str, Any]) -> str:
    if payload.get("via") == "wine":
        wine_list = (payload.get("wine_inputs") or {}).get(slot) or []
        if wine_list:
            return _basename(str(wine_list[0]))
    return _basename(payload["inputs"][slot][0])


def _to_target_path(raw_path: str, payload: dict[str, Any]) -> str:
    if payload.get("via") != "wine":
        return raw_path
    return "Z:" + raw_path.replace("/", "\\") if raw_path.startswith("/") else raw_path


def _append_bool_flags(argv: list[str], params: dict[str, Any]) -> None:
    if params.get("tag_search") is not None:
        argv.append(f"-TagSearch:{'true' if params['tag_search'] else 'false'}")
    if params.get("include_decoys") is not None:
        argv.append(f"-IncludeDecoys:{'true' if params['include_decoys'] else 'false'}")
    overwrite = "true" if params.get("overwrite", True) else "false"
    argv.append(f"-overwrite:{overwrite}")


def build_argv(payload: dict[str, Any]) -> list[str]:
    """Assemble MSPathFinderT CLI argv using relative staged paths and PRISM flags."""
    argv = [str(x) for x in (payload.get("program") or [])]
    inputs = payload["inputs"]
    params = payload.get("params") or {}

    spec_name = _resolve_staged_name("spectra", payload)
    db_name = _resolve_staged_name("database", payload)
    argv.extend([f"-i={spec_name}", f"-d={db_name}", "-o=."])

    feat_list = inputs.get("feature") or []
    if feat_list:
        feat_name = _resolve_staged_name("feature", payload)
        argv.append(f"-FeatureFile={feat_name}")

    for key, flag, default in _DEFAULT_SCALARS:
        argv.extend([flag, str(params.get(key, default))])
    for key, flag in _OPTIONAL_SCALARS:
        val = params.get(key)
        if val is not None:
            argv.extend([flag, str(val)])

    _append_bool_flags(argv, params)
    mod_file = params.get("mod_file")
    if mod_file:
        argv.append(f"-ModificationFile={_to_target_path(str(mod_file), payload)}")

    argv.extend(str(arg) for arg in (payload.get("extra_args") or []))
    return argv


def main() -> None:
    """Read command request JSON from argv[1] and write argv JSON to argv[2]."""
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    Path(sys.argv[2]).write_text(json.dumps({"argv": build_argv(payload)}), encoding="utf-8")


if __name__ == "__main__":
    main()
