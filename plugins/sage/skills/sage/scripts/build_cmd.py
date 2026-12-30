"""Write Sage v0.14 JSON config inside run_dir and return shell-free argv."""
from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath
from typing import Any


def _basename(raw_path: str) -> str:
    return PureWindowsPath(raw_path).name if "\\" in raw_path else Path(raw_path).name


def _validate_bounds(params: dict[str, Any]) -> None:
    prec_lo = float(params.get("precursor_tol_lo", -20.0))
    prec_hi = float(params.get("precursor_tol_hi", 20.0))
    frag_lo = float(params.get("fragment_tol_lo", -10.0))
    frag_hi = float(params.get("fragment_tol_hi", 10.0))
    min_len = int(params.get("min_len", 6))
    max_len = int(params.get("max_len", 50))
    if prec_lo > prec_hi:
        raise ValueError(f"precursor_tol_lo ({prec_lo}) must be <= precursor_tol_hi ({prec_hi})")
    if frag_lo > frag_hi:
        raise ValueError(f"fragment_tol_lo ({frag_lo}) must be <= fragment_tol_hi ({frag_hi})")
    if min_len > max_len:
        raise ValueError(f"min_len ({min_len}) must be <= max_len ({max_len})")


def _build_mod_dicts(params: dict[str, Any]) -> tuple[dict[str, float], dict[str, list[float]]]:
    static_mods: dict[str, float] = {}
    for param_key, residue, default in (
        ("static_mod_C", "C", 57.02146),
        ("static_mod_K", "K", 0.0),
        ("static_mod_nterm", "^", 0.0),
    ):
        mass = float(params.get(param_key, default))
        if mass != 0.0:
            static_mods[residue] = mass

    variable_mods: dict[str, list[float]] = {}
    var_m = float(params.get("variable_mod_M", 0.0))
    if var_m != 0.0:
        variable_mods["M"] = [var_m]
    return static_mods, variable_mods


def build_sage_config(payload: dict[str, Any]) -> dict[str, Any]:
    """Build a Sage 0.14.x compatible configuration dict using staged relative filenames."""
    inputs = payload.get("inputs") or {}
    params = payload.get("params") or {}
    _validate_bounds(params)

    raw_restrict = params.get("enzyme_restrict", "P")
    restrict: str | None = str(raw_restrict) if raw_restrict else None
    # Sage parses enzyme.restrict as Option<char>, so empty must serialize as null rather than "".
    if restrict is not None and len(restrict) != 1:
        raise ValueError(f"enzyme_restrict must be a single character or empty, got {restrict!r}")

    static_mods, variable_mods = _build_mod_dicts(params)
    database_cfg: dict[str, Any] = {
        "fasta": _basename(str(inputs["database"][0])),
        "enzyme": {
            "missed_cleavages": int(params.get("missed_cleavages", 2)),
            "min_len": int(params.get("min_len", 6)),
            "max_len": int(params.get("max_len", 50)),
            "cleave_at": str(params.get("enzyme_cleave_at", "KR")),
            "restrict": restrict,
        },
        "generate_decoys": bool(params.get("generate_decoys", True)),
        "decoy_tag": str(params.get("decoy_tag", "rev_")),
    }
    if static_mods:
        database_cfg["static_mods"] = static_mods
    if variable_mods:
        database_cfg["variable_mods"] = variable_mods

    return {
        "database": database_cfg,
        "precursor_tol": {"ppm": [float(params.get("precursor_tol_lo", -20.0)), float(params.get("precursor_tol_hi", 20.0))]},
        "fragment_tol": {"ppm": [float(params.get("fragment_tol_lo", -10.0)), float(params.get("fragment_tol_hi", 10.0))]},
        "predict_rt": bool(params.get("predict_rt", False)),
        "mzml_paths": [_basename(str(p)) for p in inputs["spectra"]],
        "output_directory": ".",
    }


def build_command(payload: dict[str, Any]) -> dict[str, Any]:
    """Assemble Sage argv, optional RAYON_NUM_THREADS env, and serialized sage_config.json."""
    params = payload.get("params") or {}
    argv = [str(x) for x in (payload.get("program") or [])]
    if params.get("write_pin", False):
        argv.append("--write-pin")
    argv.append("sage_config.json")
    argv.extend(str(arg) for arg in (payload.get("extra_args") or []))

    env: dict[str, str] = {}
    threads = params.get("threads")
    if threads is not None:
        env["RAYON_NUM_THREADS"] = str(threads)

    return {"argv": argv, "env": env}


def main() -> None:
    """Read request JSON from argv[1], write sage_config.json in run_dir, and write argv JSON to argv[2]."""
    out_json = Path(sys.argv[2])
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    cfg = build_sage_config(payload)
    (out_json.parent / "sage_config.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    out_json.write_text(json.dumps(build_command(payload)), encoding="utf-8")


if __name__ == "__main__":
    main()
