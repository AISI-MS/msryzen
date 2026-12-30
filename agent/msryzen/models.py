"""L0 typed contracts shared across plugin protocol, runtime, server, and agent layers."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

RunStatus = Literal["pending", "running", "completed", "success", "error", "cancelled"]
BatchStatus = Literal["pending", "running", "completed", "success", "partial_error", "error", "cancelled"]
RunMode = Literal["foreground", "background"]
ToolSource = Literal["builtin", "user"]


@dataclass(frozen=True)
class ToolError:
    """Structured error payload shared across HTTP responses and run records."""

    error_code: str
    message: str
    next_step: str | None = None

    def to_dict(self) -> dict[str, str]:
        """Serialize error fields to a plain wire dictionary."""
        data = {"error_code": self.error_code, "message": self.message}
        if self.next_step is not None:
            data["next_step"] = self.next_step
        return data


class _JsonModel(BaseModel):
    """Base contract offering consistent JSON-safe dictionary serialization."""

    def to_json_dict(self, *, exclude_none: bool = True) -> dict[str, Any]:
        """Return a JSON-serializable dictionary preserving extra metadata."""
        return self.model_dump(mode="json", exclude_none=exclude_none)


class OutputEntry(BaseModel):
    """Single declared or captured output artifact produced by a tool run."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    path: str
    kind: str = Field(validation_alias=AliasChoices("kind", "type"))
    bytes: int | None = None
    role: str | None = None


class RunRecord(_JsonModel):
    """Typed representation of runs/<run_id>/run.json."""

    model_config = ConfigDict(extra="allow")

    protocol: int = 1
    kind: Literal["tool_run"] = "tool_run"
    tool: str
    thread_id: str | None = None
    run_id: str
    plugin: str | None = None
    version: str | None = None
    category: str | None = None
    tool_source: ToolSource | None = None
    label: str | None = None
    mode: RunMode = "foreground"
    batch_id: str | None = None
    parent_run: str | None = None
    status: RunStatus = "running"
    exit_code: int | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_s: float | None = None
    pid: int | None = None
    start_token: str | None = None
    owner_pid: int | None = None
    owner_start_token: str | None = None
    worker_pid: int | None = None
    worker_start_token: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    outputs: list[OutputEntry] = Field(default_factory=list)
    command: list[str] | str | None = None
    log: str | None = None
    log_tail: str | None = None
    completion_delivery: str | None = None
    cancelled_at: str | None = None


class BatchRunItem(_JsonModel):
    """Compact per-item summary embedded inside batch.json."""

    model_config = ConfigDict(extra="allow")

    run_id: str
    status: RunStatus = "pending"
    error_code: str | None = None
    error_message: str | None = None
    duration_s: float | None = None
    outputs: list[OutputEntry] = Field(default_factory=list)
    label: str | None = None


class BatchRecord(_JsonModel):
    """Typed representation of runs/<batch_id>/batch.json."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    protocol: int = 1
    kind: Literal["tool_batch"] = "tool_batch"
    tool: str
    thread_id: str | None = None
    batch_id: str
    plugin: str | None = None
    version: str | None = None
    label: str | None = None
    mode: RunMode = "foreground"
    status: BatchStatus = "running"
    total: int = 0
    succeeded: int = Field(default=0, validation_alias=AliasChoices("succeeded", "completed"))
    failed: int = 0
    running: int = 0
    pending: int = 0
    cancelled: int = 0
    max_concurrency: int = 1
    threads_per_item: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    duration_s: float | None = None
    worker_pid: int | None = None
    worker_start_token: str | None = None
    owner_pid: int | None = None
    owner_start_token: str | None = None
    runs: list[BatchRunItem] = Field(default_factory=list)
    completion_delivery: str | None = None
    error_code: str | None = None
    error_message: str | None = None


class NotifyTarget(_JsonModel):
    """Wake delivery target passed to detached background workers."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    url: str = Field(validation_alias=AliasChoices("url", "api_url"))
    thread_id: str
    assistant_id: str = "deepagent"
    workspace_id: str | None = None
    approval_mode: str = "auto"
    job_id: str | None = None


class WorkerItemSpec(_JsonModel):
    """Serialized job specification for a single tool execution."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    kind: Literal["tool_run"] = "tool_run"
    run_id: str = ""
    run_dir: str
    workspace_root: str = Field(default="", validation_alias=AliasChoices("workspace_root", "workspace"))
    argv: list[str] = Field(default_factory=list)
    cwd: str = ""
    env: dict[str, str] = Field(default_factory=dict)
    tool: str
    plugin: str | None = None
    version: str | None = None
    label: str | None = None
    thread_id: str | None = None
    batch_id: str | None = None
    parent_run: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    declared_outputs: list[dict[str, Any]] = Field(
        default_factory=list,
        validation_alias=AliasChoices("declared_outputs", "outputs"),
    )
    stdout: str | None = None
    exit_codes: list[int] = Field(default_factory=lambda: [0])
    timeout_s: int = 3600
    notify: NotifyTarget | None = None


class WorkerBatchSpec(_JsonModel):
    """Serialized job specification for a concurrent batch execution."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    kind: Literal["tool_batch"] = "tool_batch"
    batch_id: str = ""
    batch_dir: str
    workspace_root: str = Field(default="", validation_alias=AliasChoices("workspace_root", "workspace"))
    tool: str
    plugin: str | None = None
    version: str | None = None
    label: str | None = None
    thread_id: str | None = None
    max_concurrency: int = 1
    threads_per_item: int | None = None
    items: list[WorkerItemSpec] = Field(default_factory=list)
    notify: NotifyTarget | None = None


class WorkspaceRegistration(_JsonModel):
    """Registered local workspace entry stored in the Agent Server store."""

    id: str
    name: str
    path: str
    created_at: str


class LineageNode(RunRecord):
    """Run node exposed in the thread lineage graph."""


class LineageEdge(_JsonModel):
    """Dataflow edge connecting a parent run output to a downstream run input."""

    source: str
    target: str
    input: str


class LineageGraph(_JsonModel):
    """Full run provenance graph returned by /runs/lineage."""

    nodes: list[LineageNode] = Field(default_factory=list)
    edges: list[LineageEdge] = Field(default_factory=list)


class FolderEntry(_JsonModel):
    """Single directory item returned by /folders."""

    name: str
    path: str


class FolderListing(_JsonModel):
    """Directory listing payload returned by /folders."""

    model_config = ConfigDict(populate_by_name=True)

    path: str
    parent: str | None = None
    folders: list[FolderEntry] = Field(default_factory=list, validation_alias=AliasChoices("folders", "dirs"))
    files: list[str] = Field(default_factory=list)
    files_truncated: bool = False
    is_virtual_root: bool = False

    def to_json_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Keep parent=None explicit so UI navigation knows when at a root."""
        return self.model_dump(mode="json", exclude_none=exclude_none)


class FilePreviewResponse(_JsonModel):
    """Bounded UTF-8 text preview payload returned by /files?mode=preview."""

    path: str
    content: str
    truncated: bool
    total_bytes: int
    returned_bytes: int
    is_binary: bool


class PluginProbeStatus(_JsonModel):
    """Per-plugin discovery readiness snapshot returned by cold-path probing."""

    plugin_id: str
    version: str
    status: Literal["ready", "missing"]
    installed_via: Literal["user_location", "config_location", "managed", "path", "missing"]
    location: str | None = None
    source_type: str = "manual"
    detail: str | None = None
    is_user_plugin: bool = False
    download_url: str | None = None
    installable: bool = False
    detected_version: str | None = None
    version_status: Literal["match", "mismatch", "unknown"] = "unknown"


class ModelSettings(_JsonModel):
    """Persisted model configuration stored in .state/settings.json."""

    model: str = ""
    base_url: str | None = None
    api_key: str | None = None
    max_input_tokens: int | None = None

    @field_validator("max_input_tokens", mode="before")
    @classmethod
    def _validate_max_input_tokens(cls, value: Any) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise ValueError("max_input_tokens must be a positive integer.")
        return value


class SettingsView(_JsonModel):
    """Redacted settings and plugin readiness view returned by /settings routes."""

    model: str = ""
    base_url: str | None = None
    has_api_key: bool = False
    api_key_masked: str | None = None
    max_input_tokens: int | None = None
    tool_locations: dict[str, str] = Field(default_factory=dict)
    tools: list[PluginProbeStatus] = Field(default_factory=list)

    def to_json_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Keep nullable fields explicit for predictable client deserialization."""
        return self.model_dump(mode="json", exclude_none=exclude_none)


class DirectoryTreeNode(_JsonModel):
    """Single workspace file or directory item returned by /files/tree."""

    name: str
    path: str
    is_dir: bool
    size: int | None = None

    def to_json_dict(self, *, exclude_none: bool = False) -> dict[str, Any]:
        """Keep size=None explicit for directory entries."""
        return self.model_dump(mode="json", exclude_none=exclude_none)
