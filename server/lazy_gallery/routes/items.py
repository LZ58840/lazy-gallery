"""Pages, details, neighbors and media bytes of items. The writes for tags are in tags.py.

Every route first looks up the item id in item_redirects, so an old link gives the item that now
holds the content, with its current id in the answer.
"""

import datetime
import json
import sqlite3
from pathlib import Path

from fastapi import APIRouter, Request
from starlette.responses import FileResponse, Response

from .. import query
from ..db import utc_now
from ..errors import ApiError
from ..jobs import URGENT
from ..library.item_files import current_item, open_first, present_files
from ..library.metadata import main_streams, original_type, remux_type, served_type
from ..media.ranges import file_response
from ..media.thumbs import display_copy, needs_display_copy, thumb_path

router = APIRouter(prefix="/api/items")

PAGE = 200
MAX_PAGE = 500
LASTING = "private, max-age=31536000, immutable"
# After a job has failed, a request can start it again only after this time.
FAILED_JOB_PAUSE = datetime.timedelta(hours=1)
WATCHED_AGAIN = datetime.timedelta(hours=1)

CARD = """SELECT i.id, i.revision, i.media_type, i.name, i.taken_at, i.width, i.height, i.duration_ms,
                 i.error,
                 i.missing_since IS NOT NULL AS missing,
                 (SELECT count(*) FROM files f WHERE f.item_id = i.id AND f.present = 1) AS copies
          FROM items i"""


def _card(row: sqlite3.Row) -> dict:
    return {**row, "missing": bool(row["missing"])}


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "This item does not exist.")


def _current(connection: sqlite3.Connection, item_id: int) -> int:
    found = current_item(connection, item_id)
    if found is None:
        raise _not_found()
    return found


def _view(request: Request, connection: sqlite3.Connection) -> tuple[query.Parsed, query.View]:
    parsed = query.parse(request.url.query)
    return parsed, query.compile_filter(parsed.filter, connection)


def _cursor(text: str | None) -> query.Cursor | None:
    return query.Cursor.decode(text) if text else None


NOTICES = {
    "folder": "There is no folder “{}”.",
    "tag": "There is no tag “{}”.",
    "any": "There is no tag “{}”.",
    "album": "There is no album with the number {}.",
}


@router.get("")
def page(request: Request, cursor: str | None = None, limit: str = "", around: str | None = None) -> dict:
    # A wrong limit is ignored, like every wrong value of the querystring.
    size = min(max(int(limit), 1), MAX_PAGE) if limit.isascii() and limit.isdigit() else PAGE
    with request.app.state.db.read() as connection:
        parsed, view = _view(request, connection)
        extra = {}
        try:
            if around is None:
                found = query.page(connection, view, size, _cursor(cursor))
            else:
                item_id = _current(connection, _item_id(around))
                found, before = query.page_around(connection, view, item_id, size)
                extra = {
                    "position": before if item_id in found.ids else None,
                    # The page starts at most half a page before the item.
                    "first_position": max(0, before - size // 2),
                    "id": item_id,
                }
        except query.InvalidCursor:
            raise ApiError(400, "invalid_cursor", "This link to a page is not valid.") from None
        marks = ", ".join("?" * len(found.ids))
        cards = {
            row["id"]: _card(row) for row in connection.execute(f"{CARD} WHERE i.id IN ({marks})", found.ids)
        }
        notices = query.notices(connection, view)
    return {
        "items": [cards[item_id] for item_id in found.ids],
        "prev_cursor": found.previous.encode() if found.previous else None,
        "next_cursor": found.next.encode() if found.next else None,
        "ignored": [{"key": key, "value": value} for key, value in parsed.ignored],
        "notices": [
            {"code": f"unknown_{'tag' if key == 'any' else key}", "message": NOTICES[key].format(value)}
            for key, value in notices
        ],
        "sort": view.sort,
        "order": "desc" if view.descending else "asc",
        **extra,
    }


def _item_id(text: str) -> int:
    if not (text.isascii() and text.isdigit() and len(text) <= 18):
        raise _not_found()
    return int(text)


@router.get("/count")
def count(request: Request) -> dict:
    with request.app.state.db.read() as connection:
        _, view = _view(request, connection)
        return {"count": query.count(connection, view)}


@router.get("/{item}")
def details(request: Request, item: str) -> dict:
    state = request.app.state
    with state.db.read() as connection:
        item_id = _current(connection, _item_id(item))
        card = _card(connection.execute(f"{CARD} WHERE i.id = ?", (item_id,)).fetchone())
        more = connection.execute(
            "SELECT taken_from, content_hash, probe_json FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        tags = connection.execute(
            """SELECT t.name FROM item_tags it JOIN tags t ON t.id = it.tag_id
               WHERE it.item_id = ? ORDER BY t.name_key""",
            (item_id,),
        ).fetchall()
        albums = connection.execute(
            """SELECT a.id, a.name FROM album_items ai JOIN albums a ON a.id = ai.album_id
               WHERE ai.item_id = ? ORDER BY a.name, a.id""",
            (item_id,),
        ).fetchall()
        files = connection.execute(
            """SELECT f.id, d.name AS folder, f.rel_path, f.present, f.size, f.mtime_ns
               FROM files f JOIN folders d ON d.id = f.folder_id
               WHERE f.item_id = ? ORDER BY f.present DESC, f.id""",
            (item_id,),
        ).fetchall()
    probe = json.loads(more["probe_json"]) if more["probe_json"] else None
    if probe is None and card["error"] is None and not card["missing"]:
        _enqueue(request, "probe", item_id, card["revision"], URGENT)
    name = files[0]["rel_path"]
    is_probed_video = probe is not None and card["media_type"] == "video"
    return {
        **card,
        "taken_from": more["taken_from"],
        "content_hash": more["content_hash"].hex() if more["content_hash"] else None,
        "tags": [row["name"] for row in tags],
        "albums": [dict(row) for row in albums],
        "files": [
            {
                "id": row["id"],
                "folder": row["folder"],
                "rel_path": row["rel_path"],
                "present": bool(row["present"]),
                "size": row["size"],
                "mtime": _utc(row["mtime_ns"]),
            }
            for row in files
        ],
        "display_url": f"/api/items/{item_id}/display?r={card['revision']}"
        if needs_display_copy(name)
        else f"/api/items/{item_id}/original",
        "playback": {
            "original_type": original_type(name, probe),
            "remux_type": remux_type(probe),
            "duration_ms": card["duration_ms"],
        }
        if is_probed_video
        else None,
        "has_audio": is_probed_video and main_streams(probe)[1] is not None,
    }


def _utc(mtime_ns: int) -> str:
    return datetime.datetime.fromtimestamp(mtime_ns // 10**9, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@router.get("/{item}/neighbors")
def neighbors(request: Request, item: str, position: str | None = None) -> dict:
    with request.app.state.db.read() as connection:
        item_id = _current(connection, _item_id(item))
        _, view = _view(request, connection)
        value = connection.execute(
            f"SELECT {query.SORT_COLUMNS[view.sort]} FROM items WHERE id = ?", (item_id,)
        ).fetchone()[0]
        own = query.Cursor(view.sort, value, item_id)
        try:
            given = _cursor(position)
            found = query.neighbors(connection, view, item_id, given)
        except query.InvalidCursor:
            raise ApiError(400, "invalid_cursor", "This position is not valid.") from None
        in_view = connection.execute(
            f"SELECT 1 FROM items i WHERE {view.where} AND i.id = ?", (*view.params, item_id)
        ).fetchone()
        index = connection.execute(*view.count(before=own)).fetchone()[0] if in_view else None
        total = query.count(connection, view)

    def place(cursor: query.Cursor | None) -> dict | None:
        return {"id": cursor.id, "position": cursor.encode()} if cursor else None

    return {
        "id": item_id,
        "position": (given or own).encode(),
        "previous": place(found.previous),
        "next": place(found.next),
        "index": index,
        "count": total,
    }


@router.get("/{item}/thumb")
def thumb(request: Request, item: str, r: str = "") -> Response:
    state = request.app.state
    with state.db.read() as connection:
        item_id, revision, error = _media_item(connection, item)
    path = thumb_path(state.config, item_id, revision)
    if path.is_file():
        return _stored_file(path, "image/webp", r, revision)
    raise _not_ready(request, "thumb", item_id, revision, error, URGENT)


@router.get("/{item}/display")
def display(request: Request, item: str, r: str = "") -> Response:
    state = request.app.state
    with state.db.read() as connection:
        item_id, revision, error = _media_item(connection, item)
        copy = display_copy(connection, state.config, item_id)
        files = present_files(connection, item_id)
    if copy and copy[1].is_file():
        entry_id, path = copy
        _record_watched(request, entry_id)
        return _stored_file(path, "image/jpeg", r, revision)
    if files and not needs_display_copy(files[0].rel_path):
        raise ApiError(404, "not_found", "This item has no display copy. Its original can be shown.")
    raise _not_ready(request, "display", item_id, revision, error)


@router.api_route("/{item}/original", methods=["GET", "HEAD"])
def original(request: Request, item: str, file: str | None = None) -> Response:
    with request.app.state.db.read() as connection:
        files = present_files(connection, _current(connection, _item_id(item)))
    if file is not None:
        files = [found for found in files if str(found.id) == file]
    try:
        found, handle = open_first(files)
    except OSError:
        raise _unreadable() from None
    return file_response(handle, served_type(found.rel_path), request.headers, head=request.method == "HEAD")


def _unreadable() -> ApiError:
    return ApiError(404, "file_not_found", "The file of this item cannot be read.")


def _media_item(connection: sqlite3.Connection, item: str) -> tuple[int, int, str | None]:
    """The current id, the revision and the error. 404 if all its files are in removed source folders."""
    item_id = _current(connection, _item_id(item))
    row = connection.execute(
        """SELECT i.revision, i.error FROM items i WHERE i.id = ? AND EXISTS (
             SELECT 1 FROM files f JOIN folders d ON d.id = f.folder_id
             WHERE f.item_id = i.id AND d.active = 1)""",
        (item_id,),
    ).fetchone()
    if row is None:
        raise _unreadable()
    return item_id, row["revision"], row["error"]


def _stored_file(path: Path, media_type: str, r: str, revision: int) -> Response:
    lasting = r == str(revision)
    return FileResponse(
        path, media_type=media_type, headers={"Cache-Control": LASTING if lasting else "private, no-cache"}
    )


def _not_ready(
    request: Request, kind: str, item_id: int, revision: int, error: str | None, priority: int | None = None
) -> ApiError:
    """Queues the job and returns 503, or 404 if the picture cannot be made."""
    if error:
        return ApiError(404, "cannot_be_made", error)
    since = datetime.datetime.now(datetime.UTC) - FAILED_JOB_PAUSE
    with request.app.state.db.read() as connection:
        if not present_files(connection, item_id):
            return _unreadable()
        failed = connection.execute(
            "SELECT error, finished_at FROM jobs WHERE state = 'failed' AND dedupe_key = ?",
            (f"{kind}:{item_id}:{revision}",),
        ).fetchone()
    if failed and datetime.datetime.fromisoformat(failed["finished_at"]) > since:
        return ApiError(404, "cannot_be_made", failed["error"])
    _enqueue(request, kind, item_id, revision, priority)
    return ApiError(503, "not_ready", "The picture is not ready yet.", headers={"Retry-After": "2"})


def _enqueue(request: Request, kind: str, item_id: int, revision: int, priority: int | None) -> None:
    state = request.app.state
    key = f"{kind}:{item_id}:{revision}"
    with state.db.write() as connection:
        state.jobs.enqueue(connection, kind, key, {"item_id": item_id, "revision": revision}, priority)


def _record_watched(request: Request, entry_id: int) -> None:
    """Keeps the least recently watched order of the cache, without a write for each request."""
    now = datetime.datetime.now(datetime.UTC)
    with request.app.state.db.read() as connection:
        row = connection.execute(
            "SELECT last_watched_at FROM cache_entries WHERE id = ?", (entry_id,)
        ).fetchone()
    if row and now - datetime.datetime.fromisoformat(row["last_watched_at"]) > WATCHED_AGAIN:
        with request.app.state.db.write() as connection:
            connection.execute(
                "UPDATE cache_entries SET last_watched_at = ? WHERE id = ?",
                (utc_now(), entry_id),
            )
