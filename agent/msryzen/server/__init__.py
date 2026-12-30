"""L4 local Starlette HTTP server package."""
from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.routing import BaseRoute

from ..runtime import DEFAULT_EXPOSE_HEADERS, parse_cors_origins, validate_cors_origins
from .lifespan import build_lifespan, build_mcp_lifespan
from .routes import (
    WORKSPACE_NAMESPACE,
    ClientFactory,
    InvalidateHook,
    WorkspacesLoader,
    _content_disposition_attachment,
    _default_repo_root,
    build_routes,
)
from .static import RESERVED_API_PREFIXES, StaticSpaRoute, is_reserved_api_path, resolve_ui_dist_dir


def _build_cors_middleware(cors_origins: Sequence[str] | None) -> list[Middleware]:
    raw_env = os.environ.get("MSRYZEN_CORS_ORIGINS")
    if cors_origins is not None:
        origins = validate_cors_origins(cors_origins)
    elif raw_env is not None and raw_env != "":
        # Validate fail-closed even when LangGraph API owns global CORS via thin langgraph.json.
        origins = parse_cors_origins(raw_env)
        if os.environ.get("LANGGRAPH_HTTP"):
            return []
    else:
        return []
    return [
        Middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["*"],
            allow_headers=["*"],
            allow_credentials=True,
            expose_headers=list(DEFAULT_EXPOSE_HEADERS),
        )
    ]


def create_app(
    client_factory: ClientFactory | None = None,
    *,
    sweep_interval_s: float = 5.0,
    root: Path | None = None,
    on_invalidate: InvalidateHook | None = None,
    ui_dist_dir: Path | None = None,
    cors_origins: Sequence[str] | None = None,
) -> Starlette:
    """Create the local MSRyzen Starlette app with workspace/file/lineage/settings routes, SPA hosting, and sweeper."""
    resolved_root = (root or _default_repo_root()).resolve()
    api_routes, all_workspaces = build_routes(
        client_factory=client_factory,
        root=resolved_root,
        on_invalidate=on_invalidate,
    )
    routes: list[BaseRoute] = list(api_routes)
    dist_dir = resolve_ui_dist_dir(resolved_root, explicit=ui_dist_dir)
    if dist_dir is not None:
        routes.append(StaticSpaRoute(dist_dir))
    middleware = _build_cors_middleware(cors_origins)
    lifespan = (
        build_lifespan(
            all_workspaces,
            sweep_interval_s=sweep_interval_s,
            root=resolved_root,
            on_invalidate=on_invalidate,
        )
        if client_factory is not None
        else build_mcp_lifespan(root=resolved_root, on_invalidate=on_invalidate)
    )
    return Starlette(routes=routes, middleware=middleware, lifespan=lifespan)


__all__ = [
    "RESERVED_API_PREFIXES",
    "WORKSPACE_NAMESPACE",
    "ClientFactory",
    "InvalidateHook",
    "StaticSpaRoute",
    "WorkspacesLoader",
    "_content_disposition_attachment",
    "build_lifespan",
    "build_routes",
    "create_app",
    "is_reserved_api_path",
    "resolve_ui_dist_dir",
]
