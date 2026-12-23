"""Tags. A tag exists while an item has it. Its first spelling is kept."""

import sqlite3

from fastapi import APIRouter, Request
from pydantic import BaseModel

from ..db import utc_now
from ..errors import ApiError
from ..library.edits import Id, clean_name, current_items, hash_soon
from ..query import name_key

router = APIRouter()

MAX_TAGS = 50


class TagChange(BaseModel):
    item_ids: list[Id]
    add: list[str] = []
    remove: list[str] = []


@router.get("/api/tags")
def list_tags(request: Request) -> dict:
    with request.app.state.db.read() as connection:
        # Two counts, because a look at every item of every tag would take much longer. CROSS JOIN keeps
        # the order of the tables, so SQLite starts with the few missing items.
        rows = connection.execute(
            """WITH assigned AS (SELECT tag_id, count(*) AS items FROM item_tags GROUP BY tag_id),
                    missing AS (SELECT it.tag_id, count(*) AS items
                                FROM items i CROSS JOIN item_tags it ON it.item_id = i.id
                                WHERE i.missing_since IS NOT NULL GROUP BY it.tag_id)
               SELECT t.name, a.items - coalesce(m.items, 0) AS count
               FROM assigned a JOIN tags t ON t.id = a.tag_id LEFT JOIN missing m ON m.tag_id = a.tag_id
               ORDER BY t.name_key"""
        )
        return {"tags": [dict(row) for row in rows]}


@router.post("/api/items/tags")
def change_tags(request: Request, change: TagChange) -> dict:
    state = request.app.state
    add, remove = _by_key(change.add), _by_key(change.remove)
    if add.keys() & remove.keys():
        raise ApiError(400, "invalid_tags", "The same tag cannot be added and removed.")
    if len(add) + len(remove) > MAX_TAGS:
        raise ApiError(400, "invalid_tags", f"One request can change at most {MAX_TAGS} tags.")
    with state.db.write() as connection:
        current = current_items(connection, change.item_ids)
        items = sorted(set(current.values()))
        if items:
            _add(connection, items, add)
            _remove(connection, items, remove)
            hash_soon(connection, state.jobs, items)
            state.db.content_changed()
    return {"updated": len(items), "ids": {old: new for old, new in current.items() if old != new}}


def _by_key(names: list[str]) -> dict[str, str]:
    cleaned = [clean_name(name) for name in names]
    return {name_key(name): name for name in reversed(cleaned)}


def _add(connection: sqlite3.Connection, items: list[int], names: dict[str, str]) -> None:
    now = utc_now()
    for key, name in names.items():
        connection.execute("INSERT OR IGNORE INTO tags(name, name_key) VALUES (?, ?)", (name, key))
        connection.executemany(
            """INSERT OR IGNORE INTO item_tags(item_id, tag_id, created_at)
               SELECT ?, id, ? FROM tags WHERE name_key = ?""",
            [(item, now, key) for item in items],
        )


def _remove(connection: sqlite3.Connection, items: list[int], names: dict[str, str]) -> None:
    for key in names:
        connection.executemany(
            "DELETE FROM item_tags WHERE item_id = ? AND tag_id = (SELECT id FROM tags WHERE name_key = ?)",
            [(item, key) for item in items],
        )
        # So a tag with a spelling mistake can be added again in another spelling.
        connection.execute(
            """DELETE FROM tags WHERE name_key = ?
               AND NOT EXISTS (SELECT 1 FROM item_tags WHERE tag_id = tags.id)""",
            (key,),
        )
