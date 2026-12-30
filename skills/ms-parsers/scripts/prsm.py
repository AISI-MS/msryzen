#!/usr/bin/env python3
"""TopPIC PrSM TSV quality analyzer with preamble parsing (pure Python stdlib)."""

from __future__ import annotations

import argparse
import csv
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import mean, quantiles, stdev
from typing import Any, TextIO

_PARAM_MAP: dict[str, str] = {
    "Search type": "search_type",
    "Error tolerance for matching masses": "error_tol_ppm",
    "Maximum number of unexpected modifications": "num_shift",
    "Spectrum-level cutoff type": "spectrum_cutoff_type",
    "Spectrum-level cutoff value": "spectrum_cutoff_value",
    "Proteoform-level cutoff type": "proteoform_cutoff_type",
    "Proteoform-level cutoff value": "proteoform_cutoff_value",
    "Common modification file name": "mod_file_name",
}
_REQUIRED_COLUMNS: frozenset[str] = frozenset({"Protein accession", "E-value"})


def _safe_float(value: Any, default: float = 1.0) -> float:
    try:
        return float(str(value or "").strip())
    except ValueError:
        return default


def _percentiles(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"min": None, "p5": None, "median": None, "p95": None, "max": None}
    ordered = sorted(values)
    n = len(ordered)
    if n == 1:
        val = round(ordered[0], 6)
        return {"min": val, "p5": val, "median": val, "p95": val, "max": val}
    if n < 4:
        lo, hi = ordered[0], ordered[-1]
        mid = ordered[1] if n == 3 else (lo + hi) / 2.0
        return {
            "min": round(lo, 6),
            "p5": round(lo + (hi - lo) * 0.05, 6),
            "median": round(mid, 6),
            "p95": round(lo + (hi - lo) * 0.95, 6),
            "max": round(hi, 6),
        }
    qs = quantiles(ordered, n=20, method="inclusive")
    return {
        "min": round(ordered[0], 6),
        "p5": round(qs[0], 6),
        "median": round(qs[9], 6),
        "p95": round(qs[18], 6),
        "max": round(ordered[-1], 6),
    }


def _parse_preamble_value(mapped: str, raw: str) -> Any:
    if mapped == "error_tol_ppm":
        cleaned = raw.replace("ppm", "").strip()
        try:
            return float(cleaned)
        except ValueError:
            return cleaned
    if mapped == "num_shift":
        try:
            return int(raw)
        except ValueError:
            return raw
    if mapped in {"spectrum_cutoff_value", "proteoform_cutoff_value"}:
        try:
            return float(raw)
        except ValueError:
            return raw
    return raw


def _parse_toppic_header(fh: TextIO) -> tuple[dict[str, Any], list[str]]:
    """Read TopPIC parameter preamble and advance fh past the tab-delimited column header."""
    params: dict[str, Any] = {}
    for raw_line in fh:
        line = raw_line.rstrip("\r\n")
        if line.startswith("Data file name\t"):
            columns = line.split("\t")
            missing = _REQUIRED_COLUMNS - set(columns)
            if missing:
                raise ValueError(f"Missing required PrSM columns: {sorted(missing)}")
            return params, columns
        if ":" in line and not line.startswith("*"):
            key_raw, _, val_raw = line.partition(":")
            mapped = _PARAM_MAP.get(key_raw.strip())
            if mapped:
                params[mapped] = _parse_preamble_value(mapped, val_raw.strip())
    raise ValueError("Missing TopPIC PrSM TSV header ('Data file name\\t...')")


def _normalize_cutoff_type(value: Any, default: str = "FDR") -> str:
    return "EVALUE" if str(value or default).strip().upper() == "EVALUE" else "FDR"


def _passes_cutoff(row: dict[str, str], cutoff_type: str, cutoff_value: float, qcol: str) -> bool:
    if cutoff_type == "EVALUE":
        return _safe_float(row.get("E-value"), float("inf")) <= cutoff_value
    return _safe_float(row.get(qcol), 1.0) <= cutoff_value


@dataclass(slots=True)
class _PrsmStats:
    prsm_total: int = 0
    prsm_pass_count: int = 0
    evalues_pass: list[float] = field(default_factory=list)
    correction_ppm: list[float] = field(default_factory=list)
    mod_count: Counter[int] = field(default_factory=Counter)
    protein_counter: Counter[str] = field(default_factory=Counter)
    proteoform_pass_ids: set[str] = field(default_factory=set)

    def record_passing(
        self,
        row: dict[str, str],
        accession: str,
        pf_cutoff_type: str,
        pf_cutoff_val: float,
    ) -> None:
        self.prsm_pass_count += 1
        self.protein_counter[accession] += 1
        if _passes_cutoff(row, pf_cutoff_type, pf_cutoff_val, "Proteoform-level Q-value"):
            pf_id = (row.get("Proteoform ID") or row.get("Prsm ID") or str(self.prsm_pass_count)).strip()
            self.proteoform_pass_ids.add(pf_id)
        self.evalues_pass.append(_safe_float(row.get("E-value"), 1.0))

        # Adjusted - Precursor captures monoisotopic mass correction; Adjusted - Proteoform is 0 by construction.
        prec = _safe_float(row.get("Precursor mass"), 0.0)
        adj = _safe_float(row.get("Adjusted precursor mass"), 0.0)
        if prec > 0 and adj > 0:
            self.correction_ppm.append((adj - prec) / prec * 1e6)

        raw_mods = (row.get("# Unexpected modifications") or "").strip()
        if raw_mods:
            try:
                self.mod_count[int(raw_mods)] += 1
            except ValueError:
                pass


def _build_prsm_report(
    file_path: Path,
    params: dict[str, Any],
    cutoffs: dict[str, Any],
    stats: _PrsmStats,
    mzml_ms2_count: int | None,
    top_proteins_limit: int,
) -> dict[str, Any]:
    pf_pass_count = len(stats.proteoform_pass_ids)
    mod_total = sum(stats.mod_count.values())
    corr_mean = round(mean(stats.correction_ppm), 2) if stats.correction_ppm else None
    corr_std = (
        round(stdev(stats.correction_ppm), 2)
        if len(stats.correction_ppm) >= 2
        else (0.0 if stats.correction_ppm else None)
    )
    return {
        "file": str(file_path),
        "params": params,
        "cutoffs": cutoffs,
        "prsm_total": stats.prsm_total,
        "prsm_pass_count": stats.prsm_pass_count,
        "proteoform_pass_count": pf_pass_count,
        "protein_pass_count": len(stats.protein_counter),
        "prsm_yield_ratio": round(stats.prsm_pass_count / mzml_ms2_count, 6) if mzml_ms2_count else None,
        "proteoform_per_prsm_ratio": round(pf_pass_count / stats.prsm_pass_count, 6) if stats.prsm_pass_count else None,
        "evalue_percentiles": _percentiles(stats.evalues_pass),
        "precursor_correction_mean_ppm": corr_mean,
        "precursor_correction_std_ppm": corr_std,
        "unmod_ratio": round(stats.mod_count.get(0, 0) / mod_total, 4) if mod_total else None,
        "multi_mod_ratio": round(sum(v for k, v in stats.mod_count.items() if k >= 2) / mod_total, 4) if mod_total else None,
        "top_proteins": [
            {"accession": acc, "prsm_count": cnt}
            for acc, cnt in stats.protein_counter.most_common(top_proteins_limit)
        ],
    }


def analyze(
    path: str | Path,
    *,
    mzml_ms2_count: int | None = None,
    top_proteins_limit: int = 5,
) -> dict[str, Any]:
    """Parse a TopPIC PrSM TSV file and return deterministic identification metrics."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")
    if mzml_ms2_count is not None and mzml_ms2_count <= 0:
        raise ValueError("mzml_ms2_count must be positive when provided")

    stats = _PrsmStats()
    with file_path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        params, header_cols = _parse_toppic_header(fh)
        spec_type = _normalize_cutoff_type(params.get("spectrum_cutoff_type"))
        spec_val = _safe_float(params.get("spectrum_cutoff_value"), 0.01)
        pf_type = _normalize_cutoff_type(params.get("proteoform_cutoff_type"), default=spec_type)
        pf_val = _safe_float(params.get("proteoform_cutoff_value"), spec_val)

        reader = csv.DictReader(fh, fieldnames=header_cols, delimiter="\t", quoting=csv.QUOTE_NONE)
        for row in reader:
            accession = (row.get("Protein accession") or "").strip()
            if not accession or accession.startswith("DECOY_"):
                continue
            stats.prsm_total += 1
            if _passes_cutoff(row, spec_type, spec_val, "Spectrum-level Q-value"):
                stats.record_passing(row, accession, pf_type, pf_val)

    cutoffs = {
        "spectrum_cutoff_type": spec_type,
        "spectrum_cutoff_value": spec_val,
        "proteoform_cutoff_type": pf_type,
        "proteoform_cutoff_value": pf_val,
    }
    return _build_prsm_report(file_path, params, cutoffs, stats, mzml_ms2_count, top_proteins_limit)


summarize = analyze


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_path", type=Path, help="Path to a TopPIC *_prsm*.tsv file.")
    parser.add_argument("--ms2-count", type=int, default=None, help="Optional reference MS2 count from sibling mzML.")
    parser.add_argument("--top-proteins", type=int, default=5, help="Max top proteins to report (default 5).")
    parser.add_argument("--json", action="store_true", help="Emit deterministic JSON (default output format).")
    args = parser.parse_args(argv)
    try:
        result = analyze(args.file_path, mzml_ms2_count=args.ms2_count, top_proteins_limit=args.top_proteins)
    except FileNotFoundError as exc:
        print(json.dumps({"ok": False, "error_code": "FILE_NOT_FOUND", "message": str(exc)}, indent=2))
        return 1
    except (ValueError, OSError, UnicodeError, csv.Error) as exc:
        print(json.dumps({"ok": False, "error_code": "INVALID_PRSM", "message": f"{args.file_path}: {exc}"}, indent=2))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
