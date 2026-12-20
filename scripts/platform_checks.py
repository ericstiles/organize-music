#!/usr/bin/env python3
"""Platform checks for the Docker tracer harness (issue organize_music-b8p.38).

Prints one JSON object with the five checks that organize_music-b8p.35 also
records, so a container run and the Pi's exFAT run are directly comparable:

* ``kernel``              -- the uname release string
* ``renameat2_noreplace`` -- {supported, errno, filesystem}: the atomic
                             no-replace rename probed against an occupied
                             destination; EEXIST means the platform honours
                             the flag (nothing moved), EINVAL means the
                             filesystem lacks it.  On non-Linux platforms
                             ``supported`` and ``errno`` are null.
* ``fsync_dir``           -- {ok, error}: fsync(2) on a directory
* ``fts5``                -- whether this SQLite build has FTS5 compiled in
* ``config_index_path``   -- the index path from the project's default config

Usage: platform_checks.py [DIR]

DIR (default: a fresh temp directory) hosts the renameat2 and fsync probe
scratch files; the probes touch nothing outside DIR and remove their files
again.  Exit 0 when the report prints, 2 when DIR cannot be prepared.
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import json
import os
import platform
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

from organize_music.config import DEFAULTS

AT_FDCWD = -100
RENAME_NOREPLACE = 1
_SCRATCH = ("pc-src", "pc-dst")


def probe_kernel() -> str:
    """The uname release string (``os.uname``; some builds lack ``sys.uname``)."""
    try:
        return os.uname().release
    except (AttributeError, OSError):
        try:
            return platform.release()
        except Exception:  # noqa: BLE001 -- the check must always report something
            return "unknown"


def _fs_type_linux(path: Path) -> str:
    """The filesystem type of ``path`` from /proc/self/mountinfo (longest mount)."""
    try:
        lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
    except OSError:
        return "unknown"
    resolved = str(path.resolve())
    best = "unknown"
    best_len = -1
    for line in lines:
        parts = line.split()
        if len(parts) < 8 or parts[6] != "-":
            continue
        mount_point, fstype = parts[4], parts[7]
        if resolved == mount_point or resolved.startswith(mount_point.rstrip("/") + "/"):
            if len(mount_point) > best_len:
                best, best_len = fstype, len(mount_point)
    return best


def probe_fs_type(path: Path) -> str:
    """Best-effort filesystem type of ``path``; never raises."""
    if sys.platform == "linux":
        return _fs_type_linux(path)
    try:
        fstype = os.statvfs(path).f_fstypename
    except (AttributeError, OSError, ValueError):
        return "unknown"
    if isinstance(fstype, bytes):
        fstype = fstype.decode("utf-8", "replace")
    return str(fstype).strip() or "unknown"


def probe_renameat2_noreplace(dir_path: Path) -> dict[str, object]:
    """Probe renameat2(2) RENAME_NOREPLACE against an occupied destination.

    Mirrors src/organize_music/fsops/primitives.py: same symbol, same
    argtypes, same flag -- but reports the raw rc/errno, which the
    exception-wrapping helper hides.  A supporting kernel refuses the
    rename with EEXIST and moves nothing; a filesystem without the flag
    answers EINVAL.  On non-Linux platforms the probe is skipped.
    """
    filesystem = probe_fs_type(dir_path)
    if sys.platform != "linux":
        return {"supported": None, "errno": None, "filesystem": filesystem}

    src = dir_path / _SCRATCH[0]
    dst = dir_path / _SCRATCH[1]
    src.write_bytes(b"pc-src")
    dst.write_bytes(b"pc-dst")
    try:
        lib = ctypes.CDLL("libc.so.6", use_errno=True)
    except OSError:
        return {"supported": False, "errno": None, "filesystem": filesystem}
    try:
        fn = lib.renameat2
    except AttributeError:
        return {"supported": False, "errno": None, "filesystem": filesystem}
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    fn.restype = ctypes.c_int
    rc = fn(AT_FDCWD, os.fsencode(src), AT_FDCWD, os.fsencode(dst), RENAME_NOREPLACE)
    if rc != 0:
        return {
            "supported": ctypes.get_errno() == errno.EEXIST,
            "errno": ctypes.get_errno(),
            "filesystem": filesystem,
        }
    # rc == 0: the occupied destination was actually replaced, so the flag
    # did not act as a no-replace guard; report it as unsupported.
    return {"supported": False, "errno": None, "filesystem": filesystem}


def probe_fsync_dir(dir_path: Path) -> dict[str, object]:
    """fsync(2) the directory itself; report ok / error (str or null)."""
    try:
        fd = os.open(os.fspath(dir_path), os.O_RDONLY)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        os.fsync(fd)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        os.close(fd)
    return {"ok": True, "error": None}


def probe_fts5() -> bool:
    """Whether this SQLite build has the FTS5 extension compiled in."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("create virtual table pc_fts5 using fts5(x)")
        return True
    except sqlite3.Error:
        return False
    finally:
        conn.close()


def default_index_path() -> str:
    """The index path from the project's default config, with ~ expanded."""
    return str(Path(str(DEFAULTS["index"])).expanduser())


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="platform_checks.py",
        description=(
            "Print one JSON object with five platform checks: kernel, renameat2 NOREPLACE "
            "support, fsync on a directory, SQLite FTS5, and the default index path. "
            "Exits 0 when the report prints, 2 when DIR cannot be created."
        ),
    )
    parser.add_argument(
        "dir",
        nargs="?",
        default=None,
        metavar="DIR",
        help=(
            "directory the rename and fsync probes run in, so you can test a specific "
            "filesystem (default: a fresh temp dir, removed afterwards). Created if missing; "
            "only the probe files are written and they are removed again."
        ),
    )
    return parser.parse_args(argv[1:])


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    if args.dir is not None:
        probe_dir = Path(args.dir)
        own_dir = False
        if not probe_dir.is_dir():
            try:
                probe_dir.mkdir(parents=True)
            except OSError as exc:
                print(f"platform_checks: cannot create {probe_dir}: {exc}", file=sys.stderr)
                return 2
    else:
        probe_dir = Path(tempfile.mkdtemp(prefix="om-platform-checks-"))
        own_dir = True

    report = {
        "kernel": probe_kernel(),
        "renameat2_noreplace": probe_renameat2_noreplace(probe_dir),
        "fsync_dir": probe_fsync_dir(probe_dir),
        "fts5": probe_fts5(),
        "config_index_path": default_index_path(),
    }
    # Probe invariant: only the given/temp dir is touched, and it is left
    # as found.
    for name in _SCRATCH:
        try:
            (probe_dir / name).unlink()
        except FileNotFoundError:
            pass
    if own_dir:
        shutil.rmtree(probe_dir, ignore_errors=True)
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
