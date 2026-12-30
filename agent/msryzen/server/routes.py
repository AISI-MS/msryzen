"""L4 Starlette HTTP routes for workspaces, folders, workspace file previews/downloads, and lineage."""
from __future__ import annotations

import asyncio
import json
import mimetypes
import re
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

from pydantic import ValidationError
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Route

from ..runtime import (
    InstallProgressEvent,
    ToolkitError,
    UserPluginError,
    WorkspaceError,
    build_lineage,
    cancel_job,
    default_mounted_roots,
    delete_user_plugin,
    get_settings_view,
    install_registered_plugin,
    list_folders,
    list_workspace_tree,
    preview_workspace_file,
    reconcile_job,
    refresh_tools_status,
    update_settings,
    validate_new_workspace,
)
from ..runtime.workspaces import (
    decode_store_file_bytes,
    encode_store_file_data,
    parse_memory_subpath,
    preview_bytes,
    resolve_html_preview_target,
    resolve_readable_file,
)
from .extensions_routes import build_extension_routes
from .study_routes import build_study_routes

WORKSPACE_NAMESPACE: tuple[str, ...] = ("workspaces",)
MEMORY_NAMESPACE: tuple[str, ...] = ("memories",)
_PREFERENCES_STORE_KEY = "/AGENTS.md"
_PREFERENCES_DISPLAY_PATH = "/memories/AGENTS.md"
_MAX_PREFERENCES_BYTES = 8192
ClientFactory = Callable[[], Any]
WorkspacesLoader = Callable[[], Awaitable[list[dict[str, Any]]]]
InvalidateHook = Callable[[], Any]

_DEFAULT_PREVIEW_BYTES = 200_000
_MAX_PREVIEW_BYTES = 512_000
_HTML_PREVIEW_CSP = (
    "default-src 'self' 'unsafe-inline' data: blob:; "
    "connect-src 'none'; "
    "form-action 'none'"
)


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _safe_settings_error(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        parts = [f"{'.'.join(str(loc) for loc in err.get('loc', ()))}: {err.get('msg', 'invalid')}" for err in exc.errors()]
        return "; ".join(parts) or "Invalid settings payload."
    return str(exc)


def _content_disposition_attachment(name: str) -> str:
    safe_name = re.sub(r'["\\\r\n\x00-\x1f\x7f]', "_", name).strip() or "download"
    if safe_name.isascii():
        return f'attachment; filename="{safe_name}"'
    ascii_fallback = safe_name.encode("ascii", "ignore").decode("ascii").strip() or "download"
    return f'attachment; filename="{ascii_fallback}"; filename*=UTF-8\'\'{quote(safe_name)}'


def _require_client(client_factory: ClientFactory | None) -> Any:
    if client_factory is None:
        raise RuntimeError("No Agent Server client factory configured for workspace routes.")
    return client_factory()


def _parse_preview_max_bytes(raw_value: str | None) -> int | None:
    if not raw_value:
        return _DEFAULT_PREVIEW_BYTES
    try:
        return min(max(1, int(raw_value)), _MAX_PREVIEW_BYTES)
    except ValueError:
        return None


_TOOLKIT_ERROR_STATUS: dict[str, int] = {
    "UNKNOWN_PLUGIN": 404,
    "NON_REDISTRIBUTABLE": 403,
    "UNSAFE_ARCHIVE": 422,
    "CORRUPT_ARCHIVE": 422,
    "DOWNLOAD_TOO_LARGE": 422,
    "DOWNLOAD_FAILED": 502,
    "CHECKSUM_MISMATCH": 502,
    "INSTALL_VERIFICATION_FAILED": 502,
}


def _toolkit_error_response(exc: ToolkitError) -> JSONResponse:
    status = _TOOLKIT_ERROR_STATUS.get(exc.code, 400)
    return JSONResponse(
        {"error_code": exc.code, "message": exc.message, "next_step": exc.next_step},
        status_code=status,
    )


def _workspace_error_response(exc: WorkspaceError) -> JSONResponse:
    status = 403 if exc.code in {"PATH_OUTSIDE_WORKSPACE", "DISALLOWED_PREVIEW_TYPE"} else 400
    return JSONResponse(
        {
            "error_code": exc.code,
            "error": exc.message,
            "message": exc.message,
            "next_step": exc.next_step,
        },
        status_code=status,
    )


def _extract_store_item_value(item: Any) -> Mapping[str, Any] | None:
    if item is None:
        return None
    raw = item.get("value") if isinstance(item, Mapping) else getattr(item, "value", None)
    return raw if isinstance(raw, Mapping) else None
async def _parse_json_object(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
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


def _cancel_run_or_batch(workspace: Path, run_id: str) -> dict[str, Any] | None:
    record = reconcile_job(workspace, run_id, include_log_tail=False)
    if record is None:
        return None
    batch_id = record.get("batch_id")
    if record.get("kind") == "tool_run" and isinstance(batch_id, str) and batch_id.strip():
        return cancel_job(workspace, batch_id.strip())
    return cancel_job(workspace, run_id)


async def _extract_workspace_id(request: Request) -> tuple[str | None, JSONResponse | None]:
    query_ws = request.query_params.get("workspace_id", "").strip()
    if query_ws:
        return query_ws, None
    raw_body = await request.body()
    if not raw_body.strip():
        return None, JSONResponse(
            {
                "error_code": "MISSING_WORKSPACE_ID",
                "message": "workspace_id is required.",
                "next_step": "Pass workspace_id as a query parameter or JSON body field.",
            },
            status_code=400,
        )
    body, err_resp = await _parse_json_object(request)
    if err_resp is not None or body is None:
        return None, err_resp or JSONResponse({"error_code": "INVALID_JSON"}, status_code=400)
    raw_ws = body.get("workspace_id")
    if not isinstance(raw_ws, str) or not raw_ws.strip():
        return None, JSONResponse(
            {
                "error_code": "MISSING_WORKSPACE_ID",
                "message": "workspace_id is required.",
                "next_step": "Pass workspace_id as a query parameter or JSON body field.",
            },
            status_code=400,
        )
    return raw_ws.strip(), None


class _WorkspaceRoutes:
    """Bound L4 HTTP handlers delegating persistence and file/lineage logic to L2 runtime."""

    def __init__(
        self,
        client_factory: ClientFactory | None,
        *,
        root: Path | None = None,
        on_invalidate: InvalidateHook | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._root = (root or _default_repo_root()).resolve()
        self._on_invalidate = on_invalidate

    async def all_workspaces(self) -> list[dict[str, Any]]:
        client = _require_client(self._client_factory)
        items = await client.store.search_items(list(WORKSPACE_NAMESPACE), limit=1000)
        return [{"id": item["key"], **item["value"]} for item in items["items"]]

    async def _workspace_path_by_id(self, ws_id: str) -> Path | None:
        if not ws_id:
            return None
        match = next((w for w in await self.all_workspaces() if w["id"] == ws_id), None)
        return Path(match["path"]) if match else None

    async def _workspace_path(self, request: Request) -> Path | None:
        return await self._workspace_path_by_id(request.query_params.get("workspace_id", ""))

    async def get_workspaces(self, _request: Request) -> Response:
        return JSONResponse(sorted(await self.all_workspaces(), key=lambda w: w["created_at"]))

    async def create_workspace(self, request: Request) -> Response:
        body, err_resp = await _parse_json_object(request)
        if err_resp is not None or body is None:
            return err_resp or JSONResponse({"error_code": "INVALID_JSON"}, status_code=400)
        existing = await self.all_workspaces()
        try:
            ws = await asyncio.to_thread(
                validate_new_workspace,
                str(body.get("path") or ""),
                name=str(body.get("name") or ""),
                existing=existing,
            )
        except WorkspaceError as exc:
            status = 409 if exc.code == "WORKSPACE_EXISTS" else 400
            payload = {**exc.record, "error_code": exc.code, "message": exc.message, "next_step": exc.next_step}
            return JSONResponse(payload, status_code=status)
        client = _require_client(self._client_factory)
        await client.store.put_item(
            list(WORKSPACE_NAMESPACE),
            ws.id,
            {"name": ws.name, "path": ws.path, "created_at": ws.created_at},
        )
        return JSONResponse(ws.to_json_dict(), status_code=201)

    async def remove_workspace(self, request: Request) -> Response:
        ws_id = request.path_params["workspace_id"]
        client = _require_client(self._client_factory)
        if await client.threads.search(metadata={"workspace_id": ws_id}, limit=1):
            return JSONResponse(
                {
                    "error_code": "WORKSPACE_HAS_THREADS",
                    "message": "This workspace still has threads.",
                    "next_step": "Only empty workspaces can be removed.",
                },
                status_code=409,
            )
        await client.store.delete_item(list(WORKSPACE_NAMESPACE), ws_id)
        return Response(status_code=204)

    async def get_folders(self, request: Request) -> Response:
        raw_path = request.query_params["path"] if "path" in request.query_params else str(Path.home())
        try:
            listing = await asyncio.to_thread(list_folders, raw_path)
        except (OSError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse(listing.to_json_dict())

    def _mounted_roots(self) -> dict[str, Path]:
        return default_mounted_roots(self._root)

    async def _serve_memory_file(self, subpath: str, mode: str, max_bytes: int) -> Response:
        client = _require_client(self._client_factory)
        item = await client.store.get_item(list(MEMORY_NAMESPACE), f"/{subpath}")
        value = _extract_store_item_value(item)
        if value is None:
            return JSONResponse({"error_code": "FILE_NOT_FOUND", "error": "file not found"}, status_code=404)
        try:
            raw_bytes, force_binary = decode_store_file_bytes(value)
        except FileNotFoundError:
            return JSONResponse({"error_code": "FILE_NOT_FOUND", "error": "file not found"}, status_code=404)
        if mode == "preview":
            preview = preview_bytes(raw_bytes, f"/memories/{subpath}", max_bytes=max_bytes, force_binary=force_binary)
            return JSONResponse(preview.to_json_dict())
        filename = subpath.rsplit("/", 1)[-1]
        default_mime = "application/octet-stream" if force_binary else "text/plain; charset=utf-8"
        media_type = mimetypes.guess_type(filename)[0] or default_mime
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": _content_disposition_attachment(filename),
        }
        return Response(content=raw_bytes, media_type=media_type, headers=headers)

    async def get_file(self, request: Request) -> Response:
        mode = request.query_params.get("mode", "download")
        if mode not in ("preview", "download"):
            return JSONResponse({"error": f"invalid mode: {mode}"}, status_code=400)
        max_bytes = _DEFAULT_PREVIEW_BYTES
        if mode == "preview":
            parsed = _parse_preview_max_bytes(request.query_params.get("max_bytes"))
            if parsed is None:
                return JSONResponse(
                    {"error": f"invalid max_bytes: {request.query_params.get('max_bytes')}"},
                    status_code=400,
                )
            max_bytes = parsed
        raw_path = request.query_params.get("path", "")
        try:
            memory_subpath = parse_memory_subpath(raw_path)
        except WorkspaceError as exc:
            return _workspace_error_response(exc)
        if memory_subpath is not None:
            return await self._serve_memory_file(memory_subpath, mode, max_bytes)
        workspace = await self._workspace_path(request)
        if workspace is None:
            return JSONResponse({"error_code": "UNKNOWN_WORKSPACE", "error": "unknown workspace"}, status_code=404)
        try:
            resolved, vpath = await asyncio.to_thread(
                resolve_readable_file,
                workspace,
                raw_path,
                mounted_roots=self._mounted_roots(),
            )
        except FileNotFoundError:
            return JSONResponse({"error_code": "FILE_NOT_FOUND", "error": "file not found"}, status_code=404)
        except WorkspaceError as exc:
            return _workspace_error_response(exc)
        if mode == "preview":
            preview = await asyncio.to_thread(preview_workspace_file, resolved, vpath, max_bytes=max_bytes)
            return JSONResponse(preview.to_json_dict())
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": _content_disposition_attachment(resolved.name),
        }
        return FileResponse(resolved, headers=headers)

    async def get_lineage(self, request: Request) -> Response:
        workspace = await self._workspace_path(request)
        if workspace is None:
            return JSONResponse({"error": "unknown workspace"}, status_code=404)
        thread_id = request.query_params.get("thread_id") or None
        graph = await asyncio.to_thread(build_lineage, workspace, thread_id=thread_id, root=self._root)
        return JSONResponse(graph.to_json_dict())

    async def get_settings(self, _request: Request) -> Response:
        view = await asyncio.to_thread(get_settings_view, self._root)
        return JSONResponse(view.to_json_dict())

    async def put_settings(self, request: Request) -> Response:
        body, err_resp = await _parse_json_object(request)
        if err_resp is not None or body is None:
            return err_resp or JSONResponse({"error_code": "INVALID_JSON"}, status_code=400)
        try:
            view = await asyncio.to_thread(
                update_settings,
                self._root,
                body,
                on_invalidate=self._on_invalidate,
            )
        except (ValueError, ValidationError) as exc:
            return JSONResponse(
                {
                    "error_code": "INVALID_SETTINGS",
                    "message": _safe_settings_error(exc),
                    "next_step": "Check model settings and configured tool paths.",
                },
                status_code=400,
            )
        return JSONResponse(view.to_json_dict())

    async def refresh_tools(self, _request: Request) -> Response:
        tools = await asyncio.to_thread(
            refresh_tools_status,
            self._root,
            on_invalidate=self._on_invalidate,
        )
        return JSONResponse({"tools": [item.to_json_dict() for item in tools]})

    def _stream_install_tool(self, plugin_id: str) -> StreamingResponse:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

        def _push(event: InstallProgressEvent) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, event.to_dict())

        def _run_sync() -> None:
            try:
                plugin, installed_dir = install_registered_plugin(
                    self._root,
                    plugin_id,
                    on_invalidate=self._on_invalidate,
                    remote_only=True,
                    on_progress=_push,
                )
                tools = refresh_tools_status(self._root, on_invalidate=self._on_invalidate)
                done = {
                    "phase": "done",
                    "percent": 100.0,
                    "plugin_id": plugin.id,
                    "version": plugin.version,
                    "install_dir": str(installed_dir),
                    "tools": [item.to_json_dict() for item in tools],
                }
                loop.call_soon_threadsafe(queue.put_nowait, done)
            except ToolkitError as exc:
                err = {
                    "phase": "error",
                    "error_code": exc.code,
                    "message": exc.message,
                    "next_step": exc.next_step,
                }
                loop.call_soon_threadsafe(queue.put_nowait, err)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        async def _events() -> Any:
            task = asyncio.create_task(asyncio.to_thread(_run_sync))
            try:
                while (item := await queue.get()) is not None:
                    yield f"{json.dumps(item, ensure_ascii=False)}\n"
            finally:
                await task

        return StreamingResponse(
            _events(),
            media_type="application/x-ndjson",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    async def install_tool(self, request: Request) -> Response:
        plugin_id = request.path_params.get("plugin_id", "").strip()
        accept = request.headers.get("accept", "")
        if "application/x-ndjson" in accept or request.query_params.get("stream") == "1":
            return self._stream_install_tool(plugin_id)
        try:
            plugin, installed_dir = await asyncio.to_thread(
                install_registered_plugin,
                self._root,
                plugin_id,
                on_invalidate=self._on_invalidate,
                remote_only=True,
            )
        except ToolkitError as exc:
            return _toolkit_error_response(exc)
        tools = await asyncio.to_thread(
            refresh_tools_status,
            self._root,
            on_invalidate=self._on_invalidate,
        )
        return JSONResponse(
            {
                "plugin_id": plugin.id,
                "version": plugin.version,
                "install_dir": str(installed_dir),
                "tools": [item.to_json_dict() for item in tools],
            },
            status_code=200,
        )

    async def remove_user_plugin(self, request: Request) -> Response:
        plugin_id = request.path_params.get("plugin_id", "").strip()
        try:
            removed = await asyncio.to_thread(
                delete_user_plugin,
                self._root,
                plugin_id,
                on_invalidate=self._on_invalidate,
            )
        except UserPluginError as exc:
            status = 403 if exc.code == "BUILTIN_PLUGIN_PROTECTED" else 400
            return JSONResponse(
                {"error_code": exc.code, "message": exc.message, "next_step": exc.next_step},
                status_code=status,
            )
        if not removed:
            return JSONResponse(
                {
                    "error_code": "USER_PLUGIN_NOT_FOUND",
                    "message": f"User plugin not found: {plugin_id}",
                    "next_step": "Check installed user plugins in Settings.",
                },
                status_code=404,
            )
        return Response(status_code=204)

    async def get_file_tree(self, request: Request) -> Response:
        workspace = await self._workspace_path(request)
        if workspace is None:
            return JSONResponse({"error_code": "UNKNOWN_WORKSPACE", "message": "Unknown workspace."}, status_code=404)
        raw_path = request.query_params.get("path", "/") or "/"
        try:
            entries = await asyncio.to_thread(list_workspace_tree, workspace, raw_path)
        except FileNotFoundError as exc:
            return JSONResponse({"error_code": "NOT_FOUND", "message": str(exc)}, status_code=404)
        except WorkspaceError as exc:
            status = 403 if exc.code == "PATH_OUTSIDE_WORKSPACE" else 400
            return JSONResponse(
                {"error_code": exc.code, "message": exc.message, "next_step": exc.next_step},
                status_code=status,
            )
        norm_rel = raw_path.strip().replace("\\", "/").strip("/")
        norm_path = f"/{norm_rel}" if norm_rel else "/"
        return JSONResponse({"path": norm_path, "entries": [e.to_json_dict() for e in entries]})

    async def get_html_preview(self, request: Request) -> Response:
        workspace = await self._workspace_path_by_id(request.path_params.get("workspace_id", ""))
        if workspace is None:
            return JSONResponse({"error_code": "UNKNOWN_WORKSPACE", "message": "Unknown workspace."}, status_code=404)
        rel_path = request.path_params.get("rel_path", "")
        try:
            resolved, mime, entry_rel = await asyncio.to_thread(
                resolve_html_preview_target,
                workspace,
                rel_path,
                mounted_roots=self._mounted_roots(),
            )
        except FileNotFoundError as exc:
            return JSONResponse({"error_code": "NOT_FOUND", "message": str(exc)}, status_code=404)
        except WorkspaceError as exc:
            return _workspace_error_response(exc)
        headers = {
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": _HTML_PREVIEW_CSP,
        }
        if entry_rel != rel_path.replace("\\", "/").strip("/"):
            ws_id = request.path_params.get("workspace_id", "")
            target_url = f"/files/html/{quote(ws_id, safe='')}/{quote(entry_rel, safe='/')}"
            return RedirectResponse(url=target_url, status_code=307, headers=headers)
        return FileResponse(resolved, media_type=mime, headers=headers)

    async def get_preferences_memory(self, _request: Request) -> Response:
        client = _require_client(self._client_factory)
        item = await client.store.get_item(list(MEMORY_NAMESPACE), _PREFERENCES_STORE_KEY)
        value = _extract_store_item_value(item)
        if value is None:
            return JSONResponse(
                {
                    "path": _PREFERENCES_DISPLAY_PATH,
                    "content": "",
                    "exists": False,
                    "max_bytes": _MAX_PREFERENCES_BYTES,
                }
            )
        try:
            raw_bytes, _ = decode_store_file_bytes(value)
        except FileNotFoundError:
            return JSONResponse(
                {
                    "path": _PREFERENCES_DISPLAY_PATH,
                    "content": "",
                    "exists": False,
                    "max_bytes": _MAX_PREFERENCES_BYTES,
                }
            )
        return JSONResponse(
            {
                "path": _PREFERENCES_DISPLAY_PATH,
                "content": raw_bytes.decode("utf-8", errors="replace"),
                "exists": True,
                "max_bytes": _MAX_PREFERENCES_BYTES,
            }
        )

    async def put_preferences_memory(self, request: Request) -> Response:
        body, err_resp = await _parse_json_object(request)
        if err_resp is not None or body is None:
            return err_resp or JSONResponse({"error_code": "INVALID_JSON"}, status_code=400)
        raw_content = body.get("content")
        if not isinstance(raw_content, str):
            return JSONResponse(
                {"error_code": "INVALID_MEMORY_CONTENT", "message": "Field 'content' must be a string."},
                status_code=400,
            )
        encoded = raw_content.encode("utf-8")
        if len(encoded) > _MAX_PREFERENCES_BYTES:
            return JSONResponse(
                {
                    "error_code": "MEMORY_TOO_LARGE",
                    "message": f"Preferences memory exceeds {_MAX_PREFERENCES_BYTES} bytes ({len(encoded)} bytes).",
                },
                status_code=400,
            )
        client = _require_client(self._client_factory)
        existing_item = await client.store.get_item(list(MEMORY_NAMESPACE), _PREFERENCES_STORE_KEY)
        existing_val = _extract_store_item_value(existing_item)
        created_at = str(existing_val.get("created_at")) if existing_val and existing_val.get("created_at") else None
        await client.store.put_item(
            list(MEMORY_NAMESPACE),
            _PREFERENCES_STORE_KEY,
            encode_store_file_data(raw_content, created_at=created_at),
        )
        return JSONResponse(
            {
                "path": _PREFERENCES_DISPLAY_PATH,
                "content": raw_content,
                "exists": True,
                "max_bytes": _MAX_PREFERENCES_BYTES,
            }
        )

    async def cancel_run(self, request: Request) -> Response:
        ws_id, err_resp = await _extract_workspace_id(request)
        if err_resp is not None or ws_id is None:
            return err_resp or JSONResponse({"error_code": "MISSING_WORKSPACE_ID"}, status_code=400)
        workspace = await self._workspace_path_by_id(ws_id)
        if workspace is None:
            return JSONResponse({"error_code": "UNKNOWN_WORKSPACE", "message": "Unknown workspace."}, status_code=404)
        run_id = request.path_params.get("run_id", "")
        result = await asyncio.to_thread(_cancel_run_or_batch, workspace, run_id)
        if result is None:
            return JSONResponse({"error_code": "RUN_NOT_FOUND", "message": f"Run not found: {run_id}"}, status_code=404)
        return JSONResponse(result, status_code=200)


def build_routes(
    client_factory: ClientFactory | None = None,
    *,
    root: Path | None = None,
    on_invalidate: InvalidateHook | None = None,
) -> tuple[list[Route], WorkspacesLoader]:
    """Construct L4 Starlette routes bound to an injected Agent Server client factory."""
    handlers = _WorkspaceRoutes(client_factory, root=root, on_invalidate=on_invalidate)
    routes = [
        Route("/workspaces", handlers.get_workspaces, methods=["GET"]),
        Route("/workspaces", handlers.create_workspace, methods=["POST"]),
        Route("/workspaces/{workspace_id}", handlers.remove_workspace, methods=["DELETE"]),
        Route("/folders", handlers.get_folders, methods=["GET"]),
        Route("/files", handlers.get_file, methods=["GET"]),
        Route("/files/tree", handlers.get_file_tree, methods=["GET"]),
        Route("/files/html/{workspace_id}/{rel_path:path}", handlers.get_html_preview, methods=["GET"]),
        Route("/runs/lineage", handlers.get_lineage, methods=["GET"]),
        Route("/runs/{run_id}/cancel", handlers.cancel_run, methods=["POST"]),
        Route("/settings", handlers.get_settings, methods=["GET"]),
        Route("/settings", handlers.put_settings, methods=["PUT"]),
        Route("/memory/preferences", handlers.get_preferences_memory, methods=["GET"]),
        Route("/memory/preferences", handlers.put_preferences_memory, methods=["PUT"]),
        Route("/settings/refresh-tools", handlers.refresh_tools, methods=["POST"]),
        Route("/settings/tools/{plugin_id}/install", handlers.install_tool, methods=["POST"]),
        Route("/user-plugins/{plugin_id}", handlers.remove_user_plugin, methods=["DELETE"]),
        *build_extension_routes(root=handlers._root, on_invalidate=on_invalidate),
        *build_study_routes(handlers._workspace_path_by_id, root=handlers._root),
    ]
    return routes, handlers.all_workspaces
