#!/usr/bin/env python3
"""Zero-dependency UniProt REST CLI for search, annotation fetch, and FASTA download."""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

_BASE_URL = "https://rest.uniprot.org"
_VALID_DATABASES: frozenset[str] = frozenset({"uniprotkb", "uniparc", "uniref"})
_ACCESSION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
_FASTA_MAX_BYTES = 256 * 1024 * 1024
_CHUNK_BYTES = 65536
_ERROR_BODY_CHARS = 600
_USER_AGENT = "MSRyzen-UniProt/1.0"


class UniProtError(RuntimeError):
    """Structured UniProt CLI error carrying a stable machine-readable code."""

    def __init__(self, message: str, *, code: str = "UNIPROT_ERROR") -> None:
        super().__init__(message)
        self.code = code


def validate_database(database: str) -> str:
    """Validate and normalize the UniProt target database name."""
    db = database.strip().lower()
    if db not in _VALID_DATABASES:
        allowed = ", ".join(sorted(_VALID_DATABASES))
        raise UniProtError(f"Unsupported database {database!r}; expected one of: {allowed}", code="INVALID_ARGUMENT")
    return db


def validate_accession(accession: str) -> str:
    """Validate an accession token before interpolating it into a REST path."""
    cleaned = accession.strip()
    if not cleaned or not _ACCESSION_RE.fullmatch(cleaned) or ".." in cleaned:
        raise UniProtError(f"Invalid UniProt accession: {accession!r}", code="INVALID_ARGUMENT")
    return cleaned


def build_query(
    query: str | None = None,
    *,
    organism: str | None = None,
    reviewed: bool = False,
    gene: str | None = None,
) -> str:
    """Compose a UniProt query string from raw query text and structured filters."""
    parts: list[str] = []
    if query and query.strip():
        parts.append(f"({query.strip()})" if any((organism, reviewed, gene)) else query.strip())
    if organism and organism.strip():
        org = organism.strip()
        if org.isdigit():
            parts.append(f"organism_id:{org}")
        else:
            escaped = org.replace('"', "")
            parts.append(f'organism_name:"{escaped}"')
    if gene and gene.strip():
        escaped_gene = gene.strip().replace('"', "")
        parts.append(f"gene:{escaped_gene}")
    if reviewed:
        parts.append("reviewed:true")
    composed = " AND ".join(parts).strip()
    if not composed:
        raise UniProtError("Provide --query, --organism, --gene, or --reviewed.", code="INVALID_ARGUMENT")
    return composed


def _assert_uniprot_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.netloc != "rest.uniprot.org":
        raise UniProtError("Refusing non-UniProt URL.", code="INVALID_ARGUMENT")


def _http_error(action: str, exc: urllib.error.HTTPError) -> UniProtError:
    raw = exc.read(_ERROR_BODY_CHARS + 64).decode("utf-8", errors="replace").strip()
    body = raw[:_ERROR_BODY_CHARS] + ("..." if len(raw) > _ERROR_BODY_CHARS else "")
    suffix = f" — {body}" if body else ""
    return UniProtError(f"UniProt {action} failed (HTTP {exc.code}){suffix}", code="UPSTREAM_ERROR")


def _open_url(url: str, *, timeout: float, accept: str | None = None) -> Any:
    _assert_uniprot_url(url)
    headers = {"User-Agent": _USER_AGENT}
    if accept:
        headers["Accept"] = accept
    req = urllib.request.Request(url, headers=headers, method="GET")
    # Fixed https://rest.uniprot.org host verified above.
    return urllib.request.urlopen(req, timeout=timeout)


def _get_json(url: str, *, action: str, timeout: float) -> tuple[dict[str, Any], dict[str, str]]:
    try:
        with _open_url(url, timeout=timeout, accept="application/json") as resp:
            headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raise _http_error(action, exc) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UniProtError(f"UniProt {action} request failed: {exc}", code="NETWORK_ERROR") from exc
    try:
        parsed = json.loads(body) if body else {}
    except json.JSONDecodeError as exc:
        raise UniProtError(f"UniProt {action} returned invalid JSON: {exc}", code="UPSTREAM_ERROR") from exc
    if not isinstance(parsed, dict):
        raise UniProtError(f"UniProt {action} returned unexpected JSON shape.", code="UPSTREAM_ERROR")
    return parsed, headers


def _extract_protein_name(entry: dict[str, Any]) -> str | None:
    desc = entry.get("proteinDescription")
    if not isinstance(desc, dict):
        return None
    rec = desc.get("recommendedName")
    if isinstance(rec, dict):
        full = rec.get("fullName")
        if isinstance(full, dict) and full.get("value"):
            return str(full["value"])
    submitted = desc.get("submissionNames")
    if isinstance(submitted, list) and submitted and isinstance(submitted[0], dict):
        full = submitted[0].get("fullName")
        if isinstance(full, dict) and full.get("value"):
            return str(full["value"])
    return None


def _summarize_entry(entry: dict[str, Any]) -> dict[str, Any]:
    genes: list[str] = []
    for item in entry.get("genes") or []:
        if isinstance(item, dict) and isinstance(item.get("geneName"), dict):
            val = item["geneName"].get("value")
            if val:
                genes.append(str(val))
    org = entry.get("organism") if isinstance(entry.get("organism"), dict) else {}
    seq = entry.get("sequence") if isinstance(entry.get("sequence"), dict) else {}
    entry_type = str(entry.get("entryType") or "")
    return {
        "accession": entry.get("primaryAccession") or entry.get("uniParcId") or entry.get("id"),
        "id": entry.get("uniProtkbId") or entry.get("id"),
        "reviewed": "Swiss-Prot" in entry_type,
        "entry_type": entry_type or None,
        "protein_name": _extract_protein_name(entry),
        "genes": genes,
        "organism": org.get("scientificName"),
        "taxonomy_id": org.get("taxonId"),
        "length": seq.get("length"),
        "mass": seq.get("molWeight"),
    }


def search_uniprot(
    query: str,
    *,
    database: str = "uniprotkb",
    limit: int = 10,
    fields: list[str] | None = None,
    raw: bool = False,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Search UniProt and return a bounded JSON page of entries."""
    db = validate_database(database)
    if not query.strip():
        raise UniProtError("Query cannot be empty.", code="INVALID_ARGUMENT")
    if limit < 1 or limit > 100:
        raise UniProtError("Limit must be between 1 and 100.", code="INVALID_ARGUMENT")
    params: dict[str, str] = {"query": query, "format": "json", "size": str(limit)}
    if fields:
        params["fields"] = ",".join(fields)
    url = f"{_BASE_URL}/{db}/search?{urllib.parse.urlencode(params)}"
    data, headers = _get_json(url, action="search", timeout=timeout)
    entries = [r for r in data.get("results") or [] if isinstance(r, dict)]
    total_raw = headers.get("x-total-results")
    total = int(total_raw) if total_raw and total_raw.isdigit() else None
    results = entries if (raw or fields) else [_summarize_entry(e) for e in entries]
    return {
        "database": db,
        "query": query,
        "total": total,
        "returned": len(results),
        "results": results,
    }


def _fetch_single_record(db: str, accession: str, timeout: float) -> dict[str, Any] | None:
    encoded = urllib.parse.quote(accession, safe="")
    url = f"{_BASE_URL}/{db}/{encoded}.json"
    try:
        data, _ = _get_json(url, action=f"fetch {accession}", timeout=timeout)
        return data
    except UniProtError as exc:
        if "HTTP 404" in str(exc) or "HTTP 400" in str(exc):
            return None
        raise


def fetch_proteins(
    accessions: list[str],
    *,
    database: str = "uniprotkb",
    fields: list[str] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Fetch UniProt JSON annotations by one or more accession IDs."""
    db = validate_database(database)
    clean_ids = [validate_accession(acc) for acc in accessions if acc and acc.strip()]
    if not clean_ids:
        raise UniProtError("Provide at least one UniProt accession.", code="INVALID_ARGUMENT")
    if fields:
        acc_expr = f"accession:{clean_ids[0]}" if len(clean_ids) == 1 else f"accession:({' OR '.join(clean_ids)})"
        searched = search_uniprot(acc_expr, database=db, limit=min(100, len(clean_ids)), fields=fields, raw=True, timeout=timeout)
        results = searched["results"]
    else:
        results = [rec for acc in clean_ids if (rec := _fetch_single_record(db, acc, timeout)) is not None]
    found_keys = {
        str(r.get("primaryAccession") or r.get("uniParcId") or r.get("id") or "")
        for r in results
        if isinstance(r, dict)
    }
    failed_ids = [acc for acc in clean_ids if acc not in found_keys]
    return {
        "database": db,
        "requested": len(clean_ids),
        "found": len(results),
        "failed_ids": failed_ids,
        "results": results,
    }


@dataclass(slots=True)
class _FastaWriterState:
    target: BinaryIO
    size: int = 0
    count: int = 0
    first_seen: bool = False
    previous: bytes = b""

    def write(self, data: bytes) -> None:
        if not data:
            return
        self.size += len(data)
        if self.size > _FASTA_MAX_BYTES:
            raise UniProtError("FASTA download exceeds 256 MiB limit.", code="FASTA_TOO_LARGE")
        self.count += (self.previous + data).count(b"\n>")
        if not self.first_seen:
            first = data.lstrip(b" \t\r\n\v\f")
            if first:
                self.first_seen = True
                if first[:1] != b">":
                    raise UniProtError("UniProt response is not valid FASTA (missing initial '>').", code="INVALID_FASTA")
                idx = len(data) - len(first)
                before = data[idx - 1 : idx] if idx else self.previous
                if before != b"\n":
                    self.count += 1
        self.target.write(data)
        self.previous = data[-1:]


def _stream_fasta(resp: Any, target: BinaryIO) -> tuple[int, int]:
    state = _FastaWriterState(target=target)
    prefix = b""
    while len(prefix) < 2:
        chunk = resp.read(_CHUNK_BYTES)
        if not chunk:
            break
        prefix += chunk
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if prefix.startswith(b"\x1f\x8b") else None

    def consume(raw: bytes) -> None:
        if decoder is None:
            state.write(raw)
            return
        pending = raw
        while pending:
            limit = min(_CHUNK_BYTES, _FASTA_MAX_BYTES - state.size + 1)
            state.write(decoder.decompress(pending, limit))
            pending = decoder.unconsumed_tail

    consume(prefix)
    while True:
        chunk = resp.read(_CHUNK_BYTES)
        if not chunk:
            break
        consume(chunk)
    if decoder is not None:
        if not decoder.eof:
            raise UniProtError("Compressed UniProt FASTA stream was truncated.", code="INVALID_FASTA")
        state.write(decoder.flush())
    if not state.first_seen or state.count == 0:
        raise UniProtError("UniProt returned an empty FASTA result.", code="EMPTY_FASTA")
    return state.count, state.size


def download_fasta(
    query: str,
    output_path: Path,
    *,
    database: str = "uniprotkb",
    include_isoforms: bool = False,
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Stream a UniProt FASTA response to a temporary file and atomically replace output_path."""
    db = validate_database(database)
    if not query.strip():
        raise UniProtError("Query cannot be empty.", code="INVALID_ARGUMENT")
    params: dict[str, str] = {"compressed": "true", "format": "fasta", "query": query}
    if include_isoforms:
        params["includeIsoform"] = "true"
    url = f"{_BASE_URL}/{db}/stream?{urllib.parse.urlencode(params)}"
    dest = Path(output_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            with _open_url(url, timeout=timeout) as resp:
                entry_count, total_bytes = _stream_fasta(resp, handle)
            handle.flush()
        os.replace(tmp_path, dest)
        tmp_path = None
    except urllib.error.HTTPError as exc:
        raise _http_error("FASTA download", exc) from exc
    except (urllib.error.URLError, TimeoutError, OSError, zlib.error) as exc:
        raise UniProtError(f"UniProt FASTA download failed: {exc}", code="NETWORK_ERROR") from exc
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return {
        "database": db,
        "query": query,
        "fasta_path": str(dest.resolve()),
        "entry_count": entry_count,
        "bytes": total_bytes,
    }


def _default_fasta_output(organism: str | None, reviewed: bool, query: str) -> Path:
    stem_raw = organism or query
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", stem_raw).strip("_").lower()[:40] or "uniprot"
    suffix = "_reviewed" if reviewed else ""
    return Path("data") / f"uniprot_{slug}{suffix}.fasta"


def _parse_fields(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    fields = [part.strip() for part in raw.split(",") if part.strip()]
    return fields or None


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_search = sub.add_parser("search", help="Search UniProt entries.")
    p_search.add_argument("--query", default=None, help="Raw UniProt query expression.")
    p_search.add_argument("--organism", default=None, help="Organism taxonomy ID (e.g. 9606) or scientific name.")
    p_search.add_argument("--gene", default=None, help="Gene symbol filter.")
    p_search.add_argument("--reviewed", action="store_true", help="Restrict to Swiss-Prot reviewed entries.")
    p_search.add_argument("--database", default="uniprotkb", help="Target database: uniprotkb, uniparc, or uniref.")
    p_search.add_argument("--limit", type=int, default=10, help="Result count (1-100).")
    p_search.add_argument("--fields", default=None, help="Comma-separated UniProt return fields.")
    p_search.add_argument("--raw", action="store_true", help="Return full UniProt JSON objects instead of summaries.")
    p_search.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds.")
    p_search.add_argument("--json", action="store_true", help="Emit deterministic JSON output.")

    p_fetch = sub.add_parser("fetch", help="Fetch UniProt annotation JSON by accession.")
    p_fetch.add_argument("accessions", nargs="+", help="One or more UniProt accession IDs.")
    p_fetch.add_argument("--database", default="uniprotkb", help="Target database: uniprotkb, uniparc, or uniref.")
    p_fetch.add_argument("--fields", default=None, help="Comma-separated UniProt return fields.")
    p_fetch.add_argument("--timeout", type=float, default=30.0, help="HTTP timeout in seconds.")
    p_fetch.add_argument("--json", action="store_true", help="Emit deterministic JSON output.")

    p_dl = sub.add_parser("download-fasta", aliases=["fasta"], help="Download FASTA sequences to disk.")
    p_dl.add_argument("--query", default=None, help="Raw UniProt query expression.")
    p_dl.add_argument("--organism", default=None, help="Organism taxonomy ID (e.g. 9606) or scientific name.")
    p_dl.add_argument("--gene", default=None, help="Gene symbol filter.")
    p_dl.add_argument("--reviewed", action="store_true", help="Restrict to Swiss-Prot reviewed entries.")
    p_dl.add_argument("--isoforms", action="store_true", help="Include canonical isoform sequences.")
    p_dl.add_argument("--database", default="uniprotkb", help="Target database: uniprotkb, uniparc, or uniref.")
    p_dl.add_argument("-o", "--output", type=Path, default=None, help="Destination .fasta path (defaults under data/).")
    p_dl.add_argument("--timeout", type=float, default=120.0, help="HTTP timeout in seconds.")
    p_dl.add_argument("--json", action="store_true", help="Emit deterministic JSON output.")
    return parser


def _dispatch(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "search":
        query = build_query(args.query, organism=args.organism, reviewed=args.reviewed, gene=args.gene)
        return search_uniprot(
            query,
            database=args.database,
            limit=args.limit,
            fields=_parse_fields(args.fields),
            raw=args.raw,
            timeout=args.timeout,
        )
    if args.command == "fetch":
        return fetch_proteins(
            args.accessions,
            database=args.database,
            fields=_parse_fields(args.fields),
            timeout=args.timeout,
        )
    query = build_query(args.query, organism=args.organism, reviewed=args.reviewed, gene=args.gene)
    dest = args.output if args.output is not None else _default_fasta_output(args.organism, args.reviewed, query)
    return download_fasta(
        query,
        dest,
        database=args.database,
        include_isoforms=args.isoforms,
        timeout=args.timeout,
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning exit code 0 on success and 1 on structured error."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        result = _dispatch(args)
    except UniProtError as exc:
        print(json.dumps({"ok": False, "error_code": exc.code, "message": str(exc)}, indent=2, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
