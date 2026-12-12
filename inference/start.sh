#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec "${FELT_PYTHON:-/workspace/feltcraft/ai-toolkit/.venv/bin/python}" -m uvicorn inference.server:create_app --factory --host 127.0.0.1 --port "${FELT_PORT:-8765}" --workers 1 --no-proxy-headers
