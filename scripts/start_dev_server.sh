#!/usr/bin/env bash
# start_dev_server.sh -- start a RUNNING web server on a throwaway library and open it in Chrome.
#
# Builds a temp library from tests/fixtures (20 small silent files), writes a temp config
# (mutations_enabled: true, so the rename page works on the copies), scans the library into a
# fresh library.db, stores a login password, runs `organize-music serve` in the foreground and
# opens the site in Google Chrome once /healthz answers. Ctrl-C stops the server and deletes the
# temp directory. Never touches a real library.
#
# Usage:  scripts/start_dev_server.sh                    login password is "password" (dev only)
#         scripts/start_dev_server.sh -p 'my secret'     choose the login password
#         OM_DEV_PORT=47500 scripts/start_dev_server.sh  other port (default 47400)
#         OM_DEV_KEEP=1 scripts/start_dev_server.sh      keep the temp directory after exit
#         OM_DEV_LIBRARY=/path/to/folder scripts/start_dev_server.sh   serve a COPY of that folder
set -euo pipefail

DEFAULT_PASSWORD="password"

usage() {
  cat <<'EOF'
Usage: scripts/start_dev_server.sh [-p PASSWORD | --password PASSWORD] [-h|--help]

Start a RUNNING web server on a throwaway library and open it in Google Chrome.
Copies 20 small silent files (or, if OM_DEV_LIBRARY is set, a copy of that folder)
into a temp dir, scans them, stores the login password, and runs
`organize-music serve` in the foreground with mutations enabled (on the copies only).
Ctrl-C stops the server and deletes the temp dir.

  -p, --password  optional  login password for the web UI (default: "password").
                            The default is public knowledge: use it only on this
                            throwaway server, on 127.0.0.1, never on a real library.
  OM_DEV_PORT     optional  port to listen on, 127.0.0.1 only (default: 47400)
  OM_DEV_KEEP     optional  set to 1 to keep the temp dir after exit (default: 0)
  OM_DEV_LIBRARY  optional  folder to copy into the temp library instead of the fixtures;
                            the original is only read, never changed or scanned in place

Pages:  http://127.0.0.1:<port>/files   (redirects to /login)   and   /healthz
Chrome opens on macOS only (`open -a "Google Chrome"`); elsewhere open the URL yourself.
EOF
}

PASSWORD=""
PASSWORD_GIVEN=0
while [ $# -gt 0 ]; do
  case "$1" in
    -h | --help) usage; exit 0 ;;
    -p | --password)
      if [ $# -lt 2 ]; then
        echo "start_dev_server: $1 needs a value" >&2; usage >&2; exit 2
      fi
      PASSWORD="$2"; PASSWORD_GIVEN=1; shift 2 ;;
    --password=*) PASSWORD="${1#--password=}"; PASSWORD_GIVEN=1; shift ;;
    *) echo "start_dev_server: unknown argument '$1'" >&2; usage >&2; exit 2 ;;
  esac
done
if [ "$PASSWORD_GIVEN" = "1" ] && [ -z "$PASSWORD" ]; then
  echo "start_dev_server: the password must not be empty" >&2
  exit 2
fi
if [ "$PASSWORD_GIVEN" = "0" ]; then
  PASSWORD="$DEFAULT_PASSWORD"
  echo "start_dev_server: WARNING no -p/--password given: the login password is \"$DEFAULT_PASSWORD\"." >&2
  echo "start_dev_server: WARNING anyone who can reach this port can log in; use -p for anything else." >&2
fi

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${REPO_DIR}/.venv/bin/python"
OM="${REPO_DIR}/.venv/bin/organize-music"
PORT="${OM_DEV_PORT:-47400}"
FIXTURES="${REPO_DIR}/tests/fixtures"
URL="http://127.0.0.1:${PORT}/files"

if [ ! -x "$PYTHON" ] || [ ! -x "$OM" ]; then
  echo "start_dev_server: missing $PYTHON / $OM -- run: .venv/bin/pip install -e '.[dev]'" >&2
  exit 1
fi

WORK="$(mktemp -d)"
cleanup() {
  trap - EXIT INT TERM
  if [ "${OM_DEV_KEEP:-0}" = "1" ]; then
    echo "start_dev_server: kept $WORK" >&2
  else
    rm -rf "$WORK"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT TERM

LIBRARY="$WORK/library"
STATE="$WORK/state"
mkdir -p "$LIBRARY" "$STATE" "$WORK/work" "$WORK/purge"
if [ -n "${OM_DEV_LIBRARY:-}" ]; then
  if [ ! -d "$OM_DEV_LIBRARY" ]; then
    echo "start_dev_server: OM_DEV_LIBRARY is not a folder: $OM_DEV_LIBRARY" >&2
    exit 1
  fi
  echo "start_dev_server: copying OM_DEV_LIBRARY into the throwaway library (originals untouched)" >&2
  cp -R "$OM_DEV_LIBRARY/." "$LIBRARY/"
else
  for i in 1 2 3 4 5 6 7 8 9 10; do
    n="$(printf '%03d' "$i")"
    cp -f "$FIXTURES/silence.mp3" "$LIBRARY/T${n}.mp3"
    cp -f "$FIXTURES/silence.m4a" "$LIBRARY/M${n}.m4a"
  done
fi

cat > "$WORK/config.yaml" <<EOF
library: $LIBRARY
index: $WORK/index.db
reports: $WORK/reports
work_dir: $WORK/work
purge_dir: $WORK/purge
state_dir: $STATE
library_mount: /
bind_host: 127.0.0.1
bind_port: $PORT
mutations_enabled: true
EOF

# The password goes in through the environment, not the command line, so it is not in `ps`.
OM_DEV_PASSWORD="$PASSWORD" "$PYTHON" - "$LIBRARY" "$STATE" <<'PYEOF'
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from organize_music.db import migrate, open_writer
from organize_music.db.files_repo import FilesRepo
from organize_music.scanner import walk_library
from organize_music.web.auth_store import save_password

AUDIO_EXTS = frozenset({"mp3", "m4a", "m4p", "ogg", "wma", "wav", "flac"})
library, state = Path(sys.argv[1]), Path(sys.argv[2])
db = state / "library.db"
now = datetime.now(UTC).isoformat(timespec="seconds")
conn = open_writer(db)
try:
    migrate(conn, db, state / "backups", now)
    repo = FilesRepo(conn)
    count = 0
    for rec in walk_library(library):
        repo.insert_scanned(rec, "audio" if rec.ext in AUDIO_EXTS else "art", now)
        count += 1
    conn.commit()
finally:
    conn.close()
save_password(state, os.environ["OM_DEV_PASSWORD"])
print(f"start_dev_server: scanned {count} files, login password stored")
PYEOF

echo "start_dev_server: files page  $URL" >&2
echo "start_dev_server: health      http://127.0.0.1:${PORT}/healthz" >&2
echo "start_dev_server: login password: $PASSWORD" >&2
echo "start_dev_server: throwaway library in $WORK (Ctrl-C to stop and delete)" >&2

# Open Chrome once the server answers; give up quietly after ~30 s.
(
  for _ in $(seq 1 60); do
    if curl -fsS -o /dev/null "http://127.0.0.1:${PORT}/healthz" 2>/dev/null; then
      if [ "$(uname -s)" = "Darwin" ] && command -v open >/dev/null 2>&1; then
        open -a "Google Chrome" "$URL" || echo "start_dev_server: could not open Chrome; open $URL" >&2
      else
        echo "start_dev_server: open $URL in a browser" >&2
      fi
      exit 0
    fi
    sleep 0.5
  done
  echo "start_dev_server: server did not answer /healthz in 30 s; open $URL yourself" >&2
) &

"$OM" serve --config "$WORK/config.yaml"
