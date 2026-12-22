"""Safe FTS5 MATCH expressions from user text (PLAN §9.5, issue 6tj.11).

The library's full-text search indexes ``path``, ``artist``, ``album`` and
``title`` in ``files_fts`` (FTS5, ``unicode61 remove_diacritics 2``, kept in
sync with ``files`` by the 0001 triggers). User text must never reach MATCH
as raw syntax, so :func:`match_expr` turns it into a sequence of quoted
literal phrases: each whitespace-separated token is wrapped in double quotes
with internal quotes doubled, at most 10 tokens, joined with spaces
(implicit AND). Quoting makes FTS5 operators (``OR``, ``NEAR(``, ``*``,
``-``, quotes) inert words, and the tokenizer folds diacritics, so
``beyonce`` matches ``Beyoncé``.
"""

from __future__ import annotations

# Keep the MATCH query small: at most this many tokens are searched.
_MAX_TOKENS = 10

# str.translate instead of .replace: the no-unsafe-fs-calls guard (PLAN §6.1)
# cannot tell str.replace from Path.replace and bans both outside fsops/
# (same workaround as the LIKE escapes in files_query.py).
_QUOTE_ESCAPES = str.maketrans({'"': '""'})


def match_expr(user_text: str) -> str | None:
    """``user_text`` as a safe FTS5 MATCH expression, or None for empty input.

    Splits on runs of whitespace (dropping empty tokens), keeps at most
    ``_MAX_TOKENS`` of them, wraps each in double quotes (internal quotes
    doubled) and joins with spaces (implicit AND). Returns None when no
    token survives, so the caller applies no filter.
    """
    tokens = user_text.split()
    if not tokens:
        return None
    return " ".join(_phrase(t) for t in tokens[:_MAX_TOKENS])


def _phrase(token: str) -> str:
    """One token as a literal FTS5 phrase: quoted, internal quotes doubled."""
    return '"' + token.translate(_QUOTE_ESCAPES) + '"'
