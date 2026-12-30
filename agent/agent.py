"""Thin Agent Server entrypoint delegating lazy graph assembly to L3 deepagents_ext."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.graph.state import CompiledStateGraph
from langgraph_sdk.runtime import ServerRuntime

from msryzen.deepagents_ext import AgentFactory
from msryzen.runtime import register_invalidation_hook

ROOT = Path(__file__).resolve().parent.parent
factory = AgentFactory(root=ROOT)
register_invalidation_hook(factory.invalidate)


async def make_agent(
    config: RunnableConfig,
    runtime: ServerRuntime,
) -> CompiledStateGraph[Any, Any, Any, Any]:
    """Resolve the workspace-scoped Deep Agent graph for each Agent Server run."""
    return await factory.make_agent(config, runtime)
