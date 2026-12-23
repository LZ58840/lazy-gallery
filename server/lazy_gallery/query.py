"""Querystring -> filter -> SQL. Section 3.4 of the plan has the grammar.

`parse`, `canonical` and `rename_folder` are pure. `compile_filter` needs a connection only for a
filter with an album. The functions that take a connection only read, and use several statements, so
run all of them for one answer in one read transaction.

A `Cursor` is a place in a sort order. It stays valid when its item leaves the view or is deleted.
Callers look up old item ids in `item_redirects` first.
"""

import re
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from sqlite3 import Connection
from typing import Self
from urllib.parse import parse_qsl, quote, urlencode

MAX_DEPTH = 10  # saved queries inside saved queries
MAX_TAGS = 50  # for each of tag, any and not; SQLite limits the depth of an expression
SORT_COLUMNS = {"date": "taken_at", "name": "name_sort"}
# Keys of the API and of /play. They are not part of a filter, and not an error either.
OTHER_KEYS = {"cursor", "limit", "around", "position", "seconds", "at"}

type KeyValue = tuple[str, str]
type Statement = tuple[str, tuple[str | int, ...]]


class InvalidCursor(ValueError):
    """The cursor is damaged, or belongs to another sort key."""


@dataclass(frozen=True, slots=True)
class Filter:
    type: str | None = None
    folder: str | None = None  # name of the source folder, or name/sub/path
    album: int | None = None
    tags: tuple[str, ...] = ()
    any_tags: tuple[str, ...] = ()
    not_tags: tuple[str, ...] = ()
    first_day: str | None = None
    last_day: str | None = None
    sort: str | None = None  # None: from the saved query, or else the default
    order: str | None = None
    missing: bool = False


@dataclass(frozen=True, slots=True)
class Parsed:
    filter: Filter
    ignored: tuple[KeyValue, ...]  # unknown keys and invalid values


@dataclass(frozen=True, slots=True)
class Cursor:
    sort: str
    value: str
    id: int
    back: bool = False  # the page before this place, not after it

    def encode(self) -> str:
        text = f"{'prev' if self.back else 'next'} {self.sort} {self.id} {self.value}"
        return urlsafe_b64encode(text.encode()).decode()

    @classmethod
    def decode(cls, token: str) -> Self:
        try:
            direction, sort, id, value = urlsafe_b64decode(token).decode().split(" ", 3)
        except ValueError as error:
            raise InvalidCursor("damaged cursor") from error
        if direction not in ("prev", "next") or sort not in SORT_COLUMNS or _number(id) is None:
            raise InvalidCursor("damaged cursor")
        return cls(sort, value, int(id), direction == "prev")


@dataclass(frozen=True, slots=True)
class View:
    """A compiled filter."""

    where: str
    params: tuple[str | int, ...]
    sort: str
    descending: bool
    missing: bool
    filters: tuple[Filter, ...]  # the filter, then the saved queries that it uses
    unknown_album: int | None

    def select(
        self, limit: int, start: Cursor | None = None, *, back: bool = False, inclusive: bool = False
    ) -> Statement:
        """Sort values and ids from `start` on. With `back`, in reverse order."""
        column = SORT_COLUMNS[self.sort]
        where, params = self._from(start, back, inclusive)
        direction = "DESC" if self.descending != back else "ASC"
        return (
            f"SELECT i.{column}, i.id FROM items i WHERE {where} "
            f"ORDER BY i.{column} {direction}, i.id {direction} LIMIT ?",
            (*params, limit),
        )

    def count(self, before: Cursor | None = None) -> Statement:
        """The number of items, or of the items before a place."""
        where, params = self._from(before, back=True, inclusive=False)
        return f"SELECT count(*) FROM items i WHERE {where}", params

    def _from(self, start: Cursor | None, back: bool, inclusive: bool) -> Statement:
        if start is None:
            return self.where, self.params
        if start.sort != self.sort:
            raise InvalidCursor(f"the cursor is for sort={start.sort}, the view has sort={self.sort}")
        operator = ("<" if self.descending != back else ">") + ("=" if inclusive else "")
        where = f"{self.where} AND (i.{SORT_COLUMNS[self.sort]}, i.id) {operator} (?, ?)"
        return where, (*self.params, start.value, start.id)


@dataclass(frozen=True, slots=True)
class Page:
    ids: tuple[int, ...]
    previous: Cursor | None
    next: Cursor | None


@dataclass(frozen=True, slots=True)
class Neighbors:
    """The places of the previous and the next item. `Cursor.id` is the item."""

    previous: Cursor | None
    next: Cursor | None


def name_key(name: str) -> str:
    """The form in which names of tags and source folders are compared."""
    return name.strip().casefold()


def _one_of(*choices: str) -> Callable[[str], str | None]:
    return lambda text: text if text in choices else None


def _number(text: str) -> int | None:
    # 18 digits always fit in an SQLite integer.
    return int(text) if re.fullmatch("[0-9]{1,18}", text) else None


def _day(text: str) -> str | None:
    try:
        # fromisoformat also reads other forms, such as 20240131.
        return text if date.fromisoformat(text).isoformat() == text else None
    except ValueError:
        return None


def _tag(text: str) -> str | None:
    return text.strip() or None


def _folder(text: str) -> str | None:
    name, _, path = text.partition("/")
    name, path = name.strip(), path.rstrip("/")
    if not name:
        return None
    return f"{name}/{path}" if path else name


# In the order of the canonical form.
_READERS: dict[str, Callable[[str], str | int | None]] = {
    "type": _one_of("photo", "video"),
    "folder": _folder,
    "album": _number,
    "tag": _tag,
    "any": _tag,
    "not": _tag,
    "from": _day,
    "to": _day,
    "sort": _one_of(*SORT_COLUMNS),
    "order": _one_of("asc", "desc"),
    "missing": _one_of("1"),
}


def parse(querystring: str) -> Parsed:
    values = defaultdict(list)
    ignored = []
    for key, text in parse_qsl(querystring, keep_blank_values=True):
        if key in OTHER_KEYS:
            continue
        value = _READERS[key](text) if key in _READERS else None
        if value is None or (_READERS[key] is _tag and len(values[key]) == MAX_TAGS):
            ignored.append((key, text))
        else:
            values[key].append(value)

    first = {key: found[0] for key, found in values.items() if found}
    album, sort, order = first.get("album"), first.get("sort"), first.get("order")
    # Drop defaults, except where they override the sort of a saved query.
    if album is None and sort == "date":
        sort = None
    if order == "desc" and (album is None or sort is not None):
        order = None
    result = Filter(
        type=first.get("type"),
        folder=first.get("folder"),
        album=album,
        tags=_unique(values["tag"]),
        any_tags=_unique(values["any"]),
        not_tags=_unique(values["not"]),
        first_day=first.get("from"),
        last_day=first.get("to"),
        sort=sort,
        order=order,
        missing="missing" in first,
    )
    return Parsed(result, tuple(ignored))


def _unique(names: list[str]) -> tuple[str, ...]:
    by_key: dict[str, str] = {}
    for name in names:
        by_key.setdefault(name_key(name), name)
    return tuple(by_key[key] for key in sorted(by_key))


def canonical(filter: Filter) -> str:
    """The stored form of a filter from `parse`: a fixed order, no defaults, no invalid values."""
    values = {
        "type": filter.type,
        "folder": filter.folder,
        "album": filter.album,
        "tag": filter.tags,
        "any": filter.any_tags,
        "not": filter.not_tags,
        "from": filter.first_day,
        "to": filter.last_day,
        "sort": filter.sort,
        "order": filter.order,
        "missing": "1" if filter.missing else None,
    }
    present = {key: value for key, value in values.items() if value is not None}
    return urlencode(present, doseq=True, quote_via=quote, safe="/")


def rename_folder(query: str, old_name: str, new_name: str) -> str:
    """A stored query after a source folder got a new name."""
    filter = parse(query).filter
    if filter.folder is None:
        return query
    name, slash, path = filter.folder.partition("/")
    if name_key(name) != name_key(old_name):
        return query
    return canonical(replace(filter, folder=new_name.strip() + slash + path))


def compile_filter(filter: Filter, conn: Connection | None = None) -> View:
    filters = [filter]
    manual_album = unknown_album = None
    while (album := filters[-1].album) is not None:
        if conn is None:
            raise ValueError("a filter with an album needs a connection")
        row = conn.execute("SELECT kind, query FROM albums WHERE id = ?", (album,)).fetchone()
        if row is None or (row[0] == "query" and len(filters) > MAX_DEPTH):
            unknown_album = album
            break
        if row[0] == "manual":
            manual_album = album
            break
        filters.append(parse(row[1]).filter)

    # One saved query with missing=1 makes the whole view show missing items.
    missing = any(part.missing for part in filters)
    sort = order = None
    for part in filters:
        order = order or part.order
        sort = part.sort
        if sort:
            break

    terms = ["i.missing_since IS NOT NULL" if missing else "i.missing_since IS NULL"]
    params: list[str | int] = []
    for part in filters:
        for term, values in _terms(part, missing):
            terms.append(term)
            params += values
    if manual_album is not None:
        terms.append("i.id IN (SELECT item_id FROM album_items WHERE album_id = ?)")
        params.append(manual_album)
    if unknown_album is not None:
        terms.append("0")
    return View(
        where=" AND ".join(terms),
        params=tuple(params),
        sort=sort or "date",
        descending=order != "asc",
        missing=missing,
        filters=tuple(filters),
        unknown_album=unknown_album,
    )


def _terms(filter: Filter, missing: bool) -> list[Statement]:
    """The conditions of one filter, without its album.

    They use IN (SELECT ...), which SQLite runs once. With EXISTS it searches again for each item:
    never fast enough for a folder, and up to 20 times slower for a rare tag.
    """
    terms: list[Statement] = []
    if filter.type:
        terms.append(("i.media_type = ?", (filter.type,)))
    if filter.folder:
        files, params = _files_in(filter.folder, missing)
        terms.append((f"i.id IN (SELECT item_id {files})", params))
    if filter.first_day:
        terms.append(("i.taken_at >= ?", (filter.first_day,)))
    if filter.last_day:
        # Above every time of that day, and below the next day.
        terms.append(("i.taken_at < ?", (filter.last_day + "\x7f",)))
    terms += [_tagged("IN", (tag,)) for tag in filter.tags]
    if filter.any_tags:
        terms.append(_tagged("IN", filter.any_tags))
    if filter.not_tags:
        terms.append(_tagged("NOT IN", filter.not_tags))
    return terms


def _tagged(operator: str, names: tuple[str, ...]) -> Statement:
    marks = ", ".join("?" * len(names))
    return (
        f"i.id {operator} (SELECT item_id FROM item_tags "
        f"WHERE tag_id IN (SELECT id FROM tags WHERE name_key IN ({marks})))",
        tuple(name_key(name) for name in names),
    )


def _folder_ids(missing: bool) -> str:
    # A missing item can be from a source folder that was removed.
    return "SELECT id FROM folders WHERE name_key = ?" + ("" if missing else " AND active = 1")


def _files_in(folder: str, missing: bool) -> Statement:
    name, _, path = folder.partition("/")
    # `present` is not a parameter, because its two indexes are partial.
    sql = f"FROM files WHERE present = {0 if missing else 1} AND folder_id IN ({_folder_ids(missing)})"
    if not path:
        return sql, (name_key(name),)
    # "0" is the character after "/".
    return sql + " AND rel_path >= ? AND rel_path < ?", (name_key(name), path + "/", path + "0")


def notices(conn: Connection, view: View) -> tuple[KeyValue, ...]:
    """Valid values that match nothing, also in the saved queries of the view."""
    found: list[KeyValue] = []
    for filter in view.filters:
        if filter.folder:
            sql, params = _files_in(filter.folder, view.missing)
            if "/" not in filter.folder:  # an empty source folder is not a mistake
                sql = f"FROM ({_folder_ids(view.missing)})"
            if not _exists(conn, sql, params):
                found.append(("folder", filter.folder))
        for key, names in (("tag", filter.tags), ("any", filter.any_tags)):
            for name in names:
                if not _exists(conn, "FROM tags WHERE name_key = ?", (name_key(name),)):
                    found.append((key, name))
    if view.unknown_album is not None:
        found.append(("album", str(view.unknown_album)))
    return tuple(dict.fromkeys(found))


def _exists(conn: Connection, sql: str, params: tuple[str | int, ...]) -> bool:
    return conn.execute(f"SELECT 1 {sql} LIMIT 1", params).fetchone() is not None


def count(conn: Connection, view: View) -> int:
    return conn.execute(*view.count()).fetchone()[0]


def page(conn: Connection, view: View, limit: int, cursor: Cursor | None = None) -> Page:
    back = cursor is not None and cursor.back
    rows = conn.execute(*view.select(limit + 1, cursor, back=back)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    if back:
        return _page(view, rows[::-1], has_previous=more, has_next=True)
    return _page(view, rows, has_previous=cursor is not None, has_next=more)


def _page(view: View, rows: list[tuple[str, int]], *, has_previous: bool, has_next: bool) -> Page:
    return Page(
        ids=tuple(id for _, id in rows),
        previous=Cursor(view.sort, *rows[0], back=True) if rows and has_previous else None,
        next=Cursor(view.sort, *rows[-1]) if rows and has_next else None,
    )


def page_around(conn: Connection, view: View, item_id: int, limit: int) -> tuple[Page, int] | None:
    """The page with the item near its middle, and the number of items before the item.

    An item outside the view gives the page at the place where it would be. None: no such item.
    """
    start = _place(conn, view, item_id)
    if start is None:
        return None
    half = limit // 2
    before = conn.execute(*view.select(half + 1, start, back=True)).fetchall()
    after = conn.execute(*view.select(limit - half + 1, start, inclusive=True)).fetchall()
    rows = before[:half][::-1] + after[: limit - half]
    around = _page(view, rows, has_previous=len(before) > half, has_next=len(after) > limit - half)
    return around, conn.execute(*view.count(before=start)).fetchone()[0]


def neighbors(conn: Connection, view: View, item_id: int, position: Cursor | None = None) -> Neighbors | None:
    """The items around `position`, or else around the item's own place. None: no such item."""
    start = position or _place(conn, view, item_id)
    if start is None:
        return None

    def nearest(back: bool) -> Cursor | None:
        # After a merge, the item itself can be next to its old position.
        rows = conn.execute(*view.select(2, start, back=back)).fetchall()
        return next((Cursor(view.sort, value, id) for value, id in rows if id != item_id), None)

    return Neighbors(nearest(back=True), nearest(back=False))


def _place(conn: Connection, view: View, item_id: int) -> Cursor | None:
    sql = f"SELECT {SORT_COLUMNS[view.sort]}, id FROM items WHERE id = ?"
    row = conn.execute(sql, (item_id,)).fetchone()
    return Cursor(view.sort, *row) if row else None
