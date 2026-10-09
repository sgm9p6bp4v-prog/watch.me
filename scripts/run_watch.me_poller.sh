#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x ".venv/bin/python" ]; then
  printf '%s\n' 'Missing local Python environment. Run the approved setup before starting the poller.' >&2
  exit 1
fi

exec .venv/bin/python -m watch_me.poller
