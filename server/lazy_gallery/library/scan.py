"""Scans the source folders and hashes files. library/identity.py decides, this module applies.

Scanner.scan and Scanner.hash are the handlers of the job kinds "scan" and "hash".

    restart_scan(connection, jobs)      replaces a scan that waits or runs, after a change of the folders
    queue_work(connection, jobs, id)    queues what an item still needs: hash, probe, thumb

A new or edited item has probe_json and error NULL and gets the jobs
"probe:<id>:<revision>" and "thumb:<id>:<revision>" with the payload {"item_id", "revision"}.
queue_work can add a thumb job for an item whose thumbnail exists already.
"""

import datetime
import hashlib
import json
import logging
import os
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from itertools import batched
from posixpath import basename

from ..config import Config
from ..db import BATCH, Database, utc_now
from ..jobs import INTERRUPTED, Job, Jobs, stopped_the_server
from ..media.thumbs import delete_thumbs
from .identity import (
    File,
    Folder,
    FoundFile,
    HashDecision,
    HashFailure,
    Issue,
    IssueKind,
    Item,
    Known,
    Merge,
    NewFile,
    NewItem,
    Place,
    Plan,
    Scan,
    WalkedFolder,
    compare,
    finish_hash_job,
    make_plan,
    primary_file,
)
from .metadata import local_time
from .source import BadFolder, changed_at, file_state, list_folder, open_source, overlaps, resolve_folder

log = logging.getLogger(__name__)

HASH_BLOCK = 1024 * 1024
MAX_PLANS = 3
RETRY_SECONDS = 24 * 3600  # for a job that failed, if nothing changed
ITEM_JOBS = ("hash", "probe", "thumb", "display")  # their keys are <kind>:<item id>:<revision>
LOOKS_EMPTY = "This folder is empty. Its disk is probably not connected."
BAD_NAME = "bad_name"

DETAILS = {
    BAD_NAME: "The name is not valid UTF-8, so this was skipped.",
    IssueKind.UNREADABLE: "This cannot be read. Nothing was changed for it.",
    IssueKind.EMPTY_FILE: "The file is empty.",
    IssueKind.AMBIGUOUS_MOVE: (
        "The file is gone, and it is not certain which new file it is. "
        "Item {item} is missing and keeps its tags and albums."
    ),
    IssueKind.OVERWRITTEN: (
        "This path now has the content of another item. Item {item}, which was here before, "
        "is missing and keeps its tags and albums."
    ),
    IssueKind.REPLACED: (
        "Item {item} moved to another path, and new content is at this path. "
        "The new content got a copy of the tags and albums."
    ),
}
# These disappear when a scan does not find them again. The others describe one event, and stay.
STATE_ISSUES = (BAD_NAME, IssueKind.UNREADABLE, IssueKind.EMPTY_FILE)

ITEM_COLUMNS = "id, media_type, content_hash, revision"
FILE_COLUMNS = "id, item_id, folder_id, rel_path, size, mtime_ns, present"


class _Outdated(Exception):
    """The database changed after the plan was made."""


@dataclass(slots=True)
class _Walk:
    folders: list[WalkedFolder] = field(default_factory=list)
    files: list[FoundFile] = field(default_factory=list)
    unreadable: list[Place] = field(default_factory=list)
    bad_names: list[Place] = field(default_factory=list)
    problems: dict[int, str] = field(default_factory=dict)  # the folders that are unavailable


# Items in the database


def queue_work(connection: sqlite3.Connection, jobs: Jobs, item_id: int) -> None:
    item = connection.execute(
        """SELECT revision, content_hash IS NULL AS hash, coalesce(probe_json, error) IS NULL AS probe,
                  error IS NULL AS thumb FROM items WHERE id = ?""",
        (item_id,),
    ).fetchone()
    for kind in ("probe", "thumb", "hash"):
        key = f"{kind}:{item_id}:{item['revision']}"
        if item[kind] and not stopped_the_server(connection, key):
            jobs.enqueue(connection, kind, key, {"item_id": item_id, "revision": item["revision"]})


def forget_failures(connection: sqlite3.Connection, folder_id: int) -> None:
    """After a folder came back or got another path, the next scan tries its files again."""
    connection.execute(
        """DELETE FROM jobs WHERE state = 'failed' AND kind IN ('hash', 'probe') AND error <> ?
           AND json_extract(payload, '$.item_id') IN (
             SELECT item_id FROM files WHERE folder_id = ? AND present = 1)""",
        (INTERRUPTED, folder_id),
    )


def refresh_items(connection: sqlite3.Connection, item_ids: Iterable[int], now: str) -> None:
    """Sets what follows from the files of an item: the name, the date and whether it is missing."""
    for item_id in item_ids:
        files = _files_of(connection, item_id)
        primary = primary_file(files)
        item = connection.execute(
            "SELECT name, taken_at, taken_from, missing_since FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        name = basename(primary.rel_path)
        taken_at = local_time(primary.mtime_ns) if item["taken_from"] == "mtime" else item["taken_at"]
        missing_since = None if primary.present else item["missing_since"] or now
        if (name, taken_at, missing_since) != (item["name"], item["taken_at"], item["missing_since"]):
            connection.execute(
                "UPDATE items SET name = ?, name_sort = ?, taken_at = ?, missing_since = ? WHERE id = ?",
                (name, name.casefold(), taken_at, missing_since, item_id),
            )


def _files_of(connection: sqlite3.Connection, item_id: int) -> list[File]:
    rows = connection.execute(f"SELECT {FILE_COLUMNS} FROM files WHERE item_id = ?", (item_id,))
    return [File(*row) for row in rows]


def _add_file(connection: sqlite3.Connection, item_id: int, file: NewFile) -> None:
    connection.execute(
        "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns) VALUES (?, ?, ?, ?, ?)",
        (item_id, file.folder_id, file.rel_path, file.size, file.mtime_ns),
    )


def _add_item(connection: sqlite3.Connection, jobs: Jobs, new: NewItem, now: str) -> None:
    first = new.files[0]
    name = basename(first.rel_path)
    item_id = connection.execute(
        """INSERT INTO items(content_hash, media_type, name, name_sort, taken_at, taken_from, created_at)
           VALUES (?, ?, ?, ?, ?, 'mtime', ?) RETURNING id""",
        (new.content_hash, new.media_type, name, name.casefold(), local_time(first.mtime_ns), now),
    ).fetchone()["id"]
    for file in new.files:
        _add_file(connection, item_id, file)
    if new.copy_from is not None:
        connection.execute(
            """INSERT INTO item_tags(item_id, tag_id, origin, created_at)
               SELECT ?, tag_id, origin, created_at FROM item_tags WHERE item_id = ?""",
            (item_id, new.copy_from),
        )
        connection.execute(
            """INSERT INTO album_items(album_id, item_id, added_at)
               SELECT album_id, ?, added_at FROM album_items WHERE item_id = ?""",
            (item_id, new.copy_from),
        )
    queue_work(connection, jobs, item_id)


def _edit_item(connection: sqlite3.Connection, jobs: Jobs, item_id: int, content_hash: bytes) -> None:
    """The item gets new content. Everything that was made from the old content is dropped."""
    _cancel_work(connection, jobs, item_id)
    connection.execute(
        """UPDATE items SET content_hash = ?, revision = revision + 1, taken_from = 'mtime', width = NULL,
                  height = NULL, duration_ms = NULL, probe_json = NULL, error = NULL WHERE id = ?""",
        (content_hash, item_id),
    )
    connection.execute("UPDATE cache_entries SET state = 'deleting' WHERE item_id = ?", (item_id,))


def _cancel_work(connection: sqlite3.Connection, jobs: Jobs, item_id: int) -> None:
    revision = connection.execute("SELECT revision FROM items WHERE id = ?", (item_id,)).fetchone()[0]
    for kind in ITEM_JOBS:
        key = f"{kind}:{item_id}:{revision}"
        jobs.cancel(connection, key)
        connection.execute("DELETE FROM jobs WHERE state = 'failed' AND dedupe_key = ?", (key,))


def merge_items(connection: sqlite3.Connection, jobs: Jobs, merge: Merge) -> None:
    """Applies the table "Details of a merge" of the plan. The caller calls refresh_items after it."""
    ids = {"survivor": merge.survivor_id, "merged": merge.merged_id}
    _cancel_work(connection, jobs, merge.merged_id)
    connection.execute("UPDATE files SET item_id = :survivor WHERE item_id = :merged", ids)
    for table, other, added in (
        ("item_tags", "tag_id", "created_at"),
        ("album_items", "album_id", "added_at"),
    ):
        columns = f"{other}, {added}" + (", origin" if table == "item_tags" else "")
        connection.execute(
            f"""INSERT INTO {table}(item_id, {columns})
                SELECT :survivor, {columns} FROM {table} WHERE item_id = :merged
                ON CONFLICT DO UPDATE SET {added} = min({added}, excluded.{added})""",
            ids,
        )
        connection.execute(f"DELETE FROM {table} WHERE item_id = :merged", ids)
    _merge_cache(connection, ids)

    shared = connection.execute(
        "SELECT content_hash, created_at FROM items WHERE id = :merged", ids
    ).fetchone()
    # A row holds only data of its current revision, because an edit clears it.
    connection.execute(
        """UPDATE items SET (taken_at, taken_from, width, height, duration_ms, probe_json, error) =
             (SELECT m.taken_at, m.taken_from, m.width, m.height, m.duration_ms, m.probe_json, m.error
              FROM items m WHERE m.id = :merged)
           WHERE id = :survivor AND probe_json IS NULL""",
        ids,
    )
    connection.execute("UPDATE item_redirects SET item_id = :survivor WHERE item_id = :merged", ids)
    connection.execute("DELETE FROM items WHERE id = :merged", ids)
    connection.execute("INSERT INTO item_redirects(old_id, item_id) VALUES (:merged, :survivor)", ids)
    connection.execute(
        """UPDATE items SET content_hash = coalesce(content_hash, ?), created_at = min(created_at, ?)
           WHERE id = ?""",
        (*shared, merge.survivor_id),
    )


def _merge_cache(connection: sqlite3.Connection, ids: Mapping[str, int]) -> None:
    """Keeps the best entry of the current content for each kind and profile."""
    entries = connection.execute(
        """SELECT c.id, c.kind, c.profile, c.state = 'complete' AS complete, c.item_id = :survivor AS own,
                  c.revision = i.revision AND c.state <> 'deleting' AS current
           FROM cache_entries c JOIN items i ON i.id = c.item_id WHERE c.item_id IN (:survivor, :merged)
           ORDER BY current DESC, complete DESC, own DESC""",
        ids,
    ).fetchall()
    kept = {}
    for entry in entries:
        if entry["current"]:
            kept.setdefault((entry["kind"], entry["profile"]), entry["id"])
    for entry in entries:
        if entry["id"] not in kept.values():
            connection.execute("UPDATE cache_entries SET state = 'deleting' WHERE id = ?", (entry["id"],))
    # An entry in the state deleting keeps its old revision.
    connection.execute(
        """UPDATE cache_entries SET item_id = :survivor, revision = CASE state WHEN 'deleting' THEN revision
             ELSE (SELECT revision FROM items WHERE id = :survivor) END
           WHERE item_id = :merged""",
        ids,
    )


# Scans


def restart_scan(connection: sqlite3.Connection, jobs: Jobs, confirm_empty: Iterable[int] = ()) -> int:
    """Cancels the scan that waits or runs, and adds a new one. Returns the job id.

    confirm_empty has the folders that the user called really empty. The new scan also takes over
    those of the old one.
    """
    confirmed = set(confirm_empty)
    old = connection.execute(
        "SELECT payload FROM jobs WHERE dedupe_key = 'scan' AND state IN ('queued', 'running')"
    ).fetchone()
    if old:
        confirmed.update(json.loads(old["payload"]).get("confirm_empty", ()))
    jobs.cancel(connection, "scan")
    return jobs.enqueue(connection, "scan", "scan", {"confirm_empty": sorted(confirmed)})


def read_hash(
    root: str, rel_path: str, size: int, mtime_ns: int, check: Callable[[], None]
) -> bytes | HashFailure:
    """Hashes a file that must still have this size and time before and after it is read."""
    try:
        with open_source(root, rel_path) as file:
            if file_state(file) != (size, mtime_ns):
                return HashFailure.UNSETTLED
            digest = hashlib.blake2b(digest_size=32)
            left = size
            while block := file.read(HASH_BLOCK):
                check()
                digest.update(block)
                left -= len(block)
                if left < 0:  # a file that keeps growing would never end
                    return HashFailure.UNSETTLED
            if file_state(file) != (size, mtime_ns):
                return HashFailure.UNSETTLED
            return digest.digest()
    except FileNotFoundError:
        return HashFailure.UNSETTLED
    except OSError:
        return HashFailure.UNREADABLE


class Scanner:
    def __init__(
        self, db: Database, jobs: Jobs, config: Config, scan_soon: Callable[[datetime.datetime], None]
    ):
        """scan_soon is called when files were still being written, to add one more scan."""
        self._db = db
        self._jobs = jobs
        self._config = config
        self._scan_soon = scan_soon

    def scan(self, job: Job) -> None:
        hashes: dict[tuple[str, str, int, int], bytes] = {}  # kept if the plan must be made again
        for _ in range(MAX_PLANS):
            try:
                self._scan_once(job, hashes)
                return
            except _Outdated:
                log.info("The library changed during the scan. Making a new plan.")
        raise RuntimeError("The library changed during each attempt to scan it. The next scan tries again.")

    def _scan_once(self, job: Job, hashes: dict[tuple[str, str, int, int], bytes]) -> None:
        with self._db.read() as connection:
            known = _read_known(connection)
        walk = self._walk(job, known)
        confirmed = set(job.payload.get("confirm_empty", ()))
        folders = [WalkedFolder(folder.id, folder.empty, folder.id in confirmed) for folder in walk.folders]
        comparison = compare(known, Scan(folders, walk.files, walk.unreadable))

        paths = {folder.id: folder.path for folder in known.folders}
        results: dict[Place, bytes | HashFailure] = {}
        for request in comparison.to_hash:
            job.check()
            file = (paths[request.place[0]], request.place[1], request.size, request.mtime_ns)
            result = hashes.get(file) or read_hash(*file, job.check)
            if isinstance(result, bytes):
                hashes[file] = result
            results[request.place] = result
            job.progress(len(results) / len(comparison.to_hash))
        plan = make_plan(comparison, results)
        # A new item with a hash is not in a batch, because an urgent hash job could take its hash before.
        now_items = [*plan.splits, *(new for new in plan.new_items if new.content_hash)]
        later_items = [new for new in plan.new_items if not new.content_hash]

        with self._db.write() as connection:
            self._check_still_valid(connection, job, known)
            _check_items(connection, known, plan)
            try:
                self._apply(connection, plan, now_items)
            except sqlite3.IntegrityError as error:  # for example, another item has a hash of the plan
                raise _Outdated from error
            problems = walk.problems | dict.fromkeys(plan.empty_folders, LOOKS_EMPTY)
            self._save_states(connection, known, problems)
            _save_issues(connection, plan.issues, walk.bad_names, known, problems)

        for number, batch in enumerate(batched(later_items, BATCH, strict=False)):
            job.check()
            job.progress(number * BATCH / len(later_items))
            self._jobs.run_urgent_hash()
            with self._db.write() as connection:
                self._check_still_valid(connection, job, known)
                now = utc_now()
                for new in batch:
                    _add_item(connection, self._jobs, new, now)
                self._db.content_changed()

        unreadable = {issue.place[0] for issue in plan.issues if issue.kind == IssueKind.UNREADABLE}
        with self._db.write() as connection:
            self._check_still_valid(connection, job, known)
            for folder in known.folders:
                if not folder.active or folder.id in problems:
                    continue
                connection.execute("UPDATE folders SET last_scan_at = ? WHERE id = ?", (utc_now(), folder.id))
                # Until every file was compared, a file with a known name can be a different photo.
                if not plan.follow_up and folder.id not in unreadable:
                    connection.execute("UPDATE folders SET previous_path = NULL WHERE id = ?", (folder.id,))
            unused = "SELECT id FROM folders WHERE active = 0 AND id NOT IN (SELECT folder_id FROM files)"
            connection.execute(f"DELETE FROM scan_issues WHERE folder_id IN ({unused})")
            connection.execute(f"DELETE FROM folders WHERE id IN ({unused})")
        self._queue_left_work(job)
        # Not before the end: a follow-up scan does nothing while this one still runs.
        if plan.follow_up:
            self._scan_soon(datetime.datetime.now())

    def _walk(self, job: Job, known: Known) -> _Walk:
        walk = _Walk()
        roots: dict[int, str] = {}
        for folder in known.folders:
            if not folder.active:
                continue
            job.check()
            try:
                resolved = resolve_folder(folder.path, self._config.home)
                if resolved != folder.path:
                    raise BadFolder("This folder was replaced by a link to another folder.")
                if any(overlaps(resolved, other) for other in roots.values()):
                    raise BadFolder("This folder contains, or is inside, another source folder.")
                self._walk_folder(job, folder, walk)
            except BadFolder as error:
                walk.problems[folder.id] = str(error)
            else:
                roots[folder.id] = resolved
        return walk

    def _walk_folder(self, job: Job, folder: Folder, walk: _Walk) -> None:
        found = _Walk()
        try:
            root = os.stat(folder.path)
            first = list_folder(folder.path)
            waiting = [("", first)]
            while waiting:
                path, listing = waiting.pop()
                if listing is None:
                    job.check()
                    try:
                        listing = list_folder(folder.path, path)
                    except FileNotFoundError:  # deleted since its parent was listed
                        continue
                    except OSError:
                        found.unreadable.append((folder.id, path))
                        continue
                found.files += [
                    FoundFile(
                        folder.id, file.rel_path, file.size, file.mtime_ns, file.media_type, file.seen_ns
                    )
                    for file in listing.files
                ]
                found.unreadable += [(folder.id, path) for path in listing.unreadable]
                found.bad_names += [(folder.id, path) for path in listing.bad_names]
                waiting += [(path, None) for path in reversed(listing.folders)]
            # Without this, a disk that disconnects during the walk would look like deleted files.
            if not os.path.samestat(root, os.stat(folder.path)):
                raise BadFolder("The disk of this folder was changed during the scan.")
        except OSError as error:
            raise BadFolder(f"This folder cannot be read: {error.strerror or error}.") from error
        walk.folders.append(WalkedFolder(folder.id, first.empty))
        walk.files += found.files
        walk.unreadable += found.unreadable
        walk.bad_names += found.bad_names

    def _check_still_valid(self, connection: sqlite3.Connection, job: Job, known: Known) -> None:
        """Checks that the scan is not cancelled, and that the folders are the ones that it read."""
        row = connection.execute("SELECT state FROM jobs WHERE id = ?", (job.id,)).fetchone()
        if row is None or row["state"] != "running":
            job.cancelled.set()
        job.check()
        if _read_folders(connection) != known.folders:
            raise _Outdated

    def _apply(self, connection: sqlite3.Connection, plan: Plan, new_items: list[NewItem]) -> None:
        now = utc_now()
        for merge in plan.merges:
            self._merge(connection, merge)
        # First free the paths and hashes, because a swap would break the unique indexes.
        connection.executemany(
            "UPDATE files SET present = 0 WHERE id = ?", [(file.id,) for file in plan.update_files]
        )
        connection.executemany(
            "UPDATE items SET content_hash = NULL WHERE id = ?", [(id,) for id in plan.hashed | plan.edited]
        )
        connection.executemany("DELETE FROM files WHERE id = ?", [(file.id,) for file in plan.drop_files])

        connection.executemany(
            "UPDATE items SET content_hash = ? WHERE id = ?", [(hash, id) for id, hash in plan.hashed.items()]
        )
        for item_id, content_hash in plan.edited.items():
            _edit_item(connection, self._jobs, item_id, content_hash)
        connection.executemany(
            """UPDATE files SET item_id = ?, folder_id = ?, rel_path = ?, size = ?, mtime_ns = ?, present = ?
               WHERE id = ?""",
            [
                (file.item_id, file.folder_id, file.rel_path, file.size, file.mtime_ns, file.present, file.id)
                for file in plan.update_files
            ],
        )
        for item_id, file in plan.new_files:
            _add_file(connection, item_id, file)
        for new in new_items:
            _add_item(connection, self._jobs, new, now)

        merged = {merge.merged_id for merge in plan.merges}
        refresh_items(connection, plan.affected_items - merged, now)
        survivors = {merge.survivor_id for merge in plan.merges}
        for item_id in sorted(survivors | plan.edited.keys() | plan.returned):
            queue_work(connection, self._jobs, item_id)
        if plan.affected_items or new_items:
            self._db.content_changed()

    def _merge(self, connection: sqlite3.Connection, merge: Merge) -> None:
        merge_items(connection, self._jobs, merge)
        self._db.after_commit(lambda: delete_thumbs(self._config, merge.merged_id))

    def _save_states(self, connection: sqlite3.Connection, known: Known, problems: Mapping[int, str]) -> None:
        for folder in known.folders:
            if folder.active:
                detail = problems.get(folder.id)
                changed = connection.execute(
                    """UPDATE folders SET state = ?1, state_detail = ?2
                       WHERE id = ?3 AND (state, state_detail) IS NOT (?1, ?2)""",
                    ("unavailable" if detail else "ok", detail, folder.id),
                )
                if changed.rowcount:
                    self._db.content_changed()
                    if not detail:
                        forget_failures(connection, folder.id)

    def _queue_left_work(self, job: Job) -> None:
        """Adds the jobs that are not there, for example because a file was offline or changed its time."""
        self._forget_old_failures()
        # Two searches, because each one has its own index.
        no_job = " AND ".join(
            f"""NOT EXISTS (SELECT 1 FROM jobs WHERE {state}
                  AND dedupe_key = '{{0}}:' || i.id || ':' || i.revision)"""
            for state in ("state IN ('queued', 'running')", "state = 'failed'")
        )
        with self._db.read() as connection:
            ids = connection.execute(
                f"""SELECT i.id FROM items i
                    WHERE i.missing_since IS NULL
                      AND ((i.content_hash IS NULL AND {no_job.format("hash")})
                        OR (i.probe_json IS NULL AND i.error IS NULL AND {no_job.format("probe")}))
                      AND EXISTS (SELECT 1 FROM files f JOIN folders d ON d.id = f.folder_id
                                  WHERE f.item_id = i.id AND f.present = 1 AND d.state = 'ok')"""
            ).fetchall()
        for batch in batched(ids, BATCH, strict=False):
            job.check()
            with self._db.write() as connection:
                for row in batch:
                    queue_work(connection, self._jobs, row["id"])

    def _forget_old_failures(self) -> None:
        """Lets a job run again if its file was changed after the failure, or after a day.

        Not after a day if the job stopped the server.
        """
        with self._db.read() as connection:
            rows = connection.execute(
                """SELECT j.id, j.error, j.finished_at, d.path, f.rel_path
                   FROM jobs j JOIN items i ON i.id = json_extract(j.payload, '$.item_id')
                     JOIN files f ON f.item_id = i.id AND f.present = 1 JOIN folders d ON d.id = f.folder_id
                   WHERE j.state = 'failed' AND d.state = 'ok'
                     AND (j.kind = 'hash' OR j.kind = 'probe' AND i.error IS NULL)"""
            ).fetchall()
        again = set()
        for row in rows:
            failed_at = datetime.datetime.fromisoformat(row["finished_at"]).timestamp()
            is_old = time.time() - failed_at > RETRY_SECONDS and row["error"] != INTERRUPTED
            if is_old or int(changed_at(row["path"], row["rel_path"])) > failed_at:
                again.add(row["id"])
        for batch in batched(sorted(again), BATCH, strict=False):
            with self._db.write() as connection:
                connection.executemany(
                    "DELETE FROM jobs WHERE id = ? AND state = 'failed'", [(id,) for id in batch]
                )

    def hash(self, job: Job) -> None:
        """Hashes an item that has no hash yet, and merges it if another item has the same content."""
        item_id = job.payload["item_id"]
        with self._db.read() as connection:
            started = _read_item(connection, item_id)
            if started is None or started[0].content_hash or started[0].revision != job.payload["revision"]:
                return
            file = started[1]
            folder = connection.execute("SELECT * FROM folders WHERE id = ?", (file.folder_id,)).fetchone()
        # A scan adds the job again when the folder is back.
        if not file.present or folder["state"] != "ok":
            return
        result = read_hash(folder["path"], file.rel_path, file.size, file.mtime_ns, job.check)
        if result is HashFailure.UNSETTLED:  # the next scan looks at the file again
            return
        if result is HashFailure.UNREADABLE:
            raise RuntimeError(f"{file.rel_path} cannot be read.")
        with self._db.write() as connection:
            path = connection.execute("SELECT path FROM folders WHERE id = ?", (file.folder_id,)).fetchone()
            if path is None or path["path"] != folder["path"]:
                return
            holder = connection.execute("SELECT id FROM items WHERE content_hash = ?", (result,)).fetchone()
            decision = finish_hash_job(started, _read_item(connection, item_id), holder and holder["id"])
            if decision is HashDecision.TAKE:
                connection.execute("UPDATE items SET content_hash = ? WHERE id = ?", (result, item_id))
            elif isinstance(decision, Merge):
                survivor = decision.survivor_id
                self._merge(connection, decision)
                connection.execute("DELETE FROM files WHERE item_id = ? AND present = 0", (survivor,))
                refresh_items(connection, [survivor], utc_now())
                queue_work(connection, self._jobs, survivor)
                self._db.content_changed()


def _read_item(connection: sqlite3.Connection, item_id: int) -> tuple[Item, File] | None:
    """An item without a hash, and its only file."""
    row = connection.execute(f"SELECT {ITEM_COLUMNS} FROM items WHERE id = ?", (item_id,)).fetchone()
    return (Item(*row), _files_of(connection, item_id)[0]) if row else None


def _read_folders(connection: sqlite3.Connection) -> list[Folder]:
    rows = connection.execute("SELECT id, path, previous_path, active FROM folders ORDER BY id")
    return [Folder(*row) for row in rows]


def _read_known(connection: sqlite3.Connection) -> Known:
    return Known(
        folders=_read_folders(connection),
        items=[Item(*row) for row in connection.execute(f"SELECT {ITEM_COLUMNS} FROM items")],
        files=[File(*row) for row in connection.execute(f"SELECT {FILE_COLUMNS} FROM files")],
    )


def _check_items(connection: sqlite3.Connection, known: Known, plan: Plan) -> None:
    """Checks that the items of the plan and their files are still the ones that it used."""
    affected = plan.affected_items
    if not affected:
        return
    items = {item.id: item for item in known.items if item.id in affected}
    files = defaultdict(set)
    for file in known.files:
        if file.item_id in affected:
            files[file.item_id].add(file)
    for item_id in affected:
        row = connection.execute(f"SELECT {ITEM_COLUMNS} FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None or Item(*row) != items[item_id]:
            raise _Outdated
        if set(_files_of(connection, item_id)) != files[item_id]:
            raise _Outdated


def _save_issues(
    connection: sqlite3.Connection,
    issues: Iterable[Issue],
    bad_names: Iterable[Place],
    known: Known,
    problems: Mapping[int, str],
) -> None:
    now = utc_now()
    old = {
        (row["folder_id"], row["rel_path"], row["kind"]): row["id"]
        for row in connection.execute("SELECT id, folder_id, rel_path, kind FROM scan_issues")
    }
    found = {(*issue.place, str(issue.kind)): issue.item_id for issue in issues}
    found |= {(*place, BAD_NAME): None for place in bad_names}
    for key, item_id in found.items():
        detail = DETAILS[key[2]].format(item=item_id)
        if key in old:
            connection.execute(
                "UPDATE scan_issues SET last_seen_at = ?, detail = ? WHERE id = ?", (now, detail, old[key])
            )
        else:
            connection.execute(
                """INSERT INTO scan_issues(folder_id, rel_path, kind, detail, first_seen_at, last_seen_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (*key, detail, now, now),
            )
    checked = {folder.id for folder in known.folders if folder.active and folder.id not in problems}
    gone = [
        (id,) for key, id in old.items() if key not in found and key[2] in STATE_ISSUES and key[0] in checked
    ]
    connection.executemany("DELETE FROM scan_issues WHERE id = ?", gone)
