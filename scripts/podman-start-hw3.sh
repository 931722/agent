#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
version="${AGENT_VERSION:-after}"
case "$version" in before|after) ;; *) echo 'AGENT_VERSION 只能是 before 或 after。' >&2; exit 1;; esac
if command -v podman >/dev/null 2>&1; then
  podman_cli() { podman "$@"; }
else
  podman_cli() { sh scripts/podman-local.sh "$@"; }
fi
podman_cli info >/dev/null
if podman_cli container exists kitchen-agent-hw3; then
  echo '作業三容器已存在。切換版本或重建前，請先執行：sh scripts/podman-local.sh stop kitchen-agent-hw3'
  echo '目前網頁設定預設為 http://127.0.0.1:8000'
  exit 0
fi
podman_cli build -t kitchen-agent:hw3 -f Containerfile .
if ! podman_cli volume exists kitchen-agent-hw3-data; then
  podman_cli volume create kitchen-agent-hw3-data >/dev/null
fi
podman_cli run --rm --name kitchen-agent-hw3 \
  -p "127.0.0.1:${PORT:-8000}:8000" \
  -e AGENT_VERSION="$version" -e MAX_RECOVERIES=2 -e MAX_TOOL_CALLS=6 \
  -e AGENT_MODE="${AGENT_MODE:-ollama}" \
  -e OLLAMA_BASE_URL="${OLLAMA_BASE_URL:-http://host.containers.internal:11434}" \
  -e OLLAMA_MODEL="${OLLAMA_MODEL:-qwen3:4b}" \
  -e OLLAMA_TIMEOUT="${OLLAMA_TIMEOUT:-120}" \
  -v kitchen-agent-hw3-data:/app/data kitchen-agent:hw3
