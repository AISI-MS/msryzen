#!/usr/bin/env python3
"""Deconvolved .msalign quality analyzer (pure Python stdlib)."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass, field
from pathlib import Path
from statistics import quantiles
from typing import Any

_HEADER_MAP: dict[str, str] = {
    "MS/MS signal/noise ratio": "ms2_sn",
    "Maximum charge": "max_charge",
    "Number of MS1 scans": "ms1_scans",
    "Number of MS/MS scans": "ms2_scans",
}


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


def _parse_header_line(line: str, params: dict[str, Any]) -> None:
    raw = line.lstrip("#").strip()
    if ":" not in raw:
        return
    key_raw, _, val_raw = raw.partition(":")
    mapped = _HEADER_MAP.get(key_raw.strip())
    if not mapped:
        return
    val_str = val_raw.strip()
    try:
        params[mapped] = float(val_str) if "." in val_str else int(val_str)
    except ValueError:
        params[mapped] = val_str


@dataclass(slots=True)
class _MsalignStats:
    header_params: dict[str, Any] = field(default_factory=dict)
    total_blocks: int = 0
    empty_blocks: int = 0
    nonempty_blocks: int = 0
    precursor_masses: list[float] = field(default_factory=list)
    peaks_per_spectrum: list[float] = field(default_factory=list)

    def record_block(self, peak_count: int, fields: dict[str, str]) -> None:
        self.total_blocks += 1
        if peak_count == 0:
            self.empty_blocks += 1
        else:
            self.nonempty_blocks += 1
            self.peaks_per_spectrum.append(float(peak_count))
        raw_mass = fields.get("PRECURSOR_MASS")
        if raw_mass is not None:
            try:
                self.precursor_masses.append(float(raw_mass))
            except ValueError:
                pass


def _consume_block_line(line: str, fields: dict[str, str], peak_count: int) -> int:
    if "=" in line:
        k, _, v = line.partition("=")
        fields[k.strip()] = v.strip()
        return peak_count
    return peak_count + 1 if (line and line[0].isdigit()) else peak_count


def _consume_msalign_line(
    line: str,
    stats: _MsalignStats,
    state: dict[str, Any],
) -> None:
    if line.startswith("#") and not state["header_done"]:
        _parse_header_line(line, stats.header_params)
        return
    if line == "BEGIN IONS":
        if state["in_block"]:
            raise ValueError("Nested BEGIN IONS block before END IONS")
        state["header_done"] = True
        state["in_block"] = True
        state["peak_count"] = 0
        state["fields"] = {}
        return
    if line == "END IONS":
        if not state["in_block"]:
            raise ValueError("Unexpected END IONS without matching BEGIN IONS")
        stats.record_block(state["peak_count"], state["fields"])
        state["in_block"] = False
        return
    if state["in_block"]:
        state["peak_count"] = _consume_block_line(line, state["fields"], state["peak_count"])


def _scan_msalign(file_path: Path) -> _MsalignStats:
    stats = _MsalignStats()
    state: dict[str, Any] = {"in_block": False, "header_done": False, "peak_count": 0, "fields": {}}
    with file_path.open(encoding="utf-8-sig", errors="replace") as fh:
        for raw_line in fh:
            _consume_msalign_line(raw_line.strip(), stats, state)

    if state["in_block"]:
        raise ValueError("Unclosed BEGIN IONS block at end of file")
    if stats.total_blocks == 0:
        raise ValueError("No BEGIN IONS ... END IONS blocks found in msalign file")
    return stats


def analyze(path: str | Path, *, mzml_ms2_count: int | None = None) -> dict[str, Any]:
    """Parse a deconvolved .msalign file and return deterministic summary metrics."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"File not found: {file_path}")
    if mzml_ms2_count is not None and mzml_ms2_count <= 0:
        raise ValueError("mzml_ms2_count must be positive when provided")

    stats = _scan_msalign(file_path)
    header_ms2 = stats.header_params.get("ms2_scans")
    denominator = mzml_ms2_count if mzml_ms2_count is not None else (header_ms2 if isinstance(header_ms2, int) and header_ms2 > 0 else None)
    coverage = round(stats.nonempty_blocks / denominator, 4) if denominator else None
    source = "mzml_ms2_count" if mzml_ms2_count is not None else ("header_ms2_scans" if denominator else None)

    return {
        "file": str(file_path),
        "header_params": stats.header_params,
        "total_blocks": stats.total_blocks,
        "nonempty_blocks": stats.nonempty_blocks,
        "empty_blocks": stats.empty_blocks,
        "deconv_coverage": coverage,
        "deconv_coverage_denominator": denominator,
        "deconv_coverage_source": source,
        "precursor_mass_da": _percentiles(stats.precursor_masses),
        "peaks_per_spectrum": _percentiles(stats.peaks_per_spectrum),
    }


summarize = analyze


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file_path", type=Path, help="Path to an .msalign file.")
    parser.add_argument("--ms2-count", type=int, default=None, help="Optional reference MS2 count from sibling mzML.")
    parser.add_argument("--json", action="store_true", help="Emit deterministic JSON (default output format).")
    args = parser.parse_args(argv)
    try:
        result = analyze(args.file_path, mzml_ms2_count=args.ms2_count)
    except FileNotFoundError as exc:
        print(json.dumps({"ok": False, "error_code": "FILE_NOT_FOUND", "message": str(exc)}, indent=2))
        return 1
    except (ValueError, OSError, UnicodeError) as exc:
        print(json.dumps({"ok": False, "error_code": "INVALID_MSALIGN", "message": f"{args.file_path}: {exc}"}, indent=2))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
