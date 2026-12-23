"""Querystring -> filter -> SQL. Section 3.4 of the plan has the grammar.

`parse`, `canonical` and `rename_folder` are pure. `compile_filter` needs a connection only for a
filter with an album. The functions that take a connection only read, and use several statements, so
run all of them for one answer in one read transaction.

A `Cursor` is a place in a sort order. It stays valid when its item leaves the view or is deleted.
Callers look up old item ids in `item_redirects` first.

A folder, a tag or an album is a set of items, and SQL can test it in two ways:

  probe  looks up each item. Fast while the view needs only few items, slow for the whole library.
  list   reads the whole set once. The time does not depend on what matches: a set of 100,000 files
         takes tens of milliseconds.

If one set has at most FEW rows, the view reads it as a list and probes the others for its items only.
Otherwise a page first walks at most WALK items in view order with probes. That finds enough unless
matches are rare. Then, and for counts, all sets are lists. So the whole library is never probed.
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
WALK = 5000  # items
FEW = 5000  # rows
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
    """A compiled filter. All SQL reads one index with every column that it needs from items."""

    plain: Statement  # conditions on the columns of items
    lists: Statement  # the sets, good for the whole view; starts with " AND " or is empty
    probes: Statement  # the sets, good for the next items in view order
    few: bool  # one set is small, so a walk would seldom find a page
    sort: str
    descending: bool
    missing: bool
    filters: tuple[Filter, ...]  # the filter, then the saved queries that it uses
    unknown_album: int | None

    def select(
        self,
        limit: int,
        start: Cursor | None = None,
        *,
        back: bool = False,
        end: Cursor | None = None,
        probe: bool = False,
    ) -> Statement:
        """Sort values and ids after `start`, up to and with `end`. With `back`, in reverse order."""
        where, params = self._where(self.probes if probe else self.lists)
        for place, direction, inclusive in ((start, back, False), (end, not back, True)):
            if place:
                where += f" AND {self._after(self._column, direction, inclusive)}"
                params += self._values(place)
        return (
            f"SELECT {self._column}, i.id {self._items} WHERE {where} "
            f"{self._order(self._column, back)} LIMIT ?",
            (*params, limit),
        )

    def at(self, index: int, limit: int) -> Statement:
        """The items from a 0-based index on. The skipped rows are read from the index only."""
        sql, params = self.select(limit)
        return f"{sql} OFFSET ?", (*params, index)

    def step(self, count: int, start: Cursor | None, back: bool) -> Statement:
        """The place that is `count` items after `start`, without a look at the sets."""
        where, params = self.plain
        if start:
            where += f" AND {self._after(self._column, back)}"
            params += self._values(start)
        return (
            f"SELECT {self._column}, i.id {self._items} WHERE {where} {self._order(self._column, back)} "
            "LIMIT 1 OFFSET ?",
            (*params, count),
        )

    def count(self) -> Statement:
        where, params = self._where(self.lists)
        return f"SELECT count(*) {self._items} WHERE {where}", params

    def measure(self, item: Cursor) -> Statement:
        """The number of items, the number before `item`, and whether `item` is in the view."""
        where, params = self._where(self.lists)
        before = self._after(self._column, back=True)
        return (
            f"SELECT count(*), coalesce(sum({before}), 0), coalesce(max(i.id = ?), 0) "
            f"{self._items} WHERE {where}",
            (*self._values(item), item.id, *params),
        )

    def around(self, item: Cursor, start: Cursor, before: int, after: int) -> Statement:
        """The numbers of `measure`, and the items next to `start`, the nearest first.

        Rows of kind, sort value and number. It builds the whole view, so it is good for few matches.
        """
        where, params = self._where(self.lists)
        sql = f"""WITH found(value, id) AS MATERIALIZED (
              SELECT {self._column}, i.id {self._items} WHERE {where})
            SELECT 'total', '', count(*) FROM found
            UNION ALL SELECT 'index', '', count(*) FROM found WHERE {self._after("value", back=True)}
            UNION ALL SELECT 'in_view', '', count(*) FROM found WHERE id = ?
            UNION ALL SELECT * FROM (SELECT 'before', value, id FROM found
              WHERE {self._after("value", back=True)} {self._order("value", back=True)} LIMIT ?)
            UNION ALL SELECT * FROM (SELECT 'after', value, id FROM found
              WHERE {self._after("value")} {self._order("value")} LIMIT ?)"""
        place = self._values(start)
        return sql, (*params, *self._values(item), item.id, *place, before, *place, after)

    @property
    def _column(self) -> str:
        return f"i.{SORT_COLUMNS[self.sort]}"

    @property
    def _items(self) -> str:
        return f"FROM items i INDEXED BY items_by_{self.sort}"

    def _where(self, sets: Statement) -> Statement:
        return self.plain[0] + sets[0], self.plain[1] + sets[1]

    def _values(self, place: Cursor) -> tuple[str, int]:
        if place.sort != self.sort:
            raise InvalidCursor(f"the cursor is for sort={place.sort}, the view has sort={self.sort}")
        return place.value, place.id

    def _after(self, column: str, back: bool = False, inclusive: bool = False) -> str:
        operator = ("<" if self.descending != back else ">") + ("=" if inclusive else "")
        return f"({column}, {'i.id' if column == self._column else 'id'}) {operator} (?, ?)"

    def _order(self, column: str, back: bool = False) -> str:
        direction = "DESC" if self.descending != back else "ASC"
        return f"ORDER BY {column} {direction}, {'i.id' if column == self._column else 'id'} {direction}"


@dataclass(frozen=True, slots=True)
class Page:
    ids: tuple[int, ...]
    previous: Cursor | None
    next: Cursor | None


@dataclass(frozen=True, slots=True)
class Neighbors:
    """The places of the previous and the next item. `Cursor.id` is the item."""

    position: Cursor  # where the search started
    previous: Cursor | None
    next: Cursor | None
    index: int | None  # the number of items before the item, or None if it is not in the view
    total: int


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


def has_too_many_tags(parsed: Parsed, view: View) -> bool:
    """Over MAX_TAGS in all filters of the view together, or already in the filter that was read."""
    dropped = any(_READERS.get(key) is _tag and _tag(text) for key, text in parsed.ignored)
    used = sum(len(part.tags) + len(part.any_tags) + len(part.not_tags) for part in view.filters)
    return dropped or used > MAX_TAGS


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

    plain: list[Statement] = [(f"i.missing_since IS {'NOT ' if missing else ''}NULL", ())]
    sets: list[_Set] = []
    for part in filters:
        plain += _plain_terms(part)
        sets += _sets(part, missing)
    if manual_album is not None:
        sets.append(_Set("album_items", "album_id = ?", (manual_album,)))
    if unknown_album is not None:
        plain.append(("0", ()))
    small = next((part for part in sets if conn and _is_small(conn, part)), None)
    params = tuple(value for part in sets for value in part.params)
    probes = [part.probe for part in sets]
    lists = [part.probe if small and part != small else part.list for part in sets]
    return View(
        plain=(" AND ".join(sql for sql, _ in plain), tuple(value for part in plain for value in part[1])),
        lists=("".join(f" AND {term}" for term in lists), params),
        probes=("".join(f" AND {term}" for term in probes), params),
        few=small is not None,
        sort=sort or "date",
        descending=order != "asc",
        missing=missing,
        filters=tuple(filters),
        unknown_album=unknown_album,
    )


@dataclass(frozen=True, slots=True)
class _Set:
    """The items with a row in a table that has the column item_id."""

    table: str
    where: str
    params: tuple[str | int, ...]
    negated: bool = False

    @property
    def list(self) -> str:
        return f"i.id {self._not}IN (SELECT item_id FROM {self.table} WHERE {self.where})"

    @property
    def probe(self) -> str:
        # SQLite would choose the index of the folder, and search the whole folder for each item.
        index = " INDEXED BY files_by_item" if self.table == "files" else ""
        return f"{self._not}EXISTS (SELECT 1 FROM {self.table}{index} WHERE item_id = i.id AND {self.where})"

    @property
    def _not(self) -> str:
        return "NOT " if self.negated else ""


def _is_small(conn: Connection, part: _Set) -> bool:
    if part.negated:
        return False
    sql = f"SELECT count(*) FROM (SELECT 1 FROM {part.table} WHERE {part.where} LIMIT ?)"
    return conn.execute(sql, (*part.params, FEW + 1)).fetchone()[0] <= FEW


def _plain_terms(filter: Filter) -> list[Statement]:
    terms: list[Statement] = []
    if filter.type:
        terms.append(("i.media_type = ?", (filter.type,)))
    if filter.first_day:
        terms.append(("i.taken_at >= ?", (filter.first_day,)))
    if filter.last_day:
        # Above every time of that day, and below the next day.
        terms.append(("i.taken_at < ?", (filter.last_day + "\x7f",)))
    return terms


def _sets(filter: Filter, missing: bool) -> list[_Set]:
    """The sets of one filter, without its album."""
    sets = [_tagged((tag,)) for tag in filter.tags]
    if filter.any_tags:
        sets.append(_tagged(filter.any_tags))
    if filter.not_tags:
        sets.append(_tagged(filter.not_tags, negated=True))
    if filter.folder:
        sets.append(_Set("files", *_files_in(filter.folder, missing)))
    return sets


def _tagged(names: tuple[str, ...], negated: bool = False) -> _Set:
    marks = ", ".join("?" * len(names))
    where = f"tag_id IN (SELECT id FROM tags WHERE name_key IN ({marks}))"
    return _Set("item_tags", where, tuple(name_key(name) for name in names), negated)


def _folder_ids(missing: bool) -> str:
    # A missing item can be from a source folder that was removed.
    return "SELECT id FROM folders WHERE name_key = ?" + ("" if missing else " AND active = 1")


def _files_in(folder: str, missing: bool) -> Statement:
    name, _, path = folder.partition("/")
    # `present` is not a parameter, because its two indexes are partial.
    sql = f"present = {0 if missing else 1} AND folder_id IN ({_folder_ids(missing)})"
    if not path:
        return sql, (name_key(name),)
    # "0" is the character after "/".
    return sql + " AND rel_path >= ? AND rel_path < ?", (name_key(name), path + "/", path + "0")


def notices(conn: Connection, view: View) -> tuple[KeyValue, ...]:
    """Valid values that match nothing, also in the saved queries of the view."""
    found: list[KeyValue] = []
    for filter in view.filters:
        if filter.folder:
            where, params = _files_in(filter.folder, view.missing)
            sql = f"FROM files WHERE {where}"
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
    rows = _walk(conn, view, limit + 1, cursor, back)
    if rows is None:
        rows = conn.execute(*view.select(limit + 1, cursor, back=back)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    if back:
        return _page(view, rows[::-1], has_previous=more, has_next=True)
    return _page(view, rows, has_previous=cursor is not None, has_next=more)


def page_at(conn: Connection, view: View, index: int, limit: int) -> tuple[Page, int]:
    """The page that starts at a 0-based index, and its index. After the end: the last page."""
    rows = conn.execute(*view.at(index, limit + 1)).fetchall()
    if not rows and index:
        index = max(0, count(conn, view) - limit)
        rows = conn.execute(*view.at(index, limit + 1)).fetchall()
    return _page(view, rows[:limit], has_previous=index > 0, has_next=len(rows) > limit), index


type _Rows = list[tuple[str, int]]  # sort values and ids


def _walk(conn: Connection, view: View, limit: int, start: Cursor | None, back: bool) -> _Rows | None:
    """The items next to `start`, or None if a short walk does not find enough of them."""
    if view.few or view.missing:  # missing items have no index in view order
        return None
    if not view.probes[0]:
        return conn.execute(*view.select(limit, start, back=back)).fetchall()
    end = conn.execute(*view.step(WALK, start, back)).fetchone()
    place = Cursor(view.sort, *end) if end else None
    rows = conn.execute(*view.select(limit, start, back=back, end=place, probe=True)).fetchall()
    return rows if len(rows) == limit or end is None else None


def _page(view: View, rows: _Rows, *, has_previous: bool, has_next: bool) -> Page:
    return Page(
        ids=tuple(id for _, id in rows),
        previous=Cursor(view.sort, *rows[0], back=True) if rows and has_previous else None,
        next=Cursor(view.sort, *rows[-1]) if rows and has_next else None,
    )


def page_around(conn: Connection, view: View, item_id: int, limit: int) -> tuple[Page, int] | None:
    """The page with the item near its middle, and the number of items before the item.

    An item outside the view gives the page at the place where it would be. None: no such item.
    """
    place = _place(conn, view, item_id)
    if place is None:
        return None
    half = limit // 2
    found = _around(conn, view, place, place, half + 1, limit - half + 1)
    before = found.before
    after = [(place.value, place.id)] * found.in_view + found.after
    rows = before[:half][::-1] + after[: limit - half]
    around = _page(view, rows, has_previous=len(before) > half, has_next=len(after) > limit - half)
    return around, found.index


def neighbors(conn: Connection, view: View, item_id: int, position: Cursor | None = None) -> Neighbors | None:
    """The items around `position`, or else around the item's own place. None: no such item."""
    place = _place(conn, view, item_id)
    if place is None:
        return None
    start = position or place
    # After a merge, the item itself can be next to its old position.
    found = _around(conn, view, place, start, 2, 2)

    def nearest(rows: _Rows) -> Cursor | None:
        return next((Cursor(view.sort, value, id) for value, id in rows if id != item_id), None)

    return Neighbors(
        position=start,
        previous=nearest(found.before),
        next=nearest(found.after),
        index=found.index if found.in_view else None,
        total=found.total,
    )


@dataclass(frozen=True, slots=True)
class _Around:
    total: int
    index: int
    in_view: int
    before: _Rows
    after: _Rows


def _around(conn: Connection, view: View, item: Cursor, start: Cursor, before: int, after: int) -> _Around:
    walked = _walk(conn, view, before, start, True), _walk(conn, view, after, start, False)
    if walked[0] is not None and walked[1] is not None:
        return _Around(*conn.execute(*view.measure(item)).fetchone(), *walked)
    found = defaultdict(list)
    for kind, value, number in conn.execute(*view.around(item, start, before, after)):
        found[kind].append((value, number))
    total, index, in_view = (found[kind][0][1] for kind in ("total", "index", "in_view"))
    return _Around(total, index, in_view, found["before"], found["after"])


def _place(conn: Connection, view: View, item_id: int) -> Cursor | None:
    sql = f"SELECT {SORT_COLUMNS[view.sort]}, id FROM items WHERE id = ?"
    row = conn.execute(sql, (item_id,)).fetchone()
    return Cursor(view.sort, *row) if row else None
