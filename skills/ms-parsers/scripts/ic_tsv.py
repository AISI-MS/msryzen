#!/usr/bin/env python3
"""Informed-Proteomics IC TSV (*_IcTda.tsv / *_IcTarget.tsv) analyzer (pure Python stdlib)."""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median, quantiles
from typing import Any

_MOD_SPLIT_RE = re.compile(r";\s*")
_REQUIRED_ANY_SCORE_COLS: frozenset[str] = frozenset({"SpecEValue", "Sequence", "Scan", "QValue"})


def _safe_int(value: Any) -> int | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _safe_float(value: Any) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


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


def _summarize_charges(counter: Counter[int]) -> dict[str, Any] | None:
    if not counter:
        return None
    total = sum(counter.values())
    expanded: list[int] = []
    for charge, count in sorted(counter.items()):
        expanded.extend([charge] * count)
    mode_charge, mode_count = counter.most_common(1)[0]
    pct = mode_count / total * 100.0 if total else 0.0
    return {
        "min": min(counter),
        "max": max(counter),
        "median": expanded[len(expanded) // 2],
        "mode": mode_charge,
        "top": f"+{mode_charge} ({pct:.1f}%)",
        "n_unique": len(counter),
    }


def _parse_mod_names(mod_field: str) -> list[str]:
    text = (mod_field or "").strip()
    if not text or text == "-":
        return []
    return [chunk.split()[0] for chunk in _MOD_SPLIT_RE.split(text) if chunk.strip()]


def _round_median(values: list[float], digits: int) -> float | None:
    return round(median(values), digits) if values else None


@dataclass(slots=True)
class _IcStats:
    prsm_total: int = 0
    prsm_pass_count: int = 0
    proteins_total: set[str] = field(default_factory=set)
    proteins_pass: set[str] = field(default_factory=set)
    specevals: list[float] = field(default_factory=list)
    qvalues: list[float] = field(default_factory=list)
    charges: Counter[int] = field(default_factory=Counter)
    probabilities: list[float] = field(default_factory=list)
    matched_fragments: list[float] = field(default_factory=list)
    ms1_features: list[float] = field(default_factory=list)
    seq_coverages: list[float] = field(default_factory=list)
    mod_counter: Counter[str] = field(default_factory=Counter)
    protein_pass_counter: Counter[str] = field(default_factory=Counter)

    def record_row(self, row: dict[str, str], qvalue_cutoff: float | None) -> None:
        protein = (row.get("ProteinName") or "").strip()
        if protein.startswith(("DECOY_", "XXX_")):
            return
        self.prsm_total += 1
        if protein:
            self.proteins_total.add(protein)

        sev = _safe_float(row.get("SpecEValue"))
        if sev is not None and sev > 0:
            self.specevals.append(sev)

        qv = _safe_float(row.get("QValue"))
        if qv is not None:
            self.qvalues.append(qv)

        charge = _safe_int(row.get("Charge"))
        if charge is not None and charge > 0:
            self.charges[charge] += 1

        # Target-only tables lack QValue; TDA tables enforce the FDR threshold strictly.
        passes = True if qvalue_cutoff is None else (qv is not None and qv <= qvalue_cutoff)
        if not passes:
            return
        self._record_passing(row, protein)

    def _record_passing(self, row: dict[str, str], protein: str) -> None:
        self.prsm_pass_count += 1
        if protein:
            self.proteins_pass.add(protein)
            self.protein_pass_counter[protein] += 1

        if (prob := _safe_float(row.get("Probability"))) is not None:
            self.probabilities.append(prob)
        if (n_frag := _safe_int(row.get("#MatchedFragments"))) is not None:
            self.matched_fragments.append(float(n_frag))
        if (n_ms1 := _safe_int(row.get("Ms1Features"))) is not None:
            self.ms1_features.append(float(n_ms1))

        start = _safe_int(row.get("Start"))
        end = _safe_int(row.get("End"))
        length = _safe_int(row.get("ProteinLength"))
        if start is not None and end is not None and length and length > 0:
            self.seq_coverages.append(round(max(end - start + 1, 0) / length, 4))

        for mod_name in _parse_mod_names(row.get("Modifications", "")):
            self.mod_counter[mod_name] += 1


def analyze(
    path: str | Path,
    *,
    qvalue_cutoff: float = 0.01,
    top_proteins_limit: int = 5,
    top_modifications_limit: int = 5,
) -> dict[str, Any]:
    """Parse an Informed-Proteomics *_IcTda.tsv or *_IcTarget.tsv file into deterministic metrics."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")
    if not (0.0 <= qvalue_cutoff <= 1.0):
        raise ValueError("qvalue_cutoff must be within [0, 1]")

    stats = _IcStats()
    with file_path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        header_cols = [col.strip() for col in (reader.fieldnames or []) if col]
        if "ProteinName" not in header_cols or not (_REQUIRED_ANY_SCORE_COLS & set(header_cols)):
            raise ValueError("Missing required Informed-Proteomics IC TSV header columns ('ProteinName', ...)")
        has_qvalue = "QValue" in header_cols
        effective_cutoff = qvalue_cutoff if has_qvalue else None
        for row in reader:
            stats.record_row(row, effective_cutoff)

    if stats.prsm_total == 0:
        fdr_status = "no_results"
    elif has_qvalue:
        fdr_status = "target_decoy_merged"
    else:
        fdr_status = "target_only"

    return {
        "file": str(file_path),
        "fdr_status": fdr_status,
        "qvalue_cutoff": effective_cutoff,
        "prsm_total": stats.prsm_total,
        "prsm_pass_count": stats.prsm_pass_count,
        "unique_proteins_total": len(stats.proteins_total),
        "unique_proteins_pass": len(stats.proteins_pass),
        "speceval_percentiles": _percentiles(stats.specevals),
        "qvalue_median": _round_median(stats.qvalues, 6),
        "probability_median": _round_median(stats.probabilities, 4),
        "matched_fragments_median": _round_median(stats.matched_fragments, 1),
        "precursor_charge_summary": _summarize_charges(stats.charges),
        "ms1_features_per_prsm_median": _round_median(stats.ms1_features, 2),
        "sequence_coverage_median": _round_median(stats.seq_coverages, 4),
        "top_modifications": dict(stats.mod_counter.most_common(top_modifications_limit)),
        "top_proteins": [
            {"accession": acc, "prsm_count": cnt}
            for acc, cnt in stats.protein_pass_counter.most_common(top_proteins_limit)
        ],
    }


summarize = analyze


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_path", type=Path, help="Path to an *_IcTda.tsv or *_IcTarget.tsv file.")
    parser.add_argument("--qvalue-cutoff", type=float, default=0.01, help="QValue FDR cutoff (default 0.01).")
    parser.add_argument("--top-proteins", type=int, default=5, help="Max top proteins to report (default 5).")
    parser.add_argument("--json", action="store_true", help="Emit deterministic JSON (default output format).")
    args = parser.parse_args(argv)
    try:
        result = analyze(args.file_path, qvalue_cutoff=args.qvalue_cutoff, top_proteins_limit=args.top_proteins)
    except FileNotFoundError as exc:
        print(json.dumps({"ok": False, "error_code": "FILE_NOT_FOUND", "message": str(exc)}, indent=2))
        return 1
    except (ValueError, OSError, UnicodeError, csv.Error) as exc:
        print(json.dumps({"ok": False, "error_code": "INVALID_IC_TSV", "message": f"{args.file_path}: {exc}"}, indent=2))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
