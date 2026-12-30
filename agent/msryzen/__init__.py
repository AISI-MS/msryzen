"""MSRyzen layered plugin protocol and Deep Agents runtime package."""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .deepagents_ext import (
        AgentFactory,
        ApprovalMode,
        BackgroundJobMiddleware,
        WorkspaceCompositeBackend,
        build_interrupt_on,
        is_read_only_shell,
        make_run_tool,
        read_approval_mode,
        rewrite_virtual_shell_paths,
    )
    from .protocol import Registry, load_registry
    from .runtime import (
        build_lineage,
        cancel_job,
        list_recent_runs,
        reconcile_job,
        reconcile_record,
        sweep_unnotified_jobs,
    )

# Lazy PEP 562 re-exports keep lightweight CLI/worker entrypoints
# (e.g. `python -m msryzen.runtime.launch` and `worker`) from importing
# LangChain, Deep Agents, or FastMCP on startup.
_LAZY_EXPORTS: dict[str, str] = {
    "AgentFactory": ".deepagents_ext",
    "ApprovalMode": ".deepagents_ext",
    "BackgroundJobMiddleware": ".deepagents_ext",
    "WorkspaceCompositeBackend": ".deepagents_ext",
    "build_interrupt_on": ".deepagents_ext",
    "is_read_only_shell": ".deepagents_ext",
    "make_run_tool": ".deepagents_ext",
    "read_approval_mode": ".deepagents_ext",
    "rewrite_virtual_shell_paths": ".deepagents_ext",
    "Registry": ".protocol",
    "load_registry": ".protocol",
    "build_lineage": ".runtime",
    "cancel_job": ".runtime",
    "list_recent_runs": ".runtime",
    "reconcile_job": ".runtime",
    "reconcile_record": ".runtime",
    "sweep_unnotified_jobs": ".runtime",
}

__all__ = [
    "AgentFactory",
    "ApprovalMode",
    "BackgroundJobMiddleware",
    "Registry",
    "WorkspaceCompositeBackend",
    "build_interrupt_on",
    "build_lineage",
    "cancel_job",
    "is_read_only_shell",
    "list_recent_runs",
    "load_registry",
    "make_run_tool",
    "read_approval_mode",
    "reconcile_job",
    "reconcile_record",
    "rewrite_virtual_shell_paths",
    "sweep_unnotified_jobs",
]


def __getattr__(name: str) -> object:
    module_name = _LAZY_EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(module_name, __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value
