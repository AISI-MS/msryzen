"""Thin Agent Server HTTP entrypoint exposing the L4 Starlette app."""
from __future__ import annotations

from pathlib import Path

from langgraph_sdk import get_client

from msryzen.server import create_app

ROOT = Path(__file__).resolve().parent.parent
app = create_app(client_factory=get_client, root=ROOT)
