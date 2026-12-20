# Linux container for the Phase 1 tracer (issue organize_music-b8p.38).
#
# Installs the project into .venv exactly as AGENTS_LOCAL.md prescribes
# (pip install -e '.[dev]') because scripts/tracer_e2e.sh hardcodes
# .venv/bin/python and .venv/bin/organize-music, and adds curl, which
# drives the HTTP rename in that script.  Runs as a non-root user.
# The container shares the host kernel: it exercises renameat2/fsync on
# the host's filesystem (tmpfs by default inside), never exFAT -- the
# exFAT comparison stays with organize_music-b8p.35 on the Pi.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

# Create the user and an omuser-owned workdir before the USER switch:
# the non-root venv and editable install must write into the workdir,
# and the explicit chown makes that independent of Docker's WORKDIR
# creation rules (issue organize_music-b8p.40).
RUN useradd --create-home --shell /usr/sbin/nologin omuser \
    && mkdir -p /workspace/organize-music \
    && chown omuser:omuser /workspace/organize-music
USER omuser
WORKDIR /workspace/organize-music

# --chown is required: without it the copied tree is root-owned and the
# non-root 'pip install -e '.[dev]'' cannot update the copied
# src/organize_music.egg-info (issue organize_music-b8p.40).
COPY --chown=omuser:omuser . .

RUN python -m venv .venv \
    && .venv/bin/pip install --no-cache-dir -e '.[dev]'

# Default: print the five platform checks.  scripts/docker_tracer.sh
# overrides this with the tracer steps.
CMD [".venv/bin/python", "scripts/platform_checks.py"]
