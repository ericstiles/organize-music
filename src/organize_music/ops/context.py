"""The dependencies a mutation op runs against (PLAN §6, issue b8p.22).

:class:`OpContext` bundles the filesystem interface, the operation log, the
write connection and the clock a move op needs, plus the library and work
directories.  It is frozen, so an op receives an immutable view of its
environment.  Failures are recorded as error codes on the op row (see
``ops/move.py``); no exception classes live here.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from organize_music.fsops.protocol import FsOps
from organize_music.ops.oplog_repo import OplogRepo


@dataclass(frozen=True)
class OpContext:
    """The environment a move op executes in (PLAN §6.2).

    ``root`` is the library root; ``work_dir`` and ``purge_dir`` live on the
    same device, outside the library; ``quarantine_dir`` is the configured
    quarantine folder (an allowed second destination root, plan C4; ``None``
    when unconfigured, which fails a quarantine op before any disk action);
    ``fs`` is the injectable filesystem (real in production,
    :class:`FaultyFs`-wrapped in the crash matrix); ``oplog`` is the
    transition-checked operation log; ``conn`` is the writer's connection to
    ``library.db``; ``clock`` supplies UTC timestamps.
    """

    root: Path
    work_dir: Path
    purge_dir: Path
    fs: FsOps
    oplog: OplogRepo
    conn: sqlite3.Connection
    clock: Callable[[], str]
    quarantine_dir: Path | None = None
