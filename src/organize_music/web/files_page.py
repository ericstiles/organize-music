"""The ``/files`` page model: validated filters, links, and the count cache.

PLAN §9.2 / §9.5 (P2-11, organize_music-6tj.16). ``FilesFilters`` is the
Pydantic model behind the ``GET /files`` query string: ``page`` (>= 1),
``size`` (1..200, default 100), ``sort`` (the :class:`SortKey` whitelist),
``dir`` (asc|desc), ``q`` (FTS), ``status``, ``ext``, ``missing_field`` and
``folder``. Invalid values fail validation and become a 422 through the
PLAN §8 handlers; ``to_query`` builds the whitelisted :class:`FileQuery`
that :mod:`~organize_music.db.files_query` executes. ``params``/``url``
rebuild the request as links (pagination, sortable headers) that keep the
current filters and drop defaults so links stay short. ``cached_count`` is
the in-process 30 s count cache of §9.5: one ``COUNT(*)`` per filter value.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from typing import Literal
from urllib.parse import urlencode

from pydantic import BaseModel, Field, field_validator

from organize_music.db import files_query
from organize_music.db.files_query import FileQuery, SortKey

# PLAN §9.5: COUNT(*) is cached per filter for this many seconds.
COUNT_CACHE_TTL = 30.0
# The cache is bounded: ``folder`` and ``q`` are arbitrary user strings, so
# an unbounded stream of filter values must not grow it without limit.
_MAX_CACHE_ENTRIES = 256

# The clock the TTL is measured against (module-level so tests can advance it).
_clock = time.monotonic

# (count, deadline in _clock units) per FileQuery; guarded by _lock.
_cache: dict[FileQuery, tuple[int, float]] = {}
_lock = threading.Lock()


class FilesFilters(BaseModel):
    """The validated ``GET /files`` query string (PLAN §9.2).

    Empty strings are treated as absent; ``status`` and ``missing_field`` are
    validated against the fixed sets in :mod:`files_query` (the same sets its
    :class:`FileQuery` enforces at the database edge); ``sort`` is whitelisted
    by construction (the :class:`SortKey` enum).
    """

    page: int = Field(default=1, ge=1)
    size: int = Field(default=100, ge=1, le=200)
    sort: SortKey = SortKey.PATH
    dir: Literal["asc", "desc"] = "asc"
    q: str | None = None
    status: str | None = None
    ext: str | None = None
    missing_field: str | None = None
    folder: str | None = None

    @field_validator("q", "status", "ext", "missing_field", "folder")
    @classmethod
    def _blank_is_absent(cls, value: str | None) -> str | None:
        """An empty string (an untouched form field) means no value at all."""
        return value or None

    @field_validator("status")
    @classmethod
    def _valid_status(cls, value: str | None) -> str | None:
        if value is not None and value not in files_query.STATUSES:
            raise ValueError(f"invalid status: {value!r}")
        return value

    @field_validator("missing_field")
    @classmethod
    def _valid_missing_field(cls, value: str | None) -> str | None:
        if value is not None and value not in files_query.MISSING_FIELDS:
            raise ValueError(f"invalid missing_field: {value!r}")
        return value

    def to_query(self) -> FileQuery:
        """The whitelisted :class:`FileQuery` these filters select."""
        return FileQuery(
            sort=self.sort,
            descending=self.dir == "desc",
            status=self.status,
            ext=self.ext,
            missing_field=self.missing_field,
            folder=self.folder,
            q=self.q,
        )

    def params(self, **overrides: str | int) -> dict[str, str]:
        """The filters as URL query parameters, dropping defaults and blanks.

        ``overrides`` replaces individual values (``page=2``, ``sort=...``,
        ``dir=...``) so pagination and sort links keep the current filters;
        values equal to their defaults (page 1, size 100, sort path, asc)
        are left out so links stay short.
        """
        values: dict[str, object] = {
            "page": self.page,
            "size": self.size,
            "sort": self.sort.value,
            "dir": self.dir,
            "q": self.q,
            "status": self.status,
            "ext": self.ext,
            "missing_field": self.missing_field,
            "folder": self.folder,
        }
        values.update(overrides)
        defaults: dict[str, object] = {
            "page": 1,
            "size": 100,
            "sort": SortKey.PATH.value,
            "dir": "asc",
        }
        out: dict[str, str] = {}
        for key, value in values.items():
            if value is None or value == "":
                continue
            if key in defaults and value == defaults[key]:
                continue
            out[key] = value if isinstance(value, str) else str(value)
        return out

    def url(self, **overrides: str | int) -> str:
        """``/files?...`` with the current filters plus ``overrides``."""
        query = urlencode(self.params(**overrides))
        return f"/files?{query}" if query else "/files"

    def pager_params(self) -> dict[str, str]:
        """Every filter except ``page`` (the pager buttons supply the page)."""
        return {k: v for k, v in self.params().items() if k != "page"}


def cached_count(conn: sqlite3.Connection, fq: FileQuery) -> int:
    """The number of rows matching ``fq``, cached in-process for 30 s.

    A hit inside the TTL window skips the ``COUNT(*)``; a miss (or an expired
    entry) computes it and stores it with a fresh deadline (PLAN §9.5). The
    cache is in-process: the server runs one worker (PLAN §9.1), so it is the
    global view. A scan can make it up to 30 s stale; that is the §9.5
    trade-off.
    """
    now = _clock()
    with _lock:
        hit = _cache.get(fq)
        if hit is not None and hit[1] > now:
            return hit[0]
    value = files_query.count(conn, fq)
    with _lock:
        if len(_cache) >= _MAX_CACHE_ENTRIES:
            _prune_locked(now)
        _cache[fq] = (value, now + COUNT_CACHE_TTL)
    return value


def _prune_locked(now: float) -> None:
    """Drop expired entries; clear everything if the cache is still full."""
    for key in [k for k, (_, deadline) in _cache.items() if deadline <= now]:
        del _cache[key]
    if len(_cache) >= _MAX_CACHE_ENTRIES:
        _cache.clear()


def clear_count_cache() -> None:
    """Drop every cached count (test helper; the TTL is the real expiry)."""
    with _lock:
        _cache.clear()
