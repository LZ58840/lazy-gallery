"""The limit for converted videos and display copies, and the sessions that keep them.

Every row of cache_entries owns the folder cache/entry-<id>/. A display copy starts as
cache/display-<item id>-<revision>.partial. The app deletes nothing else in cache/.

"In use" means the bytes on the disk plus
the part of each reservation that is not written yet, so for one entry the larger of the two numbers.

    session = cache.open(item_id, revision, "hls", profile, size, prepare=False)    # reserves the size
    cache.grow(session.entry_id, added)      # after each new file. It reserves more if that is necessary.
    cache.complete(session.entry_id)
    cache.close(session.token)

open(), grow(), make_room() and check_disk() raise ApiError if there is no room. A refusal that is clear
from the numbers removes nothing. An entry with a session is never removed. A reservation belongs to the
entry and ends with the last session, or when the entry is complete. Do not call this inside db.write().

Sizes are bytes. Tests replace the clock and the free space.
"""

import contextlib
import datetime
import logging
import re
import secrets
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..config import Config, claim_folder
from ..db import Database
from ..errors import ApiError

log = logging.getLogger(__name__)

MIN_FREE = 2 * 10**9
SESSION_SECONDS = 5 * 60  # after the last sign of life. Browsers slow the timers of background tabs.


@dataclass(eq=False, slots=True)
class Session:
    token: str
    entry_id: int
    prepared: bool  # for the next slide: it cannot use the grace until activate()
    seen: float


def entry_folder(config: Config, entry_id: int) -> Path:
    return config.cache / f"entry-{entry_id}"


class Cache:
    def __init__(
        self,
        db: Database,
        config: Config,
        clock: Callable[[], float] = time.time,
        free_space: Callable[[], int] | None = None,
    ):
        self.clock = clock
        self._db = db
        self._config = config
        self._limit = int(config.cache_limit_gb * 10**9)
        self._grace = int(config.cache_grace_gb * 10**9)
        self._free_space = free_space or (lambda: shutil.disk_usage(config.cache).free)
        self._sessions: dict[str, Session] = {}
        self._lock = threading.RLock()  # always taken before the writer lock of the database
        claim_folder(config.cache)

    def clean(self) -> None:
        """Repairs the cache after a stop or a crash. Call it before the first session."""
        with self._lock:
            entries = {f"entry-{entry['id']}": entry for entry in self._entries()}
            for folder in self._config.cache.iterdir():
                if re.fullmatch("entry-[0-9]+", folder.name) and folder.name not in entries:
                    shutil.rmtree(folder, ignore_errors=True)
                elif re.fullmatch(r"display-[0-9]+-[0-9]+\.partial", folder.name):
                    with contextlib.suppress(OSError):
                        folder.unlink()
            for entry in entries.values():
                folder = entry_folder(self._config, entry["id"])
                if (
                    entry["state"] == "deleting"
                    or not folder.is_dir()
                    or (entry["state"] == "partial" and entry["kind"] != "hls")
                ):
                    self._remove(entry)
                    continue
                for run in folder.glob("run-*"):
                    shutil.rmtree(run, ignore_errors=True)
                if entry["state"] == "partial":
                    size = sum(file.stat().st_size for file in folder.iterdir() if file.is_file())
                    with self._db.write() as connection:
                        connection.execute(
                            "UPDATE cache_entries SET bytes = ?, reserved_bytes = 0 WHERE id = ?",
                            (size, entry["id"]),
                        )
            self._trim()

    # Sessions

    def find(self, item_id: int, revision: int, kind: str, profile: str) -> int | None:
        """The id of the entry that open() would use."""
        with self._db.read() as connection:
            row = connection.execute(
                """SELECT id FROM cache_entries WHERE item_id = ? AND revision = ? AND kind = ?
                   AND profile = ? AND state <> 'deleting'""",
                (item_id, revision, kind, profile),
            ).fetchone()
        return row["id"] if row else None

    def open(
        self, item_id: int, revision: int, kind: str, profile: str, size: int, *, prepare: bool = False
    ) -> Session:
        """Starts a session, and reserves the largest possible size unless the entry is complete."""
        with self._lock:
            entry = self._entry(self.find(item_id, revision, kind, profile))
            if entry and not entry_folder(self._config, entry["id"]).is_dir():
                self._remove(entry)  # somebody has deleted the folder
                entry = None
            if entry and entry["state"] == "complete":
                size = 0
            self._make_room(entry, size, grace=not prepare)
            with self._db.write() as connection:
                # A scan can have edited or merged the item since the caller read it.
                row = connection.execute(
                    """INSERT INTO cache_entries(
                         item_id, revision, kind, profile, state, bytes, reserved_bytes, last_watched_at)
                       SELECT id, revision, ?, ?, 'partial', 0, ?, ? FROM items WHERE id = ? AND revision = ?
                       ON CONFLICT(item_id, revision, kind, profile) WHERE state <> 'deleting'
                       DO UPDATE SET reserved_bytes = max(reserved_bytes, excluded.reserved_bytes),
                         last_watched_at = excluded.last_watched_at
                       RETURNING id""",
                    (kind, profile, size, self._time(self.clock()), item_id, revision),
                ).fetchone()
            if row is None:
                raise ApiError(503, "not_ready", "This item has just changed. Try again.")
            claim_folder(self._config.cache)
            entry_folder(self._config, row["id"]).mkdir(exist_ok=True)
            session = Session(secrets.token_hex(16), row["id"], prepare, self.clock())
            self._sessions[session.token] = session
            return session

    def touch(self, token: str) -> Session:
        """Records a sign of life."""
        with self._lock:
            session = self._sessions.get(token)
            if session is None or self._is_expired(session):
                raise ApiError(404, "not_found", "This playback has ended.")
            session.seen = self.clock()
            return session

    def activate(self, token: str) -> None:
        with self._lock:
            self.touch(token).prepared = False

    def expired(self) -> list[str]:
        """The tokens of sessions without a sign of life. The caller closes them."""
        with self._lock:
            return [session.token for session in self._sessions.values() if self._is_expired(session)]

    def close(self, token: str) -> None:
        with self._lock:
            session = self._sessions.pop(token, None)
            if session is None or session.entry_id in self._live():
                return
            try:
                with self._db.write() as connection:
                    # A part of a repackaged file has no use. The parts of a transcode are segments.
                    connection.execute(
                        """UPDATE cache_entries SET reserved_bytes = 0, last_watched_at = ?, state =
                             CASE WHEN state = 'partial' AND kind = 'remux' THEN 'deleting' ELSE state END
                           WHERE id = ?""",
                        (self._time(session.seen), session.entry_id),
                    )
            except Exception:
                self._sessions[token] = session  # so that it can be closed again
                raise
            self._trim()

    # Space

    def grow(self, entry_id: int, added: int) -> None:
        """Counts new bytes of an entry with a session."""
        with self._lock:
            entry = self._entry(entry_id)
            size = entry["bytes"] + added
            sessions = [session for session in self._sessions.values() if session.entry_id == entry_id]
            self._make_room(entry, size, grace=any(not session.prepared for session in sessions))
            with self._db.write() as connection:
                connection.execute("UPDATE cache_entries SET bytes = ? WHERE id = ?", (size, entry_id))

    def complete(self, entry_id: int) -> None:
        """Ends the reservation. The entry stays "deleting" if its item has other content now."""
        with self._lock:
            with self._db.write() as connection:
                connection.execute(
                    """UPDATE cache_entries SET reserved_bytes = 0,
                         state = CASE state WHEN 'partial' THEN 'complete' ELSE state END WHERE id = ?""",
                    (entry_id,),
                )
            self._trim()

    def make_room(self, size: int) -> None:
        """For a file that is ready to be saved at once, without a session."""
        with self._lock:
            self._make_room(None, size, grace=False)

    def check_disk(self) -> None:
        """A running conversion calls this every few seconds."""
        with self._lock:
            free = self._free_space()
            for entry in self._removable() if free < MIN_FREE else ():
                if free >= MIN_FREE:
                    break
                if self._remove(entry):
                    free += entry["bytes"]
            if free < MIN_FREE:
                raise _disk_full()

    def check_size(self, size: int, *, grace: bool) -> None:
        """Refuses what can never fit."""
        if size > self._ceiling(grace):
            raise ApiError(
                507,
                "video_too_large",
                "This video is too large for the cache. To play it, raise cache_limit_gb or cache_grace_gb "
                "in config.toml and restart the server.",
            )

    def _ceiling(self, grace: bool) -> int:
        return self._limit + (self._grace if grace else 0)

    def _make_room(self, entry: sqlite3.Row | None, size: int, *, grace: bool) -> None:
        """Removes other entries until this one, or a new one, can grow to the size."""
        self._remove_deleting()
        own = _in_use(entry) if entry else 0
        more = size - own
        if more <= 0:
            return
        entries = self._entries()
        removable = [other for other in self._removable() if entry is None or other["id"] != entry["id"]]
        ceiling = self._ceiling(grace)
        used = sum(map(_in_use, entries)) + more
        # The rest of the reservations will still be written, and this one too.
        free = self._free_space() - sum(_in_use(other) - other["bytes"] for other in entries) - more
        self.check_size(size, grace=grace)
        if used - sum(map(_in_use, removable)) > ceiling:
            raise _cache_full()
        if free + sum(other["bytes"] for other in removable) < MIN_FREE:
            raise _disk_full()
        for other in removable:
            if used <= self._limit and free >= MIN_FREE:
                break
            if self._remove(other):
                used -= _in_use(other)
                free += other["bytes"]
        # Only if a file could not be deleted.
        if used > ceiling:
            raise _cache_full()
        if free < MIN_FREE:
            raise _disk_full()

    def _trim(self) -> None:
        """Gets back under the limit, after the grace was used."""
        self._remove_deleting()
        used = sum(map(_in_use, self._entries()))
        for entry in self._removable():
            if used <= self._limit:
                break
            if self._remove(entry):
                used -= _in_use(entry)

    def _remove_deleting(self) -> None:
        for entry in self._removable():
            if entry["state"] == "deleting":
                self._remove(entry)

    def _remove(self, entry: sqlite3.Row) -> bool:
        """Deletes an entry. If a file cannot be deleted, the entry still counts and is tried again later."""
        claim_folder(self._config.cache)
        with self._db.write() as connection:
            connection.execute("UPDATE cache_entries SET state = 'deleting' WHERE id = ?", (entry["id"],))
        try:
            shutil.rmtree(entry_folder(self._config, entry["id"]))
        except FileNotFoundError:
            pass
        except OSError as error:
            log.warning("The cache entry %d cannot be deleted yet: %s", entry["id"], error)
            return False
        with self._db.write() as connection:
            connection.execute("DELETE FROM cache_entries WHERE id = ?", (entry["id"],))
        return True

    # Rows

    def _entry(self, entry_id: int | None) -> sqlite3.Row | None:
        with self._db.read() as connection:
            return connection.execute("SELECT * FROM cache_entries WHERE id = ?", (entry_id,)).fetchone()

    def _entries(self) -> list[sqlite3.Row]:
        with self._db.read() as connection:
            return connection.execute("SELECT * FROM cache_entries ORDER BY last_watched_at, id").fetchall()

    def _removable(self) -> list[sqlite3.Row]:
        """The entries without a session, the least recently watched first."""
        live = self._live()
        return [entry for entry in self._entries() if entry["id"] not in live]

    def _live(self) -> set[int]:
        return {session.entry_id for session in self._sessions.values()}

    def _is_expired(self, session: Session) -> bool:
        return self.clock() - session.seen > SESSION_SECONDS

    def _time(self, seconds: float) -> str:
        """Like utc_now() in db.py."""
        return datetime.datetime.fromtimestamp(seconds, datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _in_use(entry: sqlite3.Row) -> int:
    return max(entry["bytes"], entry["reserved_bytes"])


def _cache_full() -> ApiError:
    return ApiError(
        507,
        "cache_full",
        "The cache is full of videos that are playing. Close one of them, or raise cache_limit_gb or "
        "cache_grace_gb in config.toml and restart the server.",
    )


def _disk_full() -> ApiError:
    return ApiError(507, "disk_full", "The disk is full. At least 2 GB must stay free.")
