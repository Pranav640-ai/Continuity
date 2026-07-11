#!/usr/bin/env bash
set -euo pipefail

uvicorn mcp_server:app --port 8080 &
MCP_PID=$!

cleanup() {
  kill "$MCP_PID" 2>/dev/null || true
}

trap cleanup EXIT

python app.py
