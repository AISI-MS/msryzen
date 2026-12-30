#!/usr/bin/env python3
"""Summarize TopPIC proteoform TSV tables (row counts, unique proteins, scope)."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, TextIO

ACCESSION = "Protein accession"
PROTEOFORM = "Proteoform"


class InvalidHeader(ValueError):
    """Raised when the TopPIC TSV header cannot be located."""


def _find_header(file: TextIO) -> list[str]:
    for line in file:
        if line.startswith("Data file name\t"):
            columns = line.rstrip("\r\n").split("\t")
            if ACCESSION in columns and PROTEOFORM in columns:
                return columns
    raise InvalidHeader("required TopPIC table header ('Data file name\\t...') not found")


def summarize_table(path: Path) -> dict[str, Any]:
    """Parse a TopPIC proteoform TSV file and return summary counts."""
    with path.open(encoding="utf-8-sig", newline="") as file:
        columns = _find_header(file)
        q_columns = [name for name in columns if name.endswith("Q-value")]
        count = 0
        forms: set[tuple[str, str]] = set()
        placeholders = bool(q_columns)
        reader = csv.DictReader(file, fieldnames=columns, delimiter="\t", quoting=csv.QUOTE_NONE)
        for row in reader:
            accession = (row.get(ACCESSION) or "").strip()
            if not accession:
                continue
            form = (row.get(PROTEOFORM) or "").strip()
            count += 1
            forms.add((accession, form))
            placeholders = placeholders and all((row.get(name) or "").strip() == "-" for name in q_columns)
    proteins = {accession for accession, _ in forms}
    scope = "evalue_cutoff" if (count > 0 and placeholders) else "as_exported"
    return {
        "table": str(path),
        "proteoforms": count,
        "unique_proteoforms": len(forms),
        "proteins": len(proteins),
        "scope": scope,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tables", type=Path, nargs="+", required=True, help="TopPIC proteoform TSV file(s).")
    args = parser.parse_args(argv)
    results = []
    for path in args.tables:
        if not path.is_file():
            print(json.dumps({"ok": False, "error_code": "FILE_NOT_FOUND", "message": f"File not found: {path}"}))
            return 1
        try:
            results.append(summarize_table(path))
        except (InvalidHeader, OSError, UnicodeError, csv.Error) as exc:
            print(json.dumps({"ok": False, "error_code": "INVALID_TABLE", "message": f"{path}: {exc}"}))
            return 1
    print(json.dumps({"ok": True, "samples": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
