#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x ".venv/bin/python" ]; then
  printf '%s\n' 'Missing local Python environment. Run the approved setup before starting watch.me.' >&2
  exit 1
fi

exec .venv/bin/python -m uvicorn watch_me.main:app --host 127.0.0.1 --port 5173 --timeout-graceful-shutdown 15
