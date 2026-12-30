"""L2 deterministic study metric extraction, canonical parameter signatures, and row filters."""
from __future__ import annotations

import hashlib
import json
import math
import re
import statistics
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from ...protocol import ProtocolError
from ._invariants import (
    _OK_RUN_STATUSES,
    extract_input_paths,
    extract_locked_invariant_keys,
    resolve_confined_workspace_path,
    sha256_file,
    verify_invariants,
)
from .table_io import iter_delimited_table_rows, parse_finite_float

_MAX_TEXT_BYTES = 2 * 1024 * 1024

VALID_OBJECTIVE_KINDS: frozenset[str] = frozenset({"scalar", "boolean", "discovery"})
VALID_OBJECTIVE_SOURCES: frozenset[str] = frozenset(
    {"table_row_count", "table_agg", "json_path", "text_match", "output_count", "run_duration_s", "exit_ok"}
)
VALID_OBJECTIVE_DIRECTIONS: frozenset[str] = frozenset({"max", "min"})
VALID_TABLE_AGGS: frozenset[str] = frozenset({"mean", "median", "cv_pct", "sum", "min", "max"})
VALID_FILTER_OPS: frozenset[str] = frozenset({"<=", ">=", "<", ">", "==", "!=", "contains", "regex"})

__all__ = [
    "VALID_FILTER_OPS",
    "VALID_OBJECTIVE_DIRECTIONS",
    "VALID_OBJECTIVE_KINDS",
    "VALID_OBJECTIVE_SOURCES",
    "VALID_TABLE_AGGS",
    "StudyError",
    "build_row_filter",
    "canonical_batch_param_sig",
    "canonical_param_sig",
    "evaluate_objective_item",
    "extract_effective_params",
    "extract_input_paths",
    "extract_locked_invariant_keys",
    "is_safe_relative_glob",
    "matching_run_files",
    "normalize_param_value",
    "resolve_confined_workspace_path",
    "row_passes_filter",
    "sha256_file",
    "validate_objective_item",
    "verify_invariants",
]


class StudyError(ProtocolError, ValueError):
    """Structured L2 error for study ledger validation and fail-closed verification."""


def normalize_param_value(value: Any) -> Any:
    """Quantize floats to 1e-9 relative precision and coerce exact integer floats for stable dedup."""
    if isinstance(value, bool) or value is None or isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        if value == 0.0:
            return 0
        quantized = float(f"{value:.9g}")
        return int(quantized) if quantized.is_integer() else quantized
    if isinstance(value, Mapping):
        return {str(k): normalize_param_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_param_value(v) for v in value]
    return value


def _parse_override_value(raw: str) -> Any:
    text = raw.strip()
    low = text.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if text and (text.isdigit() or (text[0] in ("+", "-") and text[1:].isdigit())):
        return int(text)
    parsed = parse_finite_float(text)
    if parsed is not None:
        return int(parsed) if parsed.is_integer() and "." not in text and "e" not in low else parsed
    return text


def _apply_override_list(effective: dict[str, Any], raw_overrides: Sequence[Any]) -> None:
    unparsed: list[Any] = []
    for item in raw_overrides:
        if isinstance(item, str) and "=" in item:
            key, _, raw_val = item.partition("=")
            clean_key = key.strip()
            if clean_key and clean_key != "overrides":
                effective[clean_key] = _parse_override_value(raw_val)
                continue
        unparsed.append(item)
    if unparsed:
        effective["overrides"] = unparsed


def extract_effective_params(record: Mapping[str, Any]) -> dict[str, Any]:
    """Extract normalized params from a trial/run record or raw param dict, flattening k=v overrides."""
    is_envelope = isinstance(record.get("params"), Mapping) and (
        len(record) == 1 or any(k in record for k in ("run_id", "trial_id", "tool", "role", "status"))
    )
    raw = record["params"] if is_envelope else record
    if not isinstance(raw, Mapping):
        return {}
    effective: dict[str, Any] = {str(k): v for k, v in raw.items() if str(k) != "overrides"}
    raw_overrides = raw.get("overrides")
    if isinstance(raw_overrides, Mapping):
        for key, val in raw_overrides.items():
            clean_key = str(key).strip()
            if clean_key and clean_key != "overrides":
                effective[clean_key] = val
    elif isinstance(raw_overrides, (list, tuple)):
        _apply_override_list(effective, raw_overrides)
    return effective


def canonical_param_sig(tool: str, params: Mapping[str, Any], inputs: Mapping[str, Any]) -> str:
    """Return a deterministic sha256 signature over tool, normalized effective params, and inputs."""
    payload = {
        "tool": tool,
        "params": normalize_param_value(extract_effective_params(params)),
        "inputs": normalize_param_value(inputs),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return f"sha256:{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


def canonical_batch_param_sig(run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> str:
    """Return a deterministic sha256 signature covering every run record in a single or batch trial."""
    entries = [
        {
            "tool": str(rec.get("tool") or ""),
            "params": normalize_param_value(extract_effective_params(rec)),
            "inputs": normalize_param_value(rec.get("inputs") if isinstance(rec.get("inputs"), Mapping) else {}),
        }
        for _, rec in run_records
    ]
    if len(entries) == 1:
        return canonical_param_sig(entries[0]["tool"], entries[0]["params"], entries[0]["inputs"])
    raw = json.dumps(entries, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return f"sha256:{hashlib.sha256(raw.encode('utf-8')).hexdigest()}"


def is_safe_relative_glob(pattern: str) -> bool:
    """Return True iff pattern is a non-empty relative glob confined inside a run directory."""
    if not isinstance(pattern, str):
        return False
    cleaned = pattern.strip()
    if not cleaned or "\x00" in cleaned or ":" in cleaned or cleaned.startswith(("/", "\\")):
        return False
    parts = PurePosixPath(cleaned.replace("\\", "/")).parts
    return bool(parts) and ".." not in parts


def matching_run_files(run_dir: Path, file_glob: str | None) -> list[Path]:
    """Return sorted confined files inside run_dir matching a safe relative glob."""
    resolved = run_dir.resolve()
    pattern = (file_glob or "*").strip() or "*"
    if not is_safe_relative_glob(pattern):
        return []
    matches: list[Path] = []
    seen: set[Path] = set()
    for path in sorted(resolved.glob(pattern)):
        real = path.resolve()
        if real.is_file() and real.is_relative_to(resolved) and real not in seen:
            seen.add(real)
            matches.append(real)
    return matches


def _compile_regex_or_raise(pattern: str, label: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise StudyError(
            "INVALID_OBJECTIVE_SPEC", f"Invalid regex for {label} ({pattern!r}): {exc}", "Provide a valid Python regex."
        ) from None


def _validate_source_requirements(item: Mapping[str, Any], key: str, source: str) -> None:
    file_glob = item.get("file_glob")
    if file_glob is not None and not is_safe_relative_glob(str(file_glob)):
        raise StudyError("INVALID_OBJECTIVE_SPEC", f"Invalid file_glob {file_glob!r} for '{key}'.", "Use a safe relative glob.")
    has_glob = bool(str(file_glob or "").strip())
    if source == "table_agg":
        val_col = str(item.get("value_column") or "").strip()
        agg = str(item.get("agg") or "").strip().lower()
        if not has_glob or not val_col or agg not in VALID_TABLE_AGGS:
            raise StudyError("INVALID_OBJECTIVE_SPEC", f"Objective '{key}' table_agg requires file_glob, value_column, valid agg.", f"Use agg in {sorted(VALID_TABLE_AGGS)}.")
    elif source == "json_path":
        if not has_glob or not str(item.get("json_path") or "").strip():
            raise StudyError("INVALID_OBJECTIVE_SPEC", f"Objective '{key}' json_path requires file_glob and json_path.", "Set file_glob and json_path.")
    elif source == "text_match":
        pattern = str(item.get("pattern") or "")
        if not has_glob or not pattern:
            raise StudyError("INVALID_OBJECTIVE_SPEC", f"Objective '{key}' text_match requires file_glob and pattern.", "Set file_glob and pattern.")
        if bool(item.get("is_regex", True)):
            _compile_regex_or_raise(pattern, f"objective '{key}' pattern")


def _validate_filter_fields(item: Mapping[str, Any], key: str) -> None:
    raw_op = item.get("filter_op")
    if raw_op is None:
        return
    op = str(raw_op).strip()
    if op not in VALID_FILTER_OPS:
        raise StudyError("INVALID_OBJECTIVE_SPEC", f"Invalid filter_op {raw_op!r} for '{key}'.", f"Use one of: {', '.join(sorted(VALID_FILTER_OPS))}.")
    if op == "regex":
        _compile_regex_or_raise(str(item.get("filter_value") or ""), f"objective '{key}' filter_value")


def validate_objective_item(raw_item: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed validation and normalization of a single objective_spec descriptor."""
    item = dict(raw_item)
    key = str(item.get("key") or "").strip()
    if not key:
        raise StudyError("INVALID_OBJECTIVE_SPEC", "Objective item requires a non-empty 'key'.", "Provide a metric key.")
    kind = str(item.get("kind") or "").strip()
    if kind not in VALID_OBJECTIVE_KINDS:
        raise StudyError("INVALID_OBJECTIVE_SPEC", f"Invalid objective kind {item.get('kind')!r} for '{key}'.", f"Use one of: {', '.join(sorted(VALID_OBJECTIVE_KINDS))}.")
    source = str(item.get("source") or "").strip()
    if source not in VALID_OBJECTIVE_SOURCES:
        raise StudyError("INVALID_OBJECTIVE_SPEC", f"Invalid objective source {item.get('source')!r} for '{key}'.", f"Use one of: {', '.join(sorted(VALID_OBJECTIVE_SOURCES))}.")
    raw_dir = item.get("direction")
    if raw_dir is not None and str(raw_dir).strip() not in VALID_OBJECTIVE_DIRECTIONS:
        raise StudyError("INVALID_OBJECTIVE_SPEC", f"Invalid direction {raw_dir!r} for '{key}'.", "Use 'max' or 'min'.")
    _validate_source_requirements(item, key, source)
    _validate_filter_fields(item, key)
    item["key"] = key
    item["label"] = str(item.get("label") or key).strip() or key
    item["kind"] = kind
    item["source"] = source
    if raw_dir is not None:
        item["direction"] = str(raw_dir).strip()
    return item


def _eval_numeric_op(op: str, num_r: float, num_t: float) -> bool:
    ops = {"<": num_r < num_t, "<=": num_r <= num_t, ">": num_r > num_t, ">=": num_r >= num_t}
    return bool(ops.get(op, False))


def build_row_filter(filter_spec: Mapping[str, Any] | None) -> Callable[[Mapping[str, str]], bool]:
    """Compile a reusable row-filter predicate matching objective_spec filter semantics."""
    if not isinstance(filter_spec, Mapping):
        return lambda _row: True
    col = filter_spec.get("filter_column")
    if not isinstance(col, str) or not col.strip():
        return lambda _row: True
    col_key = col.strip()
    op = str(filter_spec.get("filter_op") or "==").strip()
    target = filter_spec.get("filter_value")
    target_str = str(target)
    num_t = parse_finite_float(target)
    compiled = _compile_regex_or_raise(str(target or ""), "filter_value") if op == "regex" else None

    def _predicate(row: Mapping[str, str]) -> bool:
        raw = str(row.get(col_key) or "").strip()
        if op == "contains":
            return target_str in raw
        if compiled is not None:
            return compiled.search(raw) is not None
        num_r = parse_finite_float(raw)
        if op in ("==", "!="):
            equal = num_r == num_t if (num_r is not None and num_t is not None) else raw == target_str
            return equal if op == "==" else not equal
        return False if (num_r is None or num_t is None) else _eval_numeric_op(op, num_r, num_t)

    return _predicate


def row_passes_filter(row: Mapping[str, str], item: Mapping[str, Any] | None) -> bool:
    """Return True when row satisfies optional filter_column/filter_op/filter_value criteria."""
    return build_row_filter(item)(row)


def _count_table_file_rows(
    path: Path,
    predicate: Callable[[Mapping[str, str]], bool],
    distinct_col: str | None,
    distinct_vals: set[str],
) -> int:
    total = 0
    for row in iter_delimited_table_rows(path):
        if not predicate(row):
            continue
        if distinct_col:
            val = row.get(distinct_col, "").strip()
            if val:
                distinct_vals.add(val)
        else:
            total += 1
    return total


def _eval_table_row_count(item: Mapping[str, Any], run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> float:
    raw_distinct = item.get("distinct_column")
    distinct_col = raw_distinct if isinstance(raw_distinct, str) and raw_distinct else None
    predicate = build_row_filter(item)
    distinct_vals: set[str] = set()
    total = 0
    for run_dir, _ in run_records:
        for path in matching_run_files(run_dir, item.get("file_glob") or "*.tsv"):
            total += _count_table_file_rows(path, predicate, distinct_col, distinct_vals)
    return float(len(distinct_vals) if distinct_col else total)


def _aggregate_values(values: list[float], agg: str) -> float | None:
    if not values:
        return None
    if agg == "sum":
        return round(sum(values), 6)
    if agg == "min":
        return round(min(values), 6)
    if agg == "max":
        return round(max(values), 6)
    if agg == "median":
        return round(statistics.median(values), 6)
    mean_val = statistics.fmean(values)
    if agg == "cv_pct":
        if len(values) < 2 or mean_val == 0.0:
            return 0.0 if len(values) == 1 else None
        return round(100.0 * statistics.stdev(values) / abs(mean_val), 6)
    return round(mean_val, 6)


def _collect_table_file_values(
    path: Path,
    predicate: Callable[[Mapping[str, str]], bool],
    val_col: str,
) -> list[float]:
    values: list[float] = []
    for row in iter_delimited_table_rows(path):
        if predicate(row) and (parsed := parse_finite_float(row.get(val_col))) is not None:
            values.append(parsed)
    return values


def _eval_table_agg(item: Mapping[str, Any], run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> float | None:
    val_col = str(item.get("value_column") or "").strip()
    if not val_col:
        return None
    predicate = build_row_filter(item)
    values: list[float] = []
    for run_dir, _ in run_records:
        for path in matching_run_files(run_dir, item.get("file_glob") or "*.tsv"):
            values.extend(_collect_table_file_values(path, predicate, val_col))
    return _aggregate_values(values, str(item.get("agg") or "mean").strip().lower())


def _extract_json_dot_path(doc: Any, path_expr: str) -> Any:
    current = doc
    for part in path_expr.split("."):
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return None
    return current


def _eval_json_path(item: Mapping[str, Any], run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> Any:
    expr = str(item.get("json_path") or "").strip()
    if not expr:
        return None
    values: list[Any] = []
    for run_dir, _ in run_records:
        for path in matching_run_files(run_dir, item.get("file_glob") or "*.json"):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            val = _extract_json_dot_path(doc, expr)
            if val is not None:
                values.append(val)
    if not values:
        return None
    nums = [n for n in (parse_finite_float(v) for v in values) if n is not None]
    return round(statistics.fmean(nums), 6) if len(nums) == len(values) else values[0]


def _eval_text_match(item: Mapping[str, Any], run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> tuple[bool, int]:
    pattern = str(item.get("pattern") or "")
    if not pattern:
        return False, 0
    is_regex = bool(item.get("is_regex", True))
    compiled = _compile_regex_or_raise(pattern, "text_match pattern") if is_regex else None
    count = 0
    for run_dir, _ in run_records:
        for path in matching_run_files(run_dir, item.get("file_glob") or "*"):
            try:
                text = path.read_bytes()[:_MAX_TEXT_BYTES].decode("utf-8", errors="replace")
            except OSError:
                continue
            count += len(compiled.findall(text)) if compiled is not None else text.count(pattern)
    return count > 0, count


def _eval_output_count(item: Mapping[str, Any], run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> float:
    file_glob = item.get("file_glob")
    total = 0
    for run_dir, record in run_records:
        if isinstance(file_glob, str) and file_glob.strip():
            total += len(matching_run_files(run_dir, file_glob))
        elif isinstance(record.get("outputs"), list):
            total += len(record["outputs"])
    return float(total)


def _eval_run_duration(run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> float | None:
    durations = [
        float(record["duration_s"])
        for _, record in run_records
        if isinstance(record.get("duration_s"), (int, float)) and not isinstance(record.get("duration_s"), bool)
    ]
    return round(statistics.fmean(durations), 3) if durations else None


def _eval_exit_ok(run_records: Sequence[tuple[Path, Mapping[str, Any]]]) -> bool:
    return bool(run_records) and all(
        rec.get("status") in _OK_RUN_STATUSES and rec.get("exit_code") == 0 for _, rec in run_records
    )


def _dispatch_objective_source(
    source: str,
    kind: str,
    item: Mapping[str, Any],
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
) -> Any:
    if source == "run_duration_s":
        return _eval_run_duration(run_records)
    if source == "output_count":
        return _eval_output_count(item, run_records)
    if source == "table_row_count":
        return _eval_table_row_count(item, run_records)
    if source == "table_agg":
        return _eval_table_agg(item, run_records)
    if source == "json_path":
        return _eval_json_path(item, run_records)
    if source == "text_match":
        matched, count = _eval_text_match(item, run_records)
        return matched if kind == "boolean" else float(count)
    if source == "exit_ok":
        return _eval_exit_ok(run_records)
    raise StudyError("INVALID_OBJECTIVE_SPEC", f"Unsupported objective source {source!r}.", f"Use one of: {', '.join(sorted(VALID_OBJECTIVE_SOURCES))}.")


def evaluate_objective_item(
    item: Mapping[str, Any],
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
) -> dict[str, Any]:
    """Deterministically evaluate one objective_spec entry from on-disk run records and artifacts."""
    validated = validate_objective_item(item)
    key, label, kind, source = validated["key"], validated["label"], validated["kind"], validated["source"]
    out: dict[str, Any] = {"key": key, "label": label, "kind": kind}
    if validated.get("unit"):
        out["unit"] = str(validated["unit"])
    if kind == "scalar":
        out["direction"] = "min" if validated.get("direction") == "min" else "max"
    val = _dispatch_objective_source(source, kind, validated, run_records)
    if kind == "boolean":
        out["passed"] = bool(val)
    else:
        out["value"] = parse_finite_float(val) if kind == "scalar" else val
    return out
