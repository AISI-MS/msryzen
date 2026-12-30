"""L4 non-shadowing static SPA hosting for Next.js static exports (ui/out)."""
from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from starlette.datastructures import URLPath
from starlette.responses import FileResponse, PlainTextResponse, Response
from starlette.routing import BaseRoute, Match, NoMatchFound
from starlette.types import Receive, Scope, Send

RESERVED_API_PREFIXES: tuple[str, ...] = (
    "/workspaces",
    "/folders",
    "/files",
    "/settings",
    "/extensions",
    "/user-plugins",
    "/runs",
    "/studies",
    "/search-library",
    "/memory",
    "/threads",
    "/assistants",
    "/store",
    "/ok",
    "/info",
    "/docs",
    "/openapi.json",
    "/metrics",
    "/mcp",
    "/a2a",
    "/ui",
    "/profile",
    "/crons",
    "/noauth",
    "/api",
)


def _has_control_chars(value: str) -> bool:
    return any(ch in value for ch in ("\x00", "\r", "\n"))


def is_reserved_api_path(path: str) -> bool:
    """Return True when path belongs to an L4 or LangGraph Agent Server API route."""
    normalized = "/" + path.lstrip("/")
    return any(normalized == prefix or normalized.startswith(f"{prefix}/") for prefix in RESERVED_API_PREFIXES)


def resolve_ui_dist_dir(
    root: Path,
    *,
    explicit: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Return the static UI export directory when it exists and contains index.html."""
    if explicit is not None:
        candidate = explicit.expanduser().resolve()
    else:
        source = os.environ if env is None else env
        raw_override = source.get("MSRYZEN_UI_DIST_DIR")
        if raw_override is not None and raw_override.strip():
            cleaned = raw_override.strip()
            if _has_control_chars(cleaned):
                raise ValueError("MSRYZEN_UI_DIST_DIR contains disallowed control characters.")
            candidate = Path(cleaned).expanduser().resolve()
        else:
            candidate = root.resolve() / "ui" / "out"
    if candidate.is_dir() and (candidate / "index.html").is_file():
        return candidate
    return None


class StaticSpaRoute(BaseRoute):
    """Serve exported static SPA assets on GET/HEAD without shadowing LangGraph or L4 API routes."""

    def __init__(self, dist_dir: Path) -> None:
        self._dist_dir = dist_dir.resolve()
        self._index_html = self._dist_dir / "index.html"
        self.app = self._serve

    def matches(self, scope: Scope) -> tuple[Match, Scope]:
        """Match only GET/HEAD HTTP requests outside reserved API prefixes so downstream routes remain reachable."""
        if scope.get("type") != "http":
            return Match.NONE, {}
        if scope.get("method") not in {"GET", "HEAD"}:
            return Match.NONE, {}
        if is_reserved_api_path(scope.get("path", "/")):
            return Match.NONE, {}
        return Match.FULL, {"endpoint": self._serve}

    def url_path_for(self, name: str, /, **path_params: Any) -> URLPath:
        """Static SPA fallback does not expose named reverse routes."""
        raise NoMatchFound(name, path_params)

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Dispatch matched requests through the ASGI handler attribute."""
        await self.app(scope, receive, send)

    def _safe_index_html(self) -> Path | None:
        resolved = self._index_html.resolve()
        if resolved.is_relative_to(self._dist_dir) and resolved.is_file():
            return resolved
        return None

    def _resolve_asset(self, raw_path: str) -> tuple[Path, bool] | None:
        if _has_control_chars(raw_path) or "\\" in raw_path:
            return None
        rel = raw_path.lstrip("/")
        if not rel:
            idx = self._safe_index_html()
            return (idx, False) if idx is not None else None
        parts = [part for part in rel.split("/") if part]
        if any(part == ".." for part in parts):
            return None
        candidate = (self._dist_dir / Path(*parts)).resolve()
        if not candidate.is_relative_to(self._dist_dir):
            return None
        if candidate.is_file():
            return candidate, rel.startswith("_next/static/")
        if candidate.is_dir():
            nested = (candidate / "index.html").resolve()
            if nested.is_relative_to(self._dist_dir) and nested.is_file():
                return nested, False
        if rel.startswith("_next/") or Path(parts[-1]).suffix:
            return None
        idx = self._safe_index_html()
        return (idx, False) if idx is not None else None

    async def _serve(self, scope: Scope, receive: Receive, send: Send) -> None:
        resolved = await asyncio.to_thread(self._resolve_asset, scope.get("path", "/"))
        if resolved is None:
            response: Response = PlainTextResponse("Not Found", status_code=404)
            await response(scope, receive, send)
            return
        target, is_immutable = resolved
        headers = {"X-Content-Type-Options": "nosniff"}
        if is_immutable:
            headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif target.name == "index.html":
            headers["Cache-Control"] = "no-cache"
        response = FileResponse(target, headers=headers)
        await response(scope, receive, send)
