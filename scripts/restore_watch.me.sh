#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x ".venv/bin/python" ]; then
  echo "watch.me restore requires an existing .venv runtime. Set it up explicitly before retrying; this script installs nothing." >&2
  exit 1
fi

if ! .venv/bin/python -c 'import watch_me.backup' >/dev/null 2>&1; then
  echo "watch.me restore dependencies are unavailable in .venv. Check requirements.txt and the existing runtime; no packages were installed." >&2
  exit 1
fi

exec .venv/bin/python -m watch_me.backup restore "$@"
