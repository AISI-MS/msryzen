"""L3 lazy Deep Agents assembly, multi-provider chat model builder, and versioned AgentFactory."""
from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx
from deepagents import create_deep_agent
from deepagents.backends import FilesystemBackend, LocalShellBackend, StoreBackend
from deepagents.backends.protocol import BackendProtocol
from deepagents.middleware.permissions import FilesystemPermission
from deepagents.middleware.subagents import SubAgent
from langchain.agents.middleware import (
    InterruptOnConfig,
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
)
from langchain.chat_models import base as _lc_chat_base
from langchain.chat_models import init_chat_model
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_core.runnables import Runnable, RunnableConfig
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI
from langgraph.graph.state import CompiledStateGraph
from langgraph_sdk.runtime import ServerRuntime
from openai import APIConnectionError, APITimeoutError

from ..models import ModelSettings
from ..protocol import Registry, invalidate_probe_cache, load_locations, load_registry
from ..runtime import (
    RuntimeEnvironment,
    UserPluginPaths,
    get_data_dir,
    get_mcp_manager,
    get_user_skills_dir,
    load_model_settings,
    managed_tools_dir,
    user_plugins_dir,
    user_skills_fingerprint,
    valid_user_skill_names,
)
from ..runtime import user_locations_path as default_user_locations_path
from ..utils import clean_shell_env
from .approval import build_interrupt_on
from .backend import DEFAULT_EXEC_TIMEOUT, WorkspaceCompositeBackend
from .budget_guard import RunBudgetNoticeMiddleware
from .mcp_tools import ensure_mcp_tool_builder_registered
from .media_guard import MediaPayloadGuardMiddleware
from .memory_policy import build_memory_middleware
from .middleware import BackgroundJobMiddleware, is_blocked_sleep_or_poll
from .plugin_tools import (
    SkillsReloadMiddleware,
    UserPluginInstallerConfig,
    make_install_tool,
    make_install_user_plugin_tool,
    make_propose_user_skill_tool,
    make_validate_user_plugin_tool,
)
from .rubric import BackgroundAwareRubricMiddleware
from .study_tools import STUDY_FS_PERMISSIONS, make_study_tools
from .todo_hygiene import TodoHygieneMiddleware
from .tools import make_run_background_command_tool, make_run_tool

WORKSPACE_NAMESPACE: tuple[str, ...] = ("workspaces",)
MEMORY_NAMESPACE: tuple[str, ...] = ("memories",)
MEMORY_SOURCES: tuple[str, ...] = ("/memories/AGENTS.md",)
_DEFAULT_MODEL = "deepseek-v4.1-flash"
_DEFAULT_BASE_URL = "https://open.bohrium.com/openapi/model-gateway/v1"
_DEFAULT_TIMEOUT_S = 240
# Allows 12-20 trial searches (including multi-stage coupled pipelines) + holdout verification to finish in one turn.
_MAIN_MODEL_CALL_LIMIT = 150
_SUBAGENT_MODEL_CALL_LIMIT = 20
_PLUGIN_INTEGRATOR_MODEL_CALL_LIMIT = 45
_MODEL_RETRY_LIMIT = 3

SYSTEM_PROMPT = (
    "You are a helpful proteomics assistant working in the user's workspace. "
    "In file tools and run_tool, '/' is the workspace root (e.g. /data/sample.mzML). "
    "execute runs shell commands from the workspace root, so use relative paths there (e.g. data/sample.mzML). "
    "Stay strictly within your workspace and mounted read-only roots (/plugins, /user_plugins, /skills, /user_skills, /memories); "
    "never inspect host server code, /proc, or external service internals when an external tool or MCP returns an error. "
    "For registered computational tools (listed in your skills), read the skill's SKILL.md first "
    "and execute them via run_tool rather than raw shell commands or manual polling loops. "
    "When run_tool reports TOOL_NOT_INSTALLED, call install_tool only if next_step indicates it is installable; "
    "otherwise share the official download URL and ask the user to install it and configure its path in Settings. "
    "To integrate or register a new user-installed CLI tool as a custom plugin, "
    "delegate directly to the plugin-integrator subagent via task. "
    "When delegating via task to a stateless subagent, always include all concrete paths, parameters, and prior findings in the task description. "
    "For multiple samples or parameter settings of the same step, pass a list of input mappings to run_tool for concurrent batch execution; "
    "for long-running jobs, set background=True (or use run_background_command for long custom scripts), "
    "briefly report the run/batch ID, and end your turn to wait for automatic completion notification. "
    "Consolidate data inspection, statistics, plotting, and report generation into cohesive scripts rather than many tiny shell probes. "
    "For complex multi-step workflows, track progress with write_todos. "
    "For structured parameter optimization or comparative exploration, read /skills/parameter-search/SKILL.md "
    "and use study_init, study_suggest, study_record, and study_conclude. "
    "Reply in the user's language."
)

DEFAULT_FILESYSTEM_PERMISSIONS: tuple[FilesystemPermission, ...] = (
    FilesystemPermission(
        operations=["write"],
        paths=[
            "/plugins",
            "/plugins/**",
            "/user_plugins",
            "/user_plugins/**",
            "/skills",
            "/skills/**",
            "/user_skills",
            "/user_skills/**",
            "/runs/*/run.json",
            "/runs/*/batch.json",
        ],
        mode="deny",
    ),
    *STUDY_FS_PERMISSIONS,
)

_ISOLATED_GP_SUBAGENT_PROMPT = (
    "You are a bounded research helper inside the user's workspace. "
    "Inspect files within the workspace and mounted roots and summarize findings concisely. "
    "If a required path was omitted from the task description, return immediately asking the caller for it instead of scanning host root '/'. "
    "Do not launch long-running background computations."
)

_PLUGIN_INTEGRATOR_PROMPT = (
    "You integrate custom user-installed CLI tools into MSRyzen as protocol v1 user plugins. "
    "Work fast and install the complete working plugin directly (never install throwaway probe stubs): "
    "(1) inspect the user's executable `--help`/behavior and read `/plugins/filetypes.yml` "
    "(plus one example under `/plugins/` if needed—never inspect host repository source code); "
    "(2) author strict protocol v1 YAML (unknown keys are forbidden): "
    "`plugin_yaml` keys ONLY: `protocol: 1`, `id`, `version`, optional `license: {}`, "
    "`platforms: {<linux-64|win-64|any>: {acquire: {source: manual}, bin_dir: \".\", exe_suffix: \"\"}}`; "
    "`tool_yaml` keys ONLY: `protocol: 1`, `id`, `program` (executable filename resolved via `tool_location` or PATH), "
    "`inputs: [{name, types, required, multiple, stage, rename}]`, "
    "`params: {<k>: {type, default, cli: {flag, style}}}` where `style` is `separate|equals|attached|switch|repeat|positional` "
    "(`attached` renders `-Fvalue` with no space), "
    "`command: {args: [...]}` (declarative `command.args` ONLY; supports whole-token `{params}`/`{input:<name>}`/`{param:<name>}` "
    "and embedded `-F{input:<name>}`/`{run_dir}`/`{input.<name>.stem}`; omitted optional inputs vanish cleanly; commands run with cwd=run_dir; `command.script` is forbidden), "
    "`outputs: [{pattern, type, required}]`, optional `stdout`/`success`/`resources`/`allow_extra_args`; "
    "`skill_md` frontmatter `---\\nname: <tool_id>\\ndescription: ...\\n---`; "
    "(3) pass the executable's absolute file or directory path in `tool_location`, call `validate_user_plugin` first "
    "for a side-effect-free schema/executable/argv dry-run, and only call `install_user_plugin` once validation passes "
    "(pass `replace_existing=true` if updating an existing custom user plugin; direct writes to `/plugins/**` and `/user_plugins/**` are denied). "
    "If the caller omitted the executable path and it is not on PATH or under `/user_plugins`, stop immediately and ask the caller for the exact path—never scan host root `/`. "
    "Never collide with builtin plugin or tool IDs; use lowercase alphanumeric + hyphens (e.g. `tool-v2`, no dots)."
)


class _TopologyPlaceholderModel(BaseChatModel):
    """Key-free placeholder chat model used solely for read-only graph topology inspection."""

    @property
    def _llm_type(self) -> str:
        return "msryzen-topology-placeholder"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise RuntimeError("Topology graph is read-only and cannot invoke a chat model.")

    def bind_tools(
        self,
        tools: Sequence[Any],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> Runnable[Any, Any]:
        return self


def _extract_status_code(exc: BaseException) -> int | None:
    direct = getattr(exc, "status_code", None)
    if isinstance(direct, int) and not isinstance(direct, bool):
        return direct
    response = getattr(exc, "response", None)
    nested = getattr(response, "status_code", None) if response is not None else None
    if isinstance(nested, int) and not isinstance(nested, bool):
        return nested
    return None


def is_retryable_model_error(exc: Exception) -> bool:
    """Retry only transient 429/5xx/connection/timeout errors; never retry 4xx client errors."""
    status = _extract_status_code(exc)
    if status is not None:
        return status == 429 or 500 <= status < 600
    return isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            httpx.TimeoutException,
            httpx.TransportError,
            APITimeoutError,
            APIConnectionError,
        ),
    )


def _resolve_max_input_tokens(saved: ModelSettings, source: Mapping[str, str]) -> int | None:
    if saved.max_input_tokens is not None and saved.max_input_tokens > 0:
        return saved.max_input_tokens
    raw_max = source.get("MSRYZEN_MAX_INPUT_TOKENS", "").strip()
    if raw_max.isdigit() and int(raw_max) > 0:
        return int(raw_max)
    return None


def _apply_max_input_tokens(model: BaseChatModel, max_input_tokens: int | None) -> BaseChatModel:
    if max_input_tokens is None or max_input_tokens <= 0:
        return model
    existing = getattr(model, "profile", None)
    base_profile = dict(existing) if isinstance(existing, Mapping) else {}
    model.profile = {**base_profile, "max_input_tokens": max_input_tokens}
    return model


def _has_known_provider_prefix(model_spec: str) -> bool:
    if ":" not in model_spec:
        return False
    prefix = model_spec.split(":", maxsplit=1)[0].replace("-", "_").lower()
    providers = getattr(_lc_chat_base, "_BUILTIN_PROVIDERS", frozenset({"openai", "anthropic", "google_genai"}))
    return prefix in providers


def build_chat_model(
    env: Mapping[str, str] | None = None,
    *,
    root: Path | None = None,
) -> BaseChatModel:
    """Construct the configured chat model with max_retries=0 so ModelRetryMiddleware owns retries."""
    source = os.environ if env is None else env
    saved = load_model_settings(root) if root is not None else ModelSettings()
    raw_timeout = source.get("MSRYZEN_MODEL_TIMEOUT", "").strip()
    timeout = int(raw_timeout) if raw_timeout.isdigit() and int(raw_timeout) > 0 else _DEFAULT_TIMEOUT_S
    max_input_tokens = _resolve_max_input_tokens(saved, source)

    model_spec = saved.model.strip() or source.get("MSRYZEN_MODEL", "").strip()
    if model_spec:
        kwargs: dict[str, Any] = {"timeout": timeout, "max_retries": 0}
        # Only forward MSRYZEN_* and local settings overrides so non-OpenAI providers never inherit DSPROXY_* settings.
        base_url = (saved.base_url or "").strip() or source.get("MSRYZEN_BASE_URL", "").strip()
        api_key = (saved.api_key or "").strip() or source.get("MSRYZEN_API_KEY", "").strip()
        if base_url:
            kwargs["base_url"] = base_url
        if api_key:
            kwargs["api_key"] = api_key
        if base_url and not _has_known_provider_prefix(model_spec):
            kwargs["model_provider"] = "openai"
        return _apply_max_input_tokens(init_chat_model(model_spec, **kwargs), max_input_tokens)

    api_key = (saved.api_key or "").strip() or (source.get("DSPROXY_API_KEY") or source.get("OPENAI_API_KEY") or "").strip()
    if not api_key:
        raise ValueError("Missing model API key: set MSRYZEN_MODEL or DSPROXY_API_KEY / OPENAI_API_KEY.")
    base_url = (saved.base_url or "").strip() or (
        source.get("DSPROXY_BASE_URL") or source.get("DA_BASE_URL") or _DEFAULT_BASE_URL
    ).strip()
    model_name = (source.get("DA_MODEL") or _DEFAULT_MODEL).strip()
    chat_model = ChatOpenAI(
        model=model_name,
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
        max_retries=0,
    )
    return _apply_max_input_tokens(chat_model, max_input_tokens)


def build_isolated_gp_subagent(model: BaseChatModel) -> SubAgent:
    """Override default general-purpose subagent so it cannot bypass call limits or launch run_tool jobs."""
    return {
        "name": "general-purpose",
        "description": "Bounded workspace exploration helper for reading and summarizing files.",
        "system_prompt": _ISOLATED_GP_SUBAGENT_PROMPT,
        "model": model,
        "tools": [],
        "middleware": [
            ModelCallLimitMiddleware(
                thread_limit=_SUBAGENT_MODEL_CALL_LIMIT,
                run_limit=_SUBAGENT_MODEL_CALL_LIMIT,
                exit_behavior="end",
            ),
            ModelRetryMiddleware(
                max_retries=_MODEL_RETRY_LIMIT,
                retry_on=is_retryable_model_error,
                on_failure="error",
            ),
        ],
    }


def build_plugin_integrator_subagent(
    model: BaseChatModel,
    install_tool: BaseTool,
    *,
    validate_tool: BaseTool | None = None,
    permissions: Sequence[FilesystemPermission] | None = None,
    interrupt_on: Mapping[str, bool | InterruptOnConfig] | None = None,
) -> SubAgent:
    """Build the isolated plugin-integrator subagent that validates and registers user plugins."""
    scoped_perms = list(permissions) if permissions is not None else list(DEFAULT_FILESYSTEM_PERMISSIONS)
    sub_tools = [validate_tool, install_tool] if validate_tool is not None else [install_tool]
    spec: SubAgent = {
        "name": "plugin-integrator",
        "mode": "isolated",
        "description": (
            "Integrates a user-installed CLI or proteomics tool as an append-only user plugin "
            "by inspecting its binary/docs, authoring protocol v1 plugin.yml/tool.yml/SKILL.md, "
            "dry-run validating with validate_user_plugin, and registering it through install_user_plugin. "
            "Stateless: caller must include the exact executable/install path, target plugin/tool ID, "
            "version, and any inspected CLI flags in the task description."
        ),
        "system_prompt": _PLUGIN_INTEGRATOR_PROMPT,
        "model": model,
        "tools": sub_tools,
        "permissions": scoped_perms,
        "middleware": [
            ModelCallLimitMiddleware(
                run_limit=_PLUGIN_INTEGRATOR_MODEL_CALL_LIMIT,
                exit_behavior="end",
            ),
            RunBudgetNoticeMiddleware(
                run_limit=_PLUGIN_INTEGRATOR_MODEL_CALL_LIMIT,
                warn_remaining=5,
            ),
            ModelRetryMiddleware(
                max_retries=_MODEL_RETRY_LIMIT,
                retry_on=is_retryable_model_error,
                on_failure="error",
            ),
        ],
    }
    if interrupt_on is not None:
        spec["interrupt_on"] = dict(interrupt_on)
    return spec


def _skill_virtual_sources(
    registry: Registry,
    plugins_dir: Path,
    skills_dir: Path | None = None,
    user_plugins_root: Path | None = None,
    user_skill_names: Sequence[str] = (),
) -> list[str]:
    sources: list[str] = []
    resolved_plugins = plugins_dir.resolve()
    resolved_user = user_plugins_root.resolve() if user_plugins_root is not None else None
    for src in registry.skill_sources:
        path = Path(src).resolve()
        if path.is_relative_to(resolved_plugins):
            sources.append(f"/plugins/{path.relative_to(resolved_plugins).as_posix()}/")
        elif resolved_user is not None and path.is_relative_to(resolved_user):
            sources.append(f"/user_plugins/{path.relative_to(resolved_user).as_posix()}/")
    if skills_dir is not None and skills_dir.is_dir():
        sources.append("/skills/")
    # Mount only validated user skill directories last so users can extend or override built-in guidance safely.
    sources.extend(f"/user_skills/{name}/" for name in user_skill_names)
    return sources


def _scoped_permissions(*, include_skills: bool) -> list[FilesystemPermission]:
    if include_skills:
        return list(DEFAULT_FILESYSTEM_PERMISSIONS)
    return [
        FilesystemPermission(
            operations=list(perm.operations),
            paths=[p for p in perm.paths if p not in {"/skills", "/skills/**"}],
            mode=perm.mode,
        )
        for perm in DEFAULT_FILESYSTEM_PERMISSIONS
    ]


class AgentFactory:
    """Lazy, version-cached Deep Agent factory supporting key-free import and topology reads."""

    def __init__(
        self,
        *,
        root: Path,
        plugins_dir: Path | None = None,
        skills_dir: Path | None = None,
        tools_root: Path | None = None,
        locations_path: Path | None = None,
        user_locations_path: Path | None = None,
    ) -> None:
        self._root = root.resolve()
        self._plugins_dir = (plugins_dir or (self._root / "plugins")).resolve()
        self._skills_dir = (skills_dir or (self._root / "skills")).resolve()
        self._tools_root = (tools_root or managed_tools_dir(self._root)).resolve()
        self._locations_path = (locations_path or (self._root / "config" / "tool_locations.yml")).resolve()
        self._user_locations_path = (user_locations_path or default_user_locations_path(self._root)).resolve()
        self._lock = threading.RLock()
        self._version = 0
        self._cache: dict[tuple[str, int], CompiledStateGraph[Any, Any, Any, Any]] = {}
        self._topology: CompiledStateGraph[Any, Any, Any, Any] | None = None
        self._registry: Registry | None = None
        self._locations: dict[str, str] | None = None
        self._user_locations: dict[str, str] | None = None

    @property
    def version(self) -> int:
        """Return the current configuration version for cache invalidation."""
        with self._lock:
            return self._version

    @property
    def user_plugins_dir(self) -> Path:
        """Return the writable user-plugins directory under MSRYZEN_DATA_DIR."""
        return self._get_user_plugins_dir()

    def _get_user_plugins_dir(self) -> Path:
        return user_plugins_dir(self._root)

    def invalidate(self) -> int:
        """Increment cache version and drop cached workspace graphs, registry, locations, and probe entries."""
        with self._lock:
            self._version += 1
            self._cache.clear()
            self._topology = None
            self._registry = None
            self._locations = None
            self._user_locations = None
            invalidate_probe_cache()
            return self._version

    def _get_registry(self) -> Registry:
        with self._lock:
            if self._registry is None:
                self._registry = load_registry(
                    self._plugins_dir,
                    user_plugins_dir=self._get_user_plugins_dir(),
                )
            return self._registry

    def _get_locations(self) -> dict[str, str]:
        with self._lock:
            if self._locations is None:
                self._locations = load_locations(self._locations_path)
            return self._locations

    def _get_user_locations(self) -> dict[str, str]:
        with self._lock:
            if self._user_locations is None:
                self._user_locations = load_locations(self._user_locations_path)
            return self._user_locations

    def _build_runtime_env(self, resolved_ws: Path) -> RuntimeEnvironment:
        return RuntimeEnvironment(
            registry=self._get_registry(),
            workspace_root=resolved_ws,
            locations=self._get_locations(),
            tools_root=self._tools_root,
            user_locations=self._get_user_locations(),
        )

    def _build_backend(
        self,
        resolved_ws: Path,
    ) -> tuple[WorkspaceCompositeBackend, dict[str, Path], list[FilesystemPermission]]:
        has_skills = self._skills_dir.is_dir()
        user_plugins_root = self._get_user_plugins_dir()
        user_skills_root = get_user_skills_dir(self._root, create=True)
        try:
            user_plugins_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        extra_roots: dict[str, Path] = {
            "/plugins": self._plugins_dir,
            "/user_plugins": user_plugins_root,
            "/user_skills": user_skills_root,
        }
        routes: dict[str, BackendProtocol] = {
            "/plugins": FilesystemBackend(root_dir=self._plugins_dir, virtual_mode=True),
            "/user_plugins": FilesystemBackend(root_dir=user_plugins_root, virtual_mode=True),
            "/user_skills": FilesystemBackend(root_dir=user_skills_root, virtual_mode=True),
            "/runs/": FilesystemBackend(root_dir=resolved_ws / "runs", virtual_mode=True),
            "/studies/": FilesystemBackend(root_dir=resolved_ws / "studies", virtual_mode=True),
            # Global single-user long-term memory shared across all workspaces via the Agent Server store.
            "/memories/": StoreBackend(namespace=lambda _rt: MEMORY_NAMESPACE),
        }
        if has_skills:
            extra_roots["/skills"] = self._skills_dir
            routes["/skills"] = FilesystemBackend(root_dir=self._skills_dir, virtual_mode=True)
        shell = LocalShellBackend(
            root_dir=resolved_ws,
            virtual_mode=True,
            timeout=DEFAULT_EXEC_TIMEOUT,
            env=clean_shell_env(resolved_ws),
        )
        backend = WorkspaceCompositeBackend(
            workspace=resolved_ws,
            default=shell,
            # Route /plugins, /user_plugins, /skills, /user_skills, and /runs/ explicitly for FilesystemPermission scoping.
            routes=routes,
            extra_roots=extra_roots,
            artifacts_root="/.msryzen",
        )
        return backend, extra_roots, _scoped_permissions(include_skills=has_skills)

    def _resolve_extensions(self, registry: Registry, user_plugins_root: Path) -> tuple[list[BaseTool], list[str], str]:
        ensure_mcp_tool_builder_registered()
        mcp_tools = [t for t in get_mcp_manager(self._root).active_adapted_tools() if isinstance(t, BaseTool)]
        valid_user_skills = valid_user_skill_names(self._root)
        skill_sources = _skill_virtual_sources(
            registry,
            self._plugins_dir,
            self._skills_dir,
            user_plugins_root,
            valid_user_skills,
        )
        skills_fp = f"{self._version}:{user_skills_fingerprint(self._root)}:{','.join(skill_sources)}"
        return mcp_tools, skill_sources, skills_fp

    def _build_user_plugin_tools(self, user_plugins_root: Path) -> tuple[BaseTool, BaseTool]:
        paths = UserPluginPaths(
            root=self._root,
            plugins_dir=self._plugins_dir,
            user_plugins_root=user_plugins_root,
            tools_root=self._tools_root,
            config_locations_path=self._locations_path,
            user_locations_path=self._user_locations_path,
        )
        cfg = UserPluginInstallerConfig(paths=paths, on_invalidate=self.invalidate)
        return make_validate_user_plugin_tool(cfg), make_install_user_plugin_tool(cfg)

    def build_agent(
        self,
        workspace: Path,
        *,
        model: BaseChatModel | None = None,
    ) -> CompiledStateGraph[Any, Any, Any, Any]:
        """Assemble a Deep Agent graph for a specific workspace directory."""
        registry = self._get_registry()
        resolved_model = model if model is not None else build_chat_model(root=self._root)
        resolved_ws = workspace.resolve()
        user_plugins_root = self._get_user_plugins_dir()
        backend, extra_roots, permissions = self._build_backend(resolved_ws)
        mcp_tools, skill_sources, skills_fingerprint = self._resolve_extensions(registry, user_plugins_root)
        interrupt_rules = build_interrupt_on(
            workspace=resolved_ws, extra_roots=extra_roots, skip_execute=is_blocked_sleep_or_poll, mcp_tools=mcp_tools
        )
        validate_tool, install_tool = self._build_user_plugin_tools(user_plugins_root)
        run_tool = make_run_tool(lambda: self._build_runtime_env(resolved_ws))
        bg_shell_tool = make_run_background_command_tool(resolved_ws, extra_roots=extra_roots)
        builtin_install_tool = make_install_tool(self._root, on_invalidate=self.invalidate)
        study_tools = make_study_tools(resolved_ws, self._root, model=resolved_model)
        propose_skill_tool = make_propose_user_skill_tool(resolved_ws, self._root, on_invalidate=self.invalidate)
        return create_deep_agent(
            model=resolved_model,
            tools=[run_tool, bg_shell_tool, builtin_install_tool, *study_tools, propose_skill_tool, *mcp_tools],
            # Explicit official middleware stack; global ToolRetryMiddleware is intentionally omitted.
            middleware=[
                build_memory_middleware(backend, MEMORY_SOURCES),
                TodoHygieneMiddleware(),
                ModelCallLimitMiddleware(run_limit=_MAIN_MODEL_CALL_LIMIT, exit_behavior="end"),
                RunBudgetNoticeMiddleware(run_limit=_MAIN_MODEL_CALL_LIMIT),
                ModelRetryMiddleware(max_retries=_MODEL_RETRY_LIMIT, retry_on=is_retryable_model_error, on_failure="error"),
                MediaPayloadGuardMiddleware(),
                SkillsReloadMiddleware(skills_fingerprint),
                BackgroundJobMiddleware(resolved_ws),
                BackgroundAwareRubricMiddleware(
                    model=resolved_model, max_iterations=3, run_limit=_MAIN_MODEL_CALL_LIMIT
                ),
            ],
            subagents=[
                build_isolated_gp_subagent(resolved_model),
                build_plugin_integrator_subagent(
                    resolved_model,
                    install_tool,
                    validate_tool=validate_tool,
                    permissions=permissions,
                    interrupt_on=interrupt_rules,
                ),
            ],
            skills=skill_sources,
            memory=list(MEMORY_SOURCES),
            permissions=permissions,
            backend=backend,
            system_prompt=SYSTEM_PROMPT,
            interrupt_on=interrupt_rules,
        )

    def get_topology(self) -> CompiledStateGraph[Any, Any, Any, Any]:
        """Lazily build and cache the key-free read-only topology graph."""
        with self._lock:
            if self._topology is None:
                self._topology = self.build_agent(
                    get_data_dir(self._root) / "no-workspace",
                    model=_TopologyPlaceholderModel(),
                )
            return self._topology

    def get_agent(self, workspace: Path) -> CompiledStateGraph[Any, Any, Any, Any]:
        """Return a version-cached compiled graph for workspace, building lazily on first use."""
        resolved = str(workspace.resolve())
        with self._lock:
            key = (resolved, self._version)
            cached = self._cache.get(key)
            if cached is None:
                cached = self.build_agent(workspace)
                self._cache[key] = cached
            return cached

    async def make_agent(
        self,
        config: RunnableConfig,
        runtime: ServerRuntime,
    ) -> CompiledStateGraph[Any, Any, Any, Any]:
        """Agent Server graph factory resolving the thread's workspace on run creation."""
        if runtime.access_context != "threads.create_run":
            return await asyncio.to_thread(self.get_topology)
        workspace_id = (config.get("metadata") or {}).get("workspace_id")
        if not workspace_id:
            raise ValueError("This thread has no workspace; create threads with metadata.workspace_id.")
        item = await runtime.store.aget(WORKSPACE_NAMESPACE, workspace_id)
        if item is None:
            raise ValueError(f"Unknown workspace {workspace_id}.")
        return await asyncio.to_thread(self.get_agent, Path(item.value["path"]))
