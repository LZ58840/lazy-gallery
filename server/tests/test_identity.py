"""The rows of the event table in section 4 of the plan, and random sequences of the same events.

`World` is a small library in memory. Its disk maps a full path to a content number and a time, and
it applies plans as library/scan.py must do it.
"""

import copy
import random
import time
from collections import defaultdict
from dataclasses import replace

import pytest

from lazy_gallery.library.identity import (
    File,
    Folder,
    FoundFile,
    HashDecision,
    HashFailure,
    IssueKind,
    Item,
    Known,
    Merge,
    NewItem,
    Scan,
    WalkedFolder,
    compare,
    finish_hash_job,
    make_plan,
    primary_file,
)

SECOND = 1_000_000_000


def digest(content):
    return b"%d" % content


class World:
    def __init__(self, *paths):
        self.disk = {}  # full path -> (content, mtime_ns)
        self.size_of = lambda content: 1000 + content
        self.clock = 1000 * SECOND
        self.contents = 0
        self.folders = {}
        self.items = {}
        self.tags = {}
        self.files = {}
        self.redirects = {}
        self.last_id = 0
        self.offline = set()  # folder ids
        self.unreadable = set()  # places
        self.confirmed_empty = set()  # folder ids
        self.failures = {}  # full path -> HashFailure
        self.hash_count = 0
        for path in paths or ("/a", "/b", "/c"):
            self.add_folder(path)

    def new_id(self):
        self.last_id += 1
        return self.last_id

    # Changes on the disk

    def write(self, path, content=None, mtime=None):
        self.clock += 60 * SECOND
        if content is None:
            self.contents += 1
            content = self.contents
        self.disk[path] = content, self.clock if mtime is None else mtime

    def copy(self, source, target):
        self.write(target, self.disk[source][0])

    def move(self, source, target):
        self.disk[target] = self.disk.pop(source)

    def swap(self, a, b):
        self.disk[a], self.disk[b] = self.disk[b], self.disk[a]

    # Changes in the web page

    def add_folder(self, path):
        id = self.new_id()
        self.folders[id] = Folder(id, path)
        return id

    def folder(self, path):
        return next(folder.id for folder in self.folders.values() if folder.active and folder.path == path)

    def remove_folder(self, path):
        id = self.folder(path)
        self.folders[id] = replace(self.folders[id], active=False)
        for file in list(self.files.values()):
            if file.folder_id == id:
                self.files[file.id] = replace(file, present=False)
        self.drop_vanished_copies()

    def edit_path(self, path, new_path):
        folder = self.folders[self.folder(path)]
        previous = folder.previous_path or folder.path
        self.folders[folder.id] = replace(folder, path=new_path, previous_path=previous)

    def tag(self, path, *tags):
        self.tags[self.at(path)].update(tags)

    # What the database shows

    def full_path(self, file):
        return f"{self.folders[file.folder_id].path}/{file.rel_path}"

    def place(self, path):
        for folder in self.folders.values():
            if folder.active and path.startswith(folder.path + "/"):
                return folder.id, path[len(folder.path) + 1 :]
        return None

    def row(self, path):
        place = self.place(path)
        return next((file for file in self.files.values() if file.present and file.place == place), None)

    def at(self, path):
        row = self.row(path)
        return row and row.item_id

    def tags_at(self, path):
        return "".join(sorted(self.tags[self.at(path)]))

    def rows(self, item_id):
        return [file for file in self.files.values() if file.item_id == item_id]

    def is_missing(self, item_id):
        return not any(file.present for file in self.rows(item_id))

    def resolve(self, item_id):
        return self.redirects.get(item_id, item_id)

    def drop_vanished_copies(self):
        present = {file.item_id for file in self.files.values() if file.present}
        self.files = {
            id: file for id, file in self.files.items() if file.present or file.item_id not in present
        }

    # Scans and hash jobs

    def plan(self):
        files, unreadable = [], set(self.unreadable)
        for path, (content, mtime) in self.disk.items():
            place = self.place(path)
            if place and place[0] not in self.offline:
                files.append(
                    FoundFile(
                        *place, self.size_of(content), mtime, media_type(path), self.clock + 60 * SECOND
                    )
                )
        filled = {file.folder_id for file in files}
        walked = [
            WalkedFolder(id, id not in filled, id in self.confirmed_empty)
            for id, folder in self.folders.items()
            if folder.active and id not in self.offline
        ]
        known = Known(self.folders.values(), self.items.values(), self.files.values())
        comparison = compare(known, Scan(walked, files, unreadable))
        hashes = {}
        for request in comparison.to_hash:
            path = f"{self.folders[request.place[0]].path}/{request.place[1]}"
            content, mtime = self.disk[path]
            assert (request.size, request.mtime_ns) == (self.size_of(content), mtime)
            hashes[request.place] = self.failures.get(path, digest(content))
        self.hash_count = len(hashes)
        return make_plan(comparison, hashes)

    def scan(self):
        plan = self.plan()
        self.apply(plan)
        if not plan.follow_up:
            for id, folder in self.folders.items():
                if id not in self.offline and id not in plan.empty_folders:
                    self.folders[id] = replace(folder, previous_path=None)
        return plan

    def merge(self, merge):
        survivor, merged = merge.survivor_id, merge.merged_id
        self.tags[survivor] |= self.tags.pop(merged)
        gone = self.items.pop(merged)
        kept = self.items[survivor]
        assert None in (kept.content_hash, gone.content_hash), "a merge of two different contents"
        self.items[survivor] = replace(kept, content_hash=kept.content_hash or gone.content_hash)
        for file in self.rows(merged):
            self.files[file.id] = replace(file, item_id=survivor)
        for old, target in self.redirects.items():
            if target == merged:
                self.redirects[old] = survivor
        self.redirects[merged] = survivor

    def apply(self, plan):
        was_missing = {id for id in self.items if self.is_missing(id)}
        before = dict(self.items)
        offline = {id for id, file in self.files.items() if file.present and file.folder_id in self.offline}
        item_at = {file.place: file.item_id for file in self.files.values() if file.present}
        for merge in plan.merges:
            self.merge(merge)
        for id, content_hash in plan.hashed.items():
            assert self.items[id].content_hash in (None, content_hash)
            self.items[id] = replace(self.items[id], content_hash=content_hash)
        for id, content_hash in plan.edited.items():
            item = self.items[id]
            self.items[id] = replace(item, content_hash=content_hash, revision=item.revision + 1)
        for file in plan.drop_files:
            del self.files[file.id]
        for file in plan.update_files:
            assert file.id in self.files
            self.files[file.id] = file
        for item_id, file in plan.new_files:
            self.add_file(item_id, file)
        assert all(new.copy_from is not None for new in plan.splits)
        assert all(new.copy_from is None for new in plan.new_items)
        for split in plan.splits:
            old = {self.resolve(item_at.get((file.folder_id, file.rel_path), 0)) for file in split.files}
            assert split.copy_from in old, "a split copies the tags of another path"
        for new in plan.splits + plan.new_items:
            id = self.new_id()
            self.items[id] = Item(id, new.media_type, new.content_hash, 1)
            self.tags[id] = set(self.tags[new.copy_from]) if new.copy_from else set()
            for file in new.files:
                self.add_file(id, file)
        assert all(self.files[id].present for id in offline), "a file in an offline folder changed"
        assert plan.affected_items <= before.keys()
        missing = {id for id in self.items if self.is_missing(id)}
        assert missing == (was_missing - plan.returned - self.redirects.keys()) | plan.missing

    def add_file(self, item_id, file):
        id = self.new_id()
        self.files[id] = File(id, item_id, file.folder_id, file.rel_path, file.size, file.mtime_ns, True)

    def holder(self, content_hash):
        return next((item.id for item in self.items.values() if item.content_hash == content_hash), None)

    def hash_item(self, item_id):
        """Runs one hash job, if the file on the disk is the one that the database knows."""
        file = primary_file(self.rows(item_id))
        content, mtime = self.disk.get(self.full_path(file), (0, 0))
        if file.folder_id in self.offline or (file.size, file.mtime_ns) != (self.size_of(content), mtime):
            return
        rows = self.items[item_id], file
        decision = finish_hash_job(rows, rows, self.holder(digest(content)))
        if isinstance(decision, Merge):
            self.merge(decision)
            self.drop_vanished_copies()
        elif decision is HashDecision.TAKE:
            self.items[item_id] = replace(self.items[item_id], content_hash=digest(content))

    def hash_all(self):
        for id in list(self.items):
            if id in self.items and self.items[id].content_hash is None and not self.is_missing(id):
                self.hash_item(id)

    def check(self):
        hashes = [item.content_hash for item in self.items.values() if item.content_hash is not None]
        assert len(hashes) == len(set(hashes)), "two items have the same hash"
        places = [file.place for file in self.files.values() if file.present]
        assert len(places) == len(set(places)), "two present files have the same path"
        rows = defaultdict(list)
        for file in self.files.values():
            rows[file.item_id].append(file.present)
        assert rows.keys() == self.items.keys(), "an item without a file, or a file without an item"
        for id, item in self.items.items():
            assert len(set(rows[id])) == 1, "a vanished copy was kept"
            assert item.content_hash is not None or len(rows[id]) == 1, "an unhashed item has two files"
        for old, target in self.redirects.items():
            assert old not in self.items, "a redirect from an existing item"
            assert target in self.items, "a redirect to another redirect"


def media_type(path):
    return "video" if path.endswith(".mp4") else "photo"


def library(*names, hashed=True):
    """A scanned library. The file /a/x has the tag "x"."""
    world = World()
    for name in names:
        world.write(f"/a/{name}")
    world.scan()
    if hashed:
        world.hash_all()
    for name in names:
        world.tag(f"/a/{name}", name)
    return world


def stack():
    """/a/x and /b/x are one item with the tag "x"."""
    world = library("x")
    world.copy("/a/x", "/b/x")
    world.scan()
    world.hash_all()
    assert world.at("/a/x") == world.at("/b/x")
    return world


def kinds(plan):
    return [issue.kind for issue in plan.issues]


def assert_unchanged(plan):
    assert not plan.affected_items
    assert not plan.splits + plan.new_items


# Row 1
@pytest.mark.parametrize("target", ["/a/sub/x", "/b/x"])
def test_move_keeps_item(target):
    world = library("x", "z")  # a folder that loses its last file looks like an unmounted disk
    item = world.at("/a/x")
    world.move("/a/x", target)
    plan = world.scan()
    world.check()
    assert world.at(target) == item
    assert world.tags_at(target) == "x"
    assert not plan.issues
    assert_unchanged(world.scan())


# Row 2
def test_rename_keeps_item():
    world = library("x", "y")
    item = world.at("/a/x")
    world.move("/a/x", "/a/renamed")
    world.scan()
    assert world.at("/a/renamed") == item
    assert world.items[item].revision == 1
    assert len(world.rows(item)) == 1


# Row 3
def test_copy_joins_stack():
    world = library("x")
    item = world.at("/a/x")
    world.copy("/a/x", "/b/x")
    world.scan()
    assert world.at("/b/x") != item  # not hashed yet
    world.hash_all()
    world.check()
    assert world.at("/b/x") == world.at("/a/x") == item
    assert primary_file(world.rows(item)).place == world.place("/a/x")


def test_copy_of_touched_original_joins_stack():
    world = library("x")
    item = world.at("/a/x")
    world.copy("/a/x", "/b/x")
    world.write("/a/x", world.disk["/a/x"][0])
    plan = world.scan()
    assert world.at("/a/x") == world.at("/b/x") == item
    assert world.items[item].revision == 1
    assert not plan.issues


# Row 4
@pytest.mark.parametrize("hashed", [True, False])
def test_edit_in_place_keeps_item(hashed):
    world = library("x", hashed=hashed)
    item = world.at("/a/x")
    world.write("/a/x")
    plan = world.scan()
    assert plan.edited == {item: digest(2)}
    assert world.at("/a/x") == item
    assert world.items[item].revision == 2
    assert len(world.items) == 1
    assert not plan.issues


# Row 5
def test_move_plus_edit_is_new_item():
    world = library("x")
    item = world.at("/a/x")
    del world.disk["/a/x"]
    world.write("/a/y")
    world.scan()
    assert world.at("/a/y") != item
    assert world.tags_at("/a/y") == ""
    assert world.is_missing(item)
    assert world.tags[item] == {"x"}


# Row 6
@pytest.mark.parametrize("target", ["/a/x", "/c/y"])
def test_delete_then_return_restores_item(target):
    world = library("x", "z")
    item = world.at("/a/x")
    file = world.disk.pop("/a/x")
    assert world.scan().missing == {item}
    assert world.is_missing(item)
    world.disk[target] = file
    plan = world.scan()
    world.check()
    assert plan.returned == {item}
    assert world.at(target) == item
    assert world.hash_count == (target != "/a/x")


# Row 7
def test_one_of_identical_copies_moved():
    world = stack()
    item = world.at("/a/x")
    world.write("/a/keep")
    world.move("/a/x", "/c/x")
    world.scan()
    world.check()
    assert world.at("/c/x") == world.at("/b/x") == item
    assert len(world.rows(item)) == 2


# Row 8
def test_all_identical_copies_moved():
    world = stack()
    item = world.at("/a/x")
    world.move("/a/x", "/c/1")
    world.move("/b/x", "/c/2")
    world.write("/a/keep")
    world.write("/b/keep")
    world.scan()
    world.check()
    assert world.at("/c/1") == world.at("/c/2") == item
    assert len(world.rows(item)) == 2


# Row 9
def test_swapped_names_follow_content():
    world = library("x", "y")
    x, y = world.at("/a/x"), world.at("/a/y")
    world.swap("/a/x", "/a/y")
    plan = world.scan()
    world.check()
    assert (world.at("/a/x"), world.at("/a/y")) == (y, x)
    assert (world.tags_at("/a/x"), world.tags_at("/a/y")) == ("y", "x")
    assert not plan.issues
    assert not plan.edited


# Rows 10 and 11
def slow_move(hashed, tags):
    world = library("x", "z")
    item = world.at("/a/x")
    world.copy("/a/x", "/b/x")
    world.scan()
    if tags:
        world.tag("/b/x", *tags)
    if hashed:
        world.hash_all()
    del world.disk["/a/x"]
    world.scan()
    world.check()
    assert world.at("/b/x") == item
    assert not any(world.is_missing(id) for id in world.items)
    return world


@pytest.mark.parametrize("hashed", [True, False])
def test_slow_move_keeps_item(hashed):
    assert slow_move(hashed, "").tags_at("/b/x") == "x"


@pytest.mark.parametrize("hashed", [True, False])
def test_slow_move_combines_tags(hashed):
    assert slow_move(hashed, "n").tags_at("/b/x") == "nx"


# Row 12
@pytest.mark.parametrize("age", [0, 5 * SECOND, 10 * SECOND])
def test_unsettled_file_is_deferred(age):
    world = library("x", "y")
    old = world.row("/a/x")
    now = world.clock + 10_000 * SECOND
    world.write("/a/x", mtime=now - age)
    world.write("/a/new", mtime=now - age)
    world.clock = now - 60 * SECOND  # plan() reads the files 60 seconds later
    plan = world.scan()
    assert plan.follow_up
    assert_unchanged(plan)
    assert not plan.issues
    assert world.row("/a/x") == old

    world.clock += SECOND * 11
    plan = world.scan()
    assert not plan.follow_up
    assert world.items[old.item_id].revision == 2
    assert world.at("/a/new")


def test_future_date_is_not_deferred():
    world = library("x")
    world.write("/a/new", mtime=world.clock + 10_000 * SECOND)
    plan = world.scan()
    assert not plan.follow_up
    assert world.at("/a/new")


def test_file_that_changes_while_it_is_hashed_is_deferred():
    world = library("x", "y")
    old = world.row("/a/x")
    world.write("/a/x")
    world.copy("/a/y", "/a/new")
    world.copy("/a/y", "/a/y")
    world.failures = {"/a/x": HashFailure.UNSETTLED, "/a/new": HashFailure.UNSETTLED}
    plan = world.scan()
    assert plan.follow_up
    assert world.row("/a/x") == old
    assert world.at("/a/new") is None
    assert not plan.issues


def test_file_that_cannot_be_read_does_not_change():
    world = library("x", "y")
    old = world.row("/a/x"), world.row("/a/y")
    world.write("/a/x")
    world.failures = {"/a/x": HashFailure.UNREADABLE}
    world.size_of = lambda content: 0 if content == 9 else 1000 + content
    world.write("/a/y", 9)
    world.write("/a/empty", 9)
    plan = world.scan()
    assert (world.row("/a/x"), world.row("/a/y")) == old
    assert sorted(kinds(plan)) == [IssueKind.EMPTY_FILE, IssueKind.EMPTY_FILE, IssueKind.UNREADABLE]
    assert not plan.follow_up
    assert_unchanged(plan)


# Row 13
def test_unavailable_folder_changes_nothing():
    world = library("x")
    world.offline = {world.folder("/a")}
    world.disk.clear()
    assert_unchanged(world.scan())
    assert world.at("/a/x")


# Row 14
def test_empty_mount_changes_nothing():
    world = library("x")
    world.disk.clear()
    plan = world.scan()
    assert plan.empty_folders == {world.folder("/a")}  # the other folders never had files
    assert_unchanged(plan)


def test_confirm_empty_marks_missing():
    world = library("x")
    item = world.at("/a/x")
    world.disk.clear()
    world.confirmed_empty = {world.folder("/a")}
    plan = world.scan()
    assert plan.missing == {item}
    assert not plan.empty_folders
    world.confirmed_empty = set()
    assert not world.scan().empty_folders  # it has no present files now


# Row 15
def test_unreadable_subfolder_changes_nothing():
    world = library("sub/x", "sub/deep/y", "subway")
    place = world.place("/a/sub")
    x, subway = world.at("/a/sub/x"), world.at("/a/subway")
    world.disk = {"/a/other": (77, 5)}
    world.unreadable = {place}
    plan = world.scan()
    assert world.at("/a/sub/x") == x
    assert world.at("/a/sub/deep/y")
    assert plan.missing == {subway}
    assert [(issue.kind, issue.place) for issue in plan.issues] == [(IssueKind.UNREADABLE, place)]


# Row 16
def test_reused_path_of_missing_item_is_new():
    world = library("x", "z")
    item = world.at("/a/x")
    del world.disk["/a/x"]
    world.scan()
    world.write("/a/x")
    world.scan()
    world.check()
    assert world.at("/a/x") != item
    assert world.tags_at("/a/x") == ""
    assert world.is_missing(item)


# Row 17
def test_move_while_source_offline():
    world = library("x", "z")
    item = world.at("/a/x")
    world.offline = {world.folder("/a")}
    world.move("/a/x", "/b/x")
    world.scan()
    world.hash_all()
    assert world.at("/b/x") == world.at("/a/x") == item
    world.offline = set()
    world.scan()
    world.check()
    assert world.at("/a/x") is None
    assert world.at("/b/x") == item


# Row 18
def test_unhashed_move_unique_match():
    world = library("x", "z", hashed=False)
    item = world.at("/a/x")
    world.move("/a/x", "/b/x")
    plan = world.scan()
    assert world.at("/b/x") == item
    assert plan.hashed == {item: digest(1)}
    assert world.items[item].revision == 1


def test_unhashed_move_ambiguous_is_new():
    world = World()
    world.size_of = lambda content: 7
    for name in "xyz":
        world.write(f"/a/{name}", mtime=5 if name != "z" else 6)
    world.scan()
    x, y = world.at("/a/x"), world.at("/a/y")
    world.tag("/a/x", "x")
    world.move("/a/x", "/b/x")
    world.move("/a/y", "/b/y")
    plan = world.scan()
    world.check()
    assert plan.missing == {x, y}
    assert world.tags_at("/b/x") == world.tags_at("/b/y") == ""
    assert world.tags[x] == {"x"}
    assert kinds(plan) == [IssueKind.AMBIGUOUS_MOVE] * 2


def test_same_size_and_time_with_known_hash_is_no_match():
    world = World()
    world.size_of = lambda content: 7
    world.write("/a/known", mtime=5)
    world.scan()
    world.hash_all()
    known = world.at("/a/known")
    world.write("/a/x", mtime=5)
    world.scan()
    x = world.at("/a/x")
    world.tag("/a/x", "x")
    del world.disk["/a/x"]
    world.disk["/b/copy"] = world.disk["/a/known"]
    world.scan()
    world.check()
    assert world.at("/b/copy") == known
    assert world.tags_at("/b/copy") == ""
    assert world.is_missing(x)
    assert world.items[x].content_hash is None


def test_unhashed_match_needs_same_media_type():
    world = library("x", "z", hashed=False)
    item = world.at("/a/x")
    world.move("/a/x", "/b/x.mp4")
    world.scan()
    assert world.at("/b/x.mp4") != item
    assert world.is_missing(item)


def test_two_unhashed_copies_moved_take_one_hash():
    world = library("x", "z", hashed=False)
    world.copy("/a/x", "/a/y")
    world.scan()
    x, y = world.at("/a/x"), world.at("/a/y")
    world.tag("/a/y", "y")
    world.move("/a/x", "/b/x")
    world.move("/a/y", "/b/y")
    world.scan()
    world.check()
    assert world.at("/b/x") == world.at("/b/y") == x
    assert world.tags_at("/b/x") == "x"
    assert world.is_missing(y)
    assert world.tags[y] == {"y"}


# Row 19
def test_unhashed_return_restores_item():
    world = library("x", "z", hashed=False)
    item = world.at("/a/x")
    file = world.disk.pop("/a/x")
    world.scan()
    assert world.is_missing(item)
    world.disk["/a/x"] = file
    plan = world.scan()
    assert world.at("/a/x") == item
    assert not plan.new_items
    assert world.hash_count == 0


def test_unhashed_return_while_hashed_copy_is_edited():
    world = library("x", "z", hashed=False)
    file = world.disk.pop("/a/x")
    world.scan()
    world.write("/b/x", file[0])
    world.scan()
    world.hash_all()
    world.tag("/b/x", "b")
    world.disk["/a/x"] = file
    world.write("/b/x")
    plan = world.scan()
    world.check()
    assert len(plan.merges) == 1
    assert world.tags_at("/a/x") == world.tags_at("/b/x") == "bx"
    assert world.at("/a/x") != world.at("/b/x")


# Row 20
@pytest.mark.parametrize("hashed", [True, False])
def test_backup_then_edit_splits(hashed):
    world = library("w", "x", hashed=hashed)
    item = world.at("/a/x")
    world.disk["/b/backup"] = world.disk["/a/x"]
    world.write("/a/x")
    plan = world.scan()
    world.check()
    assert world.at("/b/backup") == item
    assert world.at("/a/x") != item
    assert world.tags_at("/a/x") == world.tags_at("/b/backup") == "x"
    assert kinds(plan) == [IssueKind.REPLACED]
    assert plan.issues[0].place == world.place("/a/x")


def test_moved_file_replaced_by_new_photo():
    world = library("x")
    item = world.at("/a/x")
    world.move("/a/x", "/b/x")
    world.write("/a/x")
    plan = world.scan()
    assert world.at("/b/x") == item
    assert world.items[item].revision == 1
    assert world.tags_at("/a/x") == "x"
    assert kinds(plan) == [IssueKind.REPLACED]


def test_one_or_two_scans_same_result():
    results = []
    for scans in (1, 2):
        world = library("x")
        world.copy("/a/x", "/b/x")
        if scans == 2:
            world.scan()
            world.hash_all()
        item = world.at("/a/x")
        world.write("/a/x")
        plan = world.scan()
        assert kinds(plan) == [IssueKind.REPLACED] * (scans == 1)
        assert world.at("/b/x") == item != world.at("/a/x")
        results.append((world.tags_at("/a/x"), world.tags_at("/b/x"), len(world.items)))
    assert results[0] == results[1] == ("x", "x", 2)


# Row 21
def test_folder_renamed():
    # A folder's name is not an input, so a scan after a rename finds nothing to do.
    assert "name" not in Folder.__dataclass_fields__
    world = library("x")
    assert_unchanged(world.scan())
    assert world.hash_count == 0


def move_disk(world, source, target):
    for path in [path for path in world.disk if path.startswith(source + "/")]:
        world.move(path, target + path[len(source) :])


@pytest.mark.parametrize("hashed", [True, False])
@pytest.mark.parametrize(
    ("new_path", "moved", "found"),
    [
        ("/mnt", True, {"sub/x": "/mnt/sub/x", "y": "/mnt/y"}),  # the disk has another mount point
        ("/a/sub", False, {"sub/x": "/a/sub/x"}),  # narrower
        ("/", False, {"sub/x": "/a/sub/x", "y": "/a/y"}),  # wider, and the root
    ],
)
def test_folder_path_edited(hashed, new_path, moved, found):
    world = World("/a")
    world.write("/a/sub/x")
    world.write("/a/y")
    world.scan()
    if hashed:
        world.hash_all()
    before = {name: world.at(f"/a/{name}") for name in ("sub/x", "y")}
    if moved:
        move_disk(world, "/a", new_path)
    world.edit_path("/a", new_path)
    if new_path == "/":
        world.full_path = lambda file: f"/{file.rel_path}"
        world.place = lambda path: (world.folder("/"), path[1:])
    plan = world.scan()
    world.check()
    assert world.hash_count == 0
    assert not plan.new_items
    assert {name: world.at(path) for name, path in found.items()} == {name: before[name] for name in found}
    assert plan.missing == {before[name] for name in before.keys() - found.keys()}


@pytest.mark.parametrize("remove", [True, False])
def test_folder_split(remove):
    world = World("/p")
    world.write("/p/a/x")
    world.write("/p/b/y")
    world.scan()
    x, y = world.at("/p/a/x"), world.at("/p/b/y")
    if remove:
        world.remove_folder("/p")
        world.add_folder("/p/a")
    else:
        world.edit_path("/p", "/p/a")
    world.add_folder("/p/b")
    world.scan()
    world.check()
    assert (world.at("/p/a/x"), world.at("/p/b/y")) == (x, y)
    assert world.hash_count == 0
    assert len(world.items) == 2


def test_folder_removed_then_restored():
    world = library("x", "y", hashed=False)
    world.copy("/a/y", "/b/y")
    world.scan()
    world.hash_all()
    x, y = world.at("/a/x"), world.at("/a/y")
    world.remove_folder("/a")
    assert world.is_missing(x)
    assert not world.is_missing(y)
    assert_unchanged(world.scan())
    world.add_folder("/a")
    plan = world.scan()
    assert plan.returned == {x}
    assert world.at("/a/x") == x
    assert world.tags_at("/a/x") == "x"
    world.hash_all()
    world.check()
    assert world.at("/a/y") == world.at("/b/y") == y


def test_path_edit_does_not_match_by_name():
    world = library("x")
    item = world.at("/a/x")
    world.write("/other/x")
    world.edit_path("/a", "/other")
    world.scan()
    world.check()
    assert world.at("/other/x") != item
    assert world.tags_at("/other/x") == ""
    assert world.is_missing(item)
    world.write("/other/x")  # after the first complete scan, this is an edit again
    assert world.scan().edited


# Row 22
def test_nested_unmount_and_remount_with_copy():
    world = library("disk/x", "disk/y", "z")
    x, y = world.at("/a/disk/x"), world.at("/a/disk/y")
    world.copy("/a/disk/x", "/b/x")
    world.scan()
    world.hash_all()
    unmounted = {path: world.disk.pop(path) for path in ("/a/disk/x", "/a/disk/y")}
    assert world.scan().missing == {y}
    assert world.at("/b/x") == x
    world.disk |= unmounted
    world.scan()
    world.hash_all()
    world.check()
    assert world.at("/a/disk/x") == world.at("/b/x") == x
    assert world.at("/a/disk/y") == y


# Row 23
@pytest.mark.parametrize("second_deleted", [False, True])
def test_shifted_sequence_with_new_first_file(second_deleted):
    world = library("1", "2", "3")
    first, second, third = (world.at(f"/a/{name}") for name in "123")
    if not second_deleted:
        world.move("/a/3", "/a/4")
        world.move("/a/2", "/a/3")
    world.move("/a/1", "/a/2")
    world.write("/a/1")
    plan = world.scan()
    world.check()
    assert world.at("/a/2") == first
    assert world.at("/a/1") not in (first, second, third)
    assert world.tags_at("/a/1") == "1"
    assert IssueKind.REPLACED in kinds(plan)
    if second_deleted:
        assert plan.missing == {second}
        assert world.at("/a/3") == third
    else:
        assert (world.at("/a/3"), world.at("/a/4")) == (second, third)


# Row 24
def test_copy_over_file_marks_overwritten_missing():
    world = library("x", "y")
    x, y = world.at("/a/x"), world.at("/a/y")
    world.copy("/a/x", "/a/y")
    plan = world.scan()
    world.check()
    assert world.at("/a/y") == world.at("/a/x") == x
    assert world.tags_at("/a/y") == "x"
    assert plan.missing == {y}
    assert world.tags[y] == {"y"}
    assert [(issue.kind, issue.item_id) for issue in plan.issues] == [(IssueKind.OVERWRITTEN, y)]


def test_overwritten_content_returns_with_its_tags():
    world = library("x", "y")
    y = world.at("/a/y")
    content = world.disk["/a/y"][0]
    world.copy("/a/x", "/a/y")
    world.scan()
    world.write("/c/restored", content)
    world.scan()
    world.check()
    assert world.at("/c/restored") == y
    assert world.tags_at("/c/restored") == "y"


# Row 25
def test_move_over_file_marks_overwritten_missing():
    world = library("x", "y")
    x, y = world.at("/a/x"), world.at("/a/y")
    world.move("/a/x", "/a/y")
    plan = world.scan()
    world.check()
    assert world.at("/a/y") == x
    assert world.tags_at("/a/y") == "x"
    assert plan.missing == {y}
    assert kinds(plan) == [IssueKind.OVERWRITTEN]


def test_stacked_move_over_file():
    world = library("x", "y")
    x, y = world.at("/a/x"), world.at("/a/y")
    world.copy("/a/x", "/b/x")
    world.scan()
    world.hash_all()
    world.move("/b/x", "/a/y")
    world.write("/b/keep")
    plan = world.scan()
    world.check()
    assert world.at("/a/x") == world.at("/a/y") == x
    assert plan.missing == {y}
    assert not plan.merges


# Row 26
def test_edited_copy_splits():
    world = stack()
    item = world.at("/a/x")
    world.write("/b/x")
    plan = world.scan()
    world.check()
    assert world.at("/a/x") == item
    assert world.at("/b/x") != item
    assert world.tags_at("/b/x") == "x"
    assert not plan.issues


def test_all_copies_edited_differently():
    world = stack()
    item = world.at("/a/x")
    world.write("/a/x")
    world.write("/b/x")
    world.scan()
    world.check()
    assert world.at("/a/x") == item  # the lowest file id
    assert world.items[item].revision == 2
    assert world.at("/b/x") != item
    assert world.tags_at("/b/x") == "x"


# Row 27
def test_split_and_return_five_times():
    world = stack()
    item = world.at("/a/x")
    shared = world.disk["/a/x"][0]
    for turn in range(5):
        world.write("/b/x")
        edited_content = world.disk["/b/x"][0]
        world.scan()
        edited = world.at("/b/x")
        assert edited != item
        world.tag("/b/x", str(turn))
        world.write("/b/x", shared)
        world.scan()
        world.check()
        assert world.at("/b/x") == item
        assert world.tags_at("/b/x") == "x"
        assert world.is_missing(edited)
        assert world.tags[edited] == {"x", str(turn)}
    world.write("/c/again", edited_content)
    world.scan()
    assert world.at("/c/again") == edited


# Row 28
@pytest.mark.parametrize("scans", [1, 2])
def test_edits_that_converge(scans):
    world = library("x", "y")
    x, y = world.at("/a/x"), world.at("/a/y")
    first, second = ("/a/x", "/a/y") if scans == 1 else ("/a/y", "/a/x")
    world.write(first, 9)
    if scans == 2:
        world.scan()
    world.write(second, 9)
    plan = world.scan()
    world.check()
    winner, loser = (x, y) if scans == 1 else (y, x)
    assert world.at("/a/x") == world.at("/a/y") == winner
    assert plan.missing == {loser}
    assert world.tags[winner] != world.tags[loser]
    assert kinds(plan) == [IssueKind.OVERWRITTEN]


# Row 29
def test_hash_result_merges_items():
    item = Item(7, "photo", None, 1)
    file = File(3, 7, 1, "x", 10, 20, True)
    started = item, file
    assert finish_hash_job(started, started, None) is HashDecision.TAKE
    assert finish_hash_job(started, started, 2) == Merge(survivor_id=2, merged_id=7)
    assert finish_hash_job(started, started, 9) == Merge(survivor_id=7, merged_id=9)
    for current in [
        None,
        (replace(item, revision=2), file),
        (replace(item, content_hash=b"h"), file),
        (item, replace(file, size=11)),
        (item, replace(file, mtime_ns=21)),
        (item, replace(file, rel_path="y")),
        (item, replace(file, present=False)),
    ]:
        assert finish_hash_job(started, current, 2) is HashDecision.DISCARD

    # An unhashed item with a lower id than the missing item that holds its content.
    world = library("x", "z")
    old = world.at("/a/x")
    content = world.disk.pop("/a/x")[0]
    world.scan()
    world.write("/b/x", content)
    world.size_of = lambda content: 5  # the new size hides the content from the scan
    world.write("/a/z", world.disk["/a/z"][0])
    world.scan()
    world.hash_all()
    world.check()
    assert world.at("/b/x") == old
    assert world.tags_at("/b/x") == "x"


def test_missing_hash_result_is_an_error():
    world = library("x")
    world.write("/a/x")
    known = Known(world.folders.values(), world.items.values(), world.files.values())
    walked = [WalkedFolder(world.folder("/a"))]
    found = [FoundFile(*world.place("/a/x"), 5, 5, "photo", 100 * SECOND)]
    with pytest.raises(ValueError, match="no hash result"):
        make_plan(compare(known, Scan(walked, found)), {})


def test_large_unchanged_library_is_fast():
    files = [File(i, i % 100_000, 1, f"{i % 400}/IMG_{i}.jpg", i, i, True) for i in range(160_000)]
    items = [Item(i, "photo", digest(i), 1) for i in range(100_000)]
    found = [FoundFile(1, file.rel_path, file.size, file.mtime_ns, "photo", 10**18) for file in files[1:]]
    started = time.perf_counter()
    comparison = compare(Known([Folder(1, "/a")], items, files), Scan([WalkedFolder(1)], found))
    plan = make_plan(comparison, {})
    assert time.perf_counter() - started < 5  # about 0.2 seconds. This only catches a quadratic step.
    assert [file.id for file in plan.drop_files] == [0]


# Random sequences

WEIGHTS = {
    "new": 1,
    "edit": 2,
    "move": 3,
    "copy": 3,
    "delete": 1,
    "swap": 1,
    "old": 1,  # content that existed before appears at a path
    "overwrite": 1,
    "offline": 1,
    "folder": 1,
    "path": 1,
    "tag": 4,
    "untag": 1,
    "hash": 1,
    "scan": 3,
}


def run_sequence(seed, *, distinct, eager):
    """Runs 60 random steps, and checks the library after every scan and hash job.

    distinct: all files have different times, and a size belongs to few contents. Otherwise many
    different files have an equal size and time, where a match without a hash can be wrong.
    eager: a scan and all hashes follow every change.
    """
    rng = random.Random(seed)
    world = World()
    world.size_of = lambda content: 1 + content % 5
    names = [(root, name) for root in "abc" for name in "1234"]
    paths = dict.fromkeys("abc")  # root -> the path of its folder
    for root in paths:
        paths[root] = f"/{root}"
    removed = set()
    history = []
    own_tags = defaultdict(set)  # hash -> the tags that its item has
    content_of = {}  # (item, revision) -> hash
    comparisons = 0
    queue = []

    def new_time():
        world.clock += 60 * SECOND
        return rng.randint(1, 3) if not distinct and rng.random() < 0.5 else world.clock

    for step in range(60):
        operation = queue.pop() if queue else rng.choices([*WEIGHTS], [*WEIGHTS.values()])[0]
        if eager and not queue and operation not in ("scan", "hash"):
            queue = ["hash", "scan"]
        root, name = rng.choice(names)
        target = f"{paths[root]}/{name}"
        folder_ids = {world.place(f"{path}/")[0]: r for r, path in paths.items() if r not in removed}
        offline_roots = {folder_ids[id] for id in world.offline}
        online = sorted(
            path for path in world.disk if not any(path.startswith(paths[r] + "/") for r in offline_roots)
        )
        if operation in ("new", "move", "copy", "old", "overwrite") and root in offline_roots:
            continue

        if operation == "new" and target not in world.disk:
            world.write(target, mtime=new_time())
            history.append(world.contents)
        elif operation == "edit" and online:
            world.write(rng.choice(online), mtime=new_time())
            history.append(world.contents)
        elif operation == "old" and history:
            world.write(target, rng.choice(history), new_time())
        elif operation in ("move", "copy", "overwrite") and online:
            source = rng.choice(online)
            if operation == "overwrite":
                target = rng.choice(online)
            if source != target:
                if operation == "move":
                    world.move(source, target)
                elif rng.random() < 0.5:
                    world.write(target, world.disk[source][0], new_time())
                elif not distinct:  # a copy that keeps the time
                    world.disk[target] = world.disk[source]
        elif operation == "delete" and online:
            del world.disk[rng.choice(online)]
        elif operation == "swap" and len(online) > 1:
            world.swap(*rng.sample(online, 2))
        elif operation == "offline" and root not in removed:
            world.offline ^= {world.folder(paths[root])}
        elif operation == "folder":
            if root in removed:
                world.add_folder(paths[root])
                removed.discard(root)
            else:
                world.offline.discard(world.folder(paths[root]))
                world.remove_folder(paths[root])
                removed.add(root)
            world.check()
        elif operation == "path" and root not in removed:
            # The disk gets another mount point. A path is never used again for another disk.
            new_path = f"/{root}{step}"
            world.edit_path(paths[root], new_path)
            move_disk(world, paths[root], new_path)
            paths[root] = new_path
        elif operation == "tag" and world.items:
            id = world.resolve(rng.choice([*world.items, *world.redirects]))
            world.tags[id].add(step)
            if world.items[id].content_hash is None and not world.is_missing(id) and rng.random() < 0.5:
                world.hash_item(id)  # a tag gives the hash job a high priority
        elif operation == "untag" and world.items:
            id = rng.choice(list(world.items))
            if world.tags[id]:
                tag = world.tags[id].pop()
                own_tags[world.items[id].content_hash].discard(tag)
        elif operation in ("hash", "scan"):
            items, tags = dict(world.items), {id: set(tags) for id, tags in world.tags.items()}
            if operation == "hash":
                world.hash_all()
            else:
                world.confirmed_empty = set(world.folders) if distinct else set()
                world.scan()
            world.check()

            gained = defaultdict(set)
            for id in items:
                survivor = world.resolve(id)
                assert tags[id] <= world.tags[survivor], f"item {id} lost a tag"
                if survivor != id:
                    gained[survivor] |= tags[id]
            for id, item in items.items():
                if item.content_hash is None or id not in world.items:
                    continue
                if world.items[id].content_hash == item.content_hash:
                    assert world.tags[id] <= tags[id] | gained[id], "tags came from another content"
                else:
                    own_tags.pop(item.content_hash, None)  # an edit in place takes the item with it

            if operation == "scan" and distinct:
                comparisons += check_against_disk(world, own_tags)
        if distinct:
            for item in world.items.values():
                if item.content_hash is not None:
                    key = item.id, item.revision
                    assert content_of.setdefault(key, item.content_hash) == item.content_hash
        for id, item in world.items.items():
            if item.content_hash is not None:
                own_tags[item.content_hash] |= world.tags[id]
    return comparisons


def check_against_disk(world, own_tags):
    """Compares a library that was just scanned with the disk. Returns the number of compared tags."""
    visible = {}
    for path, (content, _) in world.disk.items():
        place = world.place(path)
        if place and place[0] not in world.offline:
            visible[place] = path, content
    present = {file.place for file in world.files.values() if file.present}
    assert visible.keys() == {place for place in present if place[0] not in world.offline}
    assert_unchanged(world.plan())

    world = copy.copy(world)
    for name in ("items", "files", "redirects"):
        setattr(world, name, dict(getattr(world, name)))
    world.tags = {id: set(tags) for id, tags in world.tags.items()}
    world.hash_all()
    world.check()
    item_of = {}
    comparisons = 0
    for path, content in visible.values():
        id = world.at(path)
        assert world.items[id].content_hash == digest(content)
        assert item_of.setdefault(content, id) == id, "one content is two items"
        if own := own_tags.get(digest(content)):
            assert own <= world.tags[id], "present content does not show its own tags"
            comparisons += 1
    return comparisons


def test_random_sequences_lose_no_tag():
    comparisons = 0
    for seed in range(800):
        for distinct in (True, False):
            for eager in (True, False):
                try:
                    comparisons += run_sequence(seed, distinct=distinct, eager=eager)
                except AssertionError as error:
                    error.add_note(f"{seed=} {distinct=} {eager=}")
                    raise
    assert comparisons > 3_000


def test_new_files_with_one_unknown_content_are_one_item():
    # Their size equals that of a vanished file, so the scan hashes them.
    world = library("x", "z")
    world.size_of = lambda content: 1001
    del world.disk["/a/x"]
    world.write("/b/1", 50)
    world.write("/b/2", 50)
    plan = world.plan()
    assert [type(new) for new in plan.new_items] == [NewItem]
    assert len(plan.new_items[0].files) == 2
