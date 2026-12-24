"""SQLite connections, the writer lock, migrations and backups.

    with db.write() as connection:      # one transaction; at most one writer in the process
        connection.execute("UPDATE ...")
    with db.read() as connection:       # one consistent, read-only view; one connection per thread
        rows = connection.execute("SELECT ...").fetchall()

Rows are sqlite3.Row. An exception in write() rolls everything back. Do not nest write().
Do not read files, hash or run ffmpeg inside write(). Write at most BATCH rows in one
transaction, except the identity changes of a scan and the removal of a source folder.
After a change that a page can show, call db.content_changed() inside write(). Open pages then refresh.
Times in the database are text from utc_now(), except items.taken_at, which is local time.

Run as a program, this module only updates the database: python -m lazy_gallery.db <home>
"""

import datetime
import logging
import os
import secrets
import sqlite3
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .config import claim_folder

log = logging.getLogger(__name__)

BATCH = 500
BACKUPS_KEPT = 7
SCHEMA = Path(__file__).parent / "schema"
# Older versions have a corruption bug in write-ahead-log mode.
OLDEST_SQLITE = (3, 51, 3)


def utc_now() -> str:
    """For example 2026-05-01T12:00:00Z."""
    return datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Connection:
    """Closes its connection when the last reference goes, for example when a thread ends."""

    def __init__(self, uri: str):
        # isolation_level=None: only this module starts and ends transactions.
        self.sql = sqlite3.connect(uri, uri=True, timeout=5, isolation_level=None, check_same_thread=False)
        self.sql.row_factory = sqlite3.Row
        self.sql.execute("PRAGMA foreign_keys = ON")
        self.sql.execute("PRAGMA synchronous = FULL")

    def __del__(self):
        if hasattr(self, "sql"):
            self.sql.close()


class Database:
    def __init__(self, path: Path):
        """Opens or creates the database and applies the migrations that it does not have yet."""
        if sqlite3.sqlite_version_info < OLDEST_SQLITE:
            raise RuntimeError(f"SQLite {sqlite3.sqlite_version} is too old. 3.51.3 or later is required.")
        self.path = path
        self._writer = _Connection(path.absolute().as_uri())
        self._writer.sql.execute("PRAGMA journal_mode = WAL")
        self._lock = threading.RLock()
        self._after_commit: list[Callable[[], None]] = []
        # Rises when a page can show something new. It starts at the clock, so it also rises over a restart.
        self.change = time.time_ns() // 1_000_000
        self.saved_change: int | None = None  # the value of `change` in the last backup
        self._readers_lock = threading.Lock()  # not _lock, so that a read never waits for a writer
        self._readers: weakref.WeakSet[_Connection] = weakref.WeakSet()
        self._local = threading.local()
        self._migrate()
        # A random number names this library, so that a new one does not replace the backup of an old one.
        if not self._writer.sql.execute("PRAGMA application_id").fetchone()[0]:
            self._writer.sql.execute(f"PRAGMA application_id = {secrets.randbelow(2**31 - 1) + 1}")

    def close(self) -> None:
        with self._lock, self._readers_lock:
            for reader in list(self._readers):
                reader.sql.close()
            self._writer.sql.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        connection = self._writer.sql
        with self._lock:
            # A nested call fails here, because the lock lets the same thread in again.
            connection.execute("BEGIN IMMEDIATE")
            self._after_commit = []
            try:
                yield connection
                connection.execute("COMMIT")
            except BaseException:
                if connection.in_transaction:
                    connection.execute("ROLLBACK")
                raise
            callbacks = self._after_commit
        for callback in callbacks:
            callback()

    def after_commit(self, callback: Callable[[], None]) -> None:
        """Inside write(): calls the function after the commit. A rollback drops it."""
        self._after_commit.append(callback)

    def content_changed(self) -> None:
        """Inside write(): raises `change` after the commit."""

        def raise_change() -> None:
            with self._lock:
                self.change = max(self.change + 1, time.time_ns() // 1_000_000)

        self.after_commit(raise_change)

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        if not hasattr(self._local, "reader"):
            reader = _Connection(self.path.absolute().as_uri() + "?mode=ro")
            with self._readers_lock:
                self._readers.add(reader)
            self._local.reader = reader
        connection = self._local.reader.sql
        if connection.in_transaction:  # a nested read uses the view of the outer one
            yield connection
            return
        connection.execute("BEGIN")
        try:
            yield connection
        finally:
            connection.execute("ROLLBACK")

    def _migrate(self) -> None:
        connection = self._writer.sql
        files = {int(file.name.split("_")[0]): file for file in SCHEMA.glob("*.sql")}
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > max(files):
            raise RuntimeError(f"{self.path} was made by a newer version of Lazy Gallery.")
        for number in sorted(files):
            if number > version:
                script = files[number].read_text(encoding="utf-8")
                try:
                    connection.executescript(
                        f"BEGIN IMMEDIATE;\n{script}\n;PRAGMA user_version = {number};\nCOMMIT;"
                    )
                except sqlite3.Error:
                    if connection.in_transaction:
                        connection.execute("ROLLBACK")
                    raise


def backup_path(folder: Path, day: datetime.date) -> Path:
    return folder / f"gallery-{day.isoformat()}.db"


def _library_number(path: Path) -> bytes:
    """The application_id of a database, which is at this place in every SQLite file."""
    with path.open("rb") as file:
        file.seek(68)
        return file.read(4)


def needs_backup(db: Database, folder: Path, day: datetime.date) -> bool:
    """False if the copy of this day is up to date, or if there is nothing to save.

    A new, empty library makes no copies, so it does not push out the copies of the library before it.
    """
    if db.saved_change == db.change and backup_path(folder, day).exists():
        return False
    with db.read() as connection:
        return any(
            connection.execute(f"SELECT 1 FROM {rows} LIMIT 1").fetchone()
            for rows in ("tags", "albums", "folders WHERE active = 1")
        )


def make_backup(db: Database, folder: Path, day: datetime.date) -> None:
    """Copies the database while it is in use, and keeps the newest copies.

    There is one copy for each day. A later one of the same library replaces it.
    """
    claim_folder(folder)
    change = db.change  # before the copy, so that a change during the copy is saved later
    partial = folder / "backup.partial"
    partial.unlink(missing_ok=True)
    copy = sqlite3.connect(partial, isolation_level=None)
    try:
        with db.read() as connection:
            connection.backup(copy)
        # A restore starts with an empty cache folder, because the old ids can get new contents.
        copy.execute("DELETE FROM cache_entries")
    finally:
        copy.close()
    target = backup_path(folder, day)
    # A copy with the number 0 was made before libraries had numbers.
    if target.exists() and _library_number(target) not in (bytes(4), _library_number(partial)):
        log.warning("%s is from another library, so it was kept. The next backup is tomorrow.", target)
        partial.unlink()
    else:
        os.replace(partial, target)
        for old in sorted(folder.glob("gallery-*.db"))[:-BACKUPS_KEPT]:
            old.unlink()
    db.saved_change = change


if __name__ == "__main__":
    home = Path(sys.argv[1])
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    Database(home / "gallery.db").close()
    print(f"The database in {home} is up to date.")
