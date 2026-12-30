"""L2 MCP server configuration contracts, fail-closed validation, and 0o600 persistence."""
from __future__ import annotations

import logging
import math
import os
import re
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from ..models import _JsonModel
from ..protocol import ProtocolError
from ..utils import read_json, write_json_atomic
from .settings import get_data_dir

logger = logging.getLogger(__name__)

McpTransportKind = Literal["http", "stdio"]
McpServerStatusKind = Literal["connected", "error", "disabled"]

_SCHEMA_VERSION = 1
_DEFAULT_TIMEOUT_S = 15.0
_MIN_TIMEOUT_S = 1.0
_MAX_TIMEOUT_S = 300.0
_MAX_ERROR_CHARS = 400
_SERVER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_UNSAFE_TOOL_CHARS_RE = re.compile(r"[^A-Za-z0-9_-]+")
_AUTH_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")
_MIN_BARE_TOKEN_LEN = 6


@dataclass(frozen=True)
class _SecretFieldSpec:
    label: str
    forbid_key_chars: str
    forbid_val_chars: str
    case_insensitive: bool = False


_HEADERS_SPEC = _SecretFieldSpec("headers", " :\t\r\n\x00", "\r\n\x00", case_insensitive=True)
_ENV_SPEC = _SecretFieldSpec("env", "=\r\n\x00", "\x00", case_insensitive=False)
_ALLOWED_PAYLOAD_KEYS: frozenset[str] = frozenset({
    "transport",
    "url",
    "headers",
    "clear_headers",
    "command",
    "args",
    "env",
    "clear_env",
    "enabled",
    "timeout_s",
})


class McpConfigError(ProtocolError, ValueError):
    """Structured fail-closed validation or lookup error for MCP server configuration."""


class McpToolInfo(_JsonModel):
    """Summary metadata for a single tool discovered from an external MCP server."""

    name: str
    namespaced_name: str
    description: str = ""
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None

    def to_json_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Keep nullable hint fields explicit for consistent client rendering."""
        return self.model_dump(mode="json", exclude_none=exclude_none)


class McpServerConfig(_JsonModel):
    """Persisted configuration for one external MCP server."""

    transport: McpTransportKind
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True
    timeout_s: float = _DEFAULT_TIMEOUT_S


class McpServerView(_JsonModel):
    """Secret-redacted MCP server status and configuration view exposed by L4 routes."""

    name: str
    transport: McpTransportKind
    enabled: bool
    timeout_s: float
    url: str | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    header_keys: list[str] = Field(default_factory=list)
    env_keys: list[str] = Field(default_factory=list)
    has_headers: bool = False
    has_env: bool = False
    status: McpServerStatusKind = "disabled"
    error_message: str | None = None
    last_checked_at: str | None = None
    tools: list[McpToolInfo] = Field(default_factory=list)

    def to_json_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Keep nullable view fields explicit for predictable JSON deserialization."""
        return self.model_dump(mode="json", exclude_none=exclude_none)


class McpSummary(_JsonModel):
    """Aggregate counts across all configured MCP servers."""

    total: int = 0
    connected: int = 0
    error: int = 0
    disabled: int = 0
    tool_count: int = 0


class McpServersOverview(_JsonModel):
    """Top-level payload returned by GET /extensions/mcp."""

    servers: list[McpServerView] = Field(default_factory=list)
    summary: McpSummary = Field(default_factory=McpSummary)

    def to_json_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Serialize servers and summary with explicit nullable fields."""
        return self.model_dump(mode="json", exclude_none=exclude_none)


class McpTestResult(_JsonModel):
    """Ephemeral connectivity probe result returned by POST /extensions/mcp/{name}/test."""

    ok: bool
    status: Literal["connected", "error"]
    tools: list[McpToolInfo] = Field(default_factory=list)
    error_message: str | None = None
    latency_ms: int = 0

    def to_json_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Keep error_message explicit when null."""
        return self.model_dump(mode="json", exclude_none=exclude_none)


def mcp_servers_path(root: Path) -> Path:
    """Return the persisted mcp_servers.json path under MSRYZEN_DATA_DIR."""
    return get_data_dir(root) / "mcp_servers.json"


def _restrict_secret_permissions(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        path.chmod(0o600)
    except OSError as exc:
        logger.warning("Failed to restrict permissions on %s to 0o600: %s", path, exc)


def validate_mcp_server_name(name: str) -> str:
    """Validate and return an MCP server identifier matching ^[a-z0-9][a-z0-9_-]{0,47}$ without '__'."""
    # Reject '__' because it is the delimiter between server and tool in mcp_<server>__<tool>.
    if not isinstance(name, str) or not _SERVER_NAME_RE.fullmatch(name) or "__" in name:
        raise McpConfigError(
            "INVALID_MCP_NAME",
            f"Invalid MCP server name {name!r}.",
            "Use 1-48 lowercase ASCII letters, digits, '_' or '-', starting with a letter or digit, without '__'.",
        )
    return name


def assign_namespaced_names(server_name: str, raw_names: Sequence[str]) -> list[str]:
    """Assign deterministic collision-proof mcp_<server>__<tool> names for one server."""
    used: set[str] = set()
    assigned: list[str] = []
    for raw in raw_names:
        cleaned = _UNSAFE_TOOL_CHARS_RE.sub("_", str(raw or "")).strip("_") or "tool"
        base = f"mcp_{server_name}__{cleaned}"
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}_{suffix}"
            suffix += 1
        used.add(candidate)
        assigned.append(candidate)
    return assigned


def _has_control_chars(value: str) -> bool:
    return any(ch in value for ch in ("\x00", "\r", "\n"))


def _validate_timeout(raw: Any) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise McpConfigError("INVALID_MCP_CONFIG", "timeout_s must be a number.", "Provide a value between 1 and 300.")
    val = float(raw)
    if not math.isfinite(val) or val < _MIN_TIMEOUT_S or val > _MAX_TIMEOUT_S:
        raise McpConfigError(
            "INVALID_MCP_CONFIG",
            f"timeout_s must be between {_MIN_TIMEOUT_S:g} and {_MAX_TIMEOUT_S:g} seconds.",
            "Adjust timeout_s to a valid range.",
        )
    return val


def _validate_http_url(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise McpConfigError("INVALID_MCP_CONFIG", "HTTP MCP server requires a non-empty url.", "Provide an http(s) URL.")
    cleaned = raw.strip()
    if any(not ch.isprintable() or ch.isspace() for ch in cleaned):
        raise McpConfigError("INVALID_MCP_CONFIG", "MCP url contains disallowed whitespace or control characters.", "Fix url.")
    try:
        parsed = urllib.parse.urlparse(cleaned)
        port = parsed.port
    except ValueError as exc:
        raise McpConfigError("INVALID_MCP_CONFIG", f"MCP url has an invalid port: {exc}", "Fix url port.") from None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.netloc.endswith(":"):
        raise McpConfigError("INVALID_MCP_CONFIG", "MCP url must be a valid http:// or https:// URL.", "Fix url.")
    if port is not None and not (0 < port <= 65535):
        raise McpConfigError("INVALID_MCP_CONFIG", "MCP url port must be between 1 and 65535.", "Fix url port.")
    if parsed.username is not None or parsed.password is not None:
        raise McpConfigError(
            "INVALID_MCP_CONFIG",
            "MCP url must not contain embedded username or password credentials.",
            "Pass authentication tokens via headers instead of embedding credentials in the URL.",
        )
    return cleaned


def _validate_secret_key(key: Any, *, field_label: str, forbid_chars: str) -> str:
    if not isinstance(key, str) or not key.strip():
        raise McpConfigError("INVALID_MCP_CONFIG", f"{field_label} keys must be non-empty strings.", f"Fix {field_label}.")
    cleaned = key.strip()
    if any(not ch.isprintable() or ch in forbid_chars for ch in cleaned):
        raise McpConfigError("INVALID_MCP_CONFIG", f"Invalid {field_label} key {key!r}.", f"Fix {field_label} keys.")
    return cleaned


def _pop_matching_keys(target: dict[str, str], key: str, *, case_insensitive: bool) -> None:
    if not case_insensitive:
        target.pop(key, None)
        return
    needle = key.lower()
    for existing_key in [k for k in target if k.lower() == needle]:
        del target[existing_key]


def _lookup_existing_key(existing: Mapping[str, str], key: str, *, case_insensitive: bool) -> str | None:
    if not case_insensitive:
        return key if key in existing else None
    needle = key.lower()
    return next((k for k in existing if k.lower() == needle), None)


def _merge_secret_mapping(
    raw: Any,
    existing: Mapping[str, str],
    *,
    clear: bool,
    spec: _SecretFieldSpec,
) -> dict[str, str]:
    if not isinstance(clear, bool):
        raise McpConfigError("INVALID_MCP_CONFIG", f"clear_{spec.label} must be a boolean.", "Send true or false.")
    merged = {} if clear else dict(existing)
    if raw is None:
        return merged
    if not isinstance(raw, Mapping):
        raise McpConfigError("INVALID_MCP_CONFIG", f"{spec.label} must be a JSON object.", f"Fix {spec.label}.")
    for raw_key, raw_val in raw.items():
        key = _validate_secret_key(raw_key, field_label=spec.label, forbid_chars=spec.forbid_key_chars)
        _pop_matching_keys(merged, key, case_insensitive=spec.case_insensitive)
        if raw_val is None:
            continue
        if not isinstance(raw_val, str) or any(ch in raw_val for ch in spec.forbid_val_chars):
            raise McpConfigError("INVALID_MCP_CONFIG", f"Invalid value for {spec.label}[{key!r}].", f"Fix {spec.label}.")
        # Empty string preserves an already-stored secret when the edit form submits a redacted placeholder.
        prior_key = None if clear else _lookup_existing_key(existing, key, case_insensitive=spec.case_insensitive)
        if raw_val == "" and prior_key is not None:
            merged[prior_key] = existing[prior_key]
        else:
            merged[key] = raw_val
    return merged


def _validate_stdio_command(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise McpConfigError("INVALID_MCP_CONFIG", "stdio MCP server requires a non-empty command.", "Provide command.")
    cleaned = raw.strip()
    if any(not ch.isprintable() for ch in cleaned) or _has_control_chars(cleaned):
        raise McpConfigError("INVALID_MCP_CONFIG", "stdio command contains disallowed control characters.", "Fix command.")
    return cleaned


def _validate_stdio_args(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise McpConfigError("INVALID_MCP_CONFIG", "stdio args must be a list of strings.", "Pass argv as a list.")
    validated: list[str] = []
    for item in raw:
        if not isinstance(item, str) or _has_control_chars(item):
            raise McpConfigError("INVALID_MCP_CONFIG", "stdio args items must be strings without control characters.", "Fix args.")
        validated.append(item)
    return validated


def _check_payload_keys(payload: Mapping[str, Any]) -> None:
    unknown = sorted(set(payload.keys()) - _ALLOWED_PAYLOAD_KEYS)
    if unknown:
        raise McpConfigError(
            "INVALID_MCP_CONFIG",
            f"Unknown MCP configuration fields: {unknown}.",
            "Remove unsupported keys from the MCP configuration payload.",
        )


def resolve_server_config(
    payload: Mapping[str, Any],
    existing: McpServerConfig | None = None,
) -> McpServerConfig:
    """Validate and merge an incoming MCP server configuration payload fail-closed."""
    if not isinstance(payload, Mapping):
        raise McpConfigError("INVALID_MCP_CONFIG", "MCP configuration must be a JSON object.", "Send a JSON object.")
    _check_payload_keys(payload)
    raw_transport = payload.get("transport", existing.transport if existing is not None else None)
    if raw_transport not in ("http", "stdio"):
        raise McpConfigError("INVALID_MCP_CONFIG", "transport must be 'http' or 'stdio'.", "Set transport to 'http' or 'stdio'.")
    raw_enabled = payload.get("enabled", existing.enabled if existing is not None else True)
    if not isinstance(raw_enabled, bool):
        raise McpConfigError("INVALID_MCP_CONFIG", "enabled must be a boolean.", "Set enabled to true or false.")
    timeout_s = _validate_timeout(payload.get("timeout_s", existing.timeout_s if existing is not None else _DEFAULT_TIMEOUT_S))
    same_transport = existing is not None and existing.transport == raw_transport

    if raw_transport == "http":
        if payload.get("command") or payload.get("args") or payload.get("env"):
            raise McpConfigError("INVALID_MCP_CONFIG", "HTTP transport does not accept command/args/env.", "Remove stdio fields.")
        raw_url = payload.get("url", existing.url if same_transport else None)
        headers = _merge_secret_mapping(
            payload.get("headers"),
            existing.headers if same_transport else {},
            clear=payload.get("clear_headers", False),
            spec=_HEADERS_SPEC,
        )
        return McpServerConfig(transport="http", url=_validate_http_url(raw_url), headers=headers, enabled=raw_enabled, timeout_s=timeout_s)

    if payload.get("url") or payload.get("headers"):
        raise McpConfigError("INVALID_MCP_CONFIG", "stdio transport does not accept url/headers.", "Remove HTTP fields.")
    raw_command = payload.get("command", existing.command if same_transport else None)
    raw_args = payload["args"] if "args" in payload else (list(existing.args) if same_transport else [])
    env = _merge_secret_mapping(
        payload.get("env"),
        existing.env if same_transport else {},
        clear=payload.get("clear_env", False),
        spec=_ENV_SPEC,
    )
    return McpServerConfig(
        transport="stdio",
        command=_validate_stdio_command(raw_command),
        args=_validate_stdio_args(raw_args),
        env=env,
        enabled=raw_enabled,
        timeout_s=timeout_s,
    )


def extract_annotation_hint(annotations: Any, snake: str, camel: str) -> bool | None:
    """Extract a boolean MCP tool annotation supporting both snake_case and camelCase keys."""
    if annotations is None:
        return None
    if isinstance(annotations, Mapping):
        raw = annotations.get(snake) if snake in annotations else annotations.get(camel)
    else:
        raw = getattr(annotations, snake, None)
        if raw is None:
            raw = getattr(annotations, camel, None)
    return raw if isinstance(raw, bool) else None


def build_tool_infos(server_name: str, raw_tools: Sequence[Any]) -> list[McpToolInfo]:
    """Convert raw FastMCP tool descriptors into namespaced McpToolInfo models."""
    namespaced = assign_namespaced_names(server_name, [getattr(t, "name", "") for t in raw_tools])
    infos: list[McpToolInfo] = []
    for raw_tool, ns_name in zip(raw_tools, namespaced, strict=True):
        annotations = getattr(raw_tool, "annotations", None)
        infos.append(
            McpToolInfo(
                name=str(getattr(raw_tool, "name", "")),
                namespaced_name=ns_name,
                description=str(getattr(raw_tool, "description", "") or ""),
                read_only_hint=extract_annotation_hint(annotations, "read_only_hint", "readOnlyHint"),
                destructive_hint=extract_annotation_hint(annotations, "destructive_hint", "destructiveHint"),
            )
        )
    return infos


def _collect_redaction_secrets(cfg: McpServerConfig) -> list[str]:
    secrets: set[str] = set()
    for value in (*cfg.headers.values(), *cfg.env.values()):
        if not isinstance(value, str) or len(value) < 4:
            continue
        secrets.add(value)
        parts = value.strip().split(None, 1)
        if len(parts) == 2 and _AUTH_SCHEME_RE.fullmatch(parts[0]):
            token = parts[1].strip()
            if len(token) >= _MIN_BARE_TOKEN_LEN:
                secrets.add(token)
    return sorted(secrets, key=len, reverse=True)


def sanitize_error_message(exc: BaseException, cfg: McpServerConfig) -> str:
    """Format a bounded single-line MCP error string with all configured secret values redacted."""
    if isinstance(exc, TimeoutError):
        return f"Timed out after {cfg.timeout_s:g}s while connecting to MCP server."
    raw = f"{type(exc).__name__}: {exc}".replace("\r", " ").replace("\n", " ").strip()
    for secret in _collect_redaction_secrets(cfg):
        raw = raw.replace(secret, "[REDACTED]")
    return raw[:_MAX_ERROR_CHARS]


def _serialize_server_config(cfg: McpServerConfig) -> dict[str, Any]:
    if cfg.transport == "http":
        return {"transport": "http", "url": cfg.url, "headers": dict(cfg.headers), "enabled": cfg.enabled, "timeout_s": cfg.timeout_s}
    return {"transport": "stdio", "command": cfg.command, "args": list(cfg.args), "env": dict(cfg.env), "enabled": cfg.enabled, "timeout_s": cfg.timeout_s}


def load_persisted_configs(path: Path) -> dict[str, McpServerConfig]:
    """Load and validate mcp_servers.json, isolating and skipping any corrupted server entry."""
    raw = read_json(path)
    if raw is None:
        return {}
    servers_obj = raw.get("mcpServers")
    if not isinstance(servers_obj, Mapping):
        return {}
    configs: dict[str, McpServerConfig] = {}
    for raw_name, raw_cfg in servers_obj.items():
        try:
            name = validate_mcp_server_name(str(raw_name))
            configs[name] = resolve_server_config(raw_cfg)
        except McpConfigError as exc:
            logger.warning("Skipping invalid MCP server config %r: %s", raw_name, exc.message)
    return configs


def save_persisted_configs(path: Path, configs: Mapping[str, McpServerConfig]) -> None:
    """Atomically write mcp_servers.json with POSIX 0o600 permissions."""
    payload = {
        "schema_version": _SCHEMA_VERSION,
        "mcpServers": {name: _serialize_server_config(cfg) for name, cfg in sorted(configs.items())},
    }
    write_json_atomic(path, payload, mode=0o600)
    _restrict_secret_permissions(path)
