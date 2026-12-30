#!/usr/bin/env bash
# Starts MSRyzen in single-process production mode serving the Agent Server API and static UI (ui/out/) on one port.
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export MSRYZEN_HOST="${MSRYZEN_HOST:-127.0.0.1}"
export MSRYZEN_PORT="${MSRYZEN_PORT:-18980}"
export MSRYZEN_DATA_DIR="${MSRYZEN_DATA_DIR:-${XDG_DATA_HOME:-${HOME}/.local/share}/msryzen}"
export MSRYZEN_UI_DIST_DIR="${MSRYZEN_UI_DIST_DIR:-${REPO_ROOT}/ui/out}"
export LANGGRAPH_NO_VERSION_CHECK=1
export LANGSMITH_TRACING="${LANGSMITH_TRACING:-false}"
export PYTHONUTF8=1
export PYTHONIOENCODING=utf-8
export PYTHONDONTWRITEBYTECODE=1

if [ -n "${MSRYZEN_PYTHON:-}" ]; then
  PYTHON_BIN="${MSRYZEN_PYTHON}"
elif [ -x "${REPO_ROOT}/.venv/bin/python" ]; then
  PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3)"
fi

if [ -n "${MSRYZEN_LANGGRAPH_BIN:-}" ]; then
  LANGGRAPH_BIN="${MSRYZEN_LANGGRAPH_BIN}"
elif [ -x "$(dirname "${PYTHON_BIN}")/langgraph" ]; then
  LANGGRAPH_BIN="$(dirname "${PYTHON_BIN}")/langgraph"
else
  LANGGRAPH_BIN="$(command -v langgraph)"
fi

if [ ! -f "${MSRYZEN_UI_DIST_DIR}/index.html" ] && [ "${MSRYZEN_UI_DIST_DIR}" = "${REPO_ROOT}/ui/out" ]; then
  NEXT_EXPORT=1 NEXT_TELEMETRY_DISABLED=1 npm --prefix "${REPO_ROOT}/ui" run build
fi

mkdir -p "${MSRYZEN_DATA_DIR}"
THIN_CONFIG="$(
  PYTHONPATH="${REPO_ROOT}/agent${PYTHONPATH:+:${PYTHONPATH}}" \
    "${PYTHON_BIN}" -m msryzen.runtime.launch \
    --root "${REPO_ROOT}" \
    --data-dir "${MSRYZEN_DATA_DIR}" \
    --port "${MSRYZEN_PORT}"
)"

cd "${MSRYZEN_DATA_DIR}"
exec "${LANGGRAPH_BIN}" dev \
  --config "${THIN_CONFIG}" \
  --host "${MSRYZEN_HOST}" \
  --port "${MSRYZEN_PORT}" \
  --no-reload \
  --n-jobs-per-worker 4 \
  --no-browser \
  --allow-blocking
