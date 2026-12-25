"""Audio-payload hashing: compute the byte range of a file's audio (plan C3).

Pure range logic lives here (no file I/O); the hasher that consumes these
ranges arrives in P3-3.  For mp3, :func:`payload_range` skips the ID3v2
header and footer, a trailing ID3v1 ``TAG`` block and an APEv2 tag.  For m4a,
:func:`mdat_ranges` returns the data range of each top-level ``mdat`` atom.
"""

from organize_music.audiohash.mp3_range import HashRangeError, payload_range
from organize_music.audiohash.mp4_ranges import mdat_ranges

__all__ = [
    "HashRangeError",
    "mdat_ranges",
    "payload_range",
]
