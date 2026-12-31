"""Tag writing: the single module allowed to write tag fields (P5-1)."""

from organize_music.tags.writer import (
    FIELD_MAP,
    SUPPORTED_EXTS,
    UnsupportedFormat,
    read_fields,
    write_fields,
)

__all__ = [
    "FIELD_MAP",
    "SUPPORTED_EXTS",
    "UnsupportedFormat",
    "read_fields",
    "write_fields",
]
