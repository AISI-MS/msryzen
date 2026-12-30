"""L4 Starlette HTTP routes for generic MCP server management and user custom skills."""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from ..runtime import (
    McpConfigError,
    UserSkillError,
    delete_user_skill,
    get_mcp_manager,
    list_all_skills,
    notify_settings_changed,
)

InvalidateHook = Callable[[], Any]


def _mcp_error_response(exc: McpConfigError) -> JSONResponse:
    status = 404 if exc.code == "MCP_SERVER_NOT_FOUND" else 400
    return JSONResponse(
        {"error_code": exc.code, "message": exc.message, "next_step": exc.next_step},
        status_code=status,
    )


def _skill_error_response(exc: UserSkillError) -> JSONResponse:
    status = 403 if exc.code == "PROTECTED_SKILL" else 400
    return JSONResponse(
        {"error_code": exc.code, "message": exc.message, "next_step": exc.next_step},
        status_code=status,
    )


async def _parse_json_object(request: Request, *, allow_empty: bool = False) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    raw = await request.body()
    if allow_empty and not raw.strip():
        return None, None
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, JSONResponse(
            {
                "error_code": "INVALID_JSON",
                "message": "Request body must be valid JSON.",
                "next_step": "Send a JSON object.",
            },
            status_code=400,
        )
    if not isinstance(body, dict):
        return None, JSONResponse(
            {
                "error_code": "INVALID_JSON",
                "message": "Request body must be a JSON object.",
                "next_step": "Send a JSON object.",
            },
            status_code=400,
        )
    return body, None


class _ExtensionRoutes:
    """Bound L4 handlers for /extensions/mcp/* and /extensions/skills/*."""

    def __init__(self, *, root: Path, on_invalidate: InvalidateHook | None = None) -> None:
        self._root = root.resolve()
        self._on_invalidate = on_invalidate

    async def list_mcp_servers(self, _request: Request) -> Response:
        overview = await asyncio.to_thread(get_mcp_manager(self._root).list_overview)
        return JSONResponse(overview.to_json_dict())

    async def upsert_mcp_server(self, request: Request) -> Response:
        body, err = await _parse_json_object(request)
        if err is not None or body is None:
            return err or JSONResponse({"error_code": "INVALID_JSON"}, status_code=400)
        name = request.path_params.get("name", "")
        try:
            view = await get_mcp_manager(self._root).upsert_server(
                name,
                body,
                on_invalidate=self._on_invalidate,
            )
        except McpConfigError as exc:
            return _mcp_error_response(exc)
        return JSONResponse(view.to_json_dict())

    async def toggle_mcp_server(self, request: Request) -> Response:
        body, err = await _parse_json_object(request)
        if err is not None or body is None:
            return err or JSONResponse({"error_code": "INVALID_JSON"}, status_code=400)
        if "enabled" not in body or not isinstance(body["enabled"], bool):
            return JSONResponse(
                {
                    "error_code": "INVALID_MCP_CONFIG",
                    "message": "enabled must be a boolean.",
                    "next_step": "Send {\"enabled\": true} or {\"enabled\": false}.",
                },
                status_code=400,
            )
        name = request.path_params.get("name", "")
        try:
            view = await get_mcp_manager(self._root).set_enabled(
                name,
                body["enabled"],
                on_invalidate=self._on_invalidate,
            )
        except McpConfigError as exc:
            return _mcp_error_response(exc)
        return JSONResponse(view.to_json_dict())

    async def test_mcp_server(self, request: Request) -> Response:
        body, err = await _parse_json_object(request, allow_empty=True)
        if err is not None:
            return err
        name = request.path_params.get("name", "")
        override = body if body else None
        try:
            result = await get_mcp_manager(self._root).test_server(name, override_payload=override)
        except McpConfigError as exc:
            return _mcp_error_response(exc)
        return JSONResponse(result.to_json_dict())

    async def delete_mcp_server(self, request: Request) -> Response:
        name = request.path_params.get("name", "")
        try:
            removed = await get_mcp_manager(self._root).delete_server(
                name,
                on_invalidate=self._on_invalidate,
            )
        except McpConfigError as exc:
            return _mcp_error_response(exc)
        if not removed:
            return JSONResponse(
                {
                    "error_code": "MCP_SERVER_NOT_FOUND",
                    "message": f"MCP server not found: {name}",
                    "next_step": "Check configured MCP servers in Settings.",
                },
                status_code=404,
            )
        return Response(status_code=204)

    async def list_skills(self, _request: Request) -> Response:
        user_dir, skills = await asyncio.to_thread(list_all_skills, self._root)
        return JSONResponse(
            {
                "user_skills_dir": str(user_dir),
                "skills": [item.to_json_dict() for item in skills],
            }
        )

    async def refresh_skills(self, _request: Request) -> Response:
        user_dir, skills = await asyncio.to_thread(list_all_skills, self._root)
        notify_settings_changed()
        if self._on_invalidate is not None:
            self._on_invalidate()
        return JSONResponse(
            {
                "user_skills_dir": str(user_dir),
                "skills": [item.to_json_dict() for item in skills],
            }
        )

    async def remove_user_skill(self, request: Request) -> Response:
        name = request.path_params.get("name", "")
        try:
            removed = await asyncio.to_thread(
                delete_user_skill,
                self._root,
                name,
                on_invalidate=self._on_invalidate,
            )
        except UserSkillError as exc:
            return _skill_error_response(exc)
        if not removed:
            return JSONResponse(
                {
                    "error_code": "USER_SKILL_NOT_FOUND",
                    "message": f"User skill not found: {name}",
                    "next_step": "Check custom skills under the user_skills folder.",
                },
                status_code=404,
            )
        return Response(status_code=204)


def build_extension_routes(
    *,
    root: Path,
    on_invalidate: InvalidateHook | None = None,
) -> list[Route]:
    """Construct L4 Starlette routes for /extensions/mcp/* and /extensions/skills/*."""
    handlers = _ExtensionRoutes(root=root, on_invalidate=on_invalidate)
    return [
        Route("/extensions/mcp", handlers.list_mcp_servers, methods=["GET"]),
        Route("/extensions/mcp/{name}", handlers.upsert_mcp_server, methods=["PUT"]),
        Route("/extensions/mcp/{name}/enabled", handlers.toggle_mcp_server, methods=["PATCH"]),
        Route("/extensions/mcp/{name}/test", handlers.test_mcp_server, methods=["POST"]),
        Route("/extensions/mcp/{name}", handlers.delete_mcp_server, methods=["DELETE"]),
        Route("/extensions/skills", handlers.list_skills, methods=["GET"]),
        Route("/extensions/skills/refresh", handlers.refresh_skills, methods=["POST"]),
        Route("/extensions/skills/{name}", handlers.remove_user_skill, methods=["DELETE"]),
    ]
