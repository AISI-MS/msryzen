"""L2 production launch helpers: strict localhost CORS, API URL resolution, and thin langgraph.json generation."""
from __future__ import annotations

import argparse
import os
import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..utils import write_json_atomic
from .settings import get_data_dir

DEFAULT_API_HOST = "127.0.0.1"
DEFAULT_API_PORT = 18980
DEFAULT_API_URL = f"http://{DEFAULT_API_HOST}:{DEFAULT_API_PORT}"
DEFAULT_EXPOSE_HEADERS: tuple[str, ...] = (
    "x-pagination-total",
    "x-pagination-next",
    "content-location",
    "location",
    "deprecation",
    "link",
)
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})
_WILDCARD_BIND_HOSTS: frozenset[str] = frozenset({"0.0.0.0", "::", "[::]"})


def _has_control_chars(value: str) -> bool:
    return any(ch in value for ch in ("\x00", "\r", "\n"))


def _validate_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError(f"Port must be an integer between 1 and 65535, got {port!r}.")
    return port


def _parse_port_str(raw: str, label: str) -> int:
    cleaned = raw.strip()
    if not cleaned.isdigit():
        raise ValueError(f"{label} must be a valid TCP port number, got {raw!r}.")
    return _validate_port(int(cleaned))


def validate_cors_origin(raw: str) -> str:
    """Validate and normalize a single strict localhost CORS origin (fail-closed, never wildcard)."""
    if not isinstance(raw, str):
        raise ValueError("CORS origin must be a string.")
    cleaned = raw.strip()
    if not cleaned or "*" in cleaned or _has_control_chars(cleaned):
        raise ValueError(f"Invalid or wildcard CORS origin: {raw!r}.")
    parsed = urllib.parse.urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"CORS origin must be an http:// or https:// origin: {raw!r}.")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"CORS origin must not include userinfo: {raw!r}.")
    if parsed.path or parsed.query or parsed.fragment:
        raise ValueError(f"CORS origin must not include path, query, or fragment: {raw!r}.")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(f"CORS origin host must be localhost/127.0.0.1/::1, got {host!r}.")
    if parsed.netloc.endswith(":"):
        raise ValueError(f"CORS origin has empty port: {raw!r}.")
    # Accessing .port validates the numeric range and rejects malformed port suffixes.
    port = parsed.port
    if port is not None and port == 0:
        raise ValueError(f"CORS origin port must be between 1 and 65535: {raw!r}.")
    return f"{scheme}://{parsed.netloc.lower()}"


def validate_cors_origins(origins: Sequence[str]) -> list[str]:
    """Validate a non-empty sequence of localhost CORS origins, deduplicating while preserving order."""
    if isinstance(origins, (str, bytes)) or not origins:
        raise ValueError("At least one localhost CORS origin is required.")
    normalized: list[str] = []
    seen: set[str] = set()
    for item in origins:
        origin = validate_cors_origin(item)
        if origin not in seen:
            seen.add(origin)
            normalized.append(origin)
    return normalized


def parse_cors_origins(raw: str) -> list[str]:
    """Parse a comma-separated MSRYZEN_CORS_ORIGINS value into strict localhost origins."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("MSRYZEN_CORS_ORIGINS must contain at least one localhost origin.")
    parts = [part.strip() for part in raw.split(",")]
    if any(not part for part in parts):
        raise ValueError(f"MSRYZEN_CORS_ORIGINS contains an empty entry: {raw!r}.")
    return validate_cors_origins(parts)


def resolve_cors_origins(
    *,
    port: int | None = None,
    env: Mapping[str, str] | None = None,
) -> list[str]:
    """Resolve strict localhost CORS origins from MSRYZEN_CORS_ORIGINS or the active local port."""
    source = os.environ if env is None else env
    raw_origins = source.get("MSRYZEN_CORS_ORIGINS")
    if raw_origins is not None and raw_origins != "":
        return parse_cors_origins(raw_origins)
    if port is not None:
        effective_port = _validate_port(port)
    elif source.get("MSRYZEN_PORT", "").strip():
        effective_port = _parse_port_str(source["MSRYZEN_PORT"], "MSRYZEN_PORT")
    else:
        effective_port = DEFAULT_API_PORT
    return [f"http://127.0.0.1:{effective_port}", f"http://localhost:{effective_port}"]


def _validate_http_url(raw: str, label: str) -> str:
    cleaned = raw.strip().rstrip("/")
    if not cleaned or _has_control_chars(cleaned):
        raise ValueError(f"{label} must be a non-empty http:// or https:// URL.")
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{label} must be an http:// or https:// URL, got {raw!r}.")
    return cleaned


def resolve_api_url(*, env: Mapping[str, str] | None = None) -> str:
    """Resolve the local Agent Server callback URL for background worker notifications."""
    source = os.environ if env is None else env
    explicit = source.get("MSRYZEN_API_URL", "").strip()
    if explicit:
        return _validate_http_url(explicit, "MSRYZEN_API_URL")
    lg_url = source.get("LANGGRAPH_API_URL", "").strip()
    if lg_url:
        return _validate_http_url(lg_url, "LANGGRAPH_API_URL")
    raw_port = source.get("MSRYZEN_PORT", "").strip()
    if raw_port:
        port = _parse_port_str(raw_port, "MSRYZEN_PORT")
        raw_host = source.get("MSRYZEN_HOST", "").strip() or DEFAULT_API_HOST
        host = DEFAULT_API_HOST if raw_host in _WILDCARD_BIND_HOSTS else raw_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return _validate_http_url(f"http://{host}:{port}", "MSRYZEN_HOST")
    return DEFAULT_API_URL


def build_thin_langgraph_config(
    repo_root: Path,
    *,
    cors_origins: Sequence[str] | None = None,
    port: int | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build a thin langgraph.json payload referencing the read-only install dir via absolute POSIX paths."""
    agent_dir = (repo_root.resolve() / "agent").resolve()
    agent_entry = agent_dir / "agent.py"
    webapp_entry = agent_dir / "webapp.py"
    if not agent_entry.is_file():
        raise FileNotFoundError(f"Agent entrypoint not found: {agent_entry}")
    if not webapp_entry.is_file():
        raise FileNotFoundError(f"Webapp entrypoint not found: {webapp_entry}")

    origins = (
        validate_cors_origins(cors_origins)
        if cors_origins is not None
        else resolve_cors_origins(port=port, env=env)
    )
    # Forward-slash POSIX paths keep langgraph_api's '/' path check working on both Linux and Windows.
    return {
        "dependencies": [agent_dir.as_posix()],
        "graphs": {"deepagent": f"{agent_entry.as_posix()}:make_agent"},
        "http": {
            "app": f"{webapp_entry.as_posix()}:app",
            "cors": {
                "allow_origins": origins,
                "allow_methods": ["*"],
                "allow_headers": ["*"],
                "allow_credentials": True,
                "expose_headers": list(DEFAULT_EXPOSE_HEADERS),
            },
        },
        "python_version": "3.12",
    }


def write_thin_langgraph_config(
    repo_root: Path,
    *,
    data_dir: Path | None = None,
    cors_origins: Sequence[str] | None = None,
    port: int | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Atomically write thin langgraph.json into MSRYZEN_DATA_DIR so core.sqlite stays out of the install dir."""
    target_dir = (data_dir.expanduser().resolve() if data_dir is not None else get_data_dir(repo_root, env=env))
    payload = build_thin_langgraph_config(repo_root, cors_origins=cors_origins, port=port, env=env)
    dest = target_dir / "langgraph.json"
    write_json_atomic(dest, payload)
    return dest


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint generating thin langgraph.json inside MSRYZEN_DATA_DIR."""
    parser = argparse.ArgumentParser(prog="python -m msryzen.runtime.launch")
    parser.add_argument("--root", type=Path, default=_default_repo_root(), help="Read-only repository/install root.")
    parser.add_argument("--data-dir", type=Path, default=None, help="Override target MSRYZEN_DATA_DIR.")
    parser.add_argument("--port", type=int, default=None, help="Active server port for default localhost CORS.")
    parser.add_argument("--cors-origins", type=str, default=None, help="Comma-separated localhost CORS origins.")
    args = parser.parse_args(argv)
    origins = parse_cors_origins(args.cors_origins) if args.cors_origins is not None else None
    written = write_thin_langgraph_config(
        args.root,
        data_dir=args.data_dir,
        cors_origins=origins,
        port=args.port,
    )
    print(written)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
