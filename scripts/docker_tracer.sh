#!/usr/bin/env bash
# docker_tracer.sh -- the Phase 1 tracer on Linux, in a container
# (issue organize_music-b8p.38).
#
# Builds the Docker image (Dockerfile) from the repo root, then runs
# three steps inside it, aborting on the first failure:
#
#   1. pytest -q tests/fsops with OM_FS_TEST_DIR on a fresh directory
#      inside the container (tests/fsops/conftest.py creates it),
#   2. scripts/tracer_e2e.sh -- serve, rename over HTTP, kill -9 in the
#      fault window, startup recovery, recover no-op, disk/DB agreement,
#   3. scripts/platform_checks.py -- the five platform checks as one
#      JSON object on stdout, for the b8p.35 comparison notes.
#
# Needs docker on the host.  The container runs on the host kernel: it
# proves the tracer on Linux (tmpfs/ext4-class filesystems) but cannot
# reproduce exFAT; that comparison stays with organize_music-b8p.35 on
# the Pi.
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: scripts/docker_tracer.sh [-h|--help]

Run the Phase 1 tracer in a Linux container. Builds the Docker image, then runs,
stopping at the first failure:
  1. pytest -q tests/fsops
  2. scripts/tracer_e2e.sh
  3. scripts/platform_checks.py  (prints the platform checks as one JSON line)
Prints 'docker_tracer: all steps passed' on success; exit 0. Takes no arguments.
Needs Docker running on the host. The container has no exFAT (see b8p.35 for the Pi).

  OM_DOCKER_IMAGE  optional  image tag to build and run (default: organize-music-tracer:latest)

No ports are published: there is no URL to browse. Use scripts/dev_server.sh for that.
EOF
}
case "${1:-}" in
  -h | --help) usage; exit 0 ;;
  "") ;;
  *) echo "docker_tracer.sh: unknown argument '$1'" >&2; usage >&2; exit 2 ;;
esac

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_DIR"

if ! command -v docker >/dev/null 2>&1; then
  echo "docker_tracer: docker is required on the host" >&2
  exit 1
fi

IMAGE="${OM_DOCKER_IMAGE:-organize-music-tracer:latest}"
FS_DIR="/tmp/om-fsops"

echo "docker_tracer: building $IMAGE from $REPO_DIR" >&2
docker build -t "$IMAGE" .

run_in_container() {
  docker run --rm -e OM_FS_TEST_DIR="$FS_DIR" "$IMAGE" "$@"
}

echo "docker_tracer: step 1/3: pytest -q tests/fsops (OM_FS_TEST_DIR=$FS_DIR)" >&2
run_in_container .venv/bin/pytest -q tests/fsops

echo "docker_tracer: step 2/3: scripts/tracer_e2e.sh" >&2
run_in_container bash scripts/tracer_e2e.sh

echo "docker_tracer: step 3/3: scripts/platform_checks.py" >&2
run_in_container .venv/bin/python scripts/platform_checks.py

echo "docker_tracer: all steps passed" >&2
