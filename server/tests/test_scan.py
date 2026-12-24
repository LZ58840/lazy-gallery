import contextlib
import hashlib
import os
import random
import shutil
import time
from collections import defaultdict
from types import SimpleNamespace

import pytest

from lazy_gallery.errors import ApiError
from lazy_gallery.library import folders, scan, source
from lazy_gallery.library.item_files import current_item
from lazy_gallery.query import compile_filter, count, page, parse


@pytest.fixture
def during_scan(monkeypatch):
    """during_scan(action) runs the action once, after the next plan is made and before it is applied."""

    def install(action, *, always=False):
        make_plan = scan.make_plan
        waiting = [action]

        def make(comparison, hashes):
            plan = make_plan(comparison, hashes)
            if waiting:
                waiting[0]()
                if not always:
                    waiting.clear()
            return plan

        monkeypatch.setattr(scan, "make_plan", make)

    return install


def blake2b(content):
    return hashlib.blake2b(content, digest_size=32).digest()


def files(library, item_id):
    return library.rows(
        """SELECT d.name || '/' || f.rel_path, f.present FROM files f JOIN folders d ON d.id = f.folder_id
           WHERE f.item_id = ? ORDER BY f.id""",
        item_id,
    )


def issues(library):
    return library.rows("SELECT kind, rel_path FROM scan_issues ORDER BY id")


def view(library, query):
    with library.db.read() as connection:
        compiled = compile_filter(parse(query).filter, connection)
        return count(connection, compiled), page(connection, compiled, 100).ids


def test_two_folders_with_subfolders(library):
    library.add("a")
    library.add("b")
    library.write("a/one.JPG", "1")
    library.write("a/2024/trip/two.mp4", "22")
    library.write("b/three.heic", "333")
    library.write("b/notes.txt", "not media")
    library.write("b/logo.svg", "<svg/>")
    library.scan()
    assert library.names() == ["one.JPG", "three.heic", "two.mp4"]
    assert library.rows("SELECT media_type, taken_from FROM items ORDER BY name") == [
        ("photo", "mtime"),
        ("photo", "mtime"),
        ("video", "mtime"),
    ]
    item = library.item("a/2024/trip/two.mp4")
    assert library.rows(
        "SELECT kind, dedupe_key, payload FROM jobs WHERE dedupe_key LIKE ? ORDER BY kind", f"%:{item}:1"
    ) == [
        (kind, f"{kind}:{item}:1", f'{{"item_id": {item}, "revision": 1}}')
        for kind in ("hash", "probe", "thumb")
    ]
    assert library.rows("SELECT state, last_scan_at IS NOT NULL FROM folders") == [("ok", 1)] * 2
    library.hash_all()
    digest = library.value("SELECT content_hash FROM items WHERE id = ?", item)
    assert digest == blake2b(b"22")


def test_rescan_adds_only_new(library):
    library.add("a")
    library.write("a/one.jpg", "1")
    library.scan()
    library.hash_all()
    before = library.rows("SELECT * FROM items"), library.rows("SELECT * FROM files")
    change = library.db.change
    library.scan()
    assert (library.rows("SELECT * FROM items"), library.rows("SELECT * FROM files")) == before
    assert library.db.change == change
    library.write("a/two.jpg", "2")
    library.scan()
    assert library.names() == ["one.jpg", "two.jpg"]
    assert library.rows("SELECT * FROM items")[0] == before[0][0]
    assert library.db.change > change


def test_move_keeps_tags_and_albums(library):
    library.add("a")
    library.add("b")
    library.write("a/x.jpg", "x")
    library.write("a/keep.jpg", "keep")
    library.scan()
    library.hash_all()
    item = library.item("a/x.jpg")
    library.tag("a/x.jpg", "t")
    library.run("INSERT INTO albums(id, name, kind, created_at) VALUES (1, 'album', 'manual', '')")
    library.run("INSERT INTO album_items VALUES (1, ?, '')", item)
    library.move("a/x.jpg", "b/sub/renamed.jpg")
    library.scan()
    assert library.item("b/sub/renamed.jpg") == item
    assert library.tags(item) == "t"
    assert view(library, "album=1") == (1, (item,))
    assert library.value("SELECT name FROM items WHERE id = ?", item) == "renamed.jpg"


def test_missing_hidden_then_restored(library):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/keep.jpg", "keep")
    library.scan()
    library.hash_all()
    library.tag("a/x.jpg", "t")
    item = library.item("a/x.jpg")
    library.move("a/x.jpg", "hidden")
    library.scan()
    assert library.names() == ["keep.jpg"]
    assert view(library, "missing=1") == (1, (item,))
    library.move("hidden", "a/y.jpg")
    library.scan()
    assert library.item("a/y.jpg") == item
    assert library.names() == ["keep.jpg", "y.jpg"]
    assert library.tags(item) == "t"


def test_file_in_the_trash_is_missing(library):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/y.jpg", "y")
    library.write("a/keep.jpg", "keep")
    library.scan()
    library.hash_all()
    library.tag("a/x.jpg", "t")
    x, y = library.item("a/x.jpg"), library.item("a/y.jpg")
    library.move("a/x.jpg", "a/.Trash-1000/files/x.jpg")
    library.move("a/y.jpg", "a/$Recycle.Bin/S-1/y.jpg")
    library.write("a/._keep.jpg", "a helper file of macOS")
    library.scan()
    assert library.names() == ["keep.jpg"]
    assert view(library, "missing=1")[0] == 2
    assert issues(library) == []
    library.move("a/.Trash-1000/files/x.jpg", "a/x.jpg")
    library.scan()
    assert (library.item("a/x.jpg"), library.item("a/y.jpg")) == (x, None)
    assert library.tags(x) == "t"
    assert y in view(library, "missing=1")[1]


def test_file_in_a_hidden_folder_that_was_indexed_becomes_missing(library):
    library.add("a")
    library.write("a/keep.jpg", "keep")
    library.write("a/old/x.jpg", "x")
    library.scan()
    library.hash_all()
    item = library.item("a/old/x.jpg")
    library.move("a/old", "a/.old")
    library.run("UPDATE files SET rel_path = '.old/x.jpg' WHERE item_id = ?", item)
    library.scan()
    assert library.names() == ["keep.jpg"]
    assert view(library, "missing=1") == (1, (item,))


def test_hidden_source_folder(library):
    library.write(".hidden/.photos/sub/x.jpg", "x")
    path = str(library.root / ".hidden/.photos")
    folders.add_folder(library.db, library.jobs, library.config.home, path, None)
    library.scan()
    assert library.names() == ["x.jpg"]


def test_folder_with_only_hidden_entries_is_not_empty(library):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.scan()
    library.move("a/x.jpg", "a/.Trash-1000/files/x.jpg")
    library.scan()
    assert library.rows("SELECT state FROM folders") == [("ok",)]
    assert library.names() == []


def test_corrupt_files_reported(library):
    library.add("a")
    library.write("a/good.jpg", "good")
    library.write("a/zero.jpg", "")
    library.write("a/closed.jpg", "closed")
    library.write("a/locked/in.jpg", "in")
    (library.root / "a").joinpath(os.fsdecode(b"bad\xff.jpg")).write_text("bad name")
    (library.root / "a/closed.jpg").chmod(0)
    (library.root / "a/locked").chmod(0)
    if os.access(library.root / "a/closed.jpg", os.R_OK):
        pytest.fail("this test cannot run as root")
    try:
        library.scan()
        library.hash_all()
        assert library.names() == ["closed.jpg", "good.jpg"]
        assert sorted(issues(library)) == [
            ("bad_name", "bad\\xff.jpg"),
            ("empty_file", "zero.jpg"),
            ("unreadable", "locked"),
        ]
        assert library.failed() == [("hash", "closed.jpg cannot be read.")]
    finally:
        (library.root / "a/locked").chmod(0o755)
    library.write("a/zero.jpg", "full")
    library.scan()
    assert library.names() == ["closed.jpg", "good.jpg", "in.jpg", "zero.jpg"]
    assert issues(library) == [("bad_name", "bad\\xff.jpg")]


def test_copies_are_one_entry(library):
    for name in "abc":
        library.add(name)
        library.write(f"{name}/sub/{name}.jpg", "same")
    library.scan()
    library.tag("a/sub/a.jpg", "a")
    library.tag("c/sub/c.jpg", "c")
    first = library.item("a/sub/a.jpg")
    assert view(library, "")[0] == 3
    library.hash_all()
    assert view(library, "") == (1, (first,))
    assert library.tags(first) == "ac"
    assert files(library, first) == [("a/sub/a.jpg", 1), ("b/sub/b.jpg", 1), ("c/sub/c.jpg", 1)]
    assert library.names() == ["a.jpg"]
    for name in "abc":
        assert view(library, f"folder={name}/sub") == (1, (first,))
    # A split: the edited copy is a new entry with the same tags.
    library.write("b/sub/b.jpg", "edited")
    library.scan()
    split = library.item("b/sub/b.jpg")
    assert split != first
    assert library.tags(split) == "ac"
    assert view(library, "folder=b") == (1, (split,))
    assert view(library, "tag=a&tag=c")[0] == 2


def test_edit_starts_a_new_revision(library):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.scan()
    library.hash_all()
    item = library.item("a/x.jpg")
    library.run(
        """UPDATE items SET width = 1, height = 1, probe_json = '{}', taken_from = 'metadata',
                  taken_at = '2001-01-01T00:00:00', error = 'old'"""
    )
    library.run("INSERT INTO cache_entries VALUES (1, ?, 1, 'display', 'p', 'complete', 1, 0, '')", item)
    library.write("a/x.jpg", "new")
    library.scan()
    assert library.item("a/x.jpg") == item
    assert library.rows("SELECT revision, width, probe_json, error, taken_from FROM items") == [
        (2, None, None, None, "mtime")
    ]
    assert not library.value("SELECT taken_at FROM items").startswith("2001")
    assert library.rows("SELECT state FROM cache_entries") == [("deleting",)]
    assert library.rows("SELECT dedupe_key FROM jobs ORDER BY 1") == [
        (f"probe:{item}:2",),
        (f"thumb:{item}:2",),
    ]


def test_unsettled_file_gets_a_follow_up_scan(library):
    library.add("a")
    library.scan()
    assert not library.follow_ups
    (library.root / "a/new.jpg").write_text("still being written")
    library.scan()
    assert library.names() == []
    assert len(library.follow_ups) == 1


def test_previous_path_stays_until_every_file_was_compared(library):
    folder = library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/locked/y.jpg", "y")
    library.scan()
    x = library.item("a/x.jpg")
    shutil.move(library.root / "a", library.root / "moved")
    folders.edit_folder(
        library.db, library.jobs, library.config.home, folder, None, str(library.root / "moved")
    )
    previous = "SELECT previous_path FROM folders"
    fresh = library.root / "moved/fresh.jpg"
    fresh.write_text("fresh")
    library.scan()
    assert library.value(previous) == str(library.root / "a")
    fresh.unlink()
    (library.root / "moved/locked").chmod(0)
    try:
        library.scan()
        assert library.value(previous) == str(library.root / "a")
    finally:
        (library.root / "moved/locked").chmod(0o755)
    library.scan()
    assert library.value(previous) is None
    assert library.item("a/x.jpg") == x
    assert library.names() == ["x.jpg", "y.jpg"]


def test_unavailable_and_empty_folder(library):
    folder = library.add("a")
    library.write("a/x.jpg", "x")
    library.scan()
    library.move("a", "elsewhere")
    library.scan()
    state = "SELECT state, state_detail FROM folders"
    assert library.rows(state) == [("unavailable", "This folder does not exist.")]
    (library.root / "a").mkdir()
    library.scan()
    assert library.rows(state) == [("unavailable", scan.LOOKS_EMPTY)]
    assert library.names() == ["x.jpg"]
    folders.confirm_empty(library.db, library.jobs, folder)
    with library.db.write() as connection:  # a change of another folder must not lose the confirmation
        scan.restart_scan(connection, library.jobs)
    library.scan()
    assert library.rows(state) == [("ok", None)]
    assert library.names() == []


def test_disk_that_disconnects_during_the_walk(library, monkeypatch):
    library.add("a")
    library.write("a/one/x.jpg", "x")
    library.write("a/two/y.jpg", "y")
    library.scan()
    real = scan.list_folder

    def list_folder(root, path=""):
        listing = real(root, path)
        if not path:
            library.move("a", "disk")
            (library.root / "a").mkdir()  # the empty mount point
        return listing

    monkeypatch.setattr(scan, "list_folder", list_folder)
    library.scan()
    assert library.names() == ["x.jpg", "y.jpg"]
    assert library.value("SELECT state FROM folders") == "unavailable"


def test_nested_source_folders_are_refused_at_the_scan(library):
    library.add("a")
    library.add("b")
    library.write("a/x.jpg", "x")
    library.write("b/y.jpg", "y")
    library.scan()
    shutil.rmtree(library.root / "b")
    (library.root / "b").symlink_to(library.root / "a")
    library.scan()
    assert library.rows("SELECT name, state FROM folders ORDER BY id") == [("a", "ok"), ("b", "unavailable")]
    assert library.names() == ["x.jpg", "y.jpg"]


def test_tag_added_during_scan_survives_merge(library, during_scan):
    library.add("a")
    library.add("b")
    library.write("a/x.jpg", "x")
    library.write("a/keep.jpg", "keep")
    library.scan()
    library.hash_all()
    library.write("b/copy.jpg", "x")
    library.scan()  # the copy is not hashed yet
    old = library.item("b/copy.jpg")
    (library.root / "a/x.jpg").unlink()

    def tag_both():
        library.tag("a/x.jpg", "x")
        library.tag("b/copy.jpg", "y")

    during_scan(tag_both)
    library.scan()
    item = library.item("b/copy.jpg")
    assert item < old
    assert library.tags(item) == "xy"
    with library.db.read() as connection:
        assert current_item(connection, old) == item
        assert current_item(connection, item) == item


def test_tag_added_during_scan_is_copied_by_split(library, during_scan):
    library.add("a")
    library.add("b")
    library.write("a/x.jpg", "x")
    library.scan()
    library.hash_all()
    library.write("b/backup.jpg", "x")
    library.write("a/x.jpg", "edited")
    item = library.item("a/x.jpg")
    during_scan(lambda: library.tag("a/x.jpg", "late"))
    library.scan()
    assert library.item("b/backup.jpg") == item
    assert library.item("a/x.jpg") != item
    assert library.tags(item) == library.tags(library.item("a/x.jpg")) == "late"
    assert issues(library) == [("replaced", "x.jpg")]


def test_plan_is_remade_when_rows_change(library, during_scan):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/keep.jpg", "keep")
    library.scan()
    library.hash_all()
    library.move("a/x.jpg", "a/y.jpg")
    during_scan(lambda: library.run("UPDATE items SET revision = 7 WHERE name = 'x.jpg'"))
    library.scan()
    assert library.names() == ["keep.jpg", "y.jpg"]
    assert library.value("SELECT revision FROM items WHERE name = 'y.jpg'") == 7
    assert not library.failed()


def test_plan_that_never_fits_fails_with_a_message(library, during_scan):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/keep.jpg", "keep")
    library.scan()
    library.hash_all()
    library.move("a/x.jpg", "a/y.jpg")
    during_scan(lambda: library.run("UPDATE items SET revision = revision + 1"), always=True)
    for _ in range(3):
        library.scan()
    [(kind, error)] = library.failed()
    assert kind == "scan"
    assert "changed during each attempt" in error
    assert library.names() == ["keep.jpg", "x.jpg"]


def test_folder_removed_between_batches(library, monkeypatch):
    monkeypatch.setattr(scan, "BATCH", 2)
    folder = library.add("a")
    library.add("b")
    for number in range(6):
        library.write(f"a/{number}.jpg", str(number))
    library.write("b/other.jpg", "other")
    calls = []

    def remove_at_the_second_batch():
        calls.append(library.names())
        if len(calls) == 2:
            assert folders.remove_folder(library.db, library.jobs, folder) == 2

    monkeypatch.setattr(library.jobs, "run_urgent_hash", remove_at_the_second_batch)
    library.scan()
    assert len(calls) == 2
    assert library.names() == []  # nothing of the removed folder became visible after the removal
    assert library.value("SELECT count(*) FROM files WHERE present = 1") == 0
    library.scan()
    assert library.names() == ["other.jpg"]


def test_folder_edit_stops_running_scan(library, during_scan):
    folder = library.add("a")
    library.write("a/x.jpg", "x")
    library.write("other/x.jpg", "another photo")
    library.scan()
    library.hash_all()
    old = library.item("a/x.jpg")
    library.write("a/new.jpg", "new")
    home, path = library.config.home, str(library.root / "other")
    during_scan(lambda: folders.edit_folder(library.db, library.jobs, home, folder, None, path))
    library.scan()
    assert library.names() == ["x.jpg"]  # the running scan wrote nothing
    assert library.value("SELECT count(*) FROM jobs WHERE kind = 'scan' AND state = 'queued'") == 1
    library.scan()
    assert library.item("a/x.jpg") != old
    assert library.names() == ["x.jpg"]


def test_name_swap_respects_unique_indexes(library):
    library.add("a")
    for name in "xyz":
        library.write(f"a/{name}.jpg", name)
    library.scan()
    library.hash_all()
    x, y, z = (library.item(f"a/{name}.jpg") for name in "xyz")
    library.move("a/x.jpg", "spare")
    library.move("a/y.jpg", "a/x.jpg")
    library.move("a/z.jpg", "a/y.jpg")
    library.move("spare", "a/z.jpg")
    library.scan()
    assert [library.item(f"a/{name}.jpg") for name in "xyz"] == [y, z, x]
    assert not issues(library)
    assert library.rows("SELECT id, name FROM items ORDER BY id") == [
        (x, "z.jpg"),
        (y, "x.jpg"),
        (z, "y.jpg"),
    ]


def test_hash_discarded_when_file_changes(library, monkeypatch):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.scan()
    real = scan.read_hash

    def change(result, action):
        def read_hash(*arguments):
            found = real(*arguments)
            action()
            return found if result is None else result

        monkeypatch.setattr(scan, "read_hash", read_hash)

    unhashed = "SELECT count(*) FROM items WHERE content_hash IS NULL"
    # The row changes while the file is read.
    change(None, lambda: library.run("UPDATE items SET revision = 2"))
    library.hash_all()
    assert library.value(unhashed) == 1
    # The file changes, which read_hash itself sees.
    monkeypatch.setattr(scan, "read_hash", real)
    library.run("UPDATE items SET revision = 1")
    library.scan()
    library.write("a/x.jpg", "y")
    library.hash_all()
    assert library.value(unhashed) == 1
    assert not library.failed()
    library.scan()
    assert library.value("SELECT content_hash FROM items") == blake2b(b"y")


def test_file_that_changes_while_it_is_read(library):
    path = library.root / "x.jpg"
    path.write_bytes(b"x" * scan.HASH_BLOCK * 2)
    found = path.stat()

    def grow():
        with path.open("ab") as file:
            file.write(b"y")

    arguments = str(library.root), "x.jpg", found.st_size, found.st_mtime_ns
    assert isinstance(scan.read_hash(*arguments, lambda: None), bytes)
    assert scan.read_hash(*arguments, grow) is scan.HashFailure.UNSETTLED
    assert scan.read_hash(*arguments, lambda: None) is scan.HashFailure.UNSETTLED


CACHE = "INSERT INTO cache_entries VALUES (?, ?, ?, ?, 'p', ?, 1, 0, '')"


@pytest.mark.parametrize("copy_first", [True, False])
def test_merge_ignores_cache_and_metadata_of_old_content(library, copy_first):
    """The item with the higher id has revision 1, 2 and 3, and the survivor reaches 3 later."""
    library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/y.jpg", "y")
    library.scan()
    library.hash_all()
    x, y = library.item("a/x.jpg"), library.item("a/y.jpg")
    # An unhashed item with the content of y, and an id that is lower or higher than y.
    library.run("UPDATE items SET content_hash = NULL WHERE id = ?", x)
    library.write("a/x.jpg", "y")
    found = (library.root / "a/x.jpg").stat()
    library.run("UPDATE files SET mtime_ns = ? WHERE item_id = ?", found.st_mtime_ns, x)
    survivor, merged = (x, y)
    if not copy_first:  # y has no hash, and x has it
        library.run("UPDATE items SET content_hash = NULL WHERE id = ?", y)
        library.run("UPDATE items SET content_hash = ? WHERE id = ?", blake2b(b"y"), x)
    library.run("UPDATE items SET revision = 2, created_at = '2026-02-02' WHERE id = ?", survivor)
    library.run(
        """UPDATE items SET revision = 3, created_at = '2026-01-01', probe_json = '{}', width = 5,
                  taken_at = '1999-09-09T09:09:09', taken_from = 'metadata' WHERE id = ?""",
        merged,
    )
    library.run("DELETE FROM jobs")
    for entry in [
        (1, survivor, 1, "old", "complete"),
        (2, survivor, 2, "both", "complete"),
        (3, survivor, 2, "half", "partial"),
        (4, merged, 3, "both", "complete"),
        (5, merged, 3, "half", "complete"),
        (6, merged, 3, "new", "complete"),
        (7, merged, 2, "old", "complete"),
        (8, merged, 3, "gone", "deleting"),
    ]:
        library.run(CACHE, *entry)
    with library.db.write() as connection:
        for kind in ("thumb", "display"):
            payload = {"item_id": merged, "revision": 3}
            library.jobs.enqueue(connection, kind, f"{kind}:{merged}:3", payload)
        connection.execute("INSERT INTO item_redirects VALUES (999, ?)", (merged,))
    library.scan()
    library.run("DELETE FROM jobs WHERE kind = 'probe'")  # the merge must not add it again
    library.hash_all()

    assert library.rows("SELECT id FROM items") == [(survivor,)]
    assert library.rows("SELECT old_id, item_id FROM item_redirects ORDER BY 1") == [
        (merged, survivor),
        (999, survivor),
    ]
    assert library.rows("SELECT id, item_id, revision, state FROM cache_entries ORDER BY id") == [
        (1, survivor, 1, "deleting"),
        (2, survivor, 2, "complete"),
        (3, survivor, 2, "deleting"),
        (4, survivor, 3, "deleting"),
        (5, survivor, 2, "complete"),
        (6, survivor, 2, "complete"),
        (7, survivor, 2, "deleting"),
        (8, survivor, 3, "deleting"),
    ]
    assert library.rows("SELECT revision, created_at, width, taken_at FROM items") == [
        (2, "2026-01-01", 5, "1999-09-09T09:09:09")
    ]
    assert library.rows("SELECT dedupe_key FROM jobs") == [(f"thumb:{survivor}:2",)]

    # The survivor reaches revision 3. Nothing of the old revision 3 is current.
    library.write("a/x.jpg", "both")
    library.write("a/y.jpg", "both")
    library.scan()
    assert library.rows("SELECT id, revision, width FROM items") == [(survivor, 3, None)]
    assert library.rows("SELECT DISTINCT state FROM cache_entries") == [("deleting",)]


@pytest.mark.parametrize("case", ["split", "overwrite", "converge"])
def test_no_cache_or_metadata_moves_without_a_merge(library, case):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/y.jpg", "x" if case == "split" else "y")
    library.scan()
    library.hash_all()
    for number, item in enumerate({library.item("a/x.jpg"), library.item("a/y.jpg")}):
        library.run(CACHE, number + 1, item, 1, "display", "complete")
        library.run("UPDATE items SET probe_json = ?, width = ? WHERE id = ?", str(item), item, item)
    owners = library.rows("SELECT id, item_id FROM cache_entries")
    library.write("a/y.jpg", "edited" if case == "split" else "x" if case == "overwrite" else "both")
    if case == "converge":
        library.write("a/x.jpg", "both")
    library.scan()
    assert library.rows("SELECT id, item_id FROM cache_entries") == owners
    for item, probe, width in library.rows("SELECT id, probe_json, width FROM items"):
        assert (probe, width) in ((str(item), item), (None, None))


def test_merge_keeps_the_earlier_tag_date(library):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/y.jpg", "x")
    library.scan()
    library.tag("a/x.jpg", "t", "2026-03-03T00:00:00Z")
    library.tag("a/y.jpg", "t", "2026-02-02T00:00:00Z")
    library.hash_all()
    assert library.rows("SELECT created_at FROM item_tags") == [("2026-02-02T00:00:00Z",)]


def test_random_changes_on_a_real_disk(library, monkeypatch):
    """The random test of test_identity.py checks the rules. This one checks their use in the database."""
    monkeypatch.setattr(scan, "BATCH", 2)
    rng = random.Random(1)
    ids = {name: library.add(name) for name in "ab"}
    for name in "ab":
        library.write(f"{name}/keep.jpg", f"keep {name}")
    names = [f"{folder}/{name}.jpg" for folder in "ab" for name in "1234"]
    tagged = defaultdict(set)  # item -> tags
    for step in range(400):
        present = [name for name in names if (library.root / name).exists()]
        source, target = rng.choice(present or names), rng.choice(names)
        match rng.choice(
            ["write", "write", "copy", "move", "move", "delete", "tag", "tag", "folder", "hash"]
        ):
            case "write":
                library.write(target, "x" * rng.randint(1, 12))
            case "copy" if present and source != target:
                library.write(target, (library.root / source).read_text())
            case "move" if present and source != target:
                library.move(source, target)
            case "delete" if present:
                (library.root / source).unlink()
            case "tag" if library.item(target):
                library.tag(target, f"<{step}>")
                tagged[library.item(target)].add(f"<{step}>")
            case "folder":
                name = rng.choice("ab")
                if ids[name]:
                    folders.remove_folder(library.db, library.jobs, ids[name])
                    ids[name] = None
                else:
                    ids[name] = library.add(name)
            case "hash":
                library.hash_all()
        if rng.random() < 0.7:
            library.scan()
            check_library(library, {name for name, id in ids.items() if id})
        with library.db.read() as connection:
            for item, tags in tagged.items():
                current = library.tags(current_item(connection, item))
                assert all(tag in current for tag in tags), f"step {step}: item {item} lost a tag"
    assert library.value("SELECT count(*) FROM item_redirects") > 5
    assert not library.failed()


def check_library(library, active):
    on_disk = {
        str(path.relative_to(library.root)): path.read_text()
        for name in active
        for path in (library.root / name).glob("*.jpg")
    }
    rows = library.rows(
        """SELECT d.name || '/' || f.rel_path, i.content_hash, i.missing_since FROM files f
           JOIN folders d ON d.id = f.folder_id JOIN items i ON i.id = f.item_id WHERE f.present = 1"""
    )
    assert {path for path, _, _ in rows} == on_disk.keys()
    for path, digest, missing_since in rows:
        assert missing_since is None
        assert digest in (None, blake2b(on_disk[path].encode()))
    assert not library.rows(
        """SELECT i.id FROM items i JOIN files f ON f.item_id = i.id GROUP BY i.id
           HAVING count(DISTINCT f.present) = 2 OR (i.missing_since IS NULL) <> max(f.present)
             OR (i.content_hash IS NULL AND count(*) > 1)"""
    )
    assert not library.rows("SELECT id FROM items WHERE id NOT IN (SELECT item_id FROM files)")


def test_refused_folder_does_not_stop_a_scan(library):
    library.add("a")
    with pytest.raises(ApiError):
        folders.add_folder(library.db, library.jobs, library.config.home, str(library.root / "a"), "again")
    assert library.value("SELECT count(*) FROM jobs") == 1


def test_issue_of_a_removed_folder_does_not_stop_scans(library):
    folder = library.add("a")
    library.write("a/x.jpg", "same")
    os.link(library.root / "a/x.jpg", library.root / "a/y.jpg")  # same content, size and time
    library.scan()
    folders.remove_folder(library.db, library.jobs, folder)
    shutil.copytree(library.root / "a", library.root / "b")
    library.add("b")
    library.scan()
    assert library.rows("SELECT DISTINCT folder_id FROM scan_issues") == [(folder,)]
    library.add("a")
    library.scan()
    assert library.failed() == []
    assert library.rows("SELECT name FROM folders ORDER BY name") == [("a",), ("b",)]
    assert library.rows("SELECT * FROM scan_issues") == []


def test_time_that_the_database_cannot_hold(library, monkeypatch):
    """Some file systems can store it. The entry is a stand-in, because not every one can."""
    library.add("a")
    library.write("a/good.jpg", "good")
    library.write("a/odd.jpg", "odd")

    class Odd:
        def __init__(self, entry):
            self.entry = entry

        def __getattr__(self, name):
            return getattr(self.entry, name)

        def stat(self, **options):
            return SimpleNamespace(st_size=3, st_mtime_ns=2**63)

    def scandir(path, real=os.scandir):
        with real(path) as entries:
            found = [Odd(entry) if entry.name == "odd.jpg" else entry for entry in entries]
        return contextlib.nullcontext(iter(found))

    monkeypatch.setattr(source.os, "scandir", scandir)
    library.scan()
    assert library.failed() == []
    assert library.names() == ["good.jpg"]
    assert issues(library) == [("unreadable", "odd.jpg")]


def test_follow_up_scan_is_asked_for_at_the_end(library):
    """Otherwise it can come while a long scan still runs, and then it does nothing."""
    ended = []

    def scan_soon(now):
        ended.append(library.value("SELECT last_scan_at FROM folders") is not None)

    scanner = scan.Scanner(library.db, library.jobs, library.config, scan_soon)
    library.jobs._handlers["scan"] = scanner.scan
    library.add("a")
    (library.root / "a/new.jpg").write_text("still being written")
    library.scan()
    assert ended == [True]


def test_file_that_stopped_the_server_is_not_hashed_when_it_returns(library):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.write("a/other.jpg", "other")
    library.scan()
    library.run(
        "UPDATE jobs SET state = 'failed', error = ?, finished_at = '2099-01-01T00:00:00Z'", scan.INTERRUPTED
    )
    library.move("a/x.jpg", "x.jpg")
    library.scan()
    library.move("x.jpg", "a/x.jpg")
    library.scan()
    assert library.rows("SELECT kind FROM jobs WHERE state = 'queued'") == []


def test_unreadable_file_is_not_retried_at_each_scan(library, monkeypatch):
    runs = []

    def hash_file(job, real=library.jobs._handlers["hash"]):
        runs.append(job.key)
        real(job)

    monkeypatch.setitem(library.jobs._handlers, "hash", hash_file)

    def attempts():
        runs.clear()
        library.scan()
        library.hash_all()
        return len(runs)

    def failed_at(moment):
        text = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + moment))
        library.run("UPDATE jobs SET finished_at = ? WHERE state = 'failed'", text)

    library.add("a")
    library.write("a/x.jpg", "x")
    file = library.root / "a/x.jpg"
    file.chmod(0)
    assert attempts() == 3
    failed_at(60)
    assert attempts() == 0
    assert len(library.failed()) == 1
    library.move("a", "away")  # the folder was not available
    assert attempts() == 0
    library.move("away", "a")
    assert attempts() == 3
    failed_at(60)
    assert attempts() == 0
    failed_at(-60)  # the file was changed after the failure
    assert attempts() == 3
    failed_at(60)
    start = time.time()
    monkeypatch.setattr(scan.time, "time", lambda: start + 25 * 3600)
    assert attempts() == 3
    failed_at(0)
    library.run("UPDATE jobs SET error = ?", scan.INTERRUPTED)  # a file that stops the server is dangerous
    monkeypatch.setattr(scan.time, "time", lambda: start + 1000 * 3600)
    assert attempts() == 0
    library.run("UPDATE jobs SET finished_at = '2020-01-01T00:00:00Z'")
    file.chmod(0o644)
    assert attempts() == 1
    assert library.failed() == []
