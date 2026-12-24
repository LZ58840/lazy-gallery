"""The files of an item, and the rule that a result must belong to the content that the item has now.

A job of an item reads a file outside any transaction. The file or the item can change meanwhile:

    def make(file: ItemFile, handle: BinaryIO) -> Result: ...       # reads and computes
    def save(connection, file: ItemFile, result: Result): ...       # inside a write transaction

    run_item_job(db, job, make, save)

job.payload must have "item_id" and "revision". If size, time or revision differ before or after make(),
the result is thrown away without an error: the next scan sees the change and queues new jobs.
A MediaError is also saved in items.error, so the page can show it. A ProgramStopped is not, because it is
not a fault of the file.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import BinaryIO

from ..db import Database
from ..jobs import Job
from ..media.ffmpeg import MediaError, ProgramStopped
from .source import file_state, open_source


@dataclass(frozen=True, slots=True)
class ItemFile:
    id: int
    item_id: int
    revision: int
    media_type: str
    root: str
    rel_path: str
    size: int
    mtime_ns: int


def current_item(connection: sqlite3.Connection, item_id: int) -> int | None:
    """The id of an item now, also from the old id of a merged item. None if there is no such item.

    Use it for every id that comes from a request, inside the same transaction.
    """
    row = connection.execute(
        """SELECT id FROM items WHERE id = ?1
           UNION ALL SELECT item_id FROM item_redirects WHERE old_id = ?1""",
        (item_id,),
    ).fetchone()
    return row["id"] if row else None


def present_files(connection: sqlite3.Connection, item_id: int) -> list[ItemFile]:
    """The files that can be read, the primary file first."""
    rows = connection.execute(
        """SELECT f.id, f.item_id, i.revision, i.media_type, d.path AS root, f.rel_path, f.size, f.mtime_ns
           FROM files f JOIN items i ON i.id = f.item_id JOIN folders d ON d.id = f.folder_id
           WHERE f.item_id = ? AND f.present = 1 AND d.active = 1 ORDER BY f.id""",
        (item_id,),
    )
    return [ItemFile(**row) for row in rows]


def open_first(files: list[ItemFile]) -> tuple[ItemFile, BinaryIO]:
    """Opens the first file that can be opened. Raises the OSError of the last one if none can."""
    error: OSError = FileNotFoundError("The item has no file.")
    for file in files:
        try:
            return file, open_source(file.root, file.rel_path)
        except OSError as raised:
            error = raised
    raise error


def run_item_job[Result](
    db: Database,
    job: Job,
    make: Callable[[ItemFile, BinaryIO], Result],
    save: Callable[[sqlite3.Connection, ItemFile, Result], None],
) -> None:
    item_id, revision = job.payload["item_id"], job.payload["revision"]
    with db.read() as connection:
        files = [file for file in present_files(connection, item_id) if file.revision == revision]
    if not files:
        return  # merged, edited or missing since the job was added
    file, handle = open_first(files)
    with handle:
        if file_state(handle) != (file.size, file.mtime_ns):
            return
        try:
            result = make(file, handle)
        except ProgramStopped:
            raise
        except MediaError as error:
            message = str(error)
            _save(db, file, lambda connection: _save_error(db, connection, file, message))
            raise
    _save(db, file, lambda connection: save(connection, file, result))


def _save_error(db: Database, connection: sqlite3.Connection, file: ItemFile, message: str) -> None:
    connection.execute("UPDATE items SET error = ? WHERE id = ?", (message, file.item_id))
    db.content_changed()


def _save(db: Database, file: ItemFile, save: Callable[[sqlite3.Connection], None]) -> None:
    # Open the path again: another file can have taken its place while ffmpeg was reading.
    try:
        with open_source(file.root, file.rel_path) as handle:
            if file_state(handle) != (file.size, file.mtime_ns):
                return
    except OSError:
        return
    with db.write() as connection:
        if file in present_files(connection, file.item_id):
            save(connection)
