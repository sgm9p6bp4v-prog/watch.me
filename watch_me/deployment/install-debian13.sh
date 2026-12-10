#!/bin/bash
# First install only. Run from the extracted, trusted release root with sudo bash.
set -Eeuo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
export LC_ALL=C
umask 0077

readonly APP_DIR=/opt/watchme
readonly DATA_DIR=/var/lib/watchme
readonly UNIT_NAME=watchme.service
readonly UNIT_PATH=/etc/systemd/system/watchme.service
readonly PYTHON=/usr/bin/python3
phase=preflight
mutated=0

failure() {
    local status="$1" line="$2"
    trap - ERR INT TERM
    printf 'watch.me installation failed during %s (line %s, exit %s).\n' "$phase" "$line" "$status" >&2
    if [[ "$mutated" == 1 ]]; then
        printf '%s\n' \
            'Partial installation retained; no automatic deletion or account cleanup was attempted.' \
            'Inspect /opt/watchme, /var/lib/watchme and watchme.service before any manual recovery.' \
            'Service diagnostics: systemctl status watchme.service; journalctl -u watchme.service' >&2
    else
        printf 'No installation writes were attempted.\n' >&2
    fi
    exit "$status"
}
trap 'failure "$?" "$LINENO"' ERR
trap 'failure 130 "$LINENO"' INT
trap 'failure 143 "$LINENO"' TERM

die() {
    printf 'ERROR: %s\n' "$*" >&2
    failure 1 "${BASH_LINENO[0]}"
}

require_absent() {
    [[ ! -e "$1" && ! -L "$1" ]] || die "Fresh install requires an absent path: $1"
}

[[ "$EUID" == 0 ]] || die 'Run with sudo bash watch_me/deployment/install-debian13.sh from the extracted release root.'
[[ "$#" == 0 ]] || die 'This first-install script accepts no arguments.'
for tool in sha256sum dpkg-query uname getent useradd runuser systemctl systemd-analyze mkdir chown ln env dirname; do
    command -v "$tool" >/dev/null || die "Required preinstalled command is missing: $tool"
done
command -v ip >/dev/null || die 'Preinstall iproute2 (ip command) for Linux management-MAC discovery.'
[[ -x "$PYTHON" ]] || die 'Preinstall Debian CPython 3.13 and python3-venv; this script never installs OS packages.'
[[ -r /etc/os-release ]] || die 'Cannot identify the operating system.'
# Debian supplies this root-owned shell-compatible file.
. /etc/os-release
[[ "${ID:-}" == debian && "${VERSION_ID:-}" == 13 ]] || die 'Only Debian 13 is supported.'
[[ "$(uname -m)" == x86_64 ]] || die 'Only x86_64 is supported.'
[[ "$(dpkg-query -W -f='${db:Status-Status}' python3-venv 2>/dev/null)" == installed ]] || die 'Preinstall the Debian python3-venv package.'
"$PYTHON" -I -B - <<'PY'
import ensurepip
import platform
import sys
import venv

if (sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 13)
        or sys.maxsize <= 2**32 or platform.machine() != "x86_64"):
    raise SystemExit("Debian /usr/bin/python3 must be 64-bit CPython 3.13 on x86_64.")
PY
[[ -d /run/systemd/system && "$(</proc/1/comm)" == systemd ]] || die 'A running systemd system instance is required.'

release_root="$(pwd -P)"
script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
readonly release_root script_dir
[[ "$script_dir" == "$release_root/watch_me/deployment" ]] || die 'Invoke this script from the extracted release root.'

phase='release validation'
# Verify coverage before sha256sum: a valid subset must not conceal unchecked files.
"$PYTHON" -I -B - "$release_root" <<'PY'
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys

root = Path(sys.argv[1])
required_dirs = ("watch_me", "web", "config", "migrations", "wheelhouse")
required_files = (
    "requirements.lock", "alembic.ini", "SHA256SUMS",
    "watch_me/main.py", "web/index.html", "config/metric_catalog.yaml", "migrations/env.py",
    "watch_me/deployment/install-debian13.sh",
    "watch_me/deployment/watchme.service",
    "watch_me/deployment/watchme.nginx.conf",
    "wheelhouse/requirements-hashed.txt",
)
for name in required_dirs:
    if not (root / name).is_dir():
        raise SystemExit(f"Required release directory missing: {name}")
for name in required_files:
    if not (root / name).is_file():
        raise SystemExit(f"Required release file missing: {name}")

files = set()
runtime_dirs = {"watch_me", "web", "config", "migrations"}
forbidden = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules",
             "tests", "87_tests", "data", ".env"}
for directory, dirs, names in os.walk(root, followlinks=False):
    for name in dirs + names:
        path = Path(directory) / name
        relative = path.relative_to(root)
        mode = path.lstat().st_mode
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise SystemExit(f"Symlink or special file in release: {relative}")
        if relative.parts[0] in runtime_dirs and (
                forbidden.intersection(relative.parts)
                or relative.suffix.lower() in {".db", ".sqlite", ".sqlite3", ".pyc", ".pyo"}
                or name.endswith(("-wal", "-shm", "-journal"))):
            raise SystemExit(f"Non-runtime or persistent artifact in release: {relative}")
        if stat.S_ISREG(mode):
            files.add(relative.as_posix())

listed = set()
for line in (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
    match = re.fullmatch(r"[0-9a-fA-F]{64} [ *](.+)", line)
    if not match:
        raise SystemExit("Malformed SHA256SUMS entry.")
    name = match[1]
    if name.startswith("./"):
        name = name[2:]
    path = PurePosixPath(name)
    if (path.is_absolute() or ".." in path.parts or str(path) != name
            or "\\" in name or name in {".", "SHA256SUMS"} or name in listed):
        raise SystemExit(f"Unsafe or duplicate SHA256SUMS path: {name!r}")
    listed.add(name)
expected = files - {"SHA256SUMS"}
if listed != expected:
    raise SystemExit(f"SHA256SUMS must cover every release file exactly once; "
                     f"unlisted={sorted(expected - listed)}, missing={sorted(listed - expected)}")
wheel_files = list((root / "wheelhouse").iterdir())
if any(not path.is_file() or (path.suffix != ".whl" and path.name != "requirements-hashed.txt")
       for path in wheel_files):
    raise SystemExit("wheelhouse may contain only wheels and requirements-hashed.txt.")
if not any(path.suffix == ".whl" for path in wheel_files):
    raise SystemExit("wheelhouse must contain offline dependency wheels.")
# The packager emits exact pins and SHA-256 hashes, never URLs, includes or pip options.
hashed = (root / "wheelhouse/requirements-hashed.txt").read_text(encoding="utf-8")
entries = 0
for line in re.sub(r"\\\r?\n", " ", hashed).splitlines():
    line = line.partition("#")[0].strip()
    if not line:
        continue
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*==[A-Za-z0-9][A-Za-z0-9.!+_-]*"
                        r"(?:\s+--hash=sha256:[0-9a-fA-F]{64})+", line):
        raise SystemExit("requirements-hashed.txt must contain only exact pins with SHA-256 hashes.")
    entries += 1
if not entries:
    raise SystemExit("wheelhouse/requirements-hashed.txt must not be empty.")
PY
sha256sum --check --strict --quiet SHA256SUMS || die 'Release checksum verification failed.'

phase='host preflight'
require_absent "$APP_DIR"
require_absent "$DATA_DIR"
for database in passwd group; do
    if getent "$database" watchme >/dev/null; then
        die "The watchme $database entry already exists; refusing to reuse it."
    else
        lookup_status="$?"
        [[ "$lookup_status" == 2 ]] || die "Cannot safely query the watchme $database entry."
    fi
done
[[ -x /usr/sbin/nologin ]] || die 'The required non-login shell /usr/sbin/nologin is missing.'
for parent in /opt /var/lib /etc/systemd/system; do
    [[ -d "$parent" && ! -L "$parent" ]] || die "Expected a real preexisting directory: $parent"
done
unit_paths="$(systemd-analyze unit-paths)" || die 'Cannot enumerate systemd unit lookup paths.'
while IFS= read -r unit_dir; do
    [[ -n "$unit_dir" ]] || continue
    require_absent "$unit_dir/$UNIT_NAME"
    require_absent "$unit_dir/$UNIT_NAME.d"
    for link_dir in "$unit_dir"/*.wants "$unit_dir"/*.requires; do
        require_absent "$link_dir/$UNIT_NAME"
    done
done <<< "$unit_paths"
load_state="$(systemctl show --property=LoadState --value "$UNIT_NAME")" || \
    [[ "$load_state" == not-found ]] || die 'Cannot inspect the systemd unit state.'
[[ "$load_state" == not-found ]] || die "An existing $UNIT_NAME is known to systemd ($load_state)."
"$PYTHON" -I -B - <<'PY'
import socket

with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
    try:
        listener.bind(("127.0.0.1", 8787))
    except OSError as exc:
        raise SystemExit(f"127.0.0.1:8787 is not free; no installation attempted: {exc}")
PY

phase='creating fresh installation'
mutated=1
# mkdir is deliberately exclusive; partial installations are never reused.
mkdir --mode=0755 -- "$APP_DIR"
mkdir --mode=0700 -- "$DATA_DIR"
useradd --system --user-group --no-create-home --no-log-init \
    --home-dir "$DATA_DIR" --shell /usr/sbin/nologin watchme
chown watchme:watchme "$DATA_DIR"
"$PYTHON" -I -B - "$release_root" "$APP_DIR" <<'PY'
from pathlib import Path
import shutil
import sys

source, target = map(Path, sys.argv[1:])
for name in ("watch_me", "web", "config", "migrations"):
    shutil.copytree(source / name, target / name, copy_function=shutil.copyfile)
for name in ("requirements.lock", "alembic.ini", "SHA256SUMS"):
    shutil.copyfile(source / name, target / name)
PY

phase='offline virtual environment installation'
"$PYTHON" -I -B -m venv "$APP_DIR/.venv"
# The complete hashed closure is installed without dependency discovery or network fallback.
env -i PATH="$PATH" HOME=/root LC_ALL=C PIP_CONFIG_FILE=/dev/null \
    "$APP_DIR/.venv/bin/python" -I -B -m pip --isolated \
    --disable-pip-version-check install --no-index --no-deps --no-cache-dir --no-compile \
    --only-binary=:all: --find-links "$release_root/wheelhouse" --require-hashes \
    -r "$release_root/wheelhouse/requirements-hashed.txt"
env -i PATH="$PATH" HOME=/root LC_ALL=C PIP_CONFIG_FILE=/dev/null \
    "$APP_DIR/.venv/bin/python" -I -B -m pip --isolated --disable-pip-version-check check

phase='locking application permissions'
"$PYTHON" -I -B - "$APP_DIR" <<'PY'
import os
from pathlib import Path
import stat
import sys

root = Path(sys.argv[1])
for directory, dirs, files in os.walk(root, followlinks=False):
    os.chown(directory, 0, 0)
    os.chmod(directory, 0o755)
    for name in dirs + files:
        path = Path(directory) / name
        os.chown(path, 0, 0, follow_symlinks=False)
        mode = path.lstat().st_mode
        if stat.S_ISREG(mode):
            os.chmod(path, 0o755 if mode & 0o111 else 0o644)
PY
ln -s -- "$DATA_DIR" "$APP_DIR/data"

phase='initializing fresh database as watchme'
(
    cd -- "$APP_DIR"
    runuser --user watchme -- env -i PATH="$PATH" HOME="$DATA_DIR" LC_ALL=C \
        DATABASE_URL="sqlite:///$DATA_DIR/watch.me.db" PYTHONDONTWRITEBYTECODE=1 \
        /bin/sh -c 'umask 0077; exec "$@"' sh \
        "$APP_DIR/.venv/bin/python" -B -m alembic -c "$APP_DIR/alembic.ini" upgrade head
)

phase='installing watchme.service'
"$PYTHON" -I -B - "$APP_DIR/watch_me/deployment/watchme.service" "$UNIT_PATH" <<'PY'
import os
import shutil
import sys

with open(sys.argv[1], "rb") as source, open(sys.argv[2], "xb") as target:
    shutil.copyfileobj(source, target)
    os.fchmod(target.fileno(), 0o644)
PY
systemd-analyze verify "$UNIT_PATH"
systemctl daemon-reload
systemctl enable --now "$UNIT_NAME"

phase='readiness check'
"$PYTHON" -I -B - <<'PY'
import http.client
import json
import time

deadline = time.monotonic() + 60
last_error = "service did not respond"
while time.monotonic() < deadline:
    connection = http.client.HTTPConnection("127.0.0.1", 8787, timeout=2)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        payload = json.loads(response.read(65536))
        if (response.status == 200 and isinstance(payload, dict)
                and payload.get("status") == "ok" and payload.get("service") == "watch.me"
                and payload.get("storage") == "database" and payload.get("poller_alive") is True):
            print("Ready: watch.me HTTP health, database and managed poller are healthy.")
            break
        last_error = f"HTTP {response.status}: {payload!r}"
    except (OSError, ValueError, http.client.HTTPException) as exc:
        last_error = str(exc)
    finally:
        connection.close()
    time.sleep(1)
else:
    raise SystemExit(f"Readiness failed after 60 seconds: {last_error}")
PY
systemctl is-active --quiet "$UNIT_NAME" || die 'watchme.service is not active after readiness.'
printf '%s\n' \
    'Installed watch.me at /opt/watchme; private persistent state: /var/lib/watchme (0700).' \
    'Backend: http://127.0.0.1:8787/ (loopback only).' \
    'Nginx and ping.me were not modified or restarted.' \
    'Operator template: /opt/watchme/watch_me/deployment/watchme.nginx.conf' \
    'Have the operator review the template and nginx -t before enabling watchme.lan.'
