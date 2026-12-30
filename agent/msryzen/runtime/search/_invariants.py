"""L2 fail-closed invariant verification for study trials."""
from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .table_io import parse_finite_float

_OK_RUN_STATUSES: frozenset[str] = frozenset({"completed", "success"})


def sha256_file(path: Path) -> str:
    """Compute a streaming sha256:<hex> digest for a local workspace file."""
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return f"sha256:{hasher.hexdigest()}"


def resolve_confined_workspace_path(workspace_root: Path, raw_path: str) -> Path | None:
    """Resolve a virtual or relative workspace path strictly inside workspace_root."""
    if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
        return None
    cleaned = raw_path.strip().replace("\\", "/")
    rel = cleaned.lstrip("/")
    ws = workspace_root.resolve()
    candidate = (ws / rel).resolve() if not Path(cleaned).is_absolute() or cleaned.startswith("/") else Path(cleaned).resolve()
    if not candidate.is_relative_to(ws):
        return None
    return candidate


def extract_input_paths(inputs: Mapping[str, Any]) -> dict[str, list[str]]:
    """Extract normalized path strings grouped by input slot from a run record's inputs mapping."""
    extracted: dict[str, list[str]] = {}
    for key, val in inputs.items():
        items = val if isinstance(val, list) else [val]
        paths: list[str] = []
        for item in items:
            if isinstance(item, Mapping) and isinstance(item.get("path"), str):
                paths.append(item["path"])
            elif isinstance(item, str) and item.strip():
                paths.append(item.strip())
        extracted[str(key)] = paths
    return extracted


def extract_locked_invariant_keys(invariants: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Collect all invariant parameter, duration, and input-fingerprint keys for contract gating."""
    if not isinstance(invariants, Mapping):
        return ()
    keys: list[str] = []
    locked_params = invariants.get("locked_params")
    if isinstance(locked_params, Mapping):
        keys.extend(str(k).strip() for k in locked_params if str(k).strip())
    if invariants.get("max_duration_s") is not None:
        keys.append("max_duration_s")
    fps = invariants.get("input_fingerprints")
    if isinstance(fps, Mapping) and fps:
        keys.append("input_fingerprints")
        keys.extend(str(k).strip() for k in fps if str(k).strip())
    return tuple(dict.fromkeys(keys))


def _match_run_inputs_for_key(key: str, run_inputs: Mapping[str, list[str]]) -> list[str]:
    direct = run_inputs.get(key)
    if direct:
        return list(direct)
    key_norm = key.strip().replace("\\", "/").lstrip("/")
    key_base = key_norm.rsplit("/", 1)[-1]
    has_dir = "/" in key_norm
    matched: list[str] = []
    for paths in run_inputs.values():
        for raw in paths:
            raw_norm = raw.strip().replace("\\", "/").lstrip("/")
            raw_base = raw_norm.rsplit("/", 1)[-1]
            if (
                raw_norm == key_norm
                or (has_dir and raw_norm.endswith(f"/{key_norm}"))
                or (not has_dir and key_base and raw_base == key_base)
            ):
                matched.append(raw)
    return matched


def _check_input_fingerprint(
    key: str,
    expected_hash: str,
    workspace_root: Path,
    run_inputs: Mapping[str, list[str]],
    path_hint: str | None = None,
) -> str | None:
    candidates = _match_run_inputs_for_key(key, run_inputs)
    if not candidates and path_hint:
        candidates = _match_run_inputs_for_key(path_hint, run_inputs)
    if not candidates:
        slots = sorted(run_inputs)
        return (
            f"Locked input fingerprint '{key}' was not used in run inputs "
            f"(observed input slots: {slots}; pass input slot names or workspace /data/... paths)."
        )
    for raw in candidates:
        resolved = resolve_confined_workspace_path(workspace_root, raw)
        if resolved is None or not resolved.is_file():
            return f"Input file for '{key}' is missing or escapes workspace: {raw}"
        actual = sha256_file(resolved)
        if actual != expected_hash:
            return f"Input fingerprint mismatch for '{key}': expected {expected_hash}, got {actual}."
    return None


def _param_values_equal(actual: Any, expected: Any) -> bool:
    if isinstance(actual, bool) != isinstance(expected, bool):
        # Allow stringified booleans ('true'/'false') from key=value override lists to match bool invariants.
        if isinstance(actual, bool) and isinstance(expected, str) and expected.strip().lower() in ("true", "false"):
            return actual is (expected.strip().lower() == "true")
        if isinstance(expected, bool) and isinstance(actual, str) and actual.strip().lower() in ("true", "false"):
            return expected is (actual.strip().lower() == "true")
        return False
    return bool(actual == expected)


def _normalize_cli_flag(flag: str) -> str:
    """Preserve case for single-char POSIX short flags (e.g. -s vs -S); lowercase long flags."""
    clean = flag.strip()
    if clean.startswith("-") and not clean.startswith("--") and len(clean) == 2:
        return clean
    return clean.lower()


def _flag_variants_for_param(key: str, declared_flag: str | None) -> tuple[set[str], set[str]]:
    clean_key = key.strip()
    lower = clean_key.lower()
    hyphen = lower.replace("_", "-")
    under = lower.replace("-", "_")
    if len(clean_key) == 1:
        pos = {f"--{lower}", f"-{clean_key}"}
    else:
        pos = {f"--{hyphen}", f"--{under}", f"-{hyphen}", f"-{under}"}
    neg = {f"--no-{hyphen}", f"--no-{under}", f"--no{hyphen}", f"-no-{hyphen}", f"-no{hyphen}"}
    if declared_flag and declared_flag.strip():
        df = _normalize_cli_flag(declared_flag)
        pos.add(df)
        bare = df.lstrip("-")
        if len(bare) > 1:
            neg.add(f"--no-{bare.lower()}")
            neg.add(f"-no-{bare.lower()}")
    return pos, neg


def _cli_value_matches(raw_val: str | None, expected: Any) -> bool:
    if isinstance(expected, bool):
        if raw_val is None:
            return expected is True
        low = raw_val.strip().lower()
        if low in ("true", "1", "yes"):
            return expected is True
        if low in ("false", "0", "no"):
            return expected is False
        return False
    if raw_val is None:
        return False
    if isinstance(expected, (int, float)):
        parsed = parse_finite_float(raw_val)
        return parsed is not None and math.isclose(parsed, float(expected), rel_tol=1e-9, abs_tol=1e-12)
    return raw_val.strip() == str(expected).strip()


def _check_extra_args_smuggling(
    run_id: str,
    key: str,
    pos_flags: set[str],
    neg_flags: set[str],
    extra_args: Sequence[Any],
) -> str | None:
    for raw_tok in extra_args:
        tok = str(raw_tok).strip()
        head = _normalize_cli_flag(tok.partition("=")[0])
        if head in pos_flags or head in neg_flags:
            return f"Locked param '{key}' cannot be overridden via extra_args ({tok!r}) in '{run_id}'."
    return None


def _extract_cli_next_val(argv: Sequence[str], idx: int, expected: Any) -> str | None:
    if idx + 1 >= len(argv):
        return None
    nxt = argv[idx + 1]
    if isinstance(expected, bool):
        return nxt if nxt.strip().lower() in ("true", "false", "0", "1", "yes", "no") else None
    return nxt


def _check_command_smuggling(
    run_id: str,
    key: str,
    expected: Any,
    flag_sets: tuple[set[str], set[str]],
    command: Sequence[Any],
) -> str | None:
    pos_flags, neg_flags = flag_sets
    argv = [str(a) for a in command[1:]]
    for idx, tok in enumerate(argv):
        head, has_eq, eq_val = tok.partition("=")
        head_norm = _normalize_cli_flag(head)
        if head_norm in neg_flags:
            if expected is not False:
                return f"Locked param '{key}' overridden via negated CLI flag {tok!r} in '{run_id}'."
            continue
        if head_norm not in pos_flags:
            continue
        raw_val = eq_val if has_eq else _extract_cli_next_val(argv, idx, expected)
        if not _cli_value_matches(raw_val, expected):
            return f"Locked param '{key}' overridden via CLI flag {tok!r} (value={raw_val!r}) in '{run_id}'."
    return None


def _parse_override_scalar(raw: str) -> Any:
    text = raw.strip()
    low = text.lower()
    if low in ("true", "false"):
        return low == "true"
    num = parse_finite_float(text)
    if num is not None:
        return int(num) if num.is_integer() and "." not in text and "e" not in low else num
    return text


def _flatten_overrides(run_params: Mapping[str, Any]) -> dict[str, Any]:
    merged = {str(k): v for k, v in run_params.items() if str(k) != "overrides"}
    raw_ov = run_params.get("overrides")
    if isinstance(raw_ov, Mapping):
        merged.update({str(k).strip(): v for k, v in raw_ov.items() if str(k).strip()})
    elif isinstance(raw_ov, (list, tuple)):
        for item in raw_ov:
            if not isinstance(item, str) or "=" not in item:
                continue
            key, _, val = item.partition("=")
            clean_k = key.strip()
            if clean_k:
                parsed = _parse_override_scalar(val)
                merged[clean_k] = parsed
                merged[f"override:{clean_k}"] = parsed
    return merged


def _check_locked_params(
    locked_params: Mapping[str, Any],
    record: Mapping[str, Any],
    effective_defaults: Mapping[str, Any],
    effective_flags: Mapping[str, str],
) -> list[str]:
    violations: list[str] = []
    run_id = str(record.get("run_id") or "")
    raw_params = record.get("params") if isinstance(record.get("params"), Mapping) else {}
    run_params = _flatten_overrides(raw_params) if "overrides" in raw_params else raw_params
    extra_args = record.get("extra_args") if isinstance(record.get("extra_args"), list) else []
    command = record.get("command") if isinstance(record.get("command"), list) else []
    for key, expected in locked_params.items():
        if key in run_params:
            actual, present = run_params[key], True
        elif key in effective_defaults:
            actual, present = effective_defaults[key], True
        else:
            actual, present = None, False
        if not present or not _param_values_equal(actual, expected):
            violations.append(f"Locked param '{key}' violated in '{run_id}': expected {expected!r}, got {actual!r}.")
            continue
        flag_sets = _flag_variants_for_param(str(key), effective_flags.get(str(key)))
        extra_err = _check_extra_args_smuggling(run_id, str(key), flag_sets[0], flag_sets[1], extra_args)
        if extra_err is not None:
            violations.append(extra_err)
            continue
        cmd_err = _check_command_smuggling(run_id, str(key), expected, flag_sets, command)
        if cmd_err is not None:
            violations.append(cmd_err)
    return violations


def _split_basenames(paths: Sequence[Any] | None) -> set[str]:
    names: set[str] = set()
    for raw in paths or ():
        text = str(raw).strip().replace("\\", "/").lstrip("/")
        if text:
            names.add(text.rsplit("/", 1)[-1])
    return names


def _fingerprint_applies_to_scope(
    key: str,
    split_scope: tuple[str, Mapping[str, Sequence[Any]]] | None,
    path_hint: str | None = None,
) -> bool:
    if split_scope is None:
        return True
    role, split = split_scope
    if not role or not isinstance(split, Mapping):
        return True
    train_names = _split_basenames(split.get("train"))
    holdout_names = _split_basenames(split.get("holdout"))
    bases = {
        raw.strip().replace("\\", "/").lstrip("/").rsplit("/", 1)[-1]
        for raw in (key, path_hint or "")
        if raw and raw.strip()
    }
    if role in ("baseline", "search") and bool(bases & (holdout_names - train_names)):
        return False
    if role in ("holdout_baseline", "holdout_best") and bool(bases & (train_names - holdout_names)):
        return False
    return True


def _check_single_run_invariants(
    invariants: Mapping[str, Any],
    workspace_root: Path,
    record: Mapping[str, Any],
    tool_defaults: Mapping[str, Mapping[str, Any]] | None,
    tool_param_flags: Mapping[str, Mapping[str, str]] | None,
    split_scope: tuple[str, Mapping[str, Sequence[Any]]] | None = None,
) -> list[str]:
    violations: list[str] = []
    run_id = str(record.get("run_id") or "")
    tool_id = str(record.get("tool") or "")
    status, exit_code = record.get("status"), record.get("exit_code")
    if status not in _OK_RUN_STATUSES or exit_code != 0:
        violations.append(f"Run '{run_id}' did not succeed cleanly (status={status!r}, exit_code={exit_code!r}).")
    locked_params = invariants.get("locked_params")
    if isinstance(locked_params, Mapping) and locked_params:
        eff_defaults = tool_defaults.get(tool_id, {}) if isinstance(tool_defaults, Mapping) else {}
        eff_flags = tool_param_flags.get(tool_id, {}) if isinstance(tool_param_flags, Mapping) else {}
        violations.extend(_check_locked_params(locked_params, record, eff_defaults, eff_flags))
    max_duration = invariants.get("max_duration_s")
    if isinstance(max_duration, (int, float)) and not isinstance(max_duration, bool):
        duration = record.get("duration_s")
        if not isinstance(duration, (int, float)) or isinstance(duration, bool) or duration > max_duration:
            violations.append(f"Run '{run_id}' exceeded max_duration_s ({duration!r} > {max_duration}).")
    fingerprints = invariants.get("input_fingerprints")
    fp_paths = invariants.get("input_fingerprint_paths") if isinstance(invariants.get("input_fingerprint_paths"), Mapping) else {}
    if isinstance(fingerprints, Mapping) and fingerprints:
        run_inputs = extract_input_paths(record.get("inputs") if isinstance(record.get("inputs"), Mapping) else {})
        for key, expected_hash in fingerprints.items():
            hint = str(fp_paths.get(key) or "") or None
            if not _fingerprint_applies_to_scope(str(key), split_scope, hint):
                continue
            err = _check_input_fingerprint(str(key), str(expected_hash), workspace_root, run_inputs, hint)
            if err is not None:
                violations.append(err)
    return violations


def _collect_lineage_state(
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
    tool_defaults: Mapping[str, Mapping[str, Any]] | None,
    tool_param_flags: Mapping[str, Mapping[str, str]] | None,
) -> tuple[list[str], dict[str, Any], dict[str, Any], dict[str, str], dict[str, list[str]], float]:
    violations: list[str] = []
    merged_params: dict[str, Any] = {}
    merged_defaults: dict[str, Any] = {}
    merged_flags: dict[str, str] = {}
    merged_inputs: dict[str, list[str]] = {}
    total_dur = 0.0
    for _, rec in run_records:
        rid, tid = str(rec.get("run_id") or ""), str(rec.get("tool") or "")
        if rec.get("status") not in _OK_RUN_STATUSES or rec.get("exit_code") != 0:
            violations.append(f"Run '{rid}' did not succeed cleanly (status={rec.get('status')!r}, exit_code={rec.get('exit_code')!r}).")
        dur = rec.get("duration_s")
        if isinstance(dur, (int, float)) and not isinstance(dur, bool):
            total_dur += float(dur)
        raw_p = rec.get("params") if isinstance(rec.get("params"), Mapping) else {}
        merged_params.update(_flatten_overrides(raw_p) if "overrides" in raw_p else raw_p)
        if isinstance(tool_defaults, Mapping) and isinstance(tool_defaults.get(tid), Mapping):
            merged_defaults.update(tool_defaults[tid])
        if isinstance(tool_param_flags, Mapping) and isinstance(tool_param_flags.get(tid), Mapping):
            merged_flags.update(tool_param_flags[tid])
        for k, paths in extract_input_paths(rec.get("inputs") if isinstance(rec.get("inputs"), Mapping) else {}).items():
            merged_inputs.setdefault(k, []).extend(paths)
    return violations, merged_params, merged_defaults, merged_flags, merged_inputs, total_dur


def _check_lineage_invariants(
    invariants: Mapping[str, Any],
    workspace_root: Path,
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
    tool_defaults: Mapping[str, Mapping[str, Any]] | None,
    tool_param_flags: Mapping[str, Mapping[str, str]] | None,
    split_scope: tuple[str, Mapping[str, Sequence[Any]]] | None,
) -> list[str]:
    """Check invariants across a multi-tool provenance chain (every step must succeed; locked params matched across chain)."""
    violations, merged_params, merged_defaults, merged_flags, merged_inputs, total_dur = _collect_lineage_state(
        run_records, tool_defaults, tool_param_flags
    )
    locked = invariants.get("locked_params")
    if isinstance(locked, Mapping) and locked:
        synth = {
            "run_id": "+".join(str(r.get("run_id") or "") for _, r in run_records),
            "params": merged_params,
            "extra_args": [a for _, r in run_records for a in (r.get("extra_args") or [])],
            "command": [],
        }
        violations.extend(_check_locked_params(locked, synth, merged_defaults, merged_flags))
    max_dur = invariants.get("max_duration_s")
    if isinstance(max_dur, (int, float)) and not isinstance(max_dur, bool) and total_dur > max_dur:
        violations.append(f"Chained run duration {total_dur:.2f}s exceeded max_duration_s={max_dur}.")
    fps = invariants.get("input_fingerprints")
    fp_paths = invariants.get("input_fingerprint_paths") if isinstance(invariants.get("input_fingerprint_paths"), Mapping) else {}
    if isinstance(fps, Mapping) and fps:
        for key, expected_hash in fps.items():
            hint = str(fp_paths.get(key) or "") or None
            if not _fingerprint_applies_to_scope(str(key), split_scope, hint):
                continue
            err = _check_input_fingerprint(str(key), str(expected_hash), workspace_root, merged_inputs, hint)
            if err is not None:
                violations.append(err)
    return violations


def verify_invariants(
    invariants: Mapping[str, Any],
    workspace_root: Path,
    run_records: Sequence[tuple[Path, Mapping[str, Any]]],
    *,
    tool_defaults: Mapping[str, Mapping[str, Any]] | None = None,
    tool_param_flags: Mapping[str, Mapping[str, str]] | None = None,
    split_scope: tuple[str, Mapping[str, Sequence[Any]]] | None = None,
) -> list[str]:
    """Fail-closed invariant check across all run records belonging to a trial."""
    if not run_records:
        return ["No run records available for invariant verification."]
    distinct_tools = {str(r.get("tool") or "").strip() for _, r in run_records if str(r.get("tool") or "").strip()}
    if len(distinct_tools) > 1:
        return _check_lineage_invariants(invariants, workspace_root, run_records, tool_defaults, tool_param_flags, split_scope)
    violations: list[str] = []
    for _, record in run_records:
        violations.extend(
            _check_single_run_invariants(
                invariants, workspace_root, record, tool_defaults, tool_param_flags, split_scope
            )
        )
    return violations
