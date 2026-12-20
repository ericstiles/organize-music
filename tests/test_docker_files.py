"""Tests for the Docker harness files (Dockerfile, .dockerignore).

The sandbox has no Docker daemon, so these are plain text assertions on
the two files: they pin the ownership fix (COPY --chown plus an
omuser-owned workdir) and the nested egg-info exclusion that the image
build needs (issue organize_music-b8p.40).  The real check is
scripts/docker_tracer.sh, which the owner runs on a host with Docker
(organize_music-b8p.39).
"""

from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DOCKERFILE = REPO / "Dockerfile"
DOCKERIGNORE = REPO / ".dockerignore"


def _dockerfile_lines() -> list[str]:
    return [line.strip() for line in DOCKERFILE.read_text(encoding="utf-8").splitlines()]


def _dockerignore_entries() -> list[str]:
    raw = DOCKERIGNORE.read_text(encoding="utf-8")
    return [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def test_dockerfile_copies_with_chown() -> None:
    lines = _dockerfile_lines()

    # Invariant: the container keeps running as the non-root user.
    assert "USER omuser" in lines, "Dockerfile must keep 'USER omuser'"

    # The source-tree copy must hand ownership to omuser; without it the
    # copied files are root-owned and the non-root 'pip install -e
    # '.[dev]'' cannot update the copied src/organize_music.egg-info
    # (the build failed on exactly that, issue organize_music-b8p.40).
    copies = [line for line in lines if line.startswith("COPY")]
    assert copies, "Dockerfile has no COPY instruction"
    assert any("--chown=omuser:omuser" in line for line in copies), (
        "the COPY of the source tree must use '--chown=omuser:omuser' so the "
        "non-root user can write into it"
    )

    # The WORKDIR must be omuser-owned before the non-root steps run: a
    # Dockerfile-created WORKDIR is otherwise root-owned, and venv plus
    # the editable install must be able to write there.
    workdirs = [line.split(None, 1)[1].strip() for line in lines if line.startswith("WORKDIR")]
    assert workdirs, "Dockerfile has no WORKDIR instruction"
    workdir = workdirs[-1]
    chowns = [line for line in lines if "chown" in line]
    assert any(workdir in line and "omuser" in line for line in chowns), (
        f"the workdir {workdir!r} must be chowned to omuser"
    )


def test_dockerignore_excludes_nested_egg_info() -> None:
    entries = _dockerignore_entries()

    # Docker's matcher only applies the bare '*.egg-info' at the context
    # root, so a dev host's src/organize_music.egg-info is copied in and
    # the non-root 'pip install -e' fails on it; the nested form needs
    # '**/' (issue organize_music-b8p.40).
    assert "**/*.egg-info" in entries, (
        ".dockerignore must exclude nested egg-info directories with '**/*.egg-info'"
    )

    # Invariants: the build context still excludes per-machine state.
    for entry in (".git", ".venv", "logs", ".beads"):
        assert entry in entries, f".dockerignore must still exclude {entry!r}"
