"""L4 Starlette HTTP routes for study ledgers and global online RSI search library management."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ..runtime import (
    StudyError,
    cancel_study,
    delete_library_entry,
    get_search_library_view,
    get_study,
    list_studies,
    restore_graveyard_entry,
)

WorkspaceResolver = Callable[[str], Awaitable[Path | None]]


async def _extract_workspace_id(request: Request) -> tuple[str | None, JSONResponse | None]:
    query_ws = request.query_params.get("workspace_id", "").strip()
    if query_ws:
        return query_ws, None
    raw = await request.body()
    if raw.strip():
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return None, JSONResponse(
                {"error_code": "INVALID_JSON", "message": "Request body must be valid JSON."}, status_code=400
            )
        if isinstance(body, dict) and isinstance(body.get("workspace_id"), str) and body["workspace_id"].strip():
            return body["workspace_id"].strip(), None
    return None, JSONResponse(
        {
            "error_code": "MISSING_WORKSPACE_ID",
            "message": "workspace_id is required.",
            "next_step": "Pass workspace_id as a query parameter or JSON body field.",
        },
        status_code=400,
    )


class _StudyRoutes:
    """Bound L4 handlers delegating study and search-library operations to L2 runtime."""

    def __init__(self, resolve_workspace: WorkspaceResolver, *, root: Path) -> None:
        self._resolve_workspace = resolve_workspace
        self._root = root.resolve()

    async def list_workspace_studies(self, request: Request) -> Response:
        ws_id = request.query_params.get("workspace_id", "").strip()
        if not ws_id:
            return JSONResponse(
                {"error_code": "MISSING_WORKSPACE_ID", "message": "workspace_id is required."}, status_code=400
            )
        workspace = await self._resolve_workspace(ws_id)
        if workspace is None:
            return JSONResponse({"error_code": "UNKNOWN_WORKSPACE", "message": "Unknown workspace."}, status_code=404)
        thread_id = request.query_params.get("thread_id", "").strip() or None
        studies = await asyncio.to_thread(list_studies, workspace, thread_id=thread_id)
        return JSONResponse({"studies": studies})

    async def get_workspace_study(self, request: Request) -> Response:
        ws_id = request.query_params.get("workspace_id", "").strip()
        if not ws_id:
            return JSONResponse(
                {"error_code": "MISSING_WORKSPACE_ID", "message": "workspace_id is required."}, status_code=400
            )
        workspace = await self._resolve_workspace(ws_id)
        if workspace is None:
            return JSONResponse({"error_code": "UNKNOWN_WORKSPACE", "message": "Unknown workspace."}, status_code=404)
        study_id = request.path_params.get("study_id", "")
        study = await asyncio.to_thread(get_study, workspace, study_id)
        if study is None:
            return JSONResponse({"error_code": "STUDY_NOT_FOUND", "message": f"Study not found: {study_id}"}, status_code=404)
        return JSONResponse(study)

    async def cancel_workspace_study(self, request: Request) -> Response:
        ws_id, err = await _extract_workspace_id(request)
        if err is not None or ws_id is None:
            return err or JSONResponse({"error_code": "MISSING_WORKSPACE_ID"}, status_code=400)
        workspace = await self._resolve_workspace(ws_id)
        if workspace is None:
            return JSONResponse({"error_code": "UNKNOWN_WORKSPACE", "message": "Unknown workspace."}, status_code=404)
        study_id = request.path_params.get("study_id", "")
        try:
            cancelled = await asyncio.to_thread(cancel_study, workspace, study_id)
        except StudyError as exc:
            return JSONResponse(
                {"error_code": exc.code, "message": exc.message, "next_step": exc.next_step},
                status_code=409,
            )
        if cancelled is None:
            return JSONResponse({"error_code": "STUDY_NOT_FOUND", "message": f"Study not found: {study_id}"}, status_code=404)
        return JSONResponse(cancelled)

    async def get_library(self, _request: Request) -> Response:
        view = await asyncio.to_thread(get_search_library_view, self._root)
        return JSONResponse(view)

    async def remove_library_entry(self, request: Request) -> Response:
        entry_id = request.path_params.get("entry_id", "")
        removed = await asyncio.to_thread(delete_library_entry, self._root, entry_id)
        if not removed:
            return JSONResponse(
                {"error_code": "LIBRARY_ENTRY_NOT_FOUND", "message": f"Entry not found: {entry_id}"}, status_code=404
            )
        return Response(status_code=204)

    async def restore_library_entry(self, request: Request) -> Response:
        entry_id = request.path_params.get("entry_id", "")
        restored = await asyncio.to_thread(restore_graveyard_entry, self._root, entry_id)
        if restored is None:
            return JSONResponse(
                {"error_code": "LIBRARY_ENTRY_NOT_FOUND", "message": f"Graveyard entry not found: {entry_id}"},
                status_code=404,
            )
        return JSONResponse(restored)


def build_study_routes(resolve_workspace: WorkspaceResolver, *, root: Path) -> list[Route]:
    """Construct L4 Starlette routes for /studies/* and /search-library/*."""
    handlers = _StudyRoutes(resolve_workspace, root=root)
    return [
        Route("/studies", handlers.list_workspace_studies, methods=["GET"]),
        Route("/studies/{study_id}", handlers.get_workspace_study, methods=["GET"]),
        Route("/studies/{study_id}/cancel", handlers.cancel_workspace_study, methods=["POST"]),
        Route("/search-library", handlers.get_library, methods=["GET"]),
        Route("/search-library/{entry_id}", handlers.remove_library_entry, methods=["DELETE"]),
        Route("/search-library/{entry_id}/restore", handlers.restore_library_entry, methods=["POST"]),
    ]
