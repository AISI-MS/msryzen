"""L4 Starlette lifespan hosting the 5-second durable background wake sweeper."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path

from starlette.applications import Starlette

from ..runtime import (
    get_mcp_manager,
    notify_settings_changed,
    resolve_api_url,
    sweep_unnotified_jobs,
    warmup_plugin_probes,
)
from .routes import InvalidateHook, WorkspacesLoader

logger = logging.getLogger(__name__)
_DEFAULT_SWEEP_INTERVAL_S = 5.0
_DEFAULT_PROBE_TIMEOUT_S = 2.0
_STARTUP_DELAY_S = 2.0


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


async def _warmup_plugin_probes(root: Path, *, timeout_s: float) -> None:
    """Warm up the positive plugin probe cache in a worker thread without blocking startup."""
    try:
        await asyncio.to_thread(warmup_plugin_probes, root, timeout_s=timeout_s)
    except asyncio.CancelledError:
        raise
    except Exception:  # isolation point: best-effort startup plugin probe warm-up
        logger.exception("Startup plugin probe warm-up skipped")


async def _wake_sweeper_loop(
    all_workspaces: WorkspacesLoader,
    *,
    sweep_interval_s: float,
) -> None:
    """Periodically deliver missed wakes for completed background jobs."""
    api_url = resolve_api_url()
    await asyncio.sleep(_STARTUP_DELAY_S)
    while True:
        try:
            workspaces = [Path(w["path"]) for w in await all_workspaces() if isinstance(w.get("path"), str)]
            if workspaces:
                await asyncio.to_thread(sweep_unnotified_jobs, workspaces, api_url=api_url)
        except asyncio.CancelledError:
            raise
        except Exception:  # isolation point: best-effort background wake sweeper
            logger.exception("Background wake sweeper tick skipped")
        await asyncio.sleep(sweep_interval_s)


async def _warmup_mcp_servers(root: Path, *, on_invalidate: InvalidateHook | None = None) -> None:
    """Connect enabled external MCP servers in the background without blocking startup."""
    try:
        connected = await get_mcp_manager(root).start()
        if connected > 0:
            notify_settings_changed()
            if on_invalidate is not None:
                on_invalidate()
    except asyncio.CancelledError:
        raise
    except Exception:  # isolation point: best-effort startup MCP server warm-up
        logger.exception("Startup MCP server warm-up skipped")


def build_mcp_lifespan(
    *,
    root: Path | None = None,
    on_invalidate: InvalidateHook | None = None,
) -> Callable[[Starlette], AbstractAsyncContextManager[None]]:
    """Return a minimal Starlette lifespan managing MCP warm-up and clean shutdown."""
    resolved_root = (root or _default_repo_root()).resolve()

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
        mcp_warmup = asyncio.create_task(_warmup_mcp_servers(resolved_root, on_invalidate=on_invalidate))
        try:
            yield
        finally:
            if not mcp_warmup.done():
                mcp_warmup.cancel()
            await asyncio.gather(mcp_warmup, return_exceptions=True)
            await get_mcp_manager(resolved_root).aclose()

    return _lifespan


def build_lifespan(
    all_workspaces: WorkspacesLoader,
    *,
    sweep_interval_s: float = _DEFAULT_SWEEP_INTERVAL_S,
    root: Path | None = None,
    probe_timeout_s: float = _DEFAULT_PROBE_TIMEOUT_S,
    on_invalidate: InvalidateHook | None = None,
) -> Callable[[Starlette], AbstractAsyncContextManager[None]]:
    """Return a Starlette lifespan running the background wake sweeper, probe warm-up, and MCP pool."""
    resolved_root = (root or _default_repo_root()).resolve()

    @asynccontextmanager
    async def _lifespan(_app: Starlette) -> AsyncIterator[None]:
        sweeper = asyncio.create_task(_wake_sweeper_loop(all_workspaces, sweep_interval_s=sweep_interval_s))
        warmup = asyncio.create_task(_warmup_plugin_probes(resolved_root, timeout_s=probe_timeout_s))
        mcp_warmup = asyncio.create_task(_warmup_mcp_servers(resolved_root, on_invalidate=on_invalidate))
        try:
            yield
        finally:
            for task in (warmup, mcp_warmup, sweeper):
                if not task.done():
                    task.cancel()
            await asyncio.gather(warmup, mcp_warmup, sweeper, return_exceptions=True)
            await get_mcp_manager(resolved_root).aclose()

    return _lifespan
