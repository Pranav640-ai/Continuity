#!/usr/bin/env bash
set -e

echo "Starting ContinuityBridge MCP server..."

python -m uvicorn mcp_server:app \
  --host 127.0.0.1 \
  --port 8080 \
  --log-level info &

MCP_PID=$!

cleanup() {
  echo "Stopping MCP server..."
  kill "$MCP_PID" 2>/dev/null || true
}

trap cleanup EXIT INT TERM

echo "Waiting for MCP server..."

for i in $(seq 1 20); do
  if curl -fsS http://127.0.0.1:8080/health >/dev/null; then
    echo "MCP server is ready."
    break
  fi

  if [ "$i" -eq 20 ]; then
    echo "MCP server failed to start."
    exit 1
  fi

  sleep 1
done

echo "Starting ContinuityBridge Slack app..."
exec python app.py
