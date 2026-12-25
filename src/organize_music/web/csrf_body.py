"""Body drain and replay for the per-session CSRF token (organize_music-ex1).

The CSRF middleware (``organize_music.web.csrf``) reads a non-GET/HEAD
request's body to check the ``csrf_token`` form field whenever the
``X-CSRF-Token`` header is missing or wrong. These helpers drain the body
capped at :data:`MAX_BODY` (so a single forged oversized request cannot
exhaust server memory before the 403 refusal), extract the form field, and
replay the captured messages for the inner app.
"""

from __future__ import annotations

import urllib.parse

from starlette.types import Message, Receive

__all__ = [
    "MAX_BODY",
    "drain_body",
    "form_token",
    "replay_body",
]

# Cap on the body bytes the middleware buffers while checking the form-field
# token: legitimate plain-form posts are small (PLAN §9.4), so a forged body
# over it is refused without buffering it all (organize_music-ex1).
MAX_BODY = 1024 * 1024


async def drain_body(receive: Receive, max_bytes: int = MAX_BODY) -> tuple[list[Message], bool]:
    """Read the request body, capped at ``max_bytes``: return the raw messages
    and ``True`` when the cumulative body exceeded the cap (the message that
    crossed it is kept — cap plus one message — and the drain stops)."""
    messages: list[Message] = []
    total = 0
    overflowed = False
    while True:
        message = await receive()
        messages.append(message)
        if message.get("type") == "http.disconnect":
            break
        total += len(message.get("body", b""))
        if total > max_bytes:
            overflowed = True
            break
        if not message.get("more_body", False):
            break
    return messages, overflowed


def replay_body(messages: list[Message]) -> Receive:
    """A ``receive`` re-sending the captured messages, so the inner app reads
    them again; when exhausted, a disconnect (the ASGI end-of-stream signal)."""
    queue = list(messages)

    async def receive() -> Message:
        if queue:
            return queue.pop(0)
        return {"type": "http.disconnect"}

    return receive


def form_token(body: bytes, content_type: str | None, field: str) -> str | None:
    """The value of ``field`` in a urlencoded body, or ``None``: only
    ``application/x-www-form-urlencoded`` bodies are parsed (the forms
    ``base.html`` enhances submit that way), so any other content type fails
    closed (the token must come in the header); a missing header is treated
    as urlencoded (a form without one)."""
    if content_type is not None and not content_type.lower().startswith(
        "application/x-www-form-urlencoded"
    ):
        return None
    params = urllib.parse.parse_qsl(body.decode("utf-8", errors="replace"))
    values = [value for key, value in params if key == field]
    return values[0] if values else None
