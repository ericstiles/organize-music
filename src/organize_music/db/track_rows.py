"""A ``files`` row plus its track metadata: the planners' input row (P4-2).

:func:`plan_pattern <organize_music.ops.plan_pattern.plan_pattern>` (and
the later art planner, P4-2b) take selections of :class:`TrackRow`. The
route (P4-3) builds one per selected file from its ``files`` row and its
metadata. :class:`TrackRow` carries every :class:`FileRow` field plus the
interpreted :class:`TrackMetadata` and the row's bitrate — the value the
C5 collision policy (:mod:`~organize_music.ops.copy_suffix`) ranks claims
by.
"""

from __future__ import annotations

from dataclasses import dataclass

from organize_music.db.files_repo import FileRow
from organize_music.models import TrackMetadata


@dataclass(frozen=True)
class TrackRow:
    """One selected file: the ``files`` row's fields plus metadata, bitrate.

    The ``FileRow`` fields are flattened (not embedded) so a row can be
    compared and rebuilt cheaply; ``track`` is the interpreted metadata
    (see :mod:`organize_music.models`), and ``bitrate_kbps`` is the source
    quality in kbps (``None`` when unknown).
    """

    file_id: int
    path: str | None
    path_key: str | None
    last_path: str
    status: str
    kind: str
    size: int
    mtime_ns: int
    ext: str
    row_version: int
    artist: str | int | None
    album: str | int | None
    title: str | int | None
    track_number: str | int | None
    audio_hash: str | None
    updated_at: str | None
    track: TrackMetadata
    bitrate_kbps: int | None

    @classmethod
    def from_file(
        cls,
        file: FileRow,
        track: TrackMetadata,
        bitrate_kbps: int | None = None,
    ) -> TrackRow:
        """Build a row from a ``files`` row and metadata.

        ``bitrate_kbps`` defaults to the metadata's value when not given
        explicitly (e.g. the caller read it from the ``files`` table).
        """
        return cls(
            file_id=file.file_id,
            path=file.path,
            path_key=file.path_key,
            last_path=file.last_path,
            status=file.status,
            kind=file.kind,
            size=file.size,
            mtime_ns=file.mtime_ns,
            ext=file.ext,
            row_version=file.row_version,
            artist=file.artist,
            album=file.album,
            title=file.title,
            track_number=file.track_number,
            audio_hash=file.audio_hash,
            updated_at=file.updated_at,
            track=track,
            bitrate_kbps=track.bitrate_kbps if bitrate_kbps is None else bitrate_kbps,
        )
