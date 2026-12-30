"""Configuration, dependency, CORS, and startup script contract tests."""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest
from langgraph_api.config import ANY_ORIGIN, _cors_settings
from langgraph_api.config._parse import parse_schema
from langgraph_api.config.schemas import HttpConfig
from langgraph_cli.config import validate_config_file
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "agent"


def test_langgraph_config_validates_and_locks_cors_origins() -> None:
    """langgraph.json must pass LangGraph config validation and disallow wildcard CORS."""
    config_path = AGENT_DIR / "langgraph.json"
    raw = json.loads(config_path.read_text(encoding="utf-8"))

    validated_cli = validate_config_file(config_path)
    http_cfg = parse_schema(HttpConfig)(json.dumps(raw["http"]))
    assert http_cfg is not None
    assert validated_cli["http"] == raw["http"]

    cors = http_cfg.get("cors")
    assert cors is not None
    origins = cors.get("allow_origins", [])
    assert origins == ["http://127.0.0.1:18981", "http://localhost:18981"]
    assert "*" not in origins
    assert "allow_origin_regex" not in cors
    assert "*" in cors.get("allow_methods", [])
    assert "*" in cors.get("allow_headers", [])


@pytest.mark.parametrize(
    ("origin", "expected_status", "expect_allow_origin"),
    [
        ("http://127.0.0.1:18981", 200, "http://127.0.0.1:18981"),
        ("http://localhost:18981", 200, "http://localhost:18981"),
        ("https://evil.example", 400, None),
    ],
)
def test_cors_middleware_enforces_local_origins_for_post(
    origin: str,
    expected_status: int,
    expect_allow_origin: str | None,
) -> None:
    """CORSMiddleware built from langgraph.json must permit UI POSTs and reject foreign origins."""
    raw = json.loads((AGENT_DIR / "langgraph.json").read_text(encoding="utf-8"))
    cors_settings = _cors_settings(raw["http"]["cors"], [ANY_ORIGIN])
    app = Starlette(
        routes=[Route("/threads", lambda _req: JSONResponse({}), methods=["GET", "POST"])],
        middleware=[Middleware(CORSMiddleware, **cors_settings)],
    )
    client = TestClient(app)

    resp = client.options(
        "/threads",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert resp.status_code == expected_status
    assert resp.headers.get("access-control-allow-origin") == expect_allow_origin


def test_pyproject_declares_metadata_psutil_and_ruff() -> None:
    """pyproject.toml must declare msryzen-agent, psutil, dev deps, and Phase 0 ruff rules."""
    data = tomllib.loads((AGENT_DIR / "pyproject.toml").read_text(encoding="utf-8"))

    project = data["project"]
    assert project["name"] == "msryzen-agent"
    assert project["version"] == "1.0.0"
    assert project["requires-python"] == ">=3.12"

    dep_names = {re.split(r"[<>=!~;\s\[]", dep, maxsplit=1)[0].lower() for dep in project["dependencies"]}
    expected_deps = {
        "deepagents",
        "httpx2",
        "langchain",
        "langchain-openai",
        "langgraph",
        "langgraph-api",
        "langgraph-sdk",
        "numpy",
        "pillow",
        "pydantic",
        "pyyaml",
        "starlette",
        "psutil",
    }
    assert expected_deps <= dep_names
    assert set(project["optional-dependencies"]["dev"]) >= {"pytest", "ruff"}

    ruff_cfg = data["tool"]["ruff"]
    assert ruff_cfg["target-version"] == "py312"
    assert ruff_cfg["line-length"] == 120
    lint_cfg = ruff_cfg["lint"]
    assert {"E", "F", "W", "E722", "BLE001"} <= set(lint_cfg["select"])
    assert "E501" in lint_cfg["ignore"]


def test_psutil_is_importable() -> None:
    """psutil must be installed and usable in the active Python environment."""
    import psutil

    assert callable(psutil.virtual_memory)


def test_start_scripts_bind_localhost_and_set_worker_flags() -> None:
    """Startup scripts must default to 127.0.0.1 and configure worker/version-check flags."""
    backend_text = (ROOT / "start-backend.sh").read_text(encoding="utf-8")
    frontend_text = (ROOT / "start-frontend.sh").read_text(encoding="utf-8")

    assert "0.0.0.0" not in backend_text
    assert 'MSRYZEN_HOST="${MSRYZEN_HOST:-127.0.0.1}"' in backend_text
    assert "--n-jobs-per-worker 4" in backend_text
    assert "LANGGRAPH_NO_VERSION_CHECK=1" in backend_text
    assert "--port 18980" in backend_text
    assert "--no-browser" in backend_text
    assert "--allow-blocking" in backend_text
    assert "bohrium-coding.env" in backend_text
    assert "unset http_proxy" in backend_text

    assert "0.0.0.0" not in frontend_text
    assert 'MSRYZEN_UI_HOST="${MSRYZEN_UI_HOST:-127.0.0.1}"' in frontend_text
    assert "-p 18981" in frontend_text
    assert "NEXT_TELEMETRY_DISABLED=1" in frontend_text
