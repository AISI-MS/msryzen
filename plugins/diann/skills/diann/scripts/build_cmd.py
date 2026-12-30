"""Build DIA-NN CLI argv using staged relative filenames inside run_dir."""
from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath
from typing import Any

_BOOL_FLAGS: tuple[tuple[str, str, bool], ...] = (
    ("fasta_search", "--fasta-search", False),
    ("predictor", "--predictor", False),
    ("gen_spec_lib", "--gen-spec-lib", False),
    ("reanalyse", "--reanalyse", False),
    ("matrices", "--matrices", True),
    ("smart_profiling", "--smart-profiling", False),
    ("met_excision", "--met-excision", False),
    ("unimod4", "--unimod4", False),
    ("unimod35", "--unimod35", False),
)

_SCALAR_FLAGS: tuple[tuple[str, str], ...] = (
    ("matrix_qvalue", "--matrix-qvalue"),
    ("min_fr_mz", "--min-fr-mz"),
    ("max_fr_mz", "--max-fr-mz"),
    ("min_pr_mz", "--min-pr-mz"),
    ("max_pr_mz", "--max-pr-mz"),
    ("min_pr_charge", "--min-pr-charge"),
    ("max_pr_charge", "--max-pr-charge"),
    ("min_pep_len", "--min-pep-len"),
    ("max_pep_len", "--max-pep-len"),
    ("missed_cleavages", "--missed-cleavages"),
    ("cut", "--cut"),
    ("var_mods", "--var-mods"),
    ("mass_acc", "--mass-acc"),
    ("mass_acc_ms1", "--mass-acc-ms1"),
    ("out_lib", "--out-lib"),
)

_REPEAT_FLAGS: tuple[tuple[str, str], ...] = (
    ("mod", "--var-mod"),
    ("fixed_mod", "--fixed-mod"),
)


def _basename(raw_path: str) -> str:
    return PureWindowsPath(raw_path).name if "\\" in raw_path else Path(raw_path).name


def _staged_names(payload: dict[str, Any], slot: str) -> list[str]:
    paths = (payload.get("inputs") or {}).get(slot) or []
    return [_basename(str(p)) for p in paths]


def _validate_mode(inputs: dict[str, Any], params: dict[str, Any]) -> None:
    has_lib = bool(inputs.get("library"))
    has_fasta = bool(inputs.get("fasta"))
    fasta_search = bool(params.get("fasta_search", False))
    if fasta_search and not has_fasta:
        raise ValueError("diann fasta_search=true requires a 'fasta' input")
    if not has_lib and not fasta_search:
        raise ValueError("diann requires a 'library' input or fasta_search=true with a 'fasta' input")


def _append_input_flags(argv: list[str], payload: dict[str, Any]) -> None:
    for slot, flag in (("spectra", "--f"), ("fasta", "--fasta"), ("library", "--lib")):
        for name in _staged_names(payload, slot):
            argv.extend([flag, name])


def _append_param_flags(argv: list[str], params: dict[str, Any]) -> None:
    for key, flag, default in _BOOL_FLAGS:
        if params.get(key, default):
            argv.append(flag)
    for key, flag in _SCALAR_FLAGS:
        val = params.get(key)
        if val is not None and str(val) != "":
            argv.extend([flag, str(val)])
    for key, flag in _REPEAT_FLAGS:
        for item in params.get(key) or []:
            if str(item).strip():
                argv.extend([flag, str(item)])


def build_argv(payload: dict[str, Any]) -> list[str]:
    """Assemble DIA-NN CLI argv from .command_request.json payload."""
    inputs = payload.get("inputs") or {}
    params = payload.get("params") or {}
    _validate_mode(inputs, params)

    argv = [str(x) for x in (payload.get("program") or [])]
    _append_input_flags(argv, payload)

    out_name = str(params.get("out_name") or "report.tsv")
    # Isolate DIA-NN outputs and .quant files inside run_dir so staged inputs are never recaptured.
    argv.extend(["--out", f"out/{out_name}", "--temp", "diann_temp"])

    threads = params.get("threads")
    if threads is not None:
        argv.extend(["--threads", str(threads)])
    argv.extend(["--qvalue", str(params.get("qvalue", 0.01))])

    _append_param_flags(argv, params)
    argv.extend(str(arg) for arg in (payload.get("extra_args") or []))
    return argv


def main() -> None:
    """Create out/ and diann_temp/ inside run_dir, read request JSON from argv[1], and write argv JSON to argv[2]."""
    out_json = Path(sys.argv[2])
    (out_json.parent / "out").mkdir(exist_ok=True)
    (out_json.parent / "diann_temp").mkdir(exist_ok=True)
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out_json.write_text(json.dumps({"argv": build_argv(payload)}), encoding="utf-8")


if __name__ == "__main__":
    main()
