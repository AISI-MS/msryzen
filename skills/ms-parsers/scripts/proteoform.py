#!/usr/bin/env python3
"""TopPIC proteoform TSV analyzer with truncation, N-terminal, and MIScore stats (pure Python stdlib)."""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import quantiles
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
_PROTEOFORM_TYPES: tuple[str, ...] = ("COMPLETE", "PREFIX", "SUFFIX", "INTERNAL")
_BRACKET_RE = re.compile(r"\[([^\]]+)\]")
_NUM_PCT_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(%)?")
_DEFAULT_MISCORE_THRESHOLD = 0.15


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


def _parse_preamble_kv(line: str, params: dict[str, Any]) -> float | None:
    key_raw, sep, val_raw = line.partition(":")
    if not sep:
        key_raw, sep, val_raw = line.partition("\t")
    if not sep:
        return None
    key = key_raw.lstrip("# ").strip()
    val = val_raw.strip()
    if key.lower() == "miscore threshold":
        parsed = _safe_float(val, -1.0)
        return parsed if 0.0 < parsed <= 1.0 else None
    mapped = _PARAM_MAP.get(key)
    if not mapped:
        return None
    if mapped == "error_tol_ppm":
        cleaned = val.replace("ppm", "").strip()
        params[mapped] = _safe_float(cleaned, -1.0) if cleaned else val
    elif mapped == "num_shift":
        params[mapped] = int(val) if val.lstrip("-").isdigit() else val
    elif mapped in {"spectrum_cutoff_value", "proteoform_cutoff_value"}:
        params[mapped] = _safe_float(val, 0.01)
    else:
        params[mapped] = val
    return None


def _parse_header(fh: TextIO) -> tuple[dict[str, Any], list[str], float]:
    """Read TopPIC preamble + MIScore threshold and return (params, columns, miscore_threshold)."""
    params: dict[str, Any] = {}
    miscore_threshold = _DEFAULT_MISCORE_THRESHOLD
    for raw_line in fh:
        line = raw_line.rstrip("\r\n")
        if line.startswith("Data file name\t"):
            columns = line.split("\t")
            if "Protein accession" not in columns:
                raise ValueError("Missing required column 'Protein accession' in proteoform TSV header")
            return params, columns, miscore_threshold
        if not line.startswith("*"):
            found_threshold = _parse_preamble_kv(line, params)
            if found_threshold is not None:
                miscore_threshold = found_threshold
    raise ValueError("Missing TopPIC proteoform TSV header ('Data file name\\t...')")


def _normalize_cutoff_type(value: Any, default: str = "FDR") -> str:
    return "EVALUE" if str(value or default).strip().upper() == "EVALUE" else "FDR"


def _passes_cutoff(row: dict[str, str], cutoff_type: str, cutoff_value: float) -> bool:
    if cutoff_type == "EVALUE":
        return _safe_float(row.get("E-value"), float("inf")) <= cutoff_value
    return _safe_float(row.get("Proteoform-level Q-value"), 1.0) <= cutoff_value


def _row_nonneg_int(row: dict[str, str], *keys: str) -> int | None:
    for key in keys:
        if key not in row:
            continue
        raw = (row.get(key) or "").strip()
        try:
            return int(raw or "0")
        except ValueError:
            return None
    return None


def _classify_proteoform_type(row: dict[str, str], nterm_form: str) -> str:
    """Classify intact vs truncated proteoform from flanking residues per TopPIC conventions."""
    prev_aa = (row.get("Previous amino acid") or "").strip()
    next_aa = (row.get("Next amino acid") or "").strip()
    if prev_aa and next_aa:
        first_res = (row.get("First residue") or "").strip()
        # N-terminal methionine excision at position 2 is still N-terminally intact.
        n_intact = prev_aa == "-" or (
            nterm_form in {"NME", "NME_ACETYLATION"} and first_res == "2" and prev_aa == "M"
        )
        c_intact = next_aa == "-"
        if n_intact and c_intact:
            return "COMPLETE"
        if n_intact:
            return "PREFIX"
        return "SUFFIX" if c_intact else "INTERNAL"
    explicit = (row.get("Proteoform type") or "").strip().upper()
    return explicit if explicit in _PROTEOFORM_TYPES else "UNKNOWN"


def _parse_prob(token: str) -> float | None:
    text = token.rsplit(":", 1)[-1].strip() if ":" in token else token.strip()
    match = _NUM_PCT_RE.fullmatch(text)
    if not match:
        return None
    val = float(match.group(1))
    return val / 100.0 if match.group(2) or val > 1.0 else val


def _group_passes(group_text: str, threshold: float) -> bool:
    scores = [p for tok in group_text.split(";") if (p := _parse_prob(tok)) is not None]
    return bool(scores) and max(scores) >= threshold


def _miscore_passes(raw: str, threshold: float) -> bool:
    text = raw.strip()
    if not text or text in {"-", "NA", "N/A"}:
        return False
    brackets = _BRACKET_RE.findall(text)
    if brackets:
        return all(_group_passes(group, threshold) for group in brackets)
    parts = [p.strip() for p in text.split(";") if p.strip()]
    return bool(parts) and all(_group_passes(part, threshold) for part in parts)


@dataclass(slots=True)
class _ProteoformStats:
    pf_total: int = 0
    pf_pass_count: int = 0
    evalues_pass: list[float] = field(default_factory=list)
    protein_counter: Counter[str] = field(default_factory=Counter)
    ptype_counter: Counter[str] = field(default_factory=Counter)
    nterm_counter: Counter[str] = field(default_factory=Counter)
    mod_count: Counter[int] = field(default_factory=Counter)
    modified_pf: int = 0
    miscore_localized: int = 0

    def record_passing(self, row: dict[str, str], accession: str, miscore_threshold: float) -> None:
        self.pf_pass_count += 1
        self.protein_counter[accession] += 1
        self.evalues_pass.append(_safe_float(row.get("E-value"), 1.0))

        nterm = (row.get("Protein N-terminal form") or "").strip() or "UNKNOWN"
        self.nterm_counter[nterm] += 1
        self.ptype_counter[_classify_proteoform_type(row, nterm)] += 1

        n_unexp = _row_nonneg_int(row, "# Unexpected modifications", "#unexpected modifications")
        n_var = _row_nonneg_int(row, "# Variable PTMs", "#variable PTMs") or 0
        if n_unexp is not None:
            self.mod_count[n_unexp] += 1

        miscore_raw = (row.get("MIScore") or "").strip()
        is_mod = (n_unexp or 0) + n_var > 0 or ("[" in miscore_raw and "]" in miscore_raw)
        if not is_mod:
            return
        self.modified_pf += 1
        unexp_text = (row.get("Unexpected modifications") or "").strip()
        no_unexp = (n_unexp == 0 and unexp_text in {"", "-"}) if n_unexp is not None else (unexp_text in {"", "-"})
        if no_unexp and _miscore_passes(miscore_raw, miscore_threshold):
            self.miscore_localized += 1


def analyze(
    path: str | Path,
    *,
    mzml_ms2_count: int | None = None,
    top_proteins_limit: int = 5,
) -> dict[str, Any]:
    """Parse a TopPIC proteoform TSV file and return deterministic characterization metrics."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")
    if mzml_ms2_count is not None and mzml_ms2_count <= 0:
        raise ValueError("mzml_ms2_count must be positive when provided")

    stats = _ProteoformStats()
    with file_path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        params, header_cols, miscore_threshold = _parse_header(fh)
        cutoff_type = _normalize_cutoff_type(
            params.get("proteoform_cutoff_type") or params.get("spectrum_cutoff_type")
        )
        cutoff_val = _safe_float(
            params.get("proteoform_cutoff_value") or params.get("spectrum_cutoff_value"),
            0.01,
        )
        reader = csv.DictReader(fh, fieldnames=header_cols, delimiter="\t", quoting=csv.QUOTE_NONE)
        for row in reader:
            accession = (row.get("Protein accession") or "").strip()
            if not accession or accession.startswith("DECOY_"):
                continue
            stats.pf_total += 1
            if _passes_cutoff(row, cutoff_type, cutoff_val):
                stats.record_passing(row, accession, miscore_threshold)

    unique_proteins = len(stats.protein_counter)
    mod_total = sum(stats.mod_count.values())
    trunc_dist = {k: stats.ptype_counter[k] for k in _PROTEOFORM_TYPES if stats.ptype_counter[k]}
    return {
        "file": str(file_path),
        "params": params,
        "cutoffs": {
            "proteoform_cutoff_type": cutoff_type,
            "proteoform_cutoff_value": cutoff_val,
            "miscore_threshold": miscore_threshold,
        },
        "proteoform_total": stats.pf_total,
        "proteoform_pass_count": stats.pf_pass_count,
        "unique_proteins_pass": unique_proteins,
        "avg_proteoforms_per_protein": round(stats.pf_pass_count / unique_proteins, 2) if unique_proteins else None,
        "proteoform_yield_ratio": round(stats.pf_pass_count / mzml_ms2_count, 6) if mzml_ms2_count else None,
        "evalue_percentiles": _percentiles(stats.evalues_pass),
        "unmod_ratio": round(stats.mod_count.get(0, 0) / mod_total, 4) if mod_total else None,
        "multi_mod_ratio": round(sum(v for k, v in stats.mod_count.items() if k >= 2) / mod_total, 4) if mod_total else None,
        "nterm_form_distribution": dict(sorted(stats.nterm_counter.items())),
        "proteoform_type_distribution": trunc_dist,
        "modified_proteoform_count": stats.modified_pf,
        "miscore_localized_proteoform_count": stats.miscore_localized,
        "top_proteins": [
            {"accession": acc, "proteoform_count": cnt}
            for acc, cnt in stats.protein_counter.most_common(top_proteins_limit)
        ],
    }


summarize = analyze


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_path", type=Path, help="Path to a TopPIC *_proteoform*.tsv file.")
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
        print(json.dumps({"ok": False, "error_code": "INVALID_PROTEOFORM", "message": f"{args.file_path}: {exc}"}, indent=2))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
