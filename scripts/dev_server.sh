#!/usr/bin/env bash
# dev_server.sh -- start a RUNNING web server on a throwaway library, to look at in a browser.
#
# Builds a temp library from tests/fixtures (20 small silent files), writes a temp config
# (mutations_enabled: true, so the rename page works on the copies), scans the library into a
# fresh library.db, then runs `organize-music serve` in the foreground and prints the URLs.
# Ctrl-C stops the server and deletes the temp directory. Never touches a real library.
#
# Usage:  scripts/dev_server.sh            (port 47400, or set OM_DEV_PORT)
#         OM_DEV_KEEP=1 scripts/dev_server.sh   keep the temp directory after exit
#         OM_DEV_LIBRARY=/path/to/folder scripts/dev_server.sh   serve a COPY of that folder
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/dev_server.sh [-h|--help]

Start a RUNNING web server on a throwaway library, to look at in a browser.
Copies 20 small silent files (or, if OM_DEV_LIBRARY is set, a copy of that folder)
into a temp dir, scans them, and runs
`organize-music serve` in the foreground with mutations enabled (on the copies only).
Ctrl-C stops the server and deletes the temp dir. Takes no arguments.

  OM_DEV_PORT  optional  port to listen on, 127.0.0.1 only (default: 47400)
  OM_DEV_KEEP  optional  set to 1 to keep the temp dir after exit (default: 0)
  OM_DEV_LIBRARY optional  folder to copy into the temp library instead of the fixtures;
                           the original is only read, never changed or scanned in place

Pages:  http://127.0.0.1:<port>/files   and   /healthz
EOF
}
case "${1:-}" in
  -h | --help) usage; exit 0 ;;
  "") ;;
  *) echo "dev_server.sh: unknown argument '$1'" >&2; usage >&2; exit 2 ;;
esac

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${REPO_DIR}/.venv/bin/python"
OM="${REPO_DIR}/.venv/bin/organize-music"
PORT="${OM_DEV_PORT:-47400}"
FIXTURES="${REPO_DIR}/tests/fixtures"

if [ ! -x "$PYTHON" ] || [ ! -x "$OM" ]; then
  echo "dev_server: missing $PYTHON / $OM -- run: .venv/bin/pip install -e '.[dev]'" >&2
  exit 1
fi

WORK="$(mktemp -d)"
cleanup() {
  trap - EXIT INT TERM
  if [ "${OM_DEV_KEEP:-0}" = "1" ]; then
    echo "dev_server: kept $WORK" >&2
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
    echo "dev_server: OM_DEV_LIBRARY is not a folder: $OM_DEV_LIBRARY" >&2
    exit 1
  fi
  echo "dev_server: copying OM_DEV_LIBRARY into the throwaway library (originals untouched)" >&2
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

"$PYTHON" - "$LIBRARY" "$STATE" <<'PYEOF'
import sys
from datetime import UTC, datetime
from pathlib import Path

from organize_music.db import migrate, open_writer
from organize_music.db.files_repo import FilesRepo
from organize_music.scanner import walk_library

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
print(f"dev_server: scanned {count} files")
PYEOF

echo "dev_server: files page  http://127.0.0.1:${PORT}/files" >&2
echo "dev_server: health      http://127.0.0.1:${PORT}/healthz" >&2
echo "dev_server: throwaway library in $WORK (Ctrl-C to stop and delete)" >&2
"$OM" serve --config "$WORK/config.yaml"
