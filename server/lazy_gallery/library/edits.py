"""What the writes for tags and albums share. Call these functions inside db.write()."""

import sqlite3
import unicodedata
from collections.abc import Collection
from typing import Annotated

from pydantic import Field

from ..db import BATCH
from ..errors import ApiError
from ..jobs import URGENT, Jobs, stopped_the_server
from .item_files import current_item

MAX_NAME = 100
# A change of at most this many items hashes them next, so that a move is soon recognized.
SMALL_CHANGE = 50
AFTER_LARGE_CHANGE = 25  # still before the hashes that nobody waits for

type Id = Annotated[int, Field(ge=1, lt=2**63, strict=True)]


def clean_name(text: str) -> str:
    name = text.strip()
    if not name:
        raise ApiError(400, "invalid_name", "The name is empty.")
    if len(name) > MAX_NAME:
        raise ApiError(400, "invalid_name", f"The name is longer than {MAX_NAME} characters.")
    if any(unicodedata.category(character) in ("Cc", "Cs", "Zl", "Zp") for character in name):
        raise ApiError(400, "invalid_name", "The name contains a character that cannot be shown.")
    return name


def current_items(connection: sqlite3.Connection, item_ids: Collection[int]) -> dict[int, int]:
    """The current id of each id. An unknown id is an error, so that the whole request fails."""
    if len(item_ids) > BATCH:
        raise ApiError(400, "too_many_items", f"One request can change at most {BATCH} items.")
    found = {item_id: current_item(connection, item_id) for item_id in item_ids}
    if None in found.values():
        raise ApiError(404, "not_found", "At least one of these items does not exist.")
    return found


def hash_soon(connection: sqlite3.Connection, jobs: Jobs, item_ids: Collection[int]) -> None:
    """Without a hash, an item that is moved outside the app would lose the new tags and albums."""
    priority = URGENT if len(item_ids) <= SMALL_CHANGE else AFTER_LARGE_CHANGE
    for item_id in item_ids:
        item = connection.execute(
            "SELECT revision FROM items WHERE id = ? AND content_hash IS NULL AND missing_since IS NULL",
            (item_id,),
        ).fetchone()
        key = item and f"hash:{item_id}:{item['revision']}"
        if key and not stopped_the_server(connection, key):
            payload = {"item_id": item_id, "revision": item["revision"]}
            jobs.enqueue(connection, "hash", key, payload, priority)
