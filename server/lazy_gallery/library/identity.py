"""Decides which item each file belongs to. Pure functions: no files, no database, no clock.

An item is one piece of content. All files with that content belong to it, and tags follow the
content, not the path. Two items never have the same hash, and an item without a hash has exactly
one file. Section 4 of the plan has the full rules.

For library/scan.py
-------------------
1. Read `Known` from the database and walk the folders into a `Scan`. Use one read transaction for
   all of `Known`. Rows of a removed folder must already have `present = False`.
2. Call `compare(known, scan)`. Hash every file in `to_hash`, outside a transaction. Check the size
   and time of each file before and after you read it. If they differ from the request, the result is
   `HashFailure.UNSETTLED`. If the file cannot be read, it is `HashFailure.UNREADABLE`.
3. Call `make_plan(comparison, hashes)`. The plan holds no tags or albums, because they can change
   until the plan is applied. Read them inside the transaction.
4. In one transaction, check that the folders and `plan.affected_items` with their files still match
   `Known`. If they do not, start again. Then apply the plan in this order:
   a. `merges`: move the tags, albums and all files of the merged item to the survivor. All other
      parts of the plan use only surviving ids.
   b. Set `present = 0` on the rows in `update_files` and `content_hash = NULL` on the items in
      `hashed` and `edited`. Delete `drop_files`. This prevents conflicts in the unique indexes.
   c. Write `hashed`, `edited`, `update_files`, `new_files` and `splits`. A split copies the tags and
      albums of `copy_from`. An item in `edited` gets `revision + 1` and new metadata.
   d. Set `missing_since` for `missing` and clear it for `returned`. Choose the primary file of every
      affected item again with `primary_file`.
5. Add `new_items` in batches. No existing item depends on them.
6. If `follow_up` is true, scan again 30 seconds later. Clear `previous_path` only for a folder that
   was walked and is not in `empty_folders`, and only when `follow_up` is false.

For the hash job
----------------
Read the item and its file, hash the file, and check its size and time as in step 2. Then read both
rows again inside the write transaction and call `finish_hash_job`. After a merge, delete the
survivor's rows with `present = 0`, clear its `missing_since` and choose its primary file again. Items
merge only there and in `plan.merges`.
"""

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from enum import Enum, StrEnum

SETTLE_NS = 10 * 1_000_000_000

type Place = tuple[int, str]  # folder id, relative path


@dataclass(frozen=True, slots=True)
class Folder:
    id: int
    path: str
    previous_path: str | None = None  # set from a change of the path until the next complete scan
    active: bool = True


@dataclass(frozen=True, slots=True)
class Item:
    id: int
    media_type: str
    content_hash: bytes | None
    revision: int


@dataclass(frozen=True, slots=True)
class File:
    id: int
    item_id: int
    folder_id: int
    rel_path: str
    size: int
    mtime_ns: int
    present: bool

    @property
    def place(self) -> Place:
        return self.folder_id, self.rel_path


@dataclass(frozen=True, slots=True)
class Known:
    """The state in the database, with removed folders and missing files."""

    folders: Collection[Folder]
    items: Collection[Item]
    files: Collection[File]


@dataclass(frozen=True, slots=True)
class FoundFile:
    folder_id: int
    rel_path: str
    size: int
    mtime_ns: int
    media_type: str
    seen_ns: int  # the clock when the scan read size and mtime_ns

    @property
    def place(self) -> Place:
        return self.folder_id, self.rel_path


@dataclass(frozen=True, slots=True)
class WalkedFolder:
    id: int
    empty: bool = False  # no entry of any kind, as in the mount point of an unmounted disk
    confirmed_empty: bool = False  # the user said that the folder is really empty


@dataclass(frozen=True, slots=True)
class Scan:
    folders: Collection[WalkedFolder]  # a folder that is not listed here counts as unavailable
    files: Collection[FoundFile]
    unreadable: Collection[Place] = ()  # files, and subfolders with everything below them


@dataclass(frozen=True, slots=True)
class HashRequest:
    place: Place
    size: int
    mtime_ns: int


class HashFailure(Enum):
    UNSETTLED = "unsettled"
    UNREADABLE = "unreadable"


class IssueKind(StrEnum):
    UNREADABLE = "unreadable"
    EMPTY_FILE = "empty_file"
    AMBIGUOUS_MOVE = "ambiguous_move"  # the item stays missing, a new file could be its file
    OVERWRITTEN = "overwritten"  # the item is missing, its path now holds another item's content
    REPLACED = "replaced"  # the item moved, and new content at its old path got a copy of its tags


@dataclass(frozen=True, slots=True)
class Issue:
    kind: IssueKind
    place: Place
    item_id: int | None = None


@dataclass(frozen=True, slots=True)
class Merge:
    """The survivor gets everything of the merged item. Both hold the same content."""

    survivor_id: int
    merged_id: int


@dataclass(frozen=True, slots=True)
class NewFile:
    folder_id: int
    rel_path: str
    size: int
    mtime_ns: int


@dataclass(frozen=True, slots=True)
class NewItem:
    media_type: str
    content_hash: bytes | None
    files: tuple[NewFile, ...]
    copy_from: int | None = None  # the item whose tags and albums are copied


@dataclass(frozen=True, slots=True)
class Plan:
    merges: tuple[Merge, ...]
    hashed: Mapping[int, bytes]  # items that get their first hash; the revision stays
    edited: Mapping[int, bytes]  # items with new content; the revision rises
    update_files: tuple[File, ...]  # the new values of existing rows
    drop_files: tuple[File, ...]  # the old values of the rows to delete
    new_files: tuple[tuple[int, NewFile], ...]  # item id and its additional file
    splits: tuple[NewItem, ...]  # new items with copy_from
    new_items: tuple[NewItem, ...]  # new items that have nothing to do with an existing item
    missing: frozenset[int]  # items that lose their last present file
    returned: frozenset[int]  # items with a present file that must not be marked missing any longer
    issues: tuple[Issue, ...]
    empty_folders: frozenset[int]  # walked, but treated as an unmounted disk
    follow_up: bool

    @property
    def affected_items(self) -> frozenset[int]:
        """Every existing item that the plan reads or changes."""
        ids = {id for merge in self.merges for id in (merge.survivor_id, merge.merged_id)}
        ids |= self.hashed.keys() | self.edited.keys() | self.missing | self.returned
        ids |= {file.item_id for file in self.update_files + self.drop_files}
        ids |= {item_id for item_id, _ in self.new_files}
        ids |= {split.copy_from for split in self.splits if split.copy_from is not None}
        return frozenset(ids)


@dataclass(frozen=True, slots=True)
class Comparison:
    """The result of the first phase. A caller needs only `to_hash`."""

    to_hash: tuple[HashRequest, ...]
    known: Known
    scan: Scan
    items: Mapping[int, Item]
    kept: Mapping[Place, File]  # present and unchanged, or not checked
    relocated: tuple[tuple[File, Place], ...]  # the kept files whose row changes
    unhashed: Mapping[Place, File]  # the kept files to hash
    changed: Mapping[Place, tuple[File, FoundFile]]
    new: Mapping[Place, FoundFile]
    vanished: tuple[File, ...]
    missing: tuple[File, ...]  # rows that were not present before and did not return
    issues: tuple[Issue, ...]
    empty_folders: frozenset[int]
    follow_up: bool


def compare(known: Known, scan: Scan) -> Comparison:
    """Sorts the files, and says which of them must be hashed now."""
    return _compare(known, scan, {})


def _compare(known: Known, scan: Scan, failures: Mapping[Place, HashFailure]) -> Comparison:
    folders = {folder.id: folder for folder in known.folders}
    items = {item.id: item for item in known.items}
    walked = {folder.id for folder in scan.folders}
    empty = {folder.id for folder in scan.folders if folder.empty and not folder.confirmed_empty}
    if empty:
        empty &= {file.folder_id for file in known.files if file.present}
        walked -= empty

    # Files that keep their old state, because this scan cannot tell what they hold.
    unreadable = set(scan.unreadable)
    unsettled: set[Place] = set()
    empty_files: set[Place] = set()
    for place, failure in failures.items():
        (unsettled if failure is HashFailure.UNSETTLED else unreadable).add(place)

    def is_unreadable(place: Place) -> bool:
        folder_id, path = place
        while path:
            if (folder_id, path) in unreadable:
                return True
            path = path.rpartition("/")[0]
        return False

    def is_held(place: Place) -> bool:
        return (
            place[0] not in walked
            or place in unsettled
            or place in empty_files
            or bool(unreadable and is_unreadable(place))
        )

    found: dict[Place, FoundFile] = {}
    for file in scan.files:
        place = file.place
        if file.folder_id not in walked or (unreadable and is_unreadable(place)):
            continue
        if 0 <= file.seen_ns - file.mtime_ns <= SETTLE_NS:
            unsettled.add(place)
        elif file.size == 0:
            empty_files.add(place)
        elif place not in unsettled:
            found[place] = file

    kept: dict[Place, File] = {}
    changed: dict[Place, tuple[File, FoundFile]] = {}
    vanished: list[File] = []
    missing: list[File] = []
    repathed: list[File] = []  # files in a folder whose path was changed
    for file in known.files:
        place = file.place
        if not file.present:
            missing.append(file)
        elif folders[file.folder_id].previous_path is not None:
            repathed.append(file)
        elif (now := found.get(place)) is not None:
            del found[place]
            if now.size == file.size and now.mtime_ns == file.mtime_ns:
                kept[place] = file
            else:
                changed[place] = file, now
        elif is_held(place):
            kept[place] = file
        else:
            vanished.append(file)

    roots = [(folder.path.rstrip("/") + "/", folder.id) for folder in folders.values() if folder.active]

    def same_full_path(file: File) -> Place | None:
        folder = folders[file.folder_id]
        path = f"{(folder.previous_path or folder.path).rstrip('/')}/{file.rel_path}"
        return next(((id, path[len(root) :]) for root, id in roots if path.startswith(root)), None)

    relocated: list[tuple[File, Place]] = []

    def find(files: list[File], where: Callable[[File], Place | None]) -> list[File]:
        """Keeps the files that are at the given place, and returns the others."""
        rest = []
        for file in files:
            place = where(file)
            now = found.get(place) if place else None
            if place is None or place in kept:
                rest.append(file)
            elif (now and now.size == file.size and now.mtime_ns == file.mtime_ns) or (
                file.present and is_held(place)
            ):
                found.pop(place, None)
                kept[place] = file
                if not file.present or place != file.place:
                    relocated.append((file, place))
            else:
                rest.append(file)
        return rest

    vanished += find(find(repathed, same_full_path), lambda file: file.place)
    missing.sort(key=lambda file: -file.id)  # the newest row first, if several had the same path
    missing = find(find(missing, same_full_path), lambda file: file.place)

    gone_sizes = {file.size for file in vanished} | {file.size for file, _ in changed.values()}
    lost_sizes = gone_sizes | {file.size for file in missing}
    unhashed = {
        place: file
        for place, file in kept.items()
        if file.size in gone_sizes and items[file.item_id].content_hash is None and not is_held(place)
    }
    to_hash = [HashRequest(place, now.size, now.mtime_ns) for place, (_, now) in changed.items()]
    to_hash += [
        HashRequest(place, now.size, now.mtime_ns) for place, now in found.items() if now.size in lost_sizes
    ]
    to_hash += [HashRequest(place, file.size, file.mtime_ns) for place, file in unhashed.items()]
    return Comparison(
        to_hash=tuple(to_hash),
        known=known,
        scan=scan,
        items=items,
        kept=kept,
        relocated=tuple(relocated),
        unhashed=unhashed,
        changed=changed,
        new=found,
        vanished=tuple(vanished),
        missing=tuple(missing),
        issues=tuple(
            [Issue(IssueKind.UNREADABLE, place) for place in sorted(unreadable)]
            + [Issue(IssueKind.EMPTY_FILE, place) for place in sorted(empty_files)]
        ),
        empty_folders=frozenset(empty),
        follow_up=bool(unsettled),
    )


def make_plan(comparison: Comparison, hashes: Mapping[Place, bytes | HashFailure]) -> Plan:
    """Returns the changes to the database. `hashes` has one entry for each file in `to_hash`."""
    if absent := [request.place for request in comparison.to_hash if request.place not in hashes]:
        raise ValueError(f"no hash result for {absent}")
    c = comparison
    if failures := {place: hash for place, hash in hashes.items() if isinstance(hash, HashFailure)}:
        c = _compare(c.known, c.scan, failures)
    hash_at = {place: hash for place, hash in hashes.items() if isinstance(hash, bytes)}
    issues = list(c.issues)

    holder = {item.content_hash: item.id for item in c.items.values() if item.content_hash is not None}
    hashed: dict[int, bytes] = {}
    merges: list[Merge] = []
    survivor_of: dict[int, int] = {}

    # Present files without a hash: the same as a finished hash job. In this order the lowest id
    # survives at once, so no survivor is merged again.
    for place, file in sorted(c.unhashed.items(), key=lambda entry: entry[1].item_id):
        if place not in hash_at:
            continue
        hash, id = hash_at[place], file.item_id
        if hash in holder:
            merge = _merge(id, holder[hash])
            merges.append(merge)
            survivor_of[merge.merged_id] = merge.survivor_id
            id = merge.survivor_id
        if c.items[id].content_hash is None:
            hashed[id] = hash
        holder[hash] = id

    def owner(file: File) -> int:
        return survivor_of.get(file.item_id, file.item_id)

    update_files = [
        replace(file, item_id=owner(file), folder_id=folder_id, rel_path=rel_path, present=True)
        for file, (folder_id, rel_path) in c.relocated
    ]
    with_kept_file = {owner(file) for file in c.kept.values()}

    changed: dict[Place, tuple[File, FoundFile]] = {}
    for place, (file, now) in c.changed.items():
        if c.items[file.item_id].content_hash == hash_at[place]:  # only the time is different
            update_files.append(_updated(file, owner(file), now))
            with_kept_file.add(owner(file))
        else:
            changed[place] = file, now
    old_rows = [*c.vanished, *(file for file, _ in changed.values())]

    arrived = {place: now for place, (_, now) in changed.items()}
    arrived |= {place: now for place, now in c.new.items() if place in hash_at}
    places_of: dict[bytes, list[Place]] = defaultdict(list)
    for place in sorted(arrived):
        places_of[hash_at[place]].append(place)

    # An item that never got a hash takes the hash of new content with its size, time and type.
    candidates: dict[tuple[int, int, str], list[File]] = defaultdict(list)
    for file in sorted([*old_rows, *c.missing], key=lambda file: file.item_id):
        item = c.items[file.item_id]
        if item.content_hash is None:
            candidates[file.size, file.mtime_ns, item.media_type].append(file)
    unknown: dict[tuple[int, int, str], set[bytes]] = defaultdict(set)
    for place, now in arrived.items():
        if hash_at[place] not in holder:
            unknown[now.size, now.mtime_ns, now.media_type].add(hash_at[place])
    for key, files in candidates.items():
        if key not in unknown:
            continue
        hash = min(unknown[key])
        if len(files) == len(unknown[key]) == 1 and hash not in holder:
            hashed[files[0].item_id] = hash
            holder[hash] = files[0].item_id
        else:
            issues += [Issue(IssueKind.AMBIGUOUS_MOVE, file.place, file.item_id) for file in files]

    # Items whose old content still exists. All others can be edited in place: one item for each
    # new content, and one new content for each item.
    remaining = with_kept_file | {holder[hash] for hash in places_of if hash in holder}
    edited: dict[int, bytes] = {}
    for place, (file, _) in sorted(changed.items(), key=lambda entry: entry[1][0].id):
        hash = hash_at[place]
        if hash not in holder and owner(file) not in remaining and owner(file) not in edited:
            edited[owner(file)] = hash
            holder[hash] = owner(file)

    new_files: list[tuple[int, NewFile]] = []
    splits: list[NewItem] = []
    new_items = [_new_item([now], None) for place, now in c.new.items() if place not in hash_at]
    reused: set[int] = set()
    for hash, places in places_of.items():
        if hash in holder:
            for place in places:
                file = changed[place][0] if place in changed else None
                if file and owner(file) == holder[hash]:
                    update_files.append(_updated(file, holder[hash], arrived[place]))
                    reused.add(file.id)
                else:
                    new_files.append((holder[hash], _new_file(arrived[place])))
            continue
        item = _new_item([arrived[place] for place in places], hash)
        sources = [changed[place][0] for place in places if place in changed]
        if not sources:
            new_items.append(item)
            continue
        first = min(sources, key=lambda file: file.id)
        splits.append(replace(item, copy_from=owner(first)))
        if owner(first) in remaining - with_kept_file:
            issues.append(Issue(IssueKind.REPLACED, first.place, owner(first)))

    # Rows of files that are gone stay only while their item has no present file.
    present = remaining | edited.keys()
    old_rows = [file for file in old_rows if file.id not in reused]
    lost = [file for file in old_rows if owner(file) not in present]
    update_files += [replace(file, present=False) for file in lost]
    issues += [
        Issue(IssueKind.OVERWRITTEN, file.place, owner(file)) for file in lost if file.place in changed
    ]
    was_missing = {owner(file) for file in c.missing} | {
        owner(file) for file, _ in c.relocated if not file.present
    }
    return Plan(
        merges=tuple(merges),
        hashed=hashed,
        edited=edited,
        update_files=tuple(update_files),
        drop_files=tuple(file for file in [*old_rows, *c.missing] if owner(file) in present),
        new_files=tuple(new_files),
        splits=tuple(splits),
        new_items=tuple(new_items),
        missing=frozenset(owner(file) for file in lost),
        returned=frozenset(was_missing & present),
        issues=tuple(issues),
        empty_folders=c.empty_folders,
        follow_up=c.follow_up,
    )


class HashDecision(Enum):
    TAKE = "take"  # the item gets the hash
    DISCARD = "discard"


def finish_hash_job(
    started: tuple[Item, File], current: tuple[Item, File] | None, holder_id: int | None
) -> HashDecision | Merge:
    """Decides what to do with the hash of an item that had none.

    `started` and `current` are the rows before the file was read and in the write transaction.
    `current` is None if one of them is gone. `holder_id` is the item that has the hash, also if it
    is missing. After a merge, the survivor has the hash.
    """
    item, file = started
    if current != started or item.content_hash is not None or not file.present:
        return HashDecision.DISCARD
    return HashDecision.TAKE if holder_id is None else _merge(item.id, holder_id)


def primary_file(files: Iterable[File]) -> File:
    """The file that gives an item its name: the present file with the lowest id.

    An item without a present file uses its last rows.
    """
    return min(files, key=lambda file: (not file.present, file.id))


def _merge(a: int, b: int) -> Merge:
    return Merge(survivor_id=min(a, b), merged_id=max(a, b))


def _updated(file: File, item_id: int, now: FoundFile) -> File:
    return replace(file, item_id=item_id, size=now.size, mtime_ns=now.mtime_ns)


def _new_file(now: FoundFile) -> NewFile:
    return NewFile(now.folder_id, now.rel_path, now.size, now.mtime_ns)


def _new_item(files: list[FoundFile], hash: bytes | None) -> NewItem:
    return NewItem(files[0].media_type, hash, tuple(map(_new_file, files)))
