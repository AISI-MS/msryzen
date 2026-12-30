"""Shared full-stack L1 boundary harness: ScriptedToolChatModel, checkpointed graph compiler, and fixtures."""
from __future__ import annotations

import asyncio
import os
import stat
import struct
import sys
import textwrap
import threading
import time
import zlib
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
import yaml
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import Runnable
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.memory import InMemoryStore
from pydantic import ConfigDict

from msryzen.deepagents_ext import AgentFactory
from msryzen.protocol import current_platform

_MEDIA_BLOCK_TYPES: frozenset[str] = frozenset({"image", "image_url", "file", "audio", "video"})
_DEFAULT_GRADER_PAYLOAD: dict[str, Any] = {
    "result": "satisfied",
    "explanation": "All criteria satisfied.",
    "criteria": [{"name": "All criteria satisfied", "passed": True}],
}
_CALL_ID_COUNTER = 0
_CALL_ID_LOCK = threading.Lock()


def _next_call_id(prefix: str = "tc") -> str:
    global _CALL_ID_COUNTER
    with _CALL_ID_LOCK:
        _CALL_ID_COUNTER += 1
        return f"{prefix}-{_CALL_ID_COUNTER}"


def ai_tool_call(
    name: str,
    args: Mapping[str, Any],
    *,
    call_id: str | None = None,
    content: str = "",
) -> AIMessage:
    """Build an AIMessage emitting a single structured tool call."""
    return AIMessage(
        content=content,
        tool_calls=[{"name": name, "args": dict(args), "id": call_id or _next_call_id(), "type": "tool_call"}],
    )


def ai_tool_calls(
    calls: Sequence[tuple[str, Mapping[str, Any]]],
    *,
    content: str = "",
) -> AIMessage:
    """Build an AIMessage emitting multiple structured tool calls."""
    return AIMessage(
        content=content,
        tool_calls=[
            {"name": name, "args": dict(args), "id": _next_call_id(), "type": "tool_call"}
            for name, args in calls
        ],
    )


def _extract_tool_name(tool: Any) -> str:
    if hasattr(tool, "name") and isinstance(tool.name, str):
        return tool.name
    if isinstance(tool, type):
        return tool.__name__
    if isinstance(tool, Mapping):
        if isinstance(tool.get("name"), str):
            return str(tool["name"])
        fn = tool.get("function")
        if isinstance(fn, Mapping) and isinstance(fn.get("name"), str):
            return str(fn["name"])
    return str(tool)


def _extract_media_b64_len(block: Mapping[str, Any]) -> int | None:
    btype = block.get("type")
    if btype not in _MEDIA_BLOCK_TYPES:
        return None
    raw_b64 = block.get("base64")
    if isinstance(raw_b64, str) and raw_b64:
        return len(raw_b64)
    url = block.get("url")
    if btype == "image_url" and isinstance(block.get("image_url"), Mapping):
        url = block["image_url"].get("url")
    if isinstance(url, str) and url.startswith("data:") and ";base64," in url:
        return len(url.partition(";base64,")[2])
    return None


@dataclass(frozen=True)
class RecordedModelCall:
    """Immutable snapshot of one outbound chat model invocation."""

    messages: tuple[BaseMessage, ...]
    bound_tools: tuple[str, ...]
    tool_choice: Any
    is_grader: bool
    is_subagent: bool

    @property
    def system_text(self) -> str:
        """Concatenate text from all SystemMessage entries in this model call."""
        parts: list[str] = []
        for msg in self.messages:
            if not isinstance(msg, SystemMessage):
                continue
            if isinstance(msg.content, str):
                parts.append(msg.content)
            elif isinstance(msg.content, list):
                parts.extend(
                    str(blk.get("text", ""))
                    for blk in msg.content
                    if isinstance(blk, Mapping) and blk.get("type") == "text"
                )
        return "\n".join(parts)

    @property
    def media_blocks(self) -> list[tuple[int, int, int]]:
        """Return (msg_index, block_index, base64_len) for every inline media block in messages."""
        found: list[tuple[int, int, int]] = []
        for msg_idx, msg in enumerate(self.messages):
            if not isinstance(msg.content, list):
                continue
            for blk_idx, blk in enumerate(msg.content):
                if not isinstance(blk, Mapping):
                    continue
                b64_len = _extract_media_b64_len(blk)
                if b64_len is not None:
                    found.append((msg_idx, blk_idx, b64_len))
        return found


ScriptItem = AIMessage | Callable[[RecordedModelCall], AIMessage]
GraderItem = Mapping[str, Any] | AIMessage | Callable[[RecordedModelCall], Mapping[str, Any] | AIMessage]


@dataclass
class _ScriptState:
    calls: list[RecordedModelCall] = field(default_factory=list)
    grader_calls: list[RecordedModelCall] = field(default_factory=list)
    main_queue: deque[ScriptItem] = field(default_factory=deque)
    subagent_queue: deque[ScriptItem] = field(default_factory=deque)
    grader_queue: deque[GraderItem] = field(default_factory=deque)
    handler: Callable[[RecordedModelCall], AIMessage] | None = None
    default_grader: dict[str, Any] = field(default_factory=lambda: dict(_DEFAULT_GRADER_PAYLOAD))
    lock: Any = field(default_factory=threading.Lock)


class ScriptedToolChatModel(BaseChatModel):
    """Deterministic BaseChatModel recording bound tools and supporting GraderResponse tool calls."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    script_state: _ScriptState = field(default_factory=_ScriptState)
    bound_tool_names: tuple[str, ...] = ()
    bound_tool_choice: Any = None

    @classmethod
    def scripted(
        cls,
        responses: Sequence[ScriptItem] = (),
        *,
        subagent_responses: Sequence[ScriptItem] = (),
        grader_responses: Sequence[GraderItem] = (),
        handler: Callable[[RecordedModelCall], AIMessage] | None = None,
        default_grader: Mapping[str, Any] | None = None,
    ) -> ScriptedToolChatModel:
        """Construct a scripted chat model with independent main, subagent, and grader queues."""
        state = _ScriptState(
            main_queue=deque(responses),
            subagent_queue=deque(subagent_responses),
            grader_queue=deque(grader_responses),
            handler=handler,
            default_grader=dict(default_grader) if default_grader is not None else dict(_DEFAULT_GRADER_PAYLOAD),
        )
        return cls(script_state=state)

    @property
    def _llm_type(self) -> str:
        return "msryzen-scripted-test-chat"

    @property
    def calls(self) -> list[RecordedModelCall]:
        """Return every recorded model call across main, subagent, and grader invocations."""
        return self.script_state.calls

    @property
    def main_calls(self) -> list[RecordedModelCall]:
        """Return recorded main-agent model calls."""
        return [c for c in self.script_state.calls if not c.is_grader and not c.is_subagent]

    @property
    def subagent_calls(self) -> list[RecordedModelCall]:
        """Return recorded subagent model calls."""
        return [c for c in self.script_state.calls if c.is_subagent]

    @property
    def grader_calls(self) -> list[RecordedModelCall]:
        """Return recorded RubricMiddleware grader calls."""
        return self.script_state.grader_calls

    def push_main(self, *items: ScriptItem) -> None:
        """Append additional responses to the main-agent script queue."""
        with self.script_state.lock:
            self.script_state.main_queue.extend(items)

    def push_subagent(self, *items: ScriptItem) -> None:
        """Append additional responses to the subagent script queue."""
        with self.script_state.lock:
            self.script_state.subagent_queue.extend(items)

    def push_grader(self, *items: GraderItem) -> None:
        """Append additional responses to the Rubric grader script queue."""
        with self.script_state.lock:
            self.script_state.grader_queue.extend(items)

    def bind_tools(
        self,
        tools: Sequence[Any],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, Any]:
        """Capture bound tool names on a lightweight copy sharing script state."""
        _ = kwargs
        names = tuple(_extract_tool_name(tool) for tool in tools)
        return self.model_copy(update={"bound_tool_names": names, "bound_tool_choice": tool_choice})

    def _resolve_grader_item(self, item: GraderItem, recorded: RecordedModelCall) -> AIMessage:
        resolved = item(recorded) if callable(item) else item
        if isinstance(resolved, AIMessage):
            return resolved
        return ai_tool_call("GraderResponse", resolved, call_id=_next_call_id("grader"))

    def _next_reply(self, messages: list[BaseMessage]) -> AIMessage:
        is_grader = "GraderResponse" in self.bound_tool_names
        is_subagent = not is_grader and (
            "install_user_plugin" in self.bound_tool_names or "validate_user_plugin" in self.bound_tool_names
        )
        recorded = RecordedModelCall(
            messages=tuple(messages),
            bound_tools=self.bound_tool_names,
            tool_choice=self.bound_tool_choice,
            is_grader=is_grader,
            is_subagent=is_subagent,
        )
        with self.script_state.lock:
            self.script_state.calls.append(recorded)
            if is_grader:
                self.script_state.grader_calls.append(recorded)
                grader_item: GraderItem = (
                    self.script_state.grader_queue.popleft()
                    if self.script_state.grader_queue
                    else self.script_state.default_grader
                )
                return self._resolve_grader_item(grader_item, recorded)
            handler = self.script_state.handler
            item: ScriptItem | None = None
            if handler is None:
                queue = self.script_state.subagent_queue if is_subagent else self.script_state.main_queue
                item = queue.popleft() if queue else None
        if handler is not None:
            return handler(recorded)
        if item is None:
            return AIMessage(content="done")
        return item(recorded) if callable(item) else item

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        _ = (stop, run_manager, kwargs)
        return ChatResult(generations=[ChatGeneration(message=self._next_reply(messages))])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        _ = (stop, run_manager, kwargs)
        return ChatResult(generations=[ChatGeneration(message=self._next_reply(messages))])


def compile_test_graph(
    factory: AgentFactory,
    workspace: Path,
    model: BaseChatModel,
    *,
    saver: InMemorySaver | None = None,
    store: InMemoryStore | None = None,
) -> tuple[CompiledStateGraph[Any, Any, Any, Any], InMemorySaver, InMemoryStore]:
    """Build the full AgentFactory graph and attach InMemorySaver/InMemoryStore without editing prod code."""
    resolved_saver = saver if saver is not None else InMemorySaver()
    resolved_store = store if store is not None else InMemoryStore()
    raw_graph = factory.build_agent(workspace, model=model)
    compiled = raw_graph.copy(update={"checkpointer": resolved_saver, "store": resolved_store})
    return compiled, resolved_saver, resolved_store


def make_thread_config(
    thread_id: str,
    *,
    approval_mode: str = "yolo",
    workspace_id: str = "ws1",
) -> dict[str, Any]:
    """Build a standard RunnableConfig carrying thread_id, approval_mode, and workspace_id."""
    return {
        "configurable": {"thread_id": thread_id, "approval_mode": approval_mode},
        "metadata": {"workspace_id": workspace_id, "approval_mode": approval_mode},
    }


def write_executable_script(path: Path, python_body: str) -> Path:
    """Write a cross-platform executable test script (shebang on POSIX, .cmd wrapper on Windows)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = textwrap.dedent(python_body).lstrip()
    if os.name == "nt" and path.suffix.lower() != ".py":
        py_path = path.with_suffix(".py")
        cmd_path = path.with_suffix(".cmd")
        py_path.write_text(body, encoding="utf-8")
        cmd_path.write_text(f'@echo off\r\n"{sys.executable}" "%~dp0{py_path.name}" %*\r\n', encoding="utf-8")
        return cmd_path
    path.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    if os.name != "nt":
        path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _seed_builtin_plugin(root: Path, plat: str) -> None:
    plugin_dir = root / "plugins" / "builtin-demo"
    skill_dir = plugin_dir / "skills" / "builtin-demo"
    bin_dir = root / "builtin_bins" / "builtin-demo"
    skill_dir.mkdir(parents=True)
    exe = write_executable_script(
        bin_dir / "builtin-demo-bin",
        """
        import sys
        from pathlib import Path
        args = sys.argv[1:]
        in_path = Path(args[0]) if args else None
        text = in_path.read_text(encoding="utf-8") if in_path and in_path.is_file() else ""
        if "FAIL" in text:
            sys.stderr.write("forced failure\\n")
            sys.exit(1)
        Path("result.tsv").write_text(f"ok\\t{text.strip()}\\n", encoding="utf-8")
        print("builtin-demo-ok")
        """,
    )
    (plugin_dir / "plugin.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "id": "builtin-demo",
            "version": "1.0.0",
            "platforms": {plat: {"acquire": {"source": "manual"}, "bin_dir": ".", "exe_suffix": ""}},
        }),
        encoding="utf-8",
    )
    (skill_dir / "tool.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "id": "builtin-demo",
            "program": exe.name,
            "inputs": [{"name": "raw", "types": ["txt"], "required": True, "stage": "link"}],
            "params": {},
            "command": {"args": ["{input:raw}"]},
            "outputs": [{"pattern": "result.tsv", "type": "tsv", "required": True}],
        }),
        encoding="utf-8",
    )
    (skill_dir / "SKILL.md").write_text(
        "---\nname: builtin-demo\ndescription: Builtin demo tool.\n---\n\n# builtin-demo\n",
        encoding="utf-8",
    )
    (root / "config" / "tool_locations.yml").write_text(
        yaml.safe_dump({"builtin-demo": str(exe.resolve())}),
        encoding="utf-8",
    )


def make_test_repo(
    tmp_path: Path,
    *,
    include_builtin_plugin: bool = True,
    include_skills: bool = True,
) -> Path:
    """Create a minimal isolated repository root with filetypes, config, optional builtin plugin and skill."""
    root = tmp_path / "repo"
    (root / "plugins").mkdir(parents=True)
    (root / "config").mkdir(parents=True)
    (root / "plugins" / "filetypes.yml").write_text(
        yaml.safe_dump({
            "protocol": 1,
            "types": {
                "txt": {"extensions": [".txt"], "label": "Text", "preview": "text"},
                "tsv": {"extensions": [".tsv"], "label": "TSV", "preview": "table"},
                "fasta": {"extensions": [".fasta"], "label": "FASTA", "preview": "text"},
                "mzml": {"extensions": [".mzML", ".mzml"], "label": "mzML", "preview": "none"},
            },
        }),
        encoding="utf-8",
    )
    (root / "config" / "tool_locations.yml").write_text("{}\n", encoding="utf-8")
    if include_builtin_plugin:
        _seed_builtin_plugin(root, current_platform())
    if include_skills:
        skill_dir = root / "skills" / "demo-domain-skill"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text(
            "---\nname: demo-domain-skill\ndescription: Builtin domain workflow skill.\n---\n\n# Demo skill\n",
            encoding="utf-8",
        )
    return root


def find_tool_messages(messages: Sequence[BaseMessage], name: str | None = None) -> list[ToolMessage]:
    """Filter ToolMessage entries from a transcript, optionally matching tool name."""
    return [m for m in messages if isinstance(m, ToolMessage) and (name is None or m.name == name)]


def extract_interrupts(result: Mapping[str, Any]) -> list[Any]:
    """Return the list of LangGraph interrupt objects from an invoke/ainvoke result dict."""
    raw = result.get("__interrupt__")
    return list(raw) if isinstance(raw, (list, tuple)) else []


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def build_png_bytes(width: int, height: int, *, noisy: bool = False) -> bytes:
    """Create a valid RGB PNG stream in pure Python without requiring Pillow."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row_len = width * 3
    if noisy:
        raw_rows = b"".join(b"\x00" + os.urandom(row_len) for _ in range(height))
        idat = zlib.compress(raw_rows, level=0)
    else:
        row = b"\x00" + (b"\x28\x78\xc8" * width)
        idat = zlib.compress(row * height, level=1)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def build_png_bomb_bytes(width: int = 10_000, height: int = 10_000) -> bytes:
    """Build a tiny (<1 KB) PNG header claiming >40M pixels to test decompression-bomb rejection."""
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x02\x00\x00\x00"
    )


def clear_proxy_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove host proxy environment variables so loopback HTTP and model checks stay isolated."""
    for var in ("ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(var, raising=False)


async def wait_until(
    predicate: Callable[[], bool],
    *,
    timeout_s: float = 15.0,
    interval_s: float = 0.05,
) -> bool:
    """Poll predicate asynchronously using short asyncio.sleep steps without blocking time.sleep."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(interval_s)
    return predicate()


class FakeStore:
    """Minimal async Agent Server store stub for Starlette create_app HTTP route tests."""

    def __init__(self, items: Sequence[Mapping[str, Any]] = ()) -> None:
        self._items: dict[str, dict[str, Any]] = {
            str(item["id"]): {k: v for k, v in item.items() if k != "id"} for item in items
        }

    async def search_items(self, _namespace: list[str], *, limit: int = 1000) -> dict[str, Any]:
        return {"items": [{"key": k, "value": v} for k, v in list(self._items.items())[:limit]]}


class FakeClient:
    """Minimal Agent Server client stub exposing FakeStore for workspace routes."""

    def __init__(self, workspaces: Sequence[Mapping[str, Any]] = ()) -> None:
        self.store = FakeStore(workspaces)
