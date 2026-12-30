#!/usr/bin/env python3
"""Top-down .feature (TopFD / FLASHDeconv) quality analyzer (pure Python stdlib)."""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import dataclass, field
from pathlib import Path
from statistics import quantiles
from typing import Any

# TopFD emits -1000.0 when an MS2 scan has no linked MS1 feature.
_SENTINEL_SCORE = -1000.0
_MS2_HEADER_MARKERS: frozenset[str] = frozenset({
    "Spectrum_ID",
    "Spec_ID",
    "Fraction_feature_score",
    "Fraction_feature_intensity",
    "Precursor_neutral_monoisotopic_mass",
    "Precursor_monoisotopic_mz",
})
_MS1_HEADER_REQUIRED: frozenset[str] = frozenset({"Feature_ID", "Mass", "Intensity"})


def _percentiles(values: list[float]) -> dict[str, float | None]:
    if not values:
        return {"min": None, "p5": None, "median": None, "p95": None, "max": None}
    ordered = sorted(values)
    n = len(ordered)
    if n == 1:
        val = round(ordered[0], 4)
        return {"min": val, "p5": val, "median": val, "p95": val, "max": val}
    if n < 4:
        lo, hi = ordered[0], ordered[-1]
        mid = ordered[1] if n == 3 else (lo + hi) / 2.0
        return {
            "min": round(lo, 4),
            "p5": round(lo + (hi - lo) * 0.05, 4),
            "median": round(mid, 4),
            "p95": round(lo + (hi - lo) * 0.95, 4),
            "max": round(hi, 4),
        }
    qs = quantiles(ordered, n=20, method="inclusive")
    return {
        "min": round(ordered[0], 4),
        "p5": round(qs[0], 4),
        "median": round(qs[9], 4),
        "p95": round(qs[18], 4),
        "max": round(ordered[-1], 4),
    }


def _safe_float(raw: str | None, default: float) -> float:
    try:
        return float((raw or "").strip())
    except ValueError:
        return default


def _detect_source(header_cols: list[str], score_samples: list[float]) -> str:
    if (
        "Precursor_neutral_monoisotopic_mass" not in header_cols
        and "Precursor_monoisotopic_mz" in header_cols
    ):
        return "alt_deconv"
    if score_samples and all(0.0 <= s <= 1.0 for s in score_samples):
        return "topfd_modern"
    return "topfd_legacy"


@dataclass(slots=True)
class _FeatureStats:
    header_cols: list[str] = field(default_factory=list)
    total_rows: int = 0
    intensities: list[float] = field(default_factory=list)
    feature_times: list[float] = field(default_factory=list)
    spectrum_ids: set[str] = field(default_factory=set)
    linked_spectra: set[str] = field(default_factory=set)
    legacy_hq_spectra: set[str] = field(default_factory=set)
    score_samples: list[float] = field(default_factory=list)

    def record(self, row: dict[str, str]) -> None:
        self.total_rows += 1
        spectrum_id = (row.get("Spectrum_ID") or row.get("Spec_ID") or str(self.total_rows)).strip()
        self.spectrum_ids.add(spectrum_id)

        score = _safe_float(row.get("Fraction_feature_score"), _SENTINEL_SCORE)
        intensity = _safe_float(row.get("Fraction_feature_intensity"), 0.0)
        rt = _safe_float(
            row.get("Fraction_feature_time_apex") or row.get("Fraction_feature_apex_time"),
            0.0,
        )
        if score != _SENTINEL_SCORE:
            self.score_samples.append(score)
            self.linked_spectra.add(spectrum_id)
            if rt > 0:
                self.feature_times.append(rt)
        if score > 0:
            self.legacy_hq_spectra.add(spectrum_id)
        if intensity > 0:
            self.intensities.append(intensity)


@dataclass(slots=True)
class _Ms1FeatureStats:
    header_cols: list[str] = field(default_factory=list)
    total_rows: int = 0
    masses: list[float] = field(default_factory=list)
    intensities: list[float] = field(default_factory=list)
    min_times: list[float] = field(default_factory=list)
    max_times: list[float] = field(default_factory=list)
    rep_charges: list[float] = field(default_factory=list)
    min_charge: int | None = None
    max_charge: int | None = None
    ec_scores: list[float] = field(default_factory=list)
    has_envelope_num: bool = False

    def record(self, row: dict[str, str]) -> None:
        self.total_rows += 1
        mass = _safe_float(row.get("Mass"), 0.0)
        intensity = _safe_float(row.get("Intensity"), 0.0)
        if mass > 0:
            self.masses.append(mass)
        if intensity > 0:
            self.intensities.append(intensity)
        t_min = _safe_float(row.get("Min_time") or row.get("Apex_time"), -1.0)
        t_max = _safe_float(row.get("Max_time") or row.get("Apex_time"), -1.0)
        if t_min >= 0:
            self.min_times.append(t_min)
        if t_max >= 0:
            self.max_times.append(t_max)
        c_min = int(_safe_float(row.get("Min_charge"), 0.0))
        c_max = int(_safe_float(row.get("Max_charge"), 0.0))
        rep_c = _safe_float(row.get("Rep_charge"), 0.0)
        if c_min > 0:
            self.min_charge = c_min if self.min_charge is None else min(self.min_charge, c_min)
        if c_max > 0:
            self.max_charge = c_max if self.max_charge is None else max(self.max_charge, c_max)
        if rep_c > 0:
            self.rep_charges.append(rep_c)
        ec = _safe_float(row.get("EC_score"), 0.0)
        if ec > 0:
            self.ec_scores.append(ec)
        if _safe_float(row.get("Envelope_num"), 0.0) > 0:
            self.has_envelope_num = True


def _scan_feature(file_path: Path) -> _FeatureStats | _Ms1FeatureStats:
    with file_path.open(encoding="utf-8-sig", errors="replace", newline="") as fh:
        reader = csv.DictReader(fh, delimiter="\t")
        header_cols = [col.strip() for col in (reader.fieldnames or []) if col]
        header_set = set(header_cols)
        if _MS2_HEADER_MARKERS & header_set:
            stats: _FeatureStats | _Ms1FeatureStats = _FeatureStats(header_cols=header_cols)
        elif _MS1_HEADER_REQUIRED.issubset(header_set):
            stats = _Ms1FeatureStats(header_cols=header_cols)
        else:
            raise ValueError("Missing required feature TSV header columns")
        for row in reader:
            stats.record(row)
    if stats.total_rows == 0:
        raise ValueError("Feature file contains no data rows")
    return stats


def _summarize_ms1(file_path: Path, stats: _Ms1FeatureStats) -> dict[str, Any]:
    intensity_stats = _percentiles(stats.intensities)
    p95, p5 = intensity_stats["p95"], intensity_stats["p5"]
    dynamic_range = round(p95 / p5, 2) if p95 is not None and p5 is not None and p5 > 0 else None
    rt_span = (
        round(max(stats.max_times) - min(stats.min_times), 2)
        if stats.min_times and stats.max_times
        else None
    )
    source = "topfd_ms1" if (stats.ec_scores or stats.has_envelope_num) else "flashdeconv_ms1"
    return {
        "file": str(file_path),
        "feature_level": "ms1",
        "source": source,
        "total_rows": stats.total_rows,
        "feature_count": stats.total_rows,
        "mass_percentiles": _percentiles(stats.masses),
        "intensity_percentiles": intensity_stats,
        "dynamic_range_p95_p5": dynamic_range,
        "charge_range": {
            "min": stats.min_charge,
            "max": stats.max_charge,
            "rep_median": _percentiles(stats.rep_charges)["median"],
        },
        "ec_score_percentiles": _percentiles(stats.ec_scores) if stats.ec_scores else None,
        "rt_span_minutes": rt_span,
    }


def analyze(path: str | Path, *, reference_ms2_count: int | None = None) -> dict[str, Any]:
    """Parse a TopFD or FLASHDeconv MS1/MS2 .feature TSV and return deterministic metrics."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")
    if reference_ms2_count is not None and reference_ms2_count <= 0:
        raise ValueError("reference_ms2_count must be positive when provided")

    stats = _scan_feature(file_path)
    if isinstance(stats, _Ms1FeatureStats):
        return _summarize_ms1(file_path, stats)
    source = _detect_source(stats.header_cols, stats.score_samples)

    # Emit feature_linked_ratio only with an external MS2 denominator; self-ratio would be tautological.
    linked_ratio = (
        round(len(stats.linked_spectra) / reference_ms2_count, 4)
        if reference_ms2_count is not None
        else None
    )
    legacy_denom = reference_ms2_count or len(stats.spectrum_ids)
    legacy_hq_ratio = (
        round(len(stats.legacy_hq_spectra) / legacy_denom, 4)
        if source == "topfd_legacy" and legacy_denom
        else None
    )

    intensity_stats = _percentiles(stats.intensities)
    p95, p5 = intensity_stats["p95"], intensity_stats["p5"]
    dynamic_range = round(p95 / p5, 2) if p95 is not None and p5 is not None and p5 > 0 else None
    rt_span = (
        round(max(stats.feature_times) - min(stats.feature_times), 2)
        if len(stats.feature_times) >= 2
        else None
    )

    return {
        "file": str(file_path),
        "feature_level": "ms2",
        "source": source,
        "total_rows": stats.total_rows,
        "unique_spectra": len(stats.spectrum_ids),
        "linked_spectra": len(stats.linked_spectra),
        "feature_linked_ratio": linked_ratio,
        "reference_ms2_count": reference_ms2_count,
        "legacy_high_quality_ratio": legacy_hq_ratio,
        "intensity_percentiles": intensity_stats,
        "dynamic_range_p95_p5": dynamic_range,
        "rt_span_minutes": rt_span,
    }


summarize = analyze


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_path", type=Path, help="Path to a .feature TSV file.")
    parser.add_argument("--ms2-count", type=int, default=None, help="Optional reference MS2 count from sibling mzML.")
    parser.add_argument("--json", action="store_true", help="Emit deterministic JSON (default output format).")
    args = parser.parse_args(argv)
    try:
        result = analyze(args.file_path, reference_ms2_count=args.ms2_count)
    except FileNotFoundError as exc:
        print(json.dumps({"ok": False, "error_code": "FILE_NOT_FOUND", "message": str(exc)}, indent=2))
        return 1
    except (ValueError, OSError, UnicodeError, csv.Error) as exc:
        print(json.dumps({"ok": False, "error_code": "INVALID_FEATURE", "message": f"{args.file_path}: {exc}"}, indent=2))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
