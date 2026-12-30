"""L2 pure-FastMCP live connection pool with single-server fault isolation and sync tool snapshots."""
from __future__ import annotations

import asyncio
import logging
import threading
import time
import urllib.parse
import weakref
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
from fastmcp import Client as FastMCPClient
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

from ..utils import no_bytecode_enabled, now_iso
from .mcp_config import (
    McpConfigError,
    McpServerConfig,
    McpServersOverview,
    McpServerStatusKind,
    McpServerView,
    McpSummary,
    McpTestResult,
    McpToolInfo,
    McpTransportKind,
    assign_namespaced_names,
    build_tool_infos,
    load_persisted_configs,
    mcp_servers_path,
    resolve_server_config,
    sanitize_error_message,
    save_persisted_configs,
    validate_mcp_server_name,
)
from .settings import get_data_dir, notify_settings_changed

logger = logging.getLogger(__name__)

McpToolBuilder = Callable[[str, Any, Sequence[Any]], Awaitable[list[Any]]]

_CLOSE_TIMEOUT_S = 5.0
_LOOPBACK_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost", "::1"})

_TOOL_BUILDER_LOCK = threading.Lock()
_TOOL_BUILDER: McpToolBuilder | None = None
_MANAGERS_LOCK = threading.Lock()
_MANAGERS: dict[tuple[Path, Path], McpManager] = {}


@dataclass
class _ServerRuntimeState:
    status: McpServerStatusKind = "disabled"
    error_message: str | None = None
    last_checked_at: str | None = None
    tools: list[McpToolInfo] = field(default_factory=list)
    client: Any = None
    raw_tools: list[Any] = field(default_factory=list)
    adapted_tools: list[Any] | None = None


def register_mcp_tool_builder(builder: McpToolBuilder) -> None:
    """Register the L3 async adapter converting FastMCP tools into LangChain BaseTools."""
    global _TOOL_BUILDER
    with _TOOL_BUILDER_LOCK:
        _TOOL_BUILDER = builder


def _get_tool_builder() -> McpToolBuilder | None:
    with _TOOL_BUILDER_LOCK:
        return _TOOL_BUILDER


def _is_loopback_url(url: str) -> bool:
    return (urllib.parse.urlparse(url).hostname or "").lower() in _LOOPBACK_HOSTS


def _loopback_httpx_factory(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
    **extra: Any,
) -> httpx2.AsyncClient:
    # Bypass host proxy env vars for loopback endpoints so SOCKS/HTTP proxies never break local MCP servers.
    kwargs: dict[str, Any] = {**extra, "trust_env": False, "timeout": timeout or httpx2.Timeout(30.0, read=300.0)}
    if headers is not None:
        kwargs["headers"] = headers
    if auth is not None:
        kwargs["auth"] = auth
    return httpx2.AsyncClient(**kwargs)


def _build_fastmcp_client(cfg: McpServerConfig, *, keep_alive: bool = True) -> FastMCPClient[Any]:
    if cfg.transport == "http":
        url = cfg.url or ""
        headers = dict(cfg.headers) if cfg.headers else None
        factory = _loopback_httpx_factory if _is_loopback_url(url) else None
        transport: Any = StreamableHttpTransport(url=url, headers=headers, httpx_client_factory=factory)
    else:
        env = dict(cfg.env) if cfg.env else None
        if no_bytecode_enabled():
            env = {"PYTHONDONTWRITEBYTECODE": "1", **(env or {})}
        transport = StdioTransport(command=cfg.command or "", args=list(cfg.args), env=env, keep_alive=keep_alive)
    return FastMCPClient(transport, timeout=cfg.timeout_s, init_timeout=cfg.timeout_s)


async def _safe_close_client(client: Any) -> None:
    if client is None:
        return
    try:
        await asyncio.wait_for(client.close(), timeout=_CLOSE_TIMEOUT_S)
    except Exception:  # isolation point: best-effort cleanup of external MCP client transport
        logger.exception("Error while closing MCP client transport")


def _append_unique_tools(result: list[Any], seen_names: set[str], server_name: str, tools: Sequence[Any]) -> None:
    for tool in tools:
        tool_name = getattr(tool, "name", None)
        if isinstance(tool_name, str) and tool_name in seen_names:
            logger.warning("Skipping duplicate MCP tool name %r from server %r", tool_name, server_name)
            continue
        if isinstance(tool_name, str):
            seen_names.add(tool_name)
        result.append(tool)


class McpManager:
    """Isolated per-server MCP client pool with atomic 0o600 persistence and sync tool snapshots."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._lock = threading.RLock()
        self._configs: dict[str, McpServerConfig] = {}
        self._states: dict[str, _ServerRuntimeState] = {}
        self._generations: dict[str, int] = {}
        self._persist_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )
        self._server_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
            weakref.WeakKeyDictionary()
        )
        self._closed = False
        self._loaded = False

    def _get_persist_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._lock:
            lock = self._persist_locks.get(loop)
            if lock is None:
                lock = asyncio.Lock()
                self._persist_locks[loop] = lock
            return lock

    def _get_server_lock(self, name: str) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        with self._lock:
            per_loop = self._server_locks.get(loop)
            if per_loop is None:
                per_loop = {}
                self._server_locks[loop] = per_loop
            lock = per_loop.get(name)
            if lock is None:
                lock = asyncio.Lock()
                per_loop[name] = lock
            return lock

    def _bump_generation_locked(self, name: str) -> int:
        next_gen = self._generations.get(name, 0) + 1
        self._generations[name] = next_gen
        return next_gen

    def _is_stale_locked(self, name: str, expected_gen: int) -> bool:
        return self._closed or self._generations.get(name, 0) != expected_gen or name not in self._configs

    def _config_path(self) -> Path:
        return mcp_servers_path(self._root)

    def _ensure_loaded_sync(self) -> None:
        with self._lock:
            if self._loaded:
                return
            self._configs = load_persisted_configs(self._config_path())
            for name in self._configs:
                self._states.setdefault(name, _ServerRuntimeState(status="disabled"))
            self._loaded = True

    def _build_view_locked(self, name: str, cfg: McpServerConfig) -> McpServerView:
        state = self._states.get(name) or _ServerRuntimeState(status="disabled")
        status: McpServerStatusKind = "disabled" if not cfg.enabled else state.status
        return McpServerView(
            name=name,
            transport=cfg.transport,
            enabled=cfg.enabled,
            timeout_s=cfg.timeout_s,
            url=cfg.url if cfg.transport == "http" else None,
            command=cfg.command if cfg.transport == "stdio" else None,
            args=list(cfg.args) if cfg.transport == "stdio" else [],
            header_keys=sorted(cfg.headers.keys()),
            env_keys=sorted(cfg.env.keys()),
            has_headers=bool(cfg.headers),
            has_env=bool(cfg.env),
            status=status,
            error_message=None if status == "disabled" else state.error_message,
            last_checked_at=state.last_checked_at,
            tools=[] if status != "connected" else list(state.tools),
        )

    def list_overview(self) -> McpServersOverview:
        """Return redacted views and summary counts for all configured MCP servers."""
        self._ensure_loaded_sync()
        with self._lock:
            views = [self._build_view_locked(name, cfg) for name, cfg in sorted(self._configs.items())]
        summary = McpSummary(
            total=len(views),
            connected=sum(1 for v in views if v.status == "connected"),
            error=sum(1 for v in views if v.status == "error"),
            disabled=sum(1 for v in views if v.status == "disabled"),
            tool_count=sum(len(v.tools) for v in views if v.status == "connected"),
        )
        return McpServersOverview(servers=views, summary=summary)

    def _materialize_lazy_tools(self, server_name: str, client: Any, raw_tools: Sequence[Any]) -> list[Any] | None:
        builder = _get_tool_builder()
        if builder is None:
            return None
        try:
            asyncio.get_running_loop()
            return None
        except RuntimeError:
            if not raw_tools:
                return []
            return asyncio.run(builder(server_name, client, raw_tools))

    def _resolve_state_adapted_tools(self, name: str, state: _ServerRuntimeState) -> list[Any] | None:
        if state.adapted_tools is not None:
            return state.adapted_tools
        if not state.raw_tools or state.client is None:
            return None
        built = self._materialize_lazy_tools(name, state.client, state.raw_tools)
        if built is None:
            return None
        with self._lock:
            if self._states.get(name) is state:
                state.adapted_tools = built
        return built

    def active_adapted_tools(self) -> list[Any]:
        """Return a synchronous read-only snapshot of all connected servers' adapted LangChain tools."""
        self._ensure_loaded_sync()
        result: list[Any] = []
        seen_names: set[str] = set()
        with self._lock:
            snapshots = [
                (name, self._states.get(name))
                for name, cfg in sorted(self._configs.items())
                if cfg.enabled
            ]
        for name, state in snapshots:
            if state is None or state.status != "connected":
                continue
            adapted = self._resolve_state_adapted_tools(name, state)
            if adapted:
                _append_unique_tools(result, seen_names, name, adapted)
        return result

    async def _probe_and_adapt(
        self,
        name: str,
        cfg: McpServerConfig,
        client: Any,
    ) -> tuple[list[Any], list[McpToolInfo], list[Any] | None]:
        async with asyncio.timeout(cfg.timeout_s):
            # Build adapted tools inside the active session so client.server_info populates mcp.server metadata.
            async with client:
                raw_tools = list(await client.list_tools())
                builder = _get_tool_builder()
                adapted = await builder(name, client, raw_tools) if builder is not None else None
        return raw_tools, build_tool_infos(name, raw_tools), adapted

    def _swap_state_if_current(
        self,
        name: str,
        expected_gen: int,
        replacement: _ServerRuntimeState,
    ) -> tuple[bool, Any]:
        with self._lock:
            if self._is_stale_locked(name, expected_gen):
                return True, None
            prior = self._states.get(name)
            old_client = prior.client if prior is not None else None
            self._states[name] = replacement
            return False, old_client

    async def _commit_state(
        self,
        name: str,
        cfg: McpServerConfig,
        expected_gen: int,
        replacement: _ServerRuntimeState,
        *,
        uncommitted_client: Any = None,
    ) -> McpServerView:
        committed = False
        old_client: Any = None
        try:
            async with self._get_server_lock(name):
                stale, old_client = self._swap_state_if_current(name, expected_gen, replacement)
                committed = not stale
        finally:
            if not committed and uncommitted_client is not None:
                await _safe_close_client(uncommitted_client)
        if committed:
            await _safe_close_client(old_client)
        return self._view_for(name, cfg)

    async def _connect_single(
        self,
        name: str,
        cfg: McpServerConfig,
        *,
        expected_gen: int | None = None,
    ) -> McpServerView:
        with self._lock:
            gen = self._generations.get(name, 0) if expected_gen is None else expected_gen
            if self._is_stale_locked(name, gen):
                return self._build_view_locked(name, cfg)
        if not cfg.enabled:
            return await self._commit_state(name, cfg, gen, _ServerRuntimeState(status="disabled"))

        client = _build_fastmcp_client(cfg, keep_alive=True)
        try:
            raw_tools, tool_infos, adapted = await self._probe_and_adapt(name, cfg, client)
        except Exception as exc:  # noqa: BLE001  # isolation point: isolate failing external MCP server without logging raw secrets
            await _safe_close_client(client)
            err_msg = sanitize_error_message(exc, cfg)
            logger.warning("MCP server %r failed to connect: %s", name, err_msg)
            err_state = _ServerRuntimeState(status="error", error_message=err_msg, last_checked_at=now_iso())
            return await self._commit_state(name, cfg, gen, err_state)
        except BaseException:
            await _safe_close_client(client)
            raise

        new_state = _ServerRuntimeState(
            status="connected",
            error_message=None,
            last_checked_at=now_iso(),
            tools=tool_infos,
            client=client,
            raw_tools=raw_tools,
            adapted_tools=adapted,
        )
        return await self._commit_state(name, cfg, gen, new_state, uncommitted_client=client)

    def _detach_client(self, name: str, replacement: _ServerRuntimeState | None) -> Any:
        with self._lock:
            prior = self._states.get(name)
            old_client = prior.client if prior is not None else None
            if replacement is None:
                self._states.pop(name, None)
            else:
                self._states[name] = replacement
            return old_client

    def _view_for(self, name: str, cfg: McpServerConfig) -> McpServerView:
        with self._lock:
            return self._build_view_locked(name, cfg)

    async def start(self) -> int:
        """Load persisted configs and connect all enabled MCP servers concurrently with full isolation."""
        await asyncio.to_thread(self._ensure_loaded_sync)
        with self._lock:
            self._closed = False
            targets = [
                (name, cfg, self._generations.get(name, 0))
                for name, cfg in self._configs.items()
            ]
        if not targets:
            return 0
        await asyncio.gather(
            *(self._connect_single(name, cfg, expected_gen=gen) for name, cfg, gen in targets),
            return_exceptions=True,
        )
        with self._lock:
            return sum(1 for st in self._states.values() if st.status == "connected")

    async def upsert_server(
        self,
        name: str,
        payload: Mapping[str, Any],
        *,
        on_invalidate: Callable[[], Any] | None = None,
    ) -> McpServerView:
        """Validate, atomically persist, and reconnect one MCP server without disturbing peers."""
        valid_name = validate_mcp_server_name(name)
        await asyncio.to_thread(self._ensure_loaded_sync)
        async with self._get_persist_lock():
            with self._lock:
                existing = self._configs.get(valid_name)
                updated = resolve_server_config(payload, existing)
                next_configs = {**self._configs, valid_name: updated}
            await asyncio.to_thread(save_persisted_configs, self._config_path(), next_configs)
            with self._lock:
                self._configs[valid_name] = updated
                gen = self._bump_generation_locked(valid_name)
        view = await self._connect_single(valid_name, updated, expected_gen=gen)
        notify_settings_changed()
        if on_invalidate is not None:
            on_invalidate()
        return view

    async def set_enabled(
        self,
        name: str,
        enabled: bool,
        *,
        on_invalidate: Callable[[], Any] | None = None,
    ) -> McpServerView:
        """Toggle a single configured MCP server on or off and apply immediately."""
        if not isinstance(enabled, bool):
            raise McpConfigError("INVALID_MCP_CONFIG", "enabled must be a boolean.", "Send true or false.")
        valid_name = validate_mcp_server_name(name)
        await asyncio.to_thread(self._ensure_loaded_sync)
        async with self._get_persist_lock():
            with self._lock:
                existing = self._configs.get(valid_name)
                if existing is None:
                    raise McpConfigError("MCP_SERVER_NOT_FOUND", f"MCP server not found: {valid_name}", "Check server name.")
                updated = existing.model_copy(update={"enabled": enabled})
                next_configs = {**self._configs, valid_name: updated}
            await asyncio.to_thread(save_persisted_configs, self._config_path(), next_configs)
            with self._lock:
                self._configs[valid_name] = updated
                gen = self._bump_generation_locked(valid_name)
        view = await self._connect_single(valid_name, updated, expected_gen=gen)
        notify_settings_changed()
        if on_invalidate is not None:
            on_invalidate()
        return view

    async def test_server(
        self,
        name: str,
        override_payload: Mapping[str, Any] | None = None,
    ) -> McpTestResult:
        """Probe connectivity and list tools using saved or unsaved config without mutating state."""
        valid_name = validate_mcp_server_name(name)
        await asyncio.to_thread(self._ensure_loaded_sync)
        with self._lock:
            existing = self._configs.get(valid_name)
        if override_payload:
            cfg = resolve_server_config(override_payload, existing)
        elif existing is not None:
            cfg = existing
        else:
            raise McpConfigError("MCP_SERVER_NOT_FOUND", f"MCP server not found: {valid_name}", "Provide config or save first.")

        client = _build_fastmcp_client(cfg, keep_alive=False)
        started = time.monotonic()
        try:
            async with asyncio.timeout(cfg.timeout_s):
                async with client:
                    raw_tools = list(await client.list_tools())
            tools = build_tool_infos(valid_name, raw_tools)
            latency_ms = max(0, int((time.monotonic() - started) * 1000))
            return McpTestResult(ok=True, status="connected", tools=tools, error_message=None, latency_ms=latency_ms)
        except Exception as exc:  # noqa: BLE001  # isolation point: ephemeral MCP connectivity probe without logging raw secrets
            latency_ms = max(0, int((time.monotonic() - started) * 1000))
            return McpTestResult(
                ok=False,
                status="error",
                tools=[],
                error_message=sanitize_error_message(exc, cfg),
                latency_ms=latency_ms,
            )
        finally:
            await _safe_close_client(client)

    async def delete_server(
        self,
        name: str,
        *,
        on_invalidate: Callable[[], Any] | None = None,
    ) -> bool:
        """Disconnect, clean up, and remove a configured MCP server from persistence."""
        valid_name = validate_mcp_server_name(name)
        await asyncio.to_thread(self._ensure_loaded_sync)
        async with self._get_persist_lock():
            with self._lock:
                if valid_name not in self._configs:
                    return False
                next_configs = {k: v for k, v in self._configs.items() if k != valid_name}
            await asyncio.to_thread(save_persisted_configs, self._config_path(), next_configs)
            with self._lock:
                self._configs.pop(valid_name, None)
                self._bump_generation_locked(valid_name)
        async with self._get_server_lock(valid_name):
            old_client = self._detach_client(valid_name, None)
        await _safe_close_client(old_client)
        notify_settings_changed()
        if on_invalidate is not None:
            on_invalidate()
        return True

    async def aclose(self) -> None:
        """Close all active MCP client connections and terminate any managed stdio subprocesses."""
        with self._lock:
            self._closed = True
            for name in set(self._configs) | set(self._states) | set(self._generations):
                self._bump_generation_locked(name)
            clients = [st.client for st in self._states.values() if st.client is not None]
            for st in self._states.values():
                st.client = None
                st.adapted_tools = None
                st.raw_tools = []
                if st.status == "connected":
                    st.status = "disabled"
        if clients:
            await asyncio.gather(*(_safe_close_client(c) for c in clients), return_exceptions=True)


def get_mcp_manager(root: Path) -> McpManager:
    """Return the process-level McpManager keyed by resolved repo root and data directory."""
    resolved_root = root.resolve()
    key = (resolved_root, get_data_dir(resolved_root).resolve())
    with _MANAGERS_LOCK:
        mgr = _MANAGERS.get(key)
        if mgr is None:
            mgr = McpManager(resolved_root)
            _MANAGERS[key] = mgr
        return mgr


async def close_all_mcp_managers() -> None:
    """Close and clear all cached McpManager instances (primarily for clean test teardown)."""
    with _MANAGERS_LOCK:
        managers = list(_MANAGERS.values())
        _MANAGERS.clear()
    if managers:
        await asyncio.gather(*(m.aclose() for m in managers), return_exceptions=True)


__all__ = [
    "McpConfigError",
    "McpManager",
    "McpServerConfig",
    "McpServerStatusKind",
    "McpServerView",
    "McpServersOverview",
    "McpSummary",
    "McpTestResult",
    "McpToolBuilder",
    "McpToolInfo",
    "McpTransportKind",
    "assign_namespaced_names",
    "close_all_mcp_managers",
    "get_mcp_manager",
    "mcp_servers_path",
    "register_mcp_tool_builder",
    "resolve_server_config",
    "validate_mcp_server_name",
]
