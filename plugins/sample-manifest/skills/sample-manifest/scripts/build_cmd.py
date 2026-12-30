"""Generate manifest.tsv and/or FragPipe 4-column manifest.fp-manifest inside run_dir."""
from __future__ import annotations

import json
import sys
from pathlib import Path, PureWindowsPath
from typing import Any


def _sample_key(raw_path: str) -> str:
    return PureWindowsPath(raw_path).stem if "\\" in raw_path else Path(raw_path).stem


def _parse_csv_series(raw: str, count: int, label: str) -> list[str]:
    if any(ch in raw for ch in ("\t", "\r", "\n", "\x00")):
        raise ValueError(f"{label} cannot contain tabs or newlines")
    parts = [item.strip() for item in raw.split(",") if item.strip()]
    if not parts:
        raise ValueError(f"{label} cannot be empty")
    if len(parts) == 1:
        return parts * count
    if len(parts) != count:
        raise ValueError(f"{label} count ({len(parts)}) must be 1 or match spectra count ({count})")
    return parts


def _resolve_replicates(raw: Any, experiments: list[str]) -> list[str]:
    if raw is not None and str(raw).strip():
        return _parse_csv_series(str(raw), len(experiments), "replicates")
    counts: dict[str, int] = {}
    reps: list[str] = []
    for exp in experiments:
        counts[exp] = counts.get(exp, 0) + 1
        reps.append(str(counts[exp]))
    return reps


def build_manifest_files(payload: dict[str, Any]) -> dict[str, str]:
    """Build manifest.tsv and/or manifest.fp-manifest file contents."""
    spectra = [str(p) for p in (payload.get("inputs") or {}).get("spectra") or []]
    if not spectra:
        raise ValueError("sample-manifest requires at least one spectrum input")
    params = payload.get("params") or {}
    experiments = _parse_csv_series(str(params.get("experiments") or "exp1"), len(spectra), "experiments")
    replicates = _resolve_replicates(params.get("replicates"), experiments)
    data_type = str(params.get("data_type") or "DDA")
    output_format = str(params.get("output_format") or "both")

    tsv_lines = ["sample_key\tpath\texperiment\tbio_rep\tdata_type"]
    fp_lines: list[str] = []
    for spec_path, exp, rep in zip(spectra, experiments, replicates, strict=True):
        key = _sample_key(spec_path)
        tsv_lines.append(f"{key}\t{spec_path}\t{exp}\t{rep}\t{data_type}")
        fp_lines.append(f"{spec_path}\t{exp}\t{rep}\t{data_type}")

    files: dict[str, str] = {}
    if output_format in ("tsv", "both"):
        files["manifest.tsv"] = "\n".join(tsv_lines) + "\n"
    if output_format in ("fp_manifest", "both"):
        files["manifest.fp-manifest"] = "\n".join(fp_lines) + "\n"
    return files


def build_command(payload: dict[str, Any]) -> dict[str, Any]:
    """Return manifest file contents and a cross-platform no-op Python argv."""
    files = build_manifest_files(payload)
    program = [str(x) for x in (payload.get("program") or [])]
    # Keep test_protocol's mocked ["PROGRAM"] token while executing via sys.executable at runtime.
    prefix = program if program else [sys.executable]
    return {"argv": [*prefix, "-c", "print('manifest generated')"], "files": files}


def main() -> None:
    """Read request JSON from argv[1] and write command + manifest files JSON to argv[2]."""
    payload = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    Path(sys.argv[2]).write_text(json.dumps(build_command(payload)), encoding="utf-8")


if __name__ == "__main__":
    main()
