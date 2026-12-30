"""L2 local model settings, user tool location persistence, and cache invalidation hooks."""
from __future__ import annotations

import importlib.util
import logging
import os
import threading
import urllib.parse
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from ..models import ModelSettings, PluginProbeStatus, SettingsView
from ..protocol import invalidate_probe_cache, load_locations, load_registry, probe_all_plugins
from ..utils import read_json, write_json_atomic, write_text_atomic

logger = logging.getLogger(__name__)

_MODEL_SETTING_KEYS: frozenset[str] = frozenset({
    "model",
    "base_url",
    "api_key",
    "clear_api_key",
    "max_input_tokens",
})
_INVALIDATION_LOCK = threading.Lock()
_INVALIDATION_HOOKS: list[Callable[[], Any]] = []


def get_data_dir(root: Path, *, env: Mapping[str, str] | None = None) -> Path:
    """Resolve the writable user data directory from MSRYZEN_DATA_DIR or fallback to <root>/.state."""
    source = os.environ if env is None else env
    raw = source.get("MSRYZEN_DATA_DIR")
    if raw is not None and raw.strip():
        cleaned = raw.strip()
        if _has_control_chars(cleaned):
            raise ValueError("MSRYZEN_DATA_DIR contains disallowed control characters.")
        return Path(cleaned).expanduser().resolve()
    return root.resolve() / ".state"


def settings_path(root: Path) -> Path:
    """Return the local model settings file path inside the resolved data directory."""
    return get_data_dir(root) / "settings.json"


def user_locations_path(root: Path) -> Path:
    """Return the local user tool locations YAML path inside the resolved data directory."""
    return get_data_dir(root) / "tool_locations.yml"


def managed_tools_dir(root: Path) -> Path:
    """Return the managed tool installation directory inside the resolved data directory."""
    return get_data_dir(root) / "tools"


def user_plugins_dir(root: Path) -> Path:
    """Return the user-installed plugins directory inside the resolved data directory."""
    return get_data_dir(root) / "user_plugins"


def mask_api_key(key: str | None) -> str | None:
    """Return a masked API key preview without exposing the secret value."""
    if not isinstance(key, str):
        return None
    clean = key.strip()
    if not clean:
        return None
    if len(clean) <= 8:
        return "*" * max(4, len(clean))
    return f"{clean[:3]}...{clean[-4:]}"


def register_invalidation_hook(hook: Callable[[], Any]) -> None:
    """Register a callback invoked whenever settings or tool probes are invalidated."""
    with _INVALIDATION_LOCK:
        if hook not in _INVALIDATION_HOOKS:
            _INVALIDATION_HOOKS.append(hook)


def unregister_invalidation_hook(hook: Callable[[], Any]) -> None:
    """Remove a previously registered settings invalidation callback."""
    with _INVALIDATION_LOCK:
        if hook in _INVALIDATION_HOOKS:
            _INVALIDATION_HOOKS.remove(hook)


def notify_settings_changed() -> None:
    """Clear discovery probe caches and invoke all registered invalidation hooks."""
    invalidate_probe_cache()
    with _INVALIDATION_LOCK:
        hooks = list(_INVALIDATION_HOOKS)
    for hook in hooks:
        hook()


def _has_control_chars(value: str) -> bool:
    return any(ch in value for ch in ("\x00", "\r", "\n"))


def _normalize_optional_url(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError("base_url must be a string.")
    cleaned = raw.strip()
    if not cleaned:
        return None
    if _has_control_chars(cleaned):
        raise ValueError("base_url contains disallowed control characters.")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("base_url must be an http:// or https:// URL.")
    return cleaned


def _normalize_api_key_update(current_key: str | None, update: Mapping[str, Any]) -> str | None:
    clear_flag = update.get("clear_api_key", False)
    if not isinstance(clear_flag, bool):
        raise ValueError("clear_api_key must be a boolean.")
    if clear_flag:
        return None
    if "api_key" not in update or update["api_key"] is None:
        return current_key
    raw_key = update["api_key"]
    if not isinstance(raw_key, str):
        raise ValueError("api_key must be a string.")
    if _has_control_chars(raw_key):
        raise ValueError("api_key contains disallowed control characters.")
    cleaned = raw_key.strip()
    # Preserve existing key when the UI submits an empty placeholder string.
    return cleaned if cleaned else current_key


_PROVIDER_PACKAGES: dict[str, str] = {
    "openai": "langchain_openai",
    "anthropic": "langchain_anthropic",
    "google_genai": "langchain_google_genai",
    "google-genai": "langchain_google_genai",
    "deepseek": "langchain_deepseek",
    "openrouter": "langchain_openrouter",
    "ollama": "langchain_ollama",
    "groq": "langchain_groq",
    "mistralai": "langchain_mistralai",
}


def _validate_model_spec(model: str, base_url: str | None) -> None:
    if not model:
        return
    if ":" in model:
        provider, _, name = model.partition(":")
        provider_key = provider.strip().lower().replace("-", "_")
        if not name.strip():
            raise ValueError(f"Model name missing after provider prefix in {model!r}.")
        pkg = _PROVIDER_PACKAGES.get(provider_key)
        if pkg is not None:
            if importlib.util.find_spec(pkg) is None:
                raise ValueError(
                    f"Model provider {provider!r} is not installed; install {pkg!r} or use an installed provider."
                )
            return
        # Gateway-scoped colon model IDs (e.g. cn:deepseek-v4.1-flash, llama3:8b, deepseek/r1:free)
        # are valid when routed through a configured OpenAI-compatible base_url.
        if base_url:
            return
        raise ValueError(
            f"Unsupported or uninstalled model provider {provider!r}; "
            "use openai:<model>, anthropic:<model>, or google_genai:<model>, or configure base_url."
        )
    if base_url:
        return
    lowered = model.lower()
    inferred_prefixes = ("gpt-", "o1", "o3", "o4", "claude-", "gemini-")
    if not lowered.startswith(inferred_prefixes):
        raise ValueError(
            "Specify a provider prefix (e.g. openai:<model>, anthropic:<model>, google_genai:<model>) "
            "or configure base_url for OpenAI-compatible gateways."
        )


def _resolve_model_update(current: ModelSettings, update: Mapping[str, Any]) -> ModelSettings:
    if "model" in update:
        raw_model = update["model"]
        if raw_model is not None and not isinstance(raw_model, str):
            raise ValueError("model must be a string.")
        model = (raw_model or "").strip()
        if _has_control_chars(model):
            raise ValueError("model contains disallowed control characters.")
    else:
        model = current.model
    base_url = _normalize_optional_url(update["base_url"]) if "base_url" in update else current.base_url
    _validate_model_spec(model, base_url)
    api_key = _normalize_api_key_update(current.api_key, update)
    max_tokens = update["max_input_tokens"] if "max_input_tokens" in update else current.max_input_tokens
    return ModelSettings(
        model=model,
        base_url=base_url,
        api_key=api_key,
        max_input_tokens=max_tokens,
    )


def _restrict_secret_file_permissions(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        path.chmod(0o600)
    except OSError:
        pass


def load_model_settings(root: Path) -> ModelSettings:
    """Load local model settings from the data directory, returning defaults when absent or invalid."""
    path = settings_path(root)
    raw = read_json(path)
    if raw is None:
        return ModelSettings()
    try:
        return ModelSettings.model_validate(raw)
    except ValidationError as exc:
        logger.warning("Ignoring invalid settings schema in %s: %s", path, exc)
        return ModelSettings()


def save_model_settings(root: Path, update: Mapping[str, Any]) -> ModelSettings:
    """Validate and atomically persist updated model settings while preserving omitted API keys."""
    if not isinstance(update, Mapping):
        raise ValueError("Model settings update must be a mapping.")
    updated = _resolve_model_update(load_model_settings(root), update)
    dest = settings_path(root)
    write_json_atomic(dest, updated.to_json_dict(exclude_none=True))
    _restrict_secret_file_permissions(dest)
    return updated


def _validate_tool_location_entry(raw_id: Any, raw_path: Any) -> tuple[str, str] | None:
    if not isinstance(raw_id, str) or not raw_id.strip() or _has_control_chars(raw_id):
        raise ValueError(f"Invalid plugin id in tool_locations: {raw_id!r}.")
    plugin_id = raw_id.strip()
    if raw_path is None:
        return None
    if not isinstance(raw_path, str):
        raise ValueError(f"Tool path for {plugin_id!r} must be a string.")
    cleaned = raw_path.strip()
    if not cleaned:
        return None
    if _has_control_chars(cleaned):
        raise ValueError(f"Tool path for {plugin_id!r} contains disallowed control characters.")
    candidate = Path(cleaned).expanduser()
    if not candidate.exists():
        raise ValueError(f"Configured path for {plugin_id!r} does not exist: {cleaned}")
    return plugin_id, str(candidate.resolve())


def _validate_tool_locations(locations: Mapping[str, str]) -> dict[str, str]:
    if not isinstance(locations, Mapping):
        raise ValueError("tool_locations must be a mapping of plugin id to path.")
    normalized: dict[str, str] = {}
    for raw_id, raw_path in locations.items():
        entry = _validate_tool_location_entry(raw_id, raw_path)
        if entry is not None:
            normalized[entry[0]] = entry[1]
    return normalized


def _write_yaml_atomic(path: Path, payload: Mapping[str, str], *, retries: int = 5) -> None:
    serialized = yaml.safe_dump(dict(payload), sort_keys=True, allow_unicode=True) if payload else "{}\n"
    write_text_atomic(path, serialized, retries=retries)


def load_user_tool_locations(root: Path) -> dict[str, str]:
    """Load user-configured plugin locations from the data directory."""
    return load_locations(user_locations_path(root))


def save_user_tool_locations(root: Path, locations: Mapping[str, str]) -> dict[str, str]:
    """Validate that configured tool paths exist on disk and atomically write tool_locations.yml."""
    normalized = _validate_tool_locations(locations)
    _write_yaml_atomic(user_locations_path(root), normalized)
    return normalized


def _probe_plugins_under_root(root: Path, *, timeout_s: float = 2.0) -> list[PluginProbeStatus]:
    from .version_probe import enrich_statuses_with_versions

    resolved_root = root.resolve()
    registry = load_registry(
        resolved_root / "plugins",
        user_plugins_dir=user_plugins_dir(resolved_root),
    )
    user_locs = load_locations(user_locations_path(resolved_root))
    config_locs = load_locations(resolved_root / "config" / "tool_locations.yml")
    tools_root = managed_tools_dir(resolved_root)
    statuses = probe_all_plugins(
        registry,
        user_locations=user_locs,
        config_locations=config_locs,
        tools_root=tools_root,
        timeout_s=timeout_s,
    )
    return enrich_statuses_with_versions(
        statuses,
        registry,
        user_locations=user_locs,
        config_locations=config_locs,
        tools_root=tools_root,
    )


def get_settings_view(root: Path, *, probe_timeout_s: float = 2.0) -> SettingsView:
    """Assemble the redacted settings payload and current plugin probe statuses."""
    model_cfg = load_model_settings(root)
    user_locs = load_user_tool_locations(root)
    tools = _probe_plugins_under_root(root, timeout_s=probe_timeout_s)
    return SettingsView(
        model=model_cfg.model,
        base_url=model_cfg.base_url,
        has_api_key=bool(model_cfg.api_key),
        api_key_masked=mask_api_key(model_cfg.api_key),
        max_input_tokens=model_cfg.max_input_tokens,
        tool_locations=user_locs,
        tools=tools,
    )


def update_settings(
    root: Path,
    payload: Mapping[str, Any],
    *,
    on_invalidate: Callable[[], Any] | None = None,
    probe_timeout_s: float = 2.0,
) -> SettingsView:
    """Atomically validate and save model/location updates, invalidate caches, and re-probe tools."""
    if not isinstance(payload, Mapping):
        raise ValueError("Settings payload must be a JSON object.")
    has_model_fields = any(key in payload for key in _MODEL_SETTING_KEYS)
    has_locations = "tool_locations" in payload

    # Validate both sections before persisting either so invalid updates never leave partial writes.
    validated_model = _resolve_model_update(load_model_settings(root), payload) if has_model_fields else None
    validated_locs = _validate_tool_locations(payload["tool_locations"]) if has_locations else None

    if validated_model is not None:
        dest = settings_path(root)
        write_json_atomic(dest, validated_model.to_json_dict(exclude_none=True))
        _restrict_secret_file_permissions(dest)
    if validated_locs is not None:
        _write_yaml_atomic(user_locations_path(root), validated_locs)

    notify_settings_changed()
    if on_invalidate is not None:
        on_invalidate()
    return get_settings_view(root, probe_timeout_s=probe_timeout_s)


def refresh_tools_status(
    root: Path,
    *,
    on_invalidate: Callable[[], Any] | None = None,
    probe_timeout_s: float = 2.0,
) -> list[PluginProbeStatus]:
    """Invalidate probe, version, and graph caches, then run a fresh probe of all plugins."""
    from .version_probe import invalidate_version_cache

    invalidate_version_cache()
    notify_settings_changed()
    if on_invalidate is not None:
        on_invalidate()
    return _probe_plugins_under_root(root, timeout_s=probe_timeout_s)
