"""L2 pure-stdlib exact one-sided McNemar paired statistics and Holm-Bonferroni FWER control."""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from .metrics import build_row_filter, is_safe_relative_glob
from .table_io import iter_delimited_table_rows, read_delimited_table_header

ALPHA = 0.05  # Standard one-sided significance threshold for paired McNemar testing.
KEY_MAX_ROWS = 500_000  # Row cap so giant tables fail closed to unavailable rather than OOM.

_FILE_COLUMN_CANDIDATES: tuple[str, ...] = (
    "data file name",
    "filename",
    "file.name",
    "file name",
    "file_name",
    "source_file",
    "data_file",
    "file",
)
_KEY_COLUMN_CANDIDATES: tuple[str, ...] = (
    "id",
    "key",
    "record_id",
    "row_id",
    "entry_id",
    "item_id",
    "entity_id",
    "name",
    "precursor.id",
    "spectrum",
    "spectrum id",
    "spectrum_id",
    "scannr",
    "scan(s)",
    "scan_id",
    "scannum",
    "scan",
    "file",
)
_TABLE_GLOBS: tuple[str, ...] = ("*.tsv", "*.csv", "**/*.tsv", "**/*.csv")


@dataclass(frozen=True)
class PairedTestResult:
    """Exact one-sided McNemar test outcome between a reference key multiset and a candidate."""

    gained: int
    lost: int
    discordant: int
    z: float
    p_gain: float
    p_loss: float
    direction: Literal["better", "worse", "same"]
    decision: Literal["better", "worse", "inconclusive"]
    n_ref: int = 0
    n_cand: int = 0
    alpha: float = ALPHA
    method: str = "exact_mcnemar"

    def to_dict(self) -> dict[str, Any]:
        """Serialize paired test metrics to a plain JSON-safe dictionary."""
        return {
            "method": self.method,
            "n_ref": self.n_ref,
            "n_cand": self.n_cand,
            "gained": self.gained,
            "lost": self.lost,
            "discordant": self.discordant,
            "z": self.z,
            "p_gain": self.p_gain,
            "p_loss": self.p_loss,
            "direction": self.direction,
            "alpha": self.alpha,
            "decision": self.decision,
        }


def binom_tail(k: int, n: int) -> float:
    """Exact P(X >= k) for X ~ Binomial(n, 1/2), summed in log space to avoid overflow."""
    if n <= 0 or k <= 0:
        return 1.0
    if k > n:
        return 0.0
    log_term = math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1) - n * math.log(2.0)
    total = math.exp(log_term)
    for idx in range(k, n):
        log_term += math.log(n - idx) - math.log(idx + 1)
        total += math.exp(log_term)
    return min(1.0, total)


def holm_bonferroni_adjust(p_values: Sequence[float]) -> list[float]:
    """Compute step-down Holm-Bonferroni FWER-adjusted p-values preserving input order."""
    count = len(p_values)
    if count == 0:
        return []
    cleaned = [float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) and math.isfinite(float(p)) else 1.0 for p in p_values]
    order = sorted(range(count), key=lambda idx: cleaned[idx])
    adjusted = [1.0] * count
    running_max = 0.0
    for rank, idx in enumerate(order):
        scaled = min(1.0, (count - rank) * max(0.0, cleaned[idx]))
        running_max = max(running_max, scaled)
        adjusted[idx] = round(running_max, 6)
    return adjusted


def _mcnemar_decision(gained: int, lost: int, p_gain: float, p_loss: float) -> Literal["better", "worse", "inconclusive"]:
    if lost > gained and p_loss <= ALPHA:
        return "worse"
    if gained > lost and p_gain <= ALPHA:
        return "better"
    return "inconclusive"


def paired_mcnemar(ref_keys: Iterable[str], cand_keys: Iterable[str]) -> PairedTestResult:
    """Compute exact one-sided McNemar test on two identifier key multisets."""
    ref_list = list(ref_keys)
    cand_list = list(cand_keys)
    ref, cand = Counter(ref_list), Counter(cand_list)
    shared = sum(min(ref[key], cand[key]) for key in ref.keys() & cand.keys())
    gained = sum(cand.values()) - shared
    lost = sum(ref.values()) - shared
    discordant = gained + lost
    z_val = (gained - lost) / math.sqrt(discordant) if discordant else 0.0
    p_gain = round(binom_tail(gained, discordant), 6)
    p_loss = round(binom_tail(lost, discordant), 6)
    delta = gained - lost
    direction: Literal["better", "worse", "same"] = "better" if delta > 0 else ("worse" if delta < 0 else "same")
    return PairedTestResult(
        gained=gained,
        lost=lost,
        discordant=discordant,
        z=round(z_val, 3),
        p_gain=p_gain,
        p_loss=p_loss,
        direction=direction,
        decision=_mcnemar_decision(gained, lost, p_gain, p_loss),
        n_ref=len(ref_list),
        n_cand=len(cand_list),
    )


def significantly_better(test: PairedTestResult | Mapping[str, Any] | None) -> bool:
    """Return True when the paired test confirms candidate gained items beyond chance."""
    if isinstance(test, PairedTestResult):
        return test.decision == "better" and math.isfinite(test.p_gain) and test.p_gain <= ALPHA
    if not isinstance(test, Mapping) or test.get("decision") != "better":
        return False
    p_gain = test.get("p_gain")
    return isinstance(p_gain, (int, float)) and not isinstance(p_gain, bool) and math.isfinite(p_gain) and p_gain <= ALPHA


def significantly_worse(test: PairedTestResult | Mapping[str, Any] | None) -> bool:
    """Return True when the paired test confirms candidate lost items beyond chance."""
    if isinstance(test, PairedTestResult):
        return test.decision == "worse" and math.isfinite(test.p_loss) and test.p_loss <= ALPHA
    if not isinstance(test, Mapping) or test.get("decision") != "worse":
        return False
    p_loss = test.get("p_loss")
    return isinstance(p_loss, (int, float)) and not isinstance(p_loss, bool) and math.isfinite(p_loss) and p_loss <= ALPHA


def _match_column(header: Sequence[str], candidates: Sequence[str]) -> str | None:
    lower_map = {col.strip().lower(): col.strip() for col in header}
    for cand in candidates:
        matched = lower_map.get(cand.strip().lower())
        if matched is not None:
            return matched
    return None


def _normalize_cell(col_name: str, raw_value: str) -> str:
    cleaned = raw_value.strip()
    if col_name.strip().lower() in _FILE_COLUMN_CANDIDATES:
        return cleaned.replace("\\", "/").rsplit("/", 1)[-1]
    return cleaned


def _resolve_key_columns(header: Sequence[str], explicit: Sequence[str] | None) -> list[str] | None:
    if explicit:
        resolved = [_match_column(header, (col,)) for col in explicit]
        if any(col is None for col in resolved):
            return None
        return [col for col in resolved if col is not None]
    key_col = _match_column(header, _KEY_COLUMN_CANDIDATES)
    if key_col is None:
        return None
    file_col = _match_column(header, _FILE_COLUMN_CANDIDATES)
    return [file_col, key_col] if file_col and file_col != key_col else [key_col]


def extract_row_keys(
    table_path: Path,
    key_columns: Sequence[str] | None = None,
    *,
    row_filter: Mapping[str, Any] | None = None,
    max_rows: int = KEY_MAX_ROWS,
) -> tuple[list[str] | None, bool]:
    """Extract filtered, normalized identifier keys from a delimited table; returns (keys, truncated)."""
    if not table_path.is_file():
        return None, False
    header = read_delimited_table_header(table_path)
    if not header:
        return None, False
    cols = _resolve_key_columns(header, key_columns)
    if not cols:
        return None, False
    predicate = build_row_filter(row_filter)
    keys: set[str] = set()
    for idx, row in enumerate(iter_delimited_table_rows(table_path, max_rows=max_rows + 1)):
        if idx >= max_rows:
            return None, True
        if not predicate(row):
            continue
        parts = [_normalize_cell(col, str(row.get(col) or "")) for col in cols]
        if parts and parts[-1]:
            keys.add("|".join(parts))
    return sorted(keys), False


def _table_files(run_dir: Path, file_glob: str | None) -> list[Path]:
    if not run_dir.is_dir():
        return []
    if file_glob is not None and not is_safe_relative_glob(file_glob):
        return []
    resolved = run_dir.resolve()
    patterns = (file_glob.strip(),) if file_glob else _TABLE_GLOBS
    found: list[Path] = []
    seen: set[Path] = set()
    for pattern in patterns:
        for path in sorted(resolved.glob(pattern)):
            real = path.resolve()
            if real.is_file() and real.is_relative_to(resolved) and real not in seen:
                seen.add(real)
                found.append(real)
    return found


def _extract_dir_keys(
    run_dir: Path,
    *,
    file_glob: str | None,
    key_columns: Sequence[str] | None,
    row_filter: Mapping[str, Any] | None,
) -> list[str] | None:
    files = _table_files(run_dir, file_glob)
    if not files:
        return None
    merged: set[str] = set()
    usable = False
    for path in files:
        keys, truncated = extract_row_keys(path, key_columns=key_columns, row_filter=row_filter)
        if truncated:
            return None
        if keys is not None:
            usable = True
            merged.update(keys)
    return sorted(merged) if usable else None


def _extract_dirs_keys(
    run_dirs: Sequence[Path],
    *,
    file_glob: str | None,
    key_columns: Sequence[str] | None,
    row_filter: Mapping[str, Any] | None,
) -> list[str] | None:
    if not run_dirs:
        return None
    merged: list[str] = []
    usable = False
    for run_dir in run_dirs:
        keys = _extract_dir_keys(run_dir, file_glob=file_glob, key_columns=key_columns, row_filter=row_filter)
        if keys is None:
            return None
        usable = True
        merged.extend(keys)
    return merged if usable else None


def compare_run_table_dirs(
    baseline_dirs: Sequence[Path],
    best_dirs: Sequence[Path],
    *,
    file_glob: str | None = None,
    key_columns: Sequence[str] | None = None,
    row_filter: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Compare filtered tabular outputs aggregated across baseline and challenger run directories."""
    if file_glob is not None and not is_safe_relative_glob(file_glob):
        return None
    ref_keys = _extract_dirs_keys(baseline_dirs, file_glob=file_glob, key_columns=key_columns, row_filter=row_filter)
    cand_keys = _extract_dirs_keys(best_dirs, file_glob=file_glob, key_columns=key_columns, row_filter=row_filter)
    if ref_keys is None or cand_keys is None:
        return None
    return paired_mcnemar(ref_keys, cand_keys).to_dict()


def compare_run_tables(
    baseline_dir: Path,
    best_dir: Path,
    *,
    file_glob: str | None = None,
    key_columns: Sequence[str] | None = None,
    row_filter: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Compare filtered tabular outputs between baseline and challenger run directories via exact McNemar."""
    return compare_run_table_dirs(
        (baseline_dir,),
        (best_dir,),
        file_glob=file_glob,
        key_columns=key_columns,
        row_filter=row_filter,
    )
