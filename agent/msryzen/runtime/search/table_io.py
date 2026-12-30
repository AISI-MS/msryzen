"""L2 streaming delimited table reader and bounded reservoir quantile sampler."""
from __future__ import annotations

import csv
import itertools
import math
import random
import re
import statistics
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

_MAX_TABLE_ROWS = 500_000
_HEADER_PEEK_LINES = 250
RESERVOIR_MAX_ROWS = 50_000
_BANNER_LINE_RE = re.compile(r"^[#*=\-~_]{3,}$")


def parse_finite_float(raw: Any) -> float | None:
    """Parse a finite float from scalar or string input, rejecting booleans and NaN/Inf."""
    if isinstance(raw, bool) or raw is None:
        return None
    try:
        value = float(str(raw).strip())
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) else None


def _split_delimited_line(line: str, delimiter: str) -> list[str]:
    try:
        return next(csv.reader([line], delimiter=delimiter))
    except csv.Error:
        return []


def _is_banner_or_comment(line: str, delimiter: str) -> bool:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return True
    cols = _split_delimited_line(line, delimiter)
    if len([c for c in cols if c.strip()]) >= 2:
        return False
    return stripped.startswith(("*", "=")) or _BANNER_LINE_RE.match(stripped) is not None


def _is_valid_header_at(peeked: Sequence[str], idx: int, delimiter: str) -> bool:
    line = peeked[idx]
    if _is_banner_or_comment(line, delimiter):
        return False
    cols = _split_delimited_line(line, delimiter)
    if len([c.strip() for c in cols if c.strip()]) < 2:
        return False
    next_line = next((ln for ln in peeked[idx + 1 :] if ln.strip()), None)
    if next_line is None:
        return True
    if _is_banner_or_comment(next_line, delimiter):
        return False
    next_cols = _split_delimited_line(next_line, delimiter)
    return len(next_cols) >= 2 and abs(len(cols) - len(next_cols)) <= 1


def _find_multi_col_header(peeked: Sequence[str], delimiter: str) -> int | None:
    valid_indices = [idx for idx in range(len(peeked)) if _is_valid_header_at(peeked, idx, delimiter)]
    if not valid_indices:
        return None
    last_valid = valid_indices[-1]
    start_from = 0
    for idx, line in enumerate(peeked[:last_valid]):
        if line.strip() and _is_banner_or_comment(line, delimiter):
            start_from = idx + 1
    return next((idx for idx in valid_indices if idx >= start_from), valid_indices[0])


def _detect_table_start(peeked: Sequence[str], suffix: str) -> tuple[int, str] | None:
    primary = "," if suffix.lower() == ".csv" else "\t"
    secondary = "\t" if primary == "," else ","
    for delim in (primary, secondary):
        idx = _find_multi_col_header(peeked, delim)
        if idx is not None:
            return idx, delim
    # Fall back to single-column delimited files that contain no multi-column rows.
    for idx, line in enumerate(peeked):
        if line.strip() and not _is_banner_or_comment(line, primary):
            return idx, primary
    return None


def read_delimited_table_header(table_path: Path) -> list[str] | None:
    """Return the detected header column names after skipping comment/banner preamble lines."""
    try:
        with table_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            peeked = list(itertools.islice(handle, _HEADER_PEEK_LINES))
    except OSError:
        return None
    detected = _detect_table_start(peeked, table_path.suffix)
    if detected is None:
        return None
    header_idx, delimiter = detected
    cols = [c.strip() for c in _split_delimited_line(peeked[header_idx], delimiter)]
    return cols if any(cols) else None


def iter_delimited_table_rows(table_path: Path, *, max_rows: int = _MAX_TABLE_ROWS) -> Iterator[dict[str, str]]:
    """Stream row dicts from a TSV/CSV file after skipping leading blank/comment/banner preamble."""
    try:
        with table_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
            peeked = list(itertools.islice(handle, _HEADER_PEEK_LINES))
            detected = _detect_table_start(peeked, table_path.suffix)
            if detected is None:
                return
            header_idx, delimiter = detected
            stream = itertools.chain(peeked[header_idx:], handle)
            reader = csv.DictReader(stream, delimiter=delimiter)
            for row in itertools.islice(reader, max_rows):
                yield {str(k).strip(): str(v or "") for k, v in row.items() if k is not None}
    except (OSError, csv.Error):
        return


def _reservoir_push(sample: list[float], value: float, seen: int, cap: int, rng: random.Random) -> None:
    if len(sample) < cap:
        sample.append(value)
        return
    slot = rng.randrange(seen)
    if slot < cap:
        sample[slot] = value


def sample_numeric_column(
    table_paths: Sequence[Path],
    value_column: str,
    *,
    row_filter: Callable[[Mapping[str, str]], bool] | None = None,
    max_rows: int = RESERVOIR_MAX_ROWS,
    seed: int = 0,
) -> tuple[list[float], int]:
    """Stream finite numeric column values using deterministic Algorithm R reservoir sampling."""
    cap = max(1, int(max_rows))
    rng = random.Random(seed)
    sample: list[float] = []
    seen = 0
    for path in table_paths:
        for row in iter_delimited_table_rows(path):
            if row_filter is not None and not row_filter(row):
                continue
            val = parse_finite_float(row.get(value_column))
            if val is None:
                continue
            seen += 1
            _reservoir_push(sample, val, seen, cap, rng)
    return sample, seen


def _linear_quantile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    pos = max(0.0, min(1.0, q)) * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _single_stat(
    name: str,
    sorted_vals: Sequence[float],
    sorted_abs: Sequence[float],
) -> float | None:
    quantiles = {"p50": 0.50, "p90": 0.90, "p95": 0.95, "p99": 0.99}
    if name in quantiles:
        return round(_linear_quantile(sorted_vals, quantiles[name]), 6)
    if name == "abs_p95":
        return round(_linear_quantile(sorted_abs, 0.95), 6)
    if name == "mean":
        return round(statistics.fmean(sorted_vals), 6)
    if name == "std":
        return round(statistics.stdev(sorted_vals), 6) if len(sorted_vals) >= 2 else 0.0
    if name == "min":
        return round(sorted_vals[0], 6)
    if name == "max":
        return round(sorted_vals[-1], 6)
    if name == "count":
        return float(len(sorted_vals))
    return None


def compute_quantile_stats(values: Sequence[float], stats: Sequence[str]) -> dict[str, float | None]:
    """Compute requested quantile and summary statistics on sampled numeric values."""
    if not values:
        return {name: None for name in stats}
    sorted_vals = sorted(values)
    sorted_abs = sorted(abs(v) for v in values) if "abs_p95" in stats else []
    return {name: _single_stat(name, sorted_vals, sorted_abs) for name in stats}
