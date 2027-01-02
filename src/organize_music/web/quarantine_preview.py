"""The quarantine preview flow from /dupes (QUARANTINE_PLAN C4, cpc.7).

Slice 2 of 3 of the duplicates quarantine flow (organize_music-cpc.3): the
owner posts a duplicate group and its chosen keeper to
``POST /dupes/quarantine`` (the keeper radios on ``GET /dupes`` are slice 1,
cpc.6). The route validates the keeper (a non-member, or a group that is not
a duplicate, is a 422 naming the group; no draft written), plans the group
with the pure planner (cpc.2) and saves the units as a draft in the scratch
``drafts`` table (kind ``'quarantine'``, never ``library.db``, PLAN §6.4),
then redirects (303) to the preview page, which lists each move, the kept
file, the reclaimable space and a confirm form (slice 3, cpc.8, implements
it; here it only renders).
"""

from __future__ import annotations

import json
import logging
import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from organize_music.db import drafts_db
from organize_music.db.connection import open_reader
from organize_music.jobs import utcnow
from organize_music.ops.plan_quarantine import plan_quarantine, quarantine_description
from organize_music.web import jobs_page, quarantine_draft, routes_dupes

router = APIRouter()

_LOG = logging.getLogger(__name__)

# The guard code for a keeper or group the draft cannot be built for (PLAN §8).
_INVALID = "INVALID_INPUT"


def _open(request: Request) -> sqlite3.Connection | None:
    """A read-only connection to library.db for one request (None if unusable).

    Unusable is logged (plan §8): corrupt or unreadable at warning, a missing
    file — the expected fresh state — at info. The handler owns the connection
    (a sqlite connection may only be used from the thread that opened it).
    """
    db_path = request.app.state.db_path
    conn: sqlite3.Connection | None = None
    try:
        conn = open_reader(db_path)
        conn.execute("SELECT 1 FROM files LIMIT 1").fetchone()
    except sqlite3.Error as exc:
        if conn is not None:
            conn.close()
        if db_path.is_file():
            _LOG.warning("could not open %s: %s", db_path, exc)
        else:
            _LOG.info("library database not present: %s", db_path)
        conn = None
    return conn


def _not_initialised(request: Request) -> HTMLResponse:
    template = request.app.state.templates
    return template.TemplateResponse(request, "not_initialised.html", status_code=503)


@router.post("/dupes/quarantine")
async def quarantine_post(request: Request) -> Response:
    """``POST /dupes/quarantine``: validate, plan, save and redirect (303).

    The CSRF check runs in the middleware (P2-10); a missing or schema-less
    database is the 503 "run the scan first" page, never a 500. The form is
    validated by :class:`QuarantineForm` (a structural failure is a 422, no
    draft written); the keeper is checked against the group (a non-member,
    or a group that is not a duplicate, is a 422 naming the group, no draft
    written). Otherwise the group is planned with the cpc.2 planner
    (bitrates as the /dupes page fetches them; ``taken_keys`` the live
    collision keys of the planned destinations) and saved as one ``drafts``
    row (kind ``'quarantine'``; ``library.db`` is never written), with a
    303 redirect to the preview page.
    """
    conn = _open(request)
    if conn is None:
        return _not_initialised(request)
    try:
        form = await request.form()
        req = quarantine_draft.QuarantineForm.model_validate(quarantine_draft.form_fields(form))
        conn.execute("BEGIN")
        try:
            group = quarantine_draft.load_group(conn, req.hash_kind, req.audio_hash)
            if group is None:
                conn.rollback()
                return jobs_page.guard(
                    request,
                    422,
                    _INVALID,
                    f"group ({req.hash_kind}, {req.audio_hash}) is not a duplicate group",
                )
            if req.keeper not in {m.file_id for m in group.members}:
                conn.rollback()
                return jobs_page.guard(
                    request,
                    422,
                    _INVALID,
                    f"keeper {req.keeper} is not a member of ({req.hash_kind}, {req.audio_hash})",
                )
            bitrates = routes_dupes._member_bitrates(conn, [group])
            taken = quarantine_draft.taken_keys(conn, group, req.keeper)
        except sqlite3.OperationalError:
            # The file exists but the schema is not applied yet (a 0-byte
            # file or a partially migrated database): not initialised.
            conn.rollback()
            return _not_initialised(request)
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
        units = plan_quarantine(
            [group],
            {(req.hash_kind, req.audio_hash): req.keeper},
            bitrates,
            taken_keys=taken,
        )
        preconds = {m.file_id: m for m in group.members}
        keeper_path = next((m.path for m in group.members if m.file_id == req.keeper), None)
        request_payload = {
            **req.model_dump(),
            "keeper_path": keeper_path,
            "reclaimable": group.reclaimable,
        }
        dconn = drafts_db.open_drafts(request.app.state.state_dir / drafts_db.NAME)
        try:
            draft_id = quarantine_draft.save_draft(
                dconn,
                description=quarantine_description(units, [group]),
                request=request_payload,
                units=units,
                preconds=preconds,
                now=utcnow(),
            )
        finally:
            dconn.close()
        return RedirectResponse(f"/dupes/quarantine/{draft_id}", status_code=303)
    finally:
        conn.close()


def _request_of(draft: sqlite3.Row) -> dict[str, object]:
    """The draft's ``request_json`` decoded (the validated request plus the
    preview-time plan values and description); ``{}`` when unreadable."""
    try:
        request = json.loads(draft["request_json"] or "{}")
    except json.JSONDecodeError:
        return {}
    return request if isinstance(request, dict) else {}


@router.get("/dupes/quarantine/{draft_id}")
def quarantine_preview_page(request: Request, draft_id: str) -> Response:
    """``GET /dupes/quarantine/{draft_id}``: the preview page for a draft.

    A missing or schema-less database is the 503 "run the scan first" page,
    never a 500, and never creates the file; a draft the scratch database
    does not hold is a 404. The page lists each stored unit (source ->
    ``quarantine/<path>``, the status, the message), the kept file and the
    reclaimable space (captured with the draft at preview time), names the
    quarantine folder and renders the confirm form (slice 3 implements it;
    here it only renders).
    """
    state = request.app.state
    conn = _open(request)
    if conn is None:
        return _not_initialised(request)
    conn.close()
    dconn = drafts_db.open_drafts(state.state_dir / drafts_db.NAME)
    draft = dconn.execute(
        "SELECT draft_id, kind, request_json, units_json, created_at "
        "FROM drafts WHERE draft_id = ?",
        (draft_id,),
    ).fetchone()
    dconn.close()
    if draft is None:
        return jobs_page.guard(request, 404, jobs_page.NOT_FOUND, f"no draft {draft_id}")
    units: list[dict[str, object]] = []
    try:
        raw = json.loads(draft["units_json"] or "[]")
        if isinstance(raw, list):
            units = [unit for unit in raw if isinstance(unit, dict)]
    except json.JSONDecodeError:
        units = []
    request_json = _request_of(draft)
    context = {
        "draft_id": draft_id,
        "description": str(request_json.get("description") or ""),
        "units": units,
        "keeper": {"file_id": request_json.get("keeper"), "path": request_json.get("keeper_path")},
        "reclaimable": int(request_json.get("reclaimable") or 0),
        "quarantine_dir": str(state.quarantine_dir),
    }
    return state.templates.TemplateResponse(request, "quarantine_preview.html", context)
