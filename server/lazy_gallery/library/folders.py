"""Adds, renames, moves and removes source folders. Each change takes effect at once.

The functions raise ApiError for a change that is refused. They change only the database, never a
source file. Every change except a new name cancels the running scan and queues a new one.
"""

import os
import sqlite3
from pathlib import Path

from ..config import ConfigError, own_folders
from ..db import Database, utc_now
from ..errors import ApiError
from ..jobs import Jobs
from ..query import name_key, rename_folder
from .scan import LOOKS_EMPTY, forget_failures, refresh_items, restart_scan
from .source import BadFolder, overlaps, resolve_folder

COLUMNS = """
    SELECT d.id, d.name, d.path, d.state, d.state_detail, d.last_scan_at,
           d.state = 'unavailable' AND d.state_detail IS :looks_empty AS looks_empty,
           (SELECT count(DISTINCT item_id) FROM files WHERE folder_id = d.id AND present = 1) AS count
    FROM folders d WHERE d.active = 1"""


def list_folders(connection: sqlite3.Connection) -> list[dict]:
    rows = connection.execute(COLUMNS + " ORDER BY d.name_key", {"looks_empty": LOOKS_EMPTY})
    return [_as_dict(row) for row in rows]


def get_folder(connection: sqlite3.Connection, folder_id: int) -> dict:
    parameters = {"looks_empty": LOOKS_EMPTY, "id": folder_id}
    row = connection.execute(COLUMNS + " AND d.id = :id", parameters).fetchone()
    if row is None:
        raise ApiError(404, "not_found", "This source folder does not exist.")
    return _as_dict(row)


def _as_dict(row: sqlite3.Row) -> dict:
    return {**dict(row), "looks_empty": bool(row["looks_empty"])}


def list_subfolders(connection: sqlite3.Connection, folder: str) -> list[dict]:
    """The direct subfolders that hold an indexed file. folder is "<name>" or "<name>/<sub/path>"."""
    name, _, path = folder.strip("/").partition("/")
    row = connection.execute(
        "SELECT id, name FROM folders WHERE active = 1 AND name_key = ?", (name_key(name),)
    ).fetchone()
    if row is None:
        raise ApiError(404, "not_found", f"There is no source folder with the name {name}.")
    prefix = f"{path}/" if path else ""
    # "0" is the character after "/".
    within = "AND rel_path >= :prefix AND rel_path < :end" if path else ""
    names = connection.execute(
        f"""SELECT DISTINCT substr(rest, 1, instr(rest, '/') - 1) AS name FROM (
              SELECT substr(rel_path, length(:prefix) + 1) AS rest FROM files
              WHERE present = 1 AND folder_id = :id {within})
            WHERE instr(rest, '/') > 0""",
        {"prefix": prefix, "end": f"{path}0", "id": row["id"]},
    )
    ordered = sorted((entry["name"] for entry in names), key=lambda name: (name.casefold(), name))
    return [{"name": name, "path": f"{row['name']}/{prefix}{name}"} for name in ordered]


def add_folder(db: Database, jobs: Jobs, home: Path, path: str, name: str | None) -> int:
    resolved = _resolve(path, home)
    name = _valid_name(Path(resolved).name if name is None else name)
    with db.write() as connection:
        _check_free(connection, resolved, name)
        folder_id = connection.execute(
            "INSERT INTO folders(name, name_key, path, state) VALUES (?, ?, ?, 'ok') RETURNING id",
            (name, name_key(name), resolved),
        ).fetchone()["id"]
        restart_scan(connection, jobs)
        db.content_changed()
    return folder_id


def edit_folder(
    db: Database, jobs: Jobs, home: Path, folder_id: int, name: str | None, path: str | None
) -> None:
    """Changes the name, the path or both. None keeps the present value."""
    resolved = None if path is None else _resolve(path, home)
    name = None if name is None else _valid_name(name)
    with db.write() as connection:
        folder = get_folder(connection, folder_id)
        _check_free(connection, resolved, name, folder_id)
        if name is not None and name != folder["name"]:
            connection.execute(
                "UPDATE folders SET name = ?, name_key = ? WHERE id = ?", (name, name_key(name), folder_id)
            )
            for album in connection.execute("SELECT id, query FROM albums WHERE kind = 'query'").fetchall():
                query = rename_folder(album["query"], folder["name"], name)
                connection.execute("UPDATE albums SET query = ? WHERE id = ?", (query, album["id"]))
        if resolved is not None and resolved != folder["path"]:
            connection.execute(
                """UPDATE folders SET previous_path = coalesce(previous_path, path), path = ?,
                          state = 'ok', state_detail = NULL WHERE id = ?""",
                (resolved, folder_id),
            )
            forget_failures(connection, folder_id)
            restart_scan(connection, jobs)
        db.content_changed()


def count_hidden(connection: sqlite3.Connection, folder_id: int) -> int:
    """The number of items that become missing when the folder is removed."""
    get_folder(connection, folder_id)
    return connection.execute(
        """SELECT count(DISTINCT item_id) FROM files f WHERE folder_id = ? AND present = 1 AND NOT EXISTS (
             SELECT 1 FROM files other
             WHERE other.item_id = f.item_id AND other.present = 1 AND other.folder_id <> f.folder_id)""",
        (folder_id,),
    ).fetchone()[0]


def remove_folder(db: Database, jobs: Jobs, folder_id: int) -> int:
    """Hides the folder. Its items keep their tags and albums. Returns the number of hidden items."""
    with db.write() as connection:
        hidden = count_hidden(connection, folder_id)
        connection.execute("UPDATE folders SET active = 0 WHERE id = ?", (folder_id,))
        connection.execute("DELETE FROM scan_issues WHERE folder_id = ?", (folder_id,))
        items = "SELECT item_id FROM files WHERE folder_id = :id AND present = 1"
        has_copy = """EXISTS (SELECT 1 FROM files c
                      WHERE c.item_id = items.id AND c.present = 1 AND c.folder_id <> :id)"""
        with_copy = connection.execute(
            f"SELECT id FROM items WHERE id IN ({items}) AND {has_copy}", {"id": folder_id}
        ).fetchall()
        connection.execute(
            f"UPDATE items SET missing_since = :now WHERE id IN ({items}) AND NOT {has_copy}",
            {"id": folder_id, "now": utc_now()},
        )
        connection.execute("UPDATE files SET present = 0 WHERE folder_id = ? AND present = 1", (folder_id,))
        connection.executemany(
            "DELETE FROM files WHERE item_id = ? AND present = 0", [(row["id"],) for row in with_copy]
        )
        refresh_items(connection, [row["id"] for row in with_copy], utc_now())
        restart_scan(connection, jobs)
        db.content_changed()
    return hidden


def confirm_empty(db: Database, jobs: Jobs, folder_id: int) -> int:
    """The next scan treats the files of an empty folder as deleted. Returns the job id."""
    with db.write() as connection:
        get_folder(connection, folder_id)
        return restart_scan(connection, jobs, [folder_id])


def check_own_folders(db: Database, home: Path) -> None:
    """Run at the start: a folder of the app can be a new link into a source folder."""
    with db.read() as connection:
        sources = [row["path"] for row in connection.execute("SELECT path FROM folders WHERE active = 1")]
    for own in own_folders(home):
        for source in sources:
            if overlaps(os.path.realpath(own), source):
                raise ConfigError(
                    f"The folder {own} contains, or is inside, the source folder {source}. "
                    "Link to another folder."
                )


def _resolve(path: str, home: Path) -> str:
    try:
        return resolve_folder(path, home)
    except BadFolder as error:
        raise ApiError(400, "invalid_folder", str(error)) from None


def _valid_name(name: str) -> str:
    name = name.strip()
    if not name or "/" in name or not name.isprintable():
        raise ApiError(400, "invalid_name", "The name must not be empty and must not contain a slash.")
    return name


def _check_free(
    connection: sqlite3.Connection, path: str | None, name: str | None, own_id: int | None = None
) -> None:
    """Runs in the transaction of the change, so that two requests at once cannot both pass."""
    for other in connection.execute("SELECT id, name, name_key, path FROM folders WHERE active = 1"):
        if other["id"] == own_id:
            continue
        if path is not None and overlaps(path, other["path"]):
            message = f"This folder is, contains, or is inside, the source folder {other['name']}."
            raise ApiError(409, "folder_overlaps", message, folder=other["name"])
        if name is not None and name_key(name) == other["name_key"]:
            message = f"There is already a source folder with the name {other['name']}."
            raise ApiError(409, "name_taken", message, folder=other["name"])
