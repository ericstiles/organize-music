"""Chromaprint acoustic fingerprinting via the ``fpcalc`` binary (hpg).

:func:`fingerprint` is the single entry point: it runs fpcalc as a
subprocess to compute the encoding-robust fingerprint of one audio
file, returning ``(fingerprint, duration)`` or ``(None, None)`` when
the tool is absent or fails (the caller skips, it never errors).
"""

from organize_music.fingerprint.fingerprinter import fingerprint

__all__ = ["fingerprint"]
