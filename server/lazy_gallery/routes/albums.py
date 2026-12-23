"""Albums: manual ones with a list of items, and saved queries. A saved query cannot be edited.

A saved query can use another album in its filter. When that album is deleted, the saved query matches
nothing, and its view shows the notice "unknown_album". Ids of deleted albums are never used again.
"""

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, Path, Request
from pydantic import BaseModel

from .. import query
from ..db import BATCH, utc_now
from ..errors import ApiError
from ..jobs import Jobs
from ..library.edits import Id, clean_name, current_items, hash_soon

router = APIRouter(prefix="/api/albums")

type AlbumId = Annotated[int, Path(ge=1, lt=2**63)]


class NewAlbum(BaseModel):
    name: str
    kind: Literal["manual", "query"]
    query: str | None = None
    item_ids: list[Id] = []


class NewName(BaseModel):
    name: str


class ItemChange(BaseModel):
    add: list[Id] = []
    remove: list[Id] = []


@router.get("")
def list_albums(request: Request) -> dict:
    with request.app.state.db.read() as connection:
        albums = _describe(connection)
    return {"albums": sorted(albums, key=lambda album: (album["name"].casefold(), album["id"]))}


@router.post("", status_code=201)
def create(request: Request, new: NewAlbum) -> dict:
    state = request.app.state
    name = clean_name(new.name)
    if new.kind == "query" and (new.query is None or new.item_ids):
        raise ApiError(400, "invalid_album", "A saved query needs a filter, and has no list of items.")
    if new.kind == "manual" and new.query is not None:
        raise ApiError(400, "invalid_album", "An album with a list of items has no filter.")
    try:
        (new.query or "").encode()
    except UnicodeEncodeError:
        raise ApiError(400, "invalid_album", "The filter contains a character that is not valid.") from None
    parsed = query.parse(new.query or "")
    stored = None if new.query is None else query.canonical(parsed.filter)
    with state.db.write() as connection:
        album_id = connection.execute(
            "INSERT INTO albums(name, kind, query, created_at) VALUES (?, ?, ?, ?)",
            (name, new.kind, stored, utc_now()),
        ).lastrowid
        # This also stops a filter with the id of a future album, which could make a cycle.
        view = query.compile_filter(query.Filter(album=album_id), connection)
        if view.unknown_album is not None:
            raise ApiError(
                400,
                "invalid_album",
                "The filter uses an unknown album, or too many saved queries in each other.",
            )
        if query.has_too_many_tags(parsed, view):
            raise ApiError(
                400,
                "invalid_album",
                f"A saved query can use at most {query.MAX_TAGS} tags, together with the saved queries in it.",
            )
        _change(connection, state.jobs, album_id, new.item_ids, [])
        state.db.content_changed()
        return _describe(connection, album_id)[0]


@router.patch("/{album_id}")
def rename(request: Request, album_id: AlbumId, new: NewName) -> dict:
    db = request.app.state.db
    name = clean_name(new.name)
    with db.write() as connection:
        connection.execute("UPDATE albums SET name = ? WHERE id = ?", (name, album_id))
        db.content_changed()
        found = _describe(connection, album_id)
        if not found:
            raise _not_found()
        return found[0]


@router.delete("/{album_id}", status_code=204)
def delete(request: Request, album_id: AlbumId) -> None:
    db = request.app.state.db
    with db.write() as connection:
        if not connection.execute("DELETE FROM albums WHERE id = ?", (album_id,)).rowcount:
            raise _not_found()
        db.content_changed()


@router.post("/{album_id}/items")
def change_items(request: Request, album_id: AlbumId, change: ItemChange) -> dict:
    state = request.app.state
    with state.db.write() as connection:
        album = connection.execute("SELECT kind FROM albums WHERE id = ?", (album_id,)).fetchone()
        if album is None:
            raise _not_found()
        if album["kind"] == "query":
            raise ApiError(409, "saved_query", "The items of a saved query cannot be changed.")
        _change(connection, state.jobs, album_id, change.add, change.remove)
        state.db.content_changed()
        return {"count": _describe(connection, album_id)[0]["count"]}


def _not_found() -> ApiError:
    return ApiError(404, "not_found", "This album does not exist.")


def _change(
    connection: sqlite3.Connection, jobs: Jobs, album_id: int, add: list[int], remove: list[int]
) -> None:
    if len(add) + len(remove) > BATCH:
        raise ApiError(400, "too_many_items", f"One request can change at most {BATCH} items.")
    added = set(current_items(connection, add).values())
    removed = set(current_items(connection, remove).values())
    if added & removed:
        raise ApiError(400, "invalid_items", "The same item cannot be added and removed.")
    now = utc_now()
    connection.executemany(
        "INSERT OR IGNORE INTO album_items(album_id, item_id, added_at) VALUES (?, ?, ?)",
        [(album_id, item, now) for item in sorted(added)],
    )
    connection.executemany(
        "DELETE FROM album_items WHERE album_id = ? AND item_id = ?", [(album_id, item) for item in removed]
    )
    hash_soon(connection, jobs, added | removed)


def _describe(connection: sqlite3.Connection, album_id: int | None = None) -> list[dict]:
    """All albums or one, with the number of items that are not missing, and the newest one as cover."""
    one, params = ("", ()) if album_id is None else (" AND a.id = ?", (album_id,))
    # CROSS JOIN keeps the order of the tables, so SQLite does not start with all items.
    # With max(), SQLite takes the other columns from the row with the highest value.
    manual = {
        row["album_id"]: row
        for row in connection.execute(
            f"""SELECT a.id AS album_id, count(*) AS count, i.id, i.revision,
                       max(i.taken_at || printf('%020d', i.id))
                FROM albums a CROSS JOIN album_items ai ON ai.album_id = a.id
                     CROSS JOIN items i ON i.id = ai.item_id
                WHERE i.missing_since IS NULL{one} GROUP BY a.id""",
            params,
        )
    }
    albums = []
    rows = connection.execute(
        f"SELECT id, name, kind, query, created_at FROM albums a WHERE 1{one}", params
    ).fetchall()
    for album in rows:
        if album["kind"] == "manual":
            found = manual.get(album["id"])
            count = found["count"] if found else 0
        else:
            view = query.compile_filter(query.Filter(album=album["id"]), connection)
            count = query.count(connection, view)
            first = query.page(connection, view, 1).ids
            found = connection.execute(
                "SELECT id, revision FROM items WHERE id IN (?)", first or (0,)
            ).fetchone()
        cover = {"id": found["id"], "revision": found["revision"]} if found else None
        albums.append({**album, "count": count, "cover": cover})
    return albums
