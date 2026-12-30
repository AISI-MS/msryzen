#!/usr/bin/env python3
"""Precursor mass-error and 13C isotope-shift analyzer for PrSM tables (pure Python stdlib)."""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from statistics import median
from typing import Any, TextIO

ISOTOPE_SPACING = 1.00235
MIN_TOLERANCE_PPM = 2
_DEFAULT_TOLERANCE_PPM = 10.0
_SHIFT_RE = re.compile(r"([+-]?\d+\.\d+)\s*:\s*\[")


def _safe_float(value: Any, default: float) -> float:
    try:
        return float(str(value or "").strip())
    except ValueError:
        return default


def _row_field(row: Mapping[str, str], *keys: str) -> str:
    for key in keys:
        if key in row:
            return row[key] or ""
    return ""


def parse_shift_column(value: str) -> list[float]:
    """Parse an unexpected-modifications cell such as '+42.0106:[3];-1.0:[9]'."""
    return [float(match.group(1)) for match in _SHIFT_RE.finditer(value or "")]


def isotope_multiple(delta_da: float, tol: float = 0.02) -> int:
    """Return non-zero k when delta_da matches k 13C spacings (1 <= |k| <= 3), else 0."""
    k = round(delta_da / ISOTOPE_SPACING)
    if k == 0 or abs(k) > 3:
        return 0
    return k if abs(delta_da - k * ISOTOPE_SPACING) <= tol else 0


def precursor_error_ppm_for_prsm_row(row: Mapping[str, str]) -> float | None:
    """Return isotope-corrected precursor ppm error for an unmodified PrSM row."""
    if _row_field(row, "# Unexpected modifications", "#unexpected modifications").strip() not in ("0", ""):
        return None
    if _row_field(row, "# Variable PTMs", "#variable PTMs").strip() not in ("0", ""):
        return None
    prec = _safe_float(_row_field(row, "Precursor mass", "precursor mass"), float("nan"))
    adj = _safe_float(_row_field(row, "Adjusted precursor mass", "adjusted precursor mass"), float("nan"))
    if not (prec > 0 and adj > 0):
        return None
    delta = prec - adj
    delta -= round(delta / ISOTOPE_SPACING) * ISOTOPE_SPACING
    return delta / adj * 1e6


def precursor_errors_from_prsm_rows(rows: Iterable[Mapping[str, str]]) -> list[float]:
    """Collect isotope-corrected precursor ppm errors across unmodified PrSM rows."""
    return [err for row in rows if (err := precursor_error_ppm_for_prsm_row(row)) is not None]


def row_has_isotope_shift(row: Mapping[str, str]) -> bool:
    """Return True when a PrSM row carries an unexpected shift matching an isotope multiple."""
    cell = _row_field(row, "Unexpected modifications", "unexpected modifications")
    return any(isotope_multiple(shift) for shift in parse_shift_column(cell))


def isotope_error_fraction_from_rows(rows: Sequence[Mapping[str, str]]) -> float | None:
    """Return fraction of rows whose unexpected shift matches a 13C isotope spacing."""
    if not rows:
        return None
    hits = sum(1 for row in rows if row_has_isotope_shift(row))
    return round(hits / len(rows), 4)


def summarize_mass_error_evidence(
    errors: Sequence[float],
    tolerance_ppm: float = _DEFAULT_TOLERANCE_PPM,
) -> dict[str, Any]:
    """Summarize precursor mass errors and recommend a mass tolerance from median and MAD."""
    if not errors:
        return {
            "unmodified_n": 0,
            "median_ppm": None,
            "sigma_ppm": None,
            "p95_abs_ppm": None,
            "tolerance_ppm": tolerance_ppm,
            "suggested_tolerance_ppm": None,
            "note": "no unmodified identifications with valid precursor masses",
        }
    med = median(errors)
    mad = median(abs(err - med) for err in errors)
    sigma = 1.4826 * mad
    abs_sorted = sorted(abs(err) for err in errors)
    p95 = abs_sorted[min(len(abs_sorted) - 1, int(0.95 * len(abs_sorted)))]
    out: dict[str, Any] = {
        "unmodified_n": len(errors),
        "median_ppm": round(med, 2),
        "sigma_ppm": round(sigma, 2),
        "p95_abs_ppm": round(p95, 2),
        "tolerance_ppm": tolerance_ppm,
        "suggested_tolerance_ppm": None,
        "note": None,
    }
    if len(errors) < 5:
        out["note"] = "too few unmodified identifications to estimate"
        return out
    if p95 >= 0.8 * tolerance_ppm:
        out["suggested_tolerance_ppm"] = int(min(50, math.ceil(tolerance_ppm * 1.5)))
        out["note"] = "errors crowd the current tolerance: it is truncating the distribution"
    else:
        spread = abs(med) + 3.0 * sigma
        out["suggested_tolerance_ppm"] = int(max(MIN_TOLERANCE_PPM, min(50, math.ceil(spread - 1e-6))))
    return out


def _has_mass_columns(columns: Sequence[str]) -> bool:
    lowered = {col.strip().lower() for col in columns}
    return "precursor mass" in lowered and "adjusted precursor mass" in lowered


def _consume_param_line(line: str, params: dict[str, Any]) -> None:
    if ":" not in line or line.startswith("*"):
        return
    key_raw, _, val_raw = line.partition(":")
    key = key_raw.strip()
    val = val_raw.strip()
    if key == "Error tolerance for matching masses":
        parsed = _safe_float(val.replace("ppm", "").strip(), -1.0)
        if parsed > 0:
            params["error_tol_ppm"] = parsed
    elif key == "Spectrum-level cutoff type":
        params["spectrum_cutoff_type"] = val.upper()
    elif key == "Spectrum-level cutoff value":
        params["spectrum_cutoff_value"] = _safe_float(val, 0.01)


def _parse_header_and_params(fh: TextIO) -> tuple[dict[str, Any], list[str]]:
    """Locate either a plain TSV header or TopPIC's preamble-preceded column header."""
    params: dict[str, Any] = {}
    for idx, raw_line in enumerate(fh):
        line = raw_line.rstrip("\r\n")
        cols = line.split("\t")
        if idx == 0 and _has_mass_columns(cols):
            return params, cols
        if line.startswith("Data file name\t"):
            if not _has_mass_columns(cols):
                raise ValueError("Header is missing 'Precursor mass' or 'Adjusted precursor mass'")
            return params, cols
        _consume_param_line(line, params)
    raise ValueError("Missing PrSM header with 'Precursor mass' and 'Adjusted precursor mass' columns")


def _row_passes(row: Mapping[str, str], params: Mapping[str, Any]) -> bool:
    if "spectrum_cutoff_type" not in params:
        return True
    cutoff_val = _safe_float(params.get("spectrum_cutoff_value"), 0.01)
    if params["spectrum_cutoff_type"] == "EVALUE":
        return _safe_float(row.get("E-value"), float("inf")) <= cutoff_val
    return _safe_float(row.get("Spectrum-level Q-value"), 1.0) <= cutoff_val


def analyze(path: str | Path, *, tolerance_ppm: float | None = None) -> dict[str, Any]:
    """Analyze precursor mass errors and 13C isotope shifts from a PrSM TSV file."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")
    if tolerance_ppm is not None and tolerance_ppm <= 0:
        raise ValueError("tolerance_ppm must be positive when provided")

    passing_rows: list[dict[str, str]] = []
    with file_path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        params, header_cols = _parse_header_and_params(fh)
        reader = csv.DictReader(fh, fieldnames=header_cols, delimiter="\t", quoting=csv.QUOTE_NONE)
        for row in reader:
            accession = (row.get("Protein accession") or "").strip()
            if accession.startswith("DECOY_"):
                continue
            if _row_passes(row, params):
                passing_rows.append(row)

    effective_tol = tolerance_ppm if tolerance_ppm is not None else float(params.get("error_tol_ppm", _DEFAULT_TOLERANCE_PPM))
    errors = precursor_errors_from_prsm_rows(passing_rows)
    evidence = summarize_mass_error_evidence(errors, tolerance_ppm=effective_tol)
    iso_hits = sum(1 for row in passing_rows if row_has_isotope_shift(row))
    return {
        "file": str(file_path),
        "passing_rows": len(passing_rows),
        "isotope_shift_rows": iso_hits,
        "isotope_error_fraction": isotope_error_fraction_from_rows(passing_rows),
        **evidence,
    }


summarize = analyze


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_path", type=Path, help="Path to a PrSM TSV file.")
    parser.add_argument("--tolerance-ppm", type=float, default=None, help="Override search mass tolerance in ppm.")
    parser.add_argument("--json", action="store_true", help="Emit deterministic JSON (default output format).")
    args = parser.parse_args(argv)
    try:
        result = analyze(args.file_path, tolerance_ppm=args.tolerance_ppm)
    except FileNotFoundError as exc:
        print(json.dumps({"ok": False, "error_code": "FILE_NOT_FOUND", "message": str(exc)}, indent=2))
        return 1
    except (ValueError, OSError, UnicodeError, csv.Error) as exc:
        print(json.dumps({"ok": False, "error_code": "INVALID_MASS_ERROR_INPUT", "message": f"{args.file_path}: {exc}"}, indent=2))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
