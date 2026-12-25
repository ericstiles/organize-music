"""Audio-payload hashing: the byte range of a file's audio, and the song hash.

Pure range logic lives here (no file I/O): for mp3, :func:`payload_range`
skips the ID3v2 header and footer, a trailing ID3v1 ``TAG`` block and an
APEv2 tag.  For m4a, :func:`mdat_ranges` returns the data range of each
top-level ``mdat`` atom.  :func:`audio_hash` (P3-3) consumes those ranges to
produce the song hash, hashing only the audio payload.
"""

from organize_music.audiohash.hasher import AUDIO_KINDS, audio_hash
from organize_music.audiohash.mp3_range import HashRangeError, payload_range
from organize_music.audiohash.mp4_ranges import mdat_ranges

__all__ = [
    "AUDIO_KINDS",
    "HashRangeError",
    "audio_hash",
    "mdat_ranges",
    "payload_range",
]
