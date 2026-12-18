"""Shared mount-point checks for the web layer and ``serve`` (PLAN §6.4).

The library's mount state has one primitive, ``os.path.ismount``: a real
mount point reports True while the drive is plugged in. A subdirectory of
the mount is never a mount point, and so is the empty folder that remains
after the drive is unmounted or unplugged, as is a path that cannot be
stat'ed. That is the outage the web UI and the startup recovery must detect
(LIBRARY_NOT_MOUNTED, PLAN §6.4 "Startup").

The second predicate combines the primitive with the config flag
``library_mount_is_mount_point``: it is the distinguishing signal between
"a configured mount point that is currently unmounted" (gate mutations)
and "a dev layout where ``library_mount`` is an ordinary directory" (no
gate: on a dev machine every plain directory reports False, so a naive
``ismount`` gate would block every local development session and every web
test that uses a tmp directory).
"""

from __future__ import annotations

import os
from pathlib import Path


def is_mount_point(path: Path) -> bool:
    """True when ``path`` is a real mount point (see the module docstring)."""
    return os.path.ismount(path)


def unmounted_mount_point(mount: Path, declared: bool) -> bool:
    """True when ``mount`` is declared a mount point but is not mounted now.

    ``declared`` is the config flag (``library_mount_is_mount_point``): the
    layout says ``mount`` is the mount point of a real filesystem. With the
    flag off (the default, a dev layout) the result is always False, no
    matter what the directory is: a plain folder is not an unplugged drive,
    so nothing is gated.
    """
    return declared and not os.path.ismount(mount)
