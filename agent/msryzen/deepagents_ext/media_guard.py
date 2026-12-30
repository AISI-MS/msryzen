"""L3 media payload guard preventing oversized inline images/blobs from triggering HTTP 413."""
from __future__ import annotations

import base64
import binascii
import io
import logging
import struct
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse, ToolCallRequest
from langchain_core.messages import AnyMessage, BaseMessage, ToolMessage
from langgraph.types import Command

logger = logging.getLogger(__name__)

_DEFAULT_MAX_IMAGE_BYTES = 512 * 1024
_DEFAULT_MAX_IMAGE_DIM = 1600
_DEFAULT_MAX_BINARY_BYTES = 1024 * 1024
_DEFAULT_MAX_REQUEST_MEDIA_B64_BYTES = 2_000_000
# Allow multi-page screenshot/figure comparisons while the byte cap strictly guards gateway limits.
_DEFAULT_MAX_RECENT_MEDIA_BLOCKS = 8
_MAX_DECODE_PIXELS = 40_000_000
_MEDIA_BLOCK_TYPES: frozenset[str] = frozenset({"image", "image_url", "file", "audio", "video"})


def _extract_b64_payload(block: Mapping[str, Any]) -> tuple[str, str] | None:
    """Return (base64_str, mime_type) for an inline media block, or None if not inline."""
    btype = block.get("type")
    if btype not in _MEDIA_BLOCK_TYPES:
        return None
    raw_b64 = block.get("base64")
    if isinstance(raw_b64, str) and raw_b64:
        mime = str(block.get("mime_type") or "application/octet-stream")
        return raw_b64, mime
    url = block.get("url")
    if btype == "image_url" and isinstance(block.get("image_url"), Mapping):
        url = block["image_url"].get("url")
    if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
        header, _, payload = url.partition(";base64,")
        return payload, header[5:] or "application/octet-stream"
    return None


def _omitted_notice(path: str | None, size_kb: int, reason: str) -> dict[str, str]:
    label = f" '{path}'" if path else ""
    return {"type": "text", "text": f"[Media attachment{label} ({size_kb} KB) omitted: {reason}]"}


def _encode_resized_image(raw_bytes: bytes, *, max_dim: int, max_bytes: int) -> tuple[bytes, str, tuple[int, int], tuple[int, int]] | None:
    """Downscale an image via Pillow to fit within max_dim and max_bytes; returns None on decode/bomb failure."""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        return None

    prev_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = _MAX_DECODE_PIXELS
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            orig_size = opened.size
            if orig_size[0] * orig_size[1] > _MAX_DECODE_PIXELS:
                return None
            img = opened.copy()
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return None
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit

    if max(img.size) > max_dim:
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    new_size = img.size

    png_buf = io.BytesIO()
    img.save(png_buf, format="PNG", optimize=True)
    png_data = png_buf.getvalue()
    if len(png_data) <= max_bytes:
        return png_data, "image/png", orig_size, new_size

    rgb = img.convert("RGB")
    for quality in (85, 70, 55):
        jpg_buf = io.BytesIO()
        rgb.save(jpg_buf, format="JPEG", quality=quality, optimize=True)
        jpg_data = jpg_buf.getvalue()
        if len(jpg_data) <= max_bytes:
            return jpg_data, "image/jpeg", orig_size, new_size
    return None


def _parse_png_dimensions(raw_bytes: bytes) -> tuple[int, int] | None:
    if len(raw_bytes) < 24 or not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n") or raw_bytes[12:16] != b"IHDR":
        return None
    width, height = struct.unpack(">II", raw_bytes[16:24])
    return (width, height) if width > 0 and height > 0 else None


def _has_known_image_magic(raw_bytes: bytes) -> bool:
    if raw_bytes.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")):
        return True
    return len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"


def _inspect_image_safety(raw_bytes: bytes, *, max_dim: int) -> tuple[bool, bool]:
    """Return (is_valid_safe, needs_resize) without decoding huge decompression bombs."""
    png_dims = _parse_png_dimensions(raw_bytes)
    if png_dims is not None and png_dims[0] * png_dims[1] > _MAX_DECODE_PIXELS:
        return False, False
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError:
        if not _has_known_image_magic(raw_bytes):
            return False, False
        if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n") and png_dims is None:
            return False, False
        needs_resize = png_dims is not None and max(png_dims) > max_dim
        return True, needs_resize

    prev_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = _MAX_DECODE_PIXELS
    try:
        with Image.open(io.BytesIO(raw_bytes)) as opened:
            dims = opened.size
            if dims[0] <= 0 or dims[1] <= 0 or dims[0] * dims[1] > _MAX_DECODE_PIXELS:
                return False, False
            opened.verify()
        return True, max(dims) > max_dim
    except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return False, False
    finally:
        Image.MAX_IMAGE_PIXELS = prev_limit


def _sanitize_tool_media_block(
    block: Any,
    *,
    file_path: str | None,
    max_image_bytes: int,
    max_image_dim: int,
    max_binary_bytes: int,
) -> list[Any]:
    if not isinstance(block, Mapping):
        return [block]
    extracted = _extract_b64_payload(block)
    if extracted is None:
        return [block]
    b64_str, _mime = extracted
    approx_bytes = (len(b64_str) * 3) // 4
    btype = block.get("type")

    if btype not in {"image", "image_url"}:
        if approx_bytes <= max_binary_bytes:
            return [block]
        return [_omitted_notice(file_path, approx_bytes // 1024, "exceeds single-attachment size limit")]

    try:
        raw_bytes = base64.b64decode(b64_str, validate=False)
    except (ValueError, binascii.Error):
        return [_omitted_notice(file_path, approx_bytes // 1024, "invalid base64 image payload")]

    # Inspect header & pixel bounds even for <max_image_bytes payloads so small bombs/corrupt files cannot bypass.
    is_valid, needs_resize = _inspect_image_safety(raw_bytes, max_dim=max_image_dim)
    if not is_valid:
        reason = (
            "image is corrupt or exceeds safe pixel/byte limits (check for runaway figure dimensions or "
            "bbox_inches='tight'); regenerate cleanly before inspecting"
        )
        return [_omitted_notice(file_path, len(raw_bytes) // 1024, reason)]
    if len(raw_bytes) <= max_image_bytes and not needs_resize:
        return [block]

    resized = _encode_resized_image(raw_bytes, max_dim=max_image_dim, max_bytes=max_image_bytes)
    if resized is None:
        reason = (
            "image exceeds safe pixel/byte limits (check for runaway figure dimensions or bbox_inches='tight'); "
            "regenerate at compact dimensions/DPI before inspecting"
        )
        return [_omitted_notice(file_path, len(raw_bytes) // 1024, reason)]

    new_bytes, new_mime, orig_size, new_size = resized
    new_b64 = base64.b64encode(new_bytes).decode("ascii")
    note = (
        f"[Note: Image{f' {file_path}' if file_path else ''} downscaled from "
        f"{orig_size[0]}x{orig_size[1]} ({len(raw_bytes) // 1024} KB) to "
        f"{new_size[0]}x{new_size[1]} ({len(new_bytes) // 1024} KB, {new_mime}) for safe inspection.]"
    )
    return [
        {"type": "image", "base64": new_b64, "mime_type": new_mime},
        {"type": "text", "text": note},
    ]


def sanitize_tool_message_media(
    message: ToolMessage,
    *,
    max_image_bytes: int = _DEFAULT_MAX_IMAGE_BYTES,
    max_image_dim: int = _DEFAULT_MAX_IMAGE_DIM,
    max_binary_bytes: int = _DEFAULT_MAX_BINARY_BYTES,
) -> ToolMessage:
    """Downscale or bound oversized inline media blocks on a ToolMessage before checkpointing."""
    if not isinstance(message.content, list):
        return message
    raw_path = message.additional_kwargs.get("read_file_path") if isinstance(message.additional_kwargs, Mapping) else None
    file_path = raw_path if isinstance(raw_path, str) else None
    new_blocks: list[Any] = []
    changed = False
    for block in message.content:
        replaced = _sanitize_tool_media_block(
            block,
            file_path=file_path,
            max_image_bytes=max_image_bytes,
            max_image_dim=max_image_dim,
            max_binary_bytes=max_binary_bytes,
        )
        if len(replaced) != 1 or replaced[0] is not block:
            changed = True
        new_blocks.extend(replaced)
    if not changed:
        return message
    return message.model_copy(update={"content": new_blocks})


def _media_locations(messages: Sequence[AnyMessage]) -> list[tuple[int, int, int, str | None]]:
    """Return (msg_idx, block_idx, b64_len, optional_path) for every inline media block in message order."""
    locs: list[tuple[int, int, int, str | None]] = []
    for msg_idx, msg in enumerate(messages):
        if not isinstance(msg, BaseMessage) or not isinstance(msg.content, list):
            continue
        extra = msg.additional_kwargs if isinstance(msg.additional_kwargs, Mapping) else {}
        path = extra.get("read_file_path") if isinstance(extra.get("read_file_path"), str) else None
        for blk_idx, block in enumerate(msg.content):
            if not isinstance(block, Mapping):
                continue
            extracted = _extract_b64_payload(block)
            if extracted is not None:
                locs.append((msg_idx, blk_idx, len(extracted[0]), path))
    return locs


def prune_request_media_messages(
    messages: Sequence[AnyMessage],
    *,
    max_recent_blocks: int = _DEFAULT_MAX_RECENT_MEDIA_BLOCKS,
    max_total_b64_bytes: int = _DEFAULT_MAX_REQUEST_MEDIA_B64_BYTES,
) -> list[AnyMessage]:
    """Return a copy of messages keeping only recent media blocks within the outbound byte budget."""
    locs = _media_locations(messages)
    if not locs:
        return list(messages)

    keep: set[tuple[int, int]] = set()
    used_bytes = 0
    for msg_idx, blk_idx, b64_len, _path in reversed(locs):
        if len(keep) >= max_recent_blocks:
            break
        if used_bytes + b64_len > max_total_b64_bytes:
            continue
        keep.add((msg_idx, blk_idx))
        used_bytes += b64_len

    if len(keep) == len(locs):
        return list(messages)

    path_by_pos = {(m_i, b_i): (b64_len, path) for m_i, b_i, b64_len, path in locs}
    result: list[AnyMessage] = []
    for msg_idx, msg in enumerate(messages):
        if not isinstance(msg, BaseMessage) or not isinstance(msg.content, list):
            result.append(msg)
            continue
        updated_blocks: list[Any] = []
        changed = False
        for blk_idx, block in enumerate(msg.content):
            pos = (msg_idx, blk_idx)
            if pos in path_by_pos and pos not in keep:
                b64_len, path = path_by_pos[pos]
                # Avoid telling the model to re-read pruned media, which triggers cyclic thrashing.
                reason = (
                    "older or oversized media pruned from request context to stay within gateway payload limits; "
                    "do not re-read in a loop—rely on prior observations or inspect fewer images at a time"
                )
                updated_blocks.append(_omitted_notice(path, b64_len // 1024, reason))
                changed = True
            else:
                updated_blocks.append(block)
        result.append(msg.model_copy(update={"content": updated_blocks}) if changed else msg)
    return result


class MediaPayloadGuardMiddleware(AgentMiddleware[Any, Any]):
    """Bounds inline image/media size on tool return and prunes historical media on model requests."""

    def __init__(
        self,
        *,
        max_image_bytes: int = _DEFAULT_MAX_IMAGE_BYTES,
        max_image_dim: int = _DEFAULT_MAX_IMAGE_DIM,
        max_binary_bytes: int = _DEFAULT_MAX_BINARY_BYTES,
        max_recent_blocks: int = _DEFAULT_MAX_RECENT_MEDIA_BLOCKS,
        max_total_b64_bytes: int = _DEFAULT_MAX_REQUEST_MEDIA_B64_BYTES,
    ) -> None:
        super().__init__()
        self._max_image_bytes = max_image_bytes
        self._max_image_dim = max_image_dim
        self._max_binary_bytes = max_binary_bytes
        self._max_recent_blocks = max_recent_blocks
        self._max_total_b64_bytes = max_total_b64_bytes

    def _sanitize_tool_result(self, result: ToolMessage | Command[Any]) -> ToolMessage | Command[Any]:
        if isinstance(result, ToolMessage):
            return sanitize_tool_message_media(
                result,
                max_image_bytes=self._max_image_bytes,
                max_image_dim=self._max_image_dim,
                max_binary_bytes=self._max_binary_bytes,
            )
        return result

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """Sanitize oversized inline media returned by any tool before state persistence."""
        return self._sanitize_tool_result(handler(request))

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Async variant sanitizing oversized inline media returned by any tool."""
        return self._sanitize_tool_result(await handler(request))

    def _prune_request(self, request: ModelRequest) -> ModelRequest:
        pruned = prune_request_media_messages(
            request.messages,
            max_recent_blocks=self._max_recent_blocks,
            max_total_b64_bytes=self._max_total_b64_bytes,
        )
        return request.override(messages=pruned)

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        """Keep outbound model requests within gateway media byte limits."""
        return handler(self._prune_request(request))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        """Async variant keeping outbound model requests within gateway media byte limits."""
        return await handler(self._prune_request(request))
