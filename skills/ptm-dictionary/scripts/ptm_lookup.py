#!/usr/bin/env python3
"""Offline Unimod PTM dictionary lookup, mass-shift reverse search, and TopPIC mod-table formatter."""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any

_DEFAULT_TABLE_PATH = Path(__file__).resolve().parent.parent / "data" / "unimod_curated.json"
_DEFAULT_FULL_TABLE_PATH = Path(__file__).resolve().parent.parent / "data" / "unimod_full.json"
_AMINO_ACIDS = frozenset("ARNDCEQGHILKMFPSTWYV")
_PTM_POSITIONS = frozenset({"any", "N-term", "C-term"})
_DECIMAL_RE = re.compile(r"-?[0-9]+(?:\.[0-9]{1,6})?")
_UNIMOD_QUERY_RE = re.compile(r"^(?:unimod[:\s_-]*)?(\d+)$", re.IGNORECASE)
_EXACT_CURATED_HIT_DA = 0.005
_EXACT_FALLBACK_WINDOW_DA = 0.008
_DEFAULT_FALLBACK_LIMIT = 8


class PTMLookupError(ValueError):
    """Structured offline PTM lookup error carrying a stable error code."""

    def __init__(self, message: str, *, code: str = "PTM_ERROR") -> None:
        super().__init__(message)
        self.code = code


@lru_cache(maxsize=4)
def load_dictionary(path: Path | None = None) -> dict[str, Any]:
    """Load and validate the curated offline Unimod JSON dictionary."""
    target = (path or _DEFAULT_TABLE_PATH).resolve()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PTMLookupError(f"Failed to read PTM dictionary at {target}: {exc}", code="DICTIONARY_BROKEN") from exc
    if not isinstance(data, dict) or not isinstance(data.get("ptms"), list):
        raise PTMLookupError("PTM dictionary missing 'ptms' list.", code="DICTIONARY_BROKEN")
    return data


@lru_cache(maxsize=4)
def load_full_dictionary(path: Path | None = None) -> dict[str, Any]:
    """Load the static full offline Unimod snapshot used as tier-2 fallback."""
    if path is None and not _DEFAULT_FULL_TABLE_PATH.is_file():
        return {"version": None, "count": 0, "ptms": []}
    target = (path or _DEFAULT_FULL_TABLE_PATH).resolve()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PTMLookupError(f"Failed to read full Unimod snapshot at {target}: {exc}", code="DICTIONARY_BROKEN") from exc
    if not isinstance(data, dict) or not isinstance(data.get("ptms"), list):
        raise PTMLookupError("Full Unimod snapshot missing 'ptms' list.", code="DICTIONARY_BROKEN")
    return data


def _normalize_residue(residue: str | None) -> str | None:
    if residue is None:
        return None
    cleaned = residue.strip().upper()
    if not cleaned:
        return None
    if len(cleaned) != 1 or cleaned not in _AMINO_ACIDS:
        raise PTMLookupError(f"Residue must be a standard single-letter amino acid, got {residue!r}.", code="INVALID_ARGUMENT")
    return cleaned


def _matches_residue_filter(entry: dict[str, Any], residue: str | None, n_term: bool) -> bool:
    spec = list(entry.get("residue_specificity") or [])
    if n_term and not (entry.get("n_term_only") or any(s.startswith("N-term") for s in spec)):
        return False
    if residue is None:
        return True
    accepted = {residue, f"N-term {residue}", f"C-term {residue}"}
    if residue == "C":
        accepted.add("C-C")
    if n_term:
        accepted.add("N-term-any")
    return any(tok in accepted for tok in spec)


def _modifications_for_sites(
    name: str,
    mass: float,
    sites: Iterable[str],
    *,
    unimod_id: int = -1,
    n_term_only: bool = False,
) -> list[dict[str, Any]]:
    by_position: dict[str, str] = {}
    for raw_token in sites:
        token = raw_token.strip()
        if token == "C-C":
            raise PTMLookupError("Paired disulfide (C-C) cannot be formatted as a single-site TopPIC row.", code="UNREPRESENTABLE_PTM")
        residues, position = token, "N-term" if n_term_only else "any"
        for terminal in ("N-term", "C-term"):
            if token in (terminal, f"{terminal}-any"):
                residues, position = "*", terminal
            elif token.startswith(f"{terminal} "):
                residues, position = token[len(terminal) + 1 :].strip(), terminal
        prev = by_position.get(position, "")
        by_position[position] = "*" if "*" in (prev, residues) else "".join(dict.fromkeys(prev + residues))
    clean_name = re.sub(r"[,#\r\n]+", " ", name).strip()
    return [
        {
            "name": f"{clean_name} {pos}" if len(by_position) > 1 else clean_name,
            "mass": float(mass),
            "residues": res,
            "position": pos,
            "unimod_id": int(unimod_id),
        }
        for pos, res in by_position.items()
    ]


def _validate_toppic_row(name: str, mass_str: str, residues: str, position: str) -> None:
    if not name.strip() or not residues:
        raise PTMLookupError("TopPIC modification row has empty name or residues.", code="INVALID_FORMAT")
    if position not in _PTM_POSITIONS:
        raise PTMLookupError(f"Invalid TopPIC position {position!r}.", code="INVALID_FORMAT")
    if residues == "*" and position == "any":
        raise PTMLookupError("Wildcard '*' is only valid with N-term or C-term.", code="INVALID_FORMAT")
    if residues != "*" and any(ch not in _AMINO_ACIDS for ch in residues):
        raise PTMLookupError(f"Invalid residue specification {residues!r}.", code="INVALID_FORMAT")
    if not _DECIMAL_RE.fullmatch(mass_str):
        raise PTMLookupError(f"Invalid decimal mass {mass_str!r}.", code="INVALID_FORMAT")


def format_toppic_rows(modifications: Iterable[dict[str, Any]]) -> str:
    """Render verified TopPIC 5-column modification rows (name,mass,residues,position,unimod_id)."""
    lines: list[str] = []
    seen: set[str] = set()
    for item in modifications:
        base_name = str(item["name"]).strip()
        unique, suffix = base_name, 2
        while unique in seen:
            unique = f"{base_name} {suffix}"
            suffix += 1
        seen.add(unique)
        mass_str = f"{float(item['mass']):.6f}".rstrip("0").rstrip(".")
        residues = str(item["residues"])
        position = str(item["position"])
        _validate_toppic_row(unique, mass_str, residues, position)
        lines.append(f"{unique},{mass_str},{residues},{position},{int(item['unimod_id'])}")
    return "\n".join(lines) + ("\n" if lines else "")


def _default_entry_sites(entry: dict[str, Any]) -> list[str]:
    primary = [s for s in entry.get("primary_specificity") or [] if s != "C-C"]
    if primary:
        return primary
    return [s for s in entry.get("residue_specificity") or [] if s != "C-C"]


def _toppic_lines_for_entry(entry: dict[str, Any]) -> list[str]:
    sites = _default_entry_sites(entry)
    if not sites:
        return []
    mods = _modifications_for_sites(
        str(entry["name_en"]),
        float(entry["delta_mass"]),
        sites,
        unimod_id=int(entry.get("unimod_id", -1)),
        n_term_only=bool(entry.get("n_term_only")),
    )
    rendered = format_toppic_rows(mods)
    return [line for line in rendered.splitlines() if line]


def _format_entry(entry: dict[str, Any], *, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": entry["id"],
        "unimod_id": entry.get("unimod_id"),
        "name_en": entry["name_en"],
        "name_cn": entry.get("name_cn", ""),
        "aliases": list(entry.get("aliases") or []),
        "formula": entry.get("formula", ""),
        "delta_mass": float(entry["delta_mass"]),
        "residue_specificity": list(entry.get("residue_specificity") or []),
        "n_term_only": bool(entry.get("n_term_only")),
        "ambiguity_with": list(entry.get("ambiguity_with") or []),
        "ambiguity_note": str(entry.get("ambiguity_note") or ""),
        "ms_role": str(entry.get("ms_role") or entry.get("classification") or ""),
        "description_cn": str(entry.get("description_cn") or ""),
        "toppic_rows": _toppic_lines_for_entry(entry),
    }
    if extra:
        payload.update(extra)
    return payload


def _entry_search_tokens(entry: dict[str, Any]) -> list[str]:
    return [
        str(entry.get("id", "")).lower(),
        str(entry.get("name_en", "")).lower(),
        str(entry.get("name_cn", "")).lower(),
        *(str(alias).lower() for alias in entry.get("aliases") or []),
    ]


def _name_match_rank(entry: dict[str, Any], needle: str, unimod_query: int | None) -> int | None:
    if unimod_query is not None and entry.get("unimod_id") == unimod_query:
        return 0
    tokens = _entry_search_tokens(entry)
    if any(tok == needle for tok in tokens):
        return 0
    if any(tok.startswith(needle) for tok in tokens):
        return 1
    return 2 if any(needle in tok for tok in tokens) else None


def _search_entries_by_name(
    entries: list[dict[str, Any]],
    needle: str,
    unimod_id: int | None,
    res_filter: str | None,
    n_term: bool,
) -> list[dict[str, Any]]:
    ranked: list[tuple[int, int, str, dict[str, Any]]] = []
    for entry in entries:
        if not _matches_residue_filter(entry, res_filter, n_term):
            continue
        rank = _name_match_rank(entry, needle, unimod_id)
        if rank is None:
            continue
        prio = int(entry.get("priority_rank", 0))
        ranked.append((rank, prio, str(entry["id"]), _format_entry(entry)))
    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in ranked]


def lookup_by_name(
    query: str,
    *,
    residue: str | None = None,
    n_term: bool = False,
    path: Path | None = None,
    include_full: bool = False,
) -> dict[str, Any]:
    """Look up exact monoisotopic mass by PTM name, alias, ID, or Unimod ID (two-tier offline)."""
    cleaned = query.strip()
    if not cleaned:
        raise PTMLookupError("PTM query cannot be empty.", code="INVALID_ARGUMENT")
    res_filter = _normalize_residue(residue)
    needle = cleaned.lower()
    unimod_match = _UNIMOD_QUERY_RE.fullmatch(cleaned)
    unimod_id = int(unimod_match.group(1)) if unimod_match else None

    curated = _search_entries_by_name(load_dictionary(path)["ptms"], needle, unimod_id, res_filter, n_term)
    tier = "curated"
    matches = curated
    if path is None and (include_full or not curated):
        full_hits = _search_entries_by_name(load_full_dictionary()["ptms"], needle, unimod_id, res_filter, n_term)
        seen_ids = {m["id"] for m in curated}
        extra = [m for m in full_hits if m["id"] not in seen_ids][:_DEFAULT_FALLBACK_LIMIT]
        if extra:
            tier = "curated+unimod_full" if curated else "unimod_full_fallback"
            matches = [*curated, *extra]
    return {
        "mode": "name",
        "tier": tier,
        "query": cleaned,
        "residue": res_filter,
        "n_term": n_term,
        "count": len(matches),
        "matches": matches,
    }


def _evaluate_mass_candidate(
    delta_mass: float,
    cand_mass: float,
    *,
    tol_da: float | None,
    tol_ppm: float | None,
    ref_mass: float | None,
) -> tuple[float, float] | None:
    if cand_mass == 0:
        return None
    diff_da = delta_mass - cand_mass
    ppm_vs_shift = diff_da / abs(cand_mass) * 1e6
    if tol_da is not None:
        return (diff_da, ppm_vs_shift) if abs(diff_da) <= tol_da else None
    assert tol_ppm is not None
    if ref_mass is not None:
        da_window = abs(ref_mass) * tol_ppm / 1e6
        ppm_vs_ref = diff_da / abs(ref_mass) * 1e6
        return (diff_da, ppm_vs_ref) if abs(diff_da) <= da_window else None
    return (diff_da, ppm_vs_shift) if abs(ppm_vs_shift) <= tol_ppm else None


def _require_positive(value: float | None, name: str, code: str) -> None:
    if value is not None and value <= 0:
        raise PTMLookupError(f"{name} must be positive, got {value}.", code=code)


def _validate_mass_query(
    tol_da: float | None,
    tol_ppm: float | None,
    ref_mass: float | None,
    residue: str | None,
) -> tuple[float | None, float | None, str | None]:
    if tol_da is not None and tol_ppm is not None:
        raise PTMLookupError("Specify either --tol-da or --tol-ppm, not both.", code="INVALID_TOLERANCE")
    effective_da = 0.05 if (tol_da is None and tol_ppm is None) else tol_da
    _require_positive(effective_da, "tol_da", "INVALID_TOLERANCE")
    _require_positive(tol_ppm, "tol_ppm", "INVALID_TOLERANCE")
    _require_positive(ref_mass, "ref_mass", "INVALID_ARGUMENT")
    return effective_da, tol_ppm, _normalize_residue(residue)


def _search_entries_by_mass(
    entries: list[dict[str, Any]],
    delta_mass: float,
    *,
    tol_da: float | None,
    tol_ppm: float | None,
    ref_mass: float | None,
    filters: tuple[str | None, bool],
) -> list[dict[str, Any]]:
    res_filter, n_term = filters
    candidates: list[dict[str, Any]] = []
    for entry in entries:
        # Exclude genetic AA point substitutions from mass-shift PTM reverse lookup.
        if entry.get("classification") == "AA substitution":
            continue
        if not _matches_residue_filter(entry, res_filter, n_term):
            continue
        matched = _evaluate_mass_candidate(
            delta_mass,
            float(entry["delta_mass"]),
            tol_da=tol_da,
            tol_ppm=tol_ppm,
            ref_mass=ref_mass,
        )
        if matched is None:
            continue
        diff_da, ppm = matched
        extra: dict[str, Any] = {"delta_da": round(diff_da, 6), "ppm_offset": round(ppm, 3)}
        if "priority_rank" in entry:
            extra["priority_rank"] = int(entry["priority_rank"])
        candidates.append(_format_entry(entry, extra=extra))
    candidates.sort(key=lambda item: (int(abs(item["delta_da"]) > _EXACT_CURATED_HIT_DA), int(item.get("priority_rank", 0)), abs(item["delta_da"]), item["id"]))
    return candidates


def _fallback_sort_key(item: dict[str, Any]) -> tuple[float, int, int, str]:
    is_delta_stub = int(str(item.get("name_en") or "").startswith("Delta:"))
    return (abs(item["delta_da"]), int(item.get("priority_rank", 0)), is_delta_stub, item["id"])


def _merge_mass_fallback(
    curated: list[dict[str, Any]],
    delta_mass: float,
    *,
    tol_da: float | None,
    tol_ppm: float | None,
    ref_mass: float | None,
    filters: tuple[str | None, bool],
) -> tuple[str, list[dict[str, Any]]]:
    best_err = min((abs(item["delta_da"]) for item in curated), default=float("inf"))
    if curated and best_err <= _EXACT_CURATED_HIT_DA:
        return "curated", curated
    # Trigger tier-2 fallback when tier-1 misses completely or lacks an exact (<5 mDa) mass hit.
    fb_tol_da = min(tol_da, _EXACT_FALLBACK_WINDOW_DA) if (curated and tol_da is not None) else tol_da
    full_hits = _search_entries_by_mass(
        load_full_dictionary()["ptms"],
        delta_mass,
        tol_da=fb_tol_da,
        tol_ppm=tol_ppm,
        ref_mass=ref_mass,
        filters=filters,
    )
    curated_uids = {m.get("unimod_id") for m in curated}
    extra = [m for m in full_hits if m.get("unimod_id") not in curated_uids][:_DEFAULT_FALLBACK_LIMIT]
    if not extra:
        return "curated", curated
    tier = "curated+unimod_full_fallback" if curated else "unimod_full_fallback"
    return tier, sorted([*curated, *extra], key=_fallback_sort_key)


def lookup_by_mass(
    delta_mass: float,
    *,
    tol_da: float | None = None,
    tol_ppm: float | None = None,
    ref_mass: float | None = None,
    residue: str | None = None,
    n_term: bool = False,
) -> dict[str, Any]:
    """Reverse-search candidate PTMs by observed Δm with automatic full-Unimod fallback."""
    tol_da, tol_ppm, res_filter = _validate_mass_query(tol_da, tol_ppm, ref_mass, residue)
    filters = (res_filter, n_term)
    curated = _search_entries_by_mass(
        load_dictionary()["ptms"],
        delta_mass,
        tol_da=tol_da,
        tol_ppm=tol_ppm,
        ref_mass=ref_mass,
        filters=filters,
    )
    curated.sort(key=lambda item: (abs(item["delta_da"]), item["id"]))
    tier, matches = _merge_mass_fallback(
        curated, delta_mass, tol_da=tol_da, tol_ppm=tol_ppm, ref_mass=ref_mass, filters=filters
    )
    return {
        "mode": "mass",
        "tier": tier,
        "delta_mass": delta_mass,
        "tolerance_da": tol_da,
        "tolerance_ppm": tol_ppm,
        "ref_mass": ref_mass,
        "residue": res_filter,
        "n_term": n_term,
        "count": len(matches),
        "matches": matches,
    }


def search_full_mass(
    delta_mass: float,
    *,
    tol_da: float | None = None,
    tol_ppm: float | None = None,
    ref_mass: float | None = None,
    residue: str | None = None,
    n_term: bool = False,
) -> dict[str, Any]:
    """Search both curated and full Unimod offline snapshots explicitly without the 5 mDa gate."""
    tol_da, tol_ppm, res_filter = _validate_mass_query(tol_da, tol_ppm, ref_mass, residue)
    filters = (res_filter, n_term)
    curated = _search_entries_by_mass(
        load_dictionary()["ptms"], delta_mass, tol_da=tol_da, tol_ppm=tol_ppm, ref_mass=ref_mass, filters=filters
    )
    full_hits = _search_entries_by_mass(
        load_full_dictionary()["ptms"], delta_mass, tol_da=tol_da, tol_ppm=tol_ppm, ref_mass=ref_mass, filters=filters
    )
    curated_uid_sites: dict[int, set[str]] = {}
    for item in curated:
        uid = int(item.get("unimod_id") or -1)
        if uid > 0:
            curated_uid_sites.setdefault(uid, set()).update(item.get("residue_specificity") or [])
    seen = {m["id"] for m in curated}
    extra: list[dict[str, Any]] = []
    for item in full_hits:
        if item["id"] in seen:
            continue
        uid = int(item.get("unimod_id") or -1)
        if uid > 0 and uid in curated_uid_sites and set(item.get("residue_specificity") or []).issubset(curated_uid_sites[uid]):
            continue
        extra.append(item)
        if len(extra) >= 20:
            break
    merged = [*curated, *extra]
    merged.sort(key=_fallback_sort_key)
    return {
        "mode": "mass",
        "tier": "curated+unimod_full",
        "delta_mass": delta_mass,
        "tolerance_da": tol_da,
        "tolerance_ppm": tol_ppm,
        "ref_mass": ref_mass,
        "residue": res_filter,
        "n_term": n_term,
        "count": len(merged),
        "matches": merged,
    }


def _parse_scoped_ptm_id(raw_id: str) -> tuple[str, str | None]:
    if "@" not in raw_id:
        return raw_id, None
    base, site = raw_id.split("@", 1)
    base, site = base.strip(), site.strip()
    if not base or not site:
        raise PTMLookupError(f"Invalid scoped PTM id {raw_id!r}.", code="INVALID_SITE")
    return base, site


_TERM_ALIASES = {
    "n-term": "N-term-any",
    "n-term-any": "N-term-any",
    "nterm": "N-term-any",
    "c-term": "C-term-any",
    "c-term-any": "C-term-any",
    "cterm": "C-term-any",
}


def _normalize_site_override(site_override: str) -> str:
    lowered = site_override.lower()
    if lowered in _TERM_ALIASES:
        return _TERM_ALIASES[lowered]
    return site_override.upper() if len(site_override) == 1 else site_override


def _resolve_scoped_sites(entry: dict[str, Any], site_override: str | None) -> list[str]:
    if site_override is None:
        return _default_entry_sites(entry)
    allowed = list(entry.get("residue_specificity") or [])
    norm = _normalize_site_override(site_override)
    if norm in allowed:
        return [norm]
    if norm in ("N-term-any", "C-term-any"):
        prefix = norm.removesuffix("-any")
        matched = [s for s in allowed if s.startswith(prefix)]
        if matched:
            return matched
    raise PTMLookupError(
        f"Site {site_override!r} is not valid for {entry['id']!r}; allowed: {allowed}",
        code="INVALID_SITE",
    )


def _select_format_ids(
    data: dict[str, Any],
    ptm_ids: list[str] | None,
    scenario: str | None,
) -> tuple[list[str], dict[str, Any] | None]:
    if not scenario:
        selected = [pid.strip() for pid in (ptm_ids or []) if pid.strip()]
        if not selected:
            raise PTMLookupError("Provide --ids or --scenario.", code="INVALID_ARGUMENT")
        return selected, None
    scenarios = data.get("scenarios") or {}
    if scenario not in scenarios:
        raise PTMLookupError(f"Unknown scenario {scenario!r}; allowed: {sorted(scenarios.keys())}", code="UNKNOWN_SCENARIO")
    meta = scenarios[scenario]
    selected = list(meta.get("variable_ptm_ids") or [])
    if not selected:
        raise PTMLookupError(f"Scenario {scenario!r} has no variable_ptm_ids.", code="INVALID_ARGUMENT")
    return selected, meta


def _filter_rows_by_positions(
    raw_pid: str,
    rows: list[dict[str, Any]],
    allowed_pos: set[str] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    if allowed_pos is None:
        return rows, None
    kept = [r for r in rows if str(r["position"]) in allowed_pos]
    dropped = sorted({str(r["position"]) for r in rows if str(r["position"]) not in allowed_pos})
    if not dropped:
        return kept, None
    return kept, {
        "id": raw_pid,
        "code": "UNSUPPORTED_POSITION",
        "partial": bool(kept),
        "reason": f"Positions {dropped} unsupported by engine; allowed: {sorted(allowed_pos)}.",
    }


def _collect_format_rows(
    selected_ids: list[str],
    by_id: dict[str, dict[str, Any]],
    full_by_id: dict[str, dict[str, Any]],
    allowed_positions: Iterable[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    allowed_pos = {str(p).strip() for p in allowed_positions if str(p).strip()} if allowed_positions is not None else None
    modifications: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for raw_pid in selected_ids:
        base_id, site_override = _parse_scoped_ptm_id(raw_pid)
        entry = by_id.get(base_id) or full_by_id.get(base_id)
        if entry is None:
            raise PTMLookupError(f"Unknown PTM id {raw_pid!r}.", code="UNKNOWN_PTM")
        sites = _resolve_scoped_sites(entry, site_override)
        if not sites:
            skipped.append({"id": raw_pid, "code": "UNREPRESENTABLE_PTM", "reason": "Paired C-C linkage cannot be written as a single-site row."})
            continue
        rows = _modifications_for_sites(
            str(entry["name_en"]),
            float(entry["delta_mass"]),
            sites,
            unimod_id=int(entry.get("unimod_id", -1)),
            n_term_only=bool(entry.get("n_term_only")),
        )
        kept, skip_rec = _filter_rows_by_positions(raw_pid, rows, allowed_pos)
        if skip_rec is not None:
            skipped.append(skip_rec)
        modifications.extend(kept)
    return modifications, skipped


def _dedup_and_expand_rows(
    modifications: list[dict[str, Any]],
    *,
    expand_per_residue: bool = False,
) -> tuple[list[dict[str, Any]], list[tuple[int, str, str]]]:
    """Deduplicate by canonical (unimod_id, residue, position) and optionally expand multi-site rows."""
    seen: set[tuple[int, str, str] | tuple[str, float, str, str]] = set()
    canonical_keys: list[tuple[int, str, str]] = []
    out: list[dict[str, Any]] = []
    for item in modifications:
        pos = str(item["position"])
        uid = int(item["unimod_id"])
        mass = float(item["mass"])
        res_raw = str(item["residues"])
        atoms = ["*"] if res_raw == "*" else [ch for ch in res_raw.upper() if ch.isalpha()]
        kept_atoms: list[str] = []
        for atom in atoms:
            dedup_key = (uid, atom, pos) if uid >= 0 else (str(item["name"]), round(mass, 6), atom, pos)
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            kept_atoms.append(atom)
            if uid >= 0:
                canonical_keys.append((uid, atom, pos))
        if not kept_atoms:
            continue
        if expand_per_residue and pos == "any" and len(kept_atoms) > 1:
            for atom in kept_atoms:
                out.append({**item, "name": f"{item['name']}_{atom}", "residues": atom})
        else:
            out.append({**item, "residues": "*" if "*" in kept_atoms else "".join(kept_atoms)})
    return out, sorted(set(canonical_keys))


def resolve_canonical_keys(
    ptm_ids: Iterable[str],
    *,
    path: Path | None = None,
    allowed_positions: Iterable[str] | None = None,
) -> list[tuple[int, str, str]]:
    """Resolve arbitrary PTM IDs or aliases into sorted canonical (unimod_id, residue, position) tuples."""
    data = load_dictionary(path)
    selected_ids, _ = _select_format_ids(data, list(ptm_ids), None)
    by_id = {entry["id"]: entry for entry in data["ptms"]}
    full_by_id = {entry["id"]: entry for entry in load_full_dictionary()["ptms"]} if path is None else {}
    modifications, _ = _collect_format_rows(selected_ids, by_id, full_by_id, allowed_positions)
    _, canonical_keys = _dedup_and_expand_rows(modifications, expand_per_residue=True)
    return canonical_keys


def format_mod_table(
    *,
    ptm_ids: list[str] | None = None,
    scenario: str | None = None,
    path: Path | None = None,
    allowed_positions: Iterable[str] | None = None,
    expand_per_residue: bool = False,
) -> dict[str, Any]:
    """Generate a verified TopPIC 5-column modification table from curated or full-Unimod IDs."""
    data = load_dictionary(path)
    selected_ids, scenario_meta = _select_format_ids(data, ptm_ids, scenario)
    by_id = {entry["id"]: entry for entry in data["ptms"]}
    full_by_id = {entry["id"]: entry for entry in load_full_dictionary()["ptms"]} if path is None else {}
    raw_mods, skipped = _collect_format_rows(selected_ids, by_id, full_by_id, allowed_positions)
    modifications, canonical_keys = _dedup_and_expand_rows(raw_mods, expand_per_residue=expand_per_residue)
    table_text = format_toppic_rows(modifications)
    result: dict[str, Any] = {
        "mode": "format",
        "ptm_ids": selected_ids,
        "toppic_table": table_text,
        "row_count": len([ln for ln in table_text.splitlines() if ln.strip()]),
        "canonical_keys": [list(key) for key in canonical_keys],
        "skipped": skipped,
    }
    if scenario_meta is not None:
        result["scenario"] = {
            "id": scenario,
            "name_cn": scenario_meta.get("name_cn"),
            "fixed_mod": scenario_meta.get("fixed_mod"),
            "num_shift": scenario_meta.get("num_shift"),
            "variable_ptm_num": scenario_meta.get("variable_ptm_num"),
            "rationale_cn": scenario_meta.get("rationale_cn"),
            "caveats": list(scenario_meta.get("caveats") or []),
        }
    return result


def list_entries(path: Path | None = None) -> dict[str, Any]:
    """Return a concise catalog of curated Unimod PTMs, scenarios, and full-snapshot count."""
    data = load_dictionary(path)
    full_count = int(load_full_dictionary().get("count", 0)) if path is None else 0
    items = [
        {
            "id": p["id"],
            "unimod_id": p.get("unimod_id"),
            "name_en": p["name_en"],
            "name_cn": p.get("name_cn", ""),
            "delta_mass": float(p["delta_mass"]),
            "residue_specificity": list(p.get("residue_specificity") or []),
        }
        for p in data["ptms"]
    ]
    return {
        "mode": "list",
        "version": data.get("version"),
        "count": len(items),
        "full_unimod_count": full_count,
        "ptms": items,
        "scenarios": sorted((data.get("scenarios") or {}).keys()),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_name = sub.add_parser("name", help="Look up exact monoisotopic mass by PTM name, alias, or Unimod ID.")
    p_name.add_argument("query", help="PTM name, alias, ID, or Unimod ID (e.g. phospho, 磷酸化, UNIMOD:21).")
    p_name.add_argument("--residue", default=None, help="Filter by single-letter amino acid residue (e.g. K, S, C).")
    p_name.add_argument("--n-term", action="store_true", help="Restrict to N-terminal modifications.")
    p_name.add_argument("--full", action="store_true", help="Include full offline Unimod snapshot matches even when curated hits exist.")
    p_name.add_argument("--json", action="store_true", help="Emit deterministic JSON output.")

    p_mass = sub.add_parser("mass", help="Reverse-search candidate PTMs by observed Δm (Da or ppm tolerance).")
    p_mass.add_argument("delta_mass", type=float, help="Observed monoisotopic mass shift in Daltons (e.g. 79.966 or -17.0265).")
    p_mass.add_argument("--tol-da", type=float, default=None, help="Absolute mass tolerance in Daltons (default 0.05 if neither flag set).")
    p_mass.add_argument("--tol-ppm", type=float, default=None, help="Relative tolerance in ppm (vs PTM mass, or vs --ref-mass if given).")
    p_mass.add_argument("--ref-mass", type=float, default=None, help="Optional precursor/protein mass (Da) for ppm window calculation.")
    p_mass.add_argument("--residue", default=None, help="Filter by single-letter amino acid residue.")
    p_mass.add_argument("--n-term", action="store_true", help="Restrict to N-terminal modifications.")
    p_mass.add_argument("--full", action="store_true", help="Always query both curated and full offline Unimod snapshots.")
    p_mass.add_argument("--json", action="store_true", help="Emit deterministic JSON output.")

    p_fmt = sub.add_parser("format", help="Format TopPIC 5-column modification rows from PTM IDs or a scenario.")
    p_fmt.add_argument("--ids", default=None, help="Comma-separated PTM IDs (supports optional @RESIDUE scoping, e.g. unimod_1342_iodotmt6plex@C).")
    p_fmt.add_argument("--scenario", default=None, help="Curated scenario preset name.")
    p_fmt.add_argument("--allowed-positions", default=None, help="Optional comma-separated engine-supported positions (e.g. 'any').")
    p_fmt.add_argument("--expand-per-residue", action="store_true", help="Emit one row per amino acid residue for per-site attribution and complexity counting.")
    p_fmt.add_argument("--json", action="store_true", help="Emit deterministic JSON output.")

    p_list = sub.add_parser("list", help="List all curated Unimod PTMs and scenarios.")
    p_list.add_argument("--json", action="store_true", help="Emit deterministic JSON output.")
    return parser


def _dispatch(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "name":
        return lookup_by_name(args.query, residue=args.residue, n_term=args.n_term, include_full=args.full)
    if args.command == "mass":
        fn = search_full_mass if args.full else lookup_by_mass
        return fn(
            args.delta_mass,
            tol_da=args.tol_da,
            tol_ppm=args.tol_ppm,
            ref_mass=args.ref_mass,
            residue=args.residue,
            n_term=args.n_term,
        )
    if args.command == "format":
        ids = [part.strip() for part in args.ids.split(",") if part.strip()] if args.ids else None
        pos = [part.strip() for part in args.allowed_positions.split(",") if part.strip()] if args.allowed_positions else None
        return format_mod_table(
            ptm_ids=ids,
            scenario=args.scenario,
            allowed_positions=pos,
            expand_per_residue=bool(args.expand_per_residue),
        )
    return list_entries()


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning exit code 0 on success and 1 on structured error."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        result = _dispatch(args)
    except PTMLookupError as exc:
        print(json.dumps({"ok": False, "error_code": exc.code, "message": str(exc)}, indent=2, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
