#!/usr/bin/env python3
"""Streaming mzML quality profiler (pure Python stdlib)."""

from __future__ import annotations

import argparse
import json
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ACTIVATION_MAP: dict[str, str] = {
    "MS:1000133": "CID",
    "MS:1000422": "HCD",
    "MS:1000598": "ETD",
    "MS:1000250": "ECD",
    "MS:1000433": "EThcD",
    "MS:1003247": "UVPD",
}

_MS_LEVEL_ACC = "MS:1000511"
_SCAN_START_TIME_ACC = "MS:1000016"
_CHARGE_STATE_ACC = "MS:1000041"
_CENTROID_ACC = "MS:1000127"
_PROFILE_ACC = "MS:1000128"
_UNIT_SECOND_ACC = "UO:0000010"


def _local_name(tag: str) -> str:
    """Strip XML namespace prefix so files with or without xmlns match."""
    return tag.rsplit("}", 1)[-1]


def _scan_time_minutes(cv: ET.Element) -> float | None:
    try:
        value = float(cv.get("value", ""))
    except ValueError:
        return None
    unit_acc = (cv.get("unitAccession") or "").strip()
    unit_name = (cv.get("unitName") or "").strip().lower()
    if unit_acc == _UNIT_SECOND_ACC or unit_name in {"second", "seconds", "s"}:
        return value / 60.0
    return value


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


@dataclass(slots=True)
class _SpectrumSummary:
    ms_level: int | None = None
    scan_time_min: float | None = None
    activations: set[str] = field(default_factory=set)
    charges: list[int] = field(default_factory=list)
    representation: str | None = None


def _parse_int(raw: str | None) -> int | None:
    try:
        return int(raw or "")
    except ValueError:
        return None


def _apply_cv_param(node: ET.Element, summary: _SpectrumSummary) -> None:
    acc = node.get("accession", "")
    if acc == _MS_LEVEL_ACC:
        if (level := _parse_int(node.get("value"))) is not None:
            summary.ms_level = level
    elif acc == _SCAN_START_TIME_ACC:
        summary.scan_time_min = _scan_time_minutes(node)
    elif acc in ACTIVATION_MAP:
        summary.activations.add(ACTIVATION_MAP[acc])
    elif acc == _CHARGE_STATE_ACC:
        charge = _parse_int(node.get("value"))
        if charge is not None and charge > 0:
            summary.charges.append(charge)
    elif acc == _CENTROID_ACC:
        summary.representation = "centroid"
    elif acc == _PROFILE_ACC:
        summary.representation = "profile"


def _extract_spectrum(elem: ET.Element) -> _SpectrumSummary:
    summary = _SpectrumSummary()
    for node in elem.iter():
        if _local_name(node.tag) == "cvParam":
            _apply_cv_param(node, summary)
    return summary


@dataclass(slots=True)
class _MzmlStats:
    seen_mzml: bool = False
    total_from_attr: int = 0
    ms1_count: int = 0
    ms2_count: int = 0
    other_ms_level_count: int = 0
    centroid_spectra: int = 0
    profile_spectra: int = 0
    rt_min: float | None = None
    rt_max: float | None = None
    rt_samples: int = 0
    activations: Counter[str] = field(default_factory=Counter)
    ms2_charges: Counter[int] = field(default_factory=Counter)

    def record(self, spec: _SpectrumSummary) -> None:
        if spec.representation == "centroid":
            self.centroid_spectra += 1
        elif spec.representation == "profile":
            self.profile_spectra += 1

        if spec.scan_time_min is not None:
            self.rt_samples += 1
            self.rt_min = spec.scan_time_min if self.rt_min is None else min(self.rt_min, spec.scan_time_min)
            self.rt_max = spec.scan_time_min if self.rt_max is None else max(self.rt_max, spec.scan_time_min)

        if spec.ms_level == 1:
            self.ms1_count += 1
        elif spec.ms_level == 2:
            self.ms2_count += 1
            for method in spec.activations:
                self.activations[method] += 1
            for charge in spec.charges:
                self.ms2_charges[charge] += 1
        elif spec.ms_level is not None:
            self.other_ms_level_count += 1


def analyze(path: str | Path) -> dict[str, Any]:
    """Stream-parse an mzML file and return deterministic QC summary metrics."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")

    stats = _MzmlStats()
    for _event, elem in ET.iterparse(file_path, events=("end",)):
        local = _local_name(elem.tag)
        if local in {"mzML", "indexedmzML"}:
            stats.seen_mzml = True
        elif local == "spectrumList":
            try:
                stats.total_from_attr = int(elem.get("count", "0"))
            except ValueError:
                pass
        elif local == "spectrum":
            stats.record(_extract_spectrum(elem))
            # Clear parsed spectrum subtree to keep memory bounded on large mzML files.
            elem.clear()

    if not stats.seen_mzml:
        raise ValueError("Not a valid mzML document (missing <mzML> root element)")

    total_spectra = stats.ms1_count + stats.ms2_count + stats.other_ms_level_count
    if total_spectra == 0 and stats.total_from_attr > 0:
        total_spectra = stats.total_from_attr

    gradient_minutes = (
        round(stats.rt_max - stats.rt_min, 4)
        if stats.rt_samples >= 2 and stats.rt_min is not None and stats.rt_max is not None
        else None
    )
    total_act = sum(stats.activations.values())
    activation_methods = (
        {method: round(cnt / total_act, 4) for method, cnt in sorted(stats.activations.items())}
        if total_act > 0
        else {}
    )
    return {
        "file": str(file_path),
        "total_spectra": total_spectra,
        "ms1_count": stats.ms1_count,
        "ms2_count": stats.ms2_count,
        "other_ms_level_count": stats.other_ms_level_count,
        "ms1_ms2_ratio": round(stats.ms1_count / total_spectra, 4) if total_spectra > 0 else None,
        "gradient_minutes": gradient_minutes,
        "rt_min_minutes": round(stats.rt_min, 4) if stats.rt_min is not None else None,
        "rt_max_minutes": round(stats.rt_max, 4) if stats.rt_max is not None else None,
        "centroid_spectra": stats.centroid_spectra,
        "profile_spectra": stats.profile_spectra,
        "activation_methods": activation_methods,
        "ms2_charge_summary": _summarize_charges(stats.ms2_charges),
    }


summarize = analyze


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_path", type=Path, help="Path to an .mzML file.")
    parser.add_argument("--json", action="store_true", help="Emit deterministic JSON (default output format).")
    args = parser.parse_args(argv)
    try:
        result = analyze(args.file_path)
    except FileNotFoundError as exc:
        print(json.dumps({"ok": False, "error_code": "FILE_NOT_FOUND", "message": str(exc)}, indent=2))
        return 1
    except (ValueError, ET.ParseError, OSError, UnicodeError) as exc:
        print(json.dumps({"ok": False, "error_code": "INVALID_MZML", "message": f"{args.file_path}: {exc}"}, indent=2))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
