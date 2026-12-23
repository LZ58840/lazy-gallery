"""Checks how SQLite runs the filters of bench_query.py, on an empty database. No timing.

A set is a folder, a tag or an album. The rules:
- A page without missing=1 follows the index of its sort key. It has no sort step, and does not read the
  table of the items.
- A set that is read as a list is read once, from an index with the item ids. A search for each item
  took seconds for a folder and 20 times longer for a rare tag.
- A probe searches by the item, and for a tag or an album also by its id.
"""

import re
import sqlite3
import sys
from pathlib import Path

from bench_query import FILTERS
from lazy_gallery import query

SCHEMA = Path(query.__file__).parent / "schema"
SET_LINE = re.compile(r"SEARCH (files|item_tags|album_items)\b.*")
LISTS = {
    "files": "(folder_id=?",
    "item_tags": "(tag_id=?)",
    "album_items": "(album_id=?)",
}
PROBES = {
    "files": {"(item_id=?)"},
    "item_tags": {"(item_id=? AND tag_id=?)"},
    "album_items": {"(item_id=? AND album_id=?)", "(album_id=? AND item_id=?)"},
}


def problems(connection: sqlite3.Connection, querystring: str) -> list[str]:
    view = query.compile_filter(query.parse(querystring).filter, connection)
    place = query.Cursor(view.sort, "", 1)
    statements = {
        "first page": view.select(200),
        "later page": view.select(200, place),
        "earlier page": view.select(200, place, back=True),
        "page with probes": view.select(200, place, probe=True),
        "page at an index": view.at(80_000, 200),
        "count": view.count(),
        "measure": view.measure(place),
        "around": view.around(place, place, 100, 100),
    }
    found = []
    for name, (sql, params) in statements.items():
        lines = [row[3] for row in connection.execute(f"EXPLAIN QUERY PLAN {sql}", params)]
        wrong = []
        if not any(line.startswith(f"SEARCH i USING COVERING INDEX items_by_{view.sort} ") for line in lines):
            wrong.append("does not use only the index of the sort key")
        if "page" in name and not view.missing and any("TEMP B-TREE" in line for line in lines):
            wrong.append("needs a sort step")
        for line in lines:
            if not (match := SET_LINE.match(line)):
                continue
            if name == "page with probes":
                good = any(line.endswith(columns) for columns in PROBES[match[1]])
            else:
                covering = "COVERING" in line or "PRIMARY KEY" in line
                good = LISTS[match[1]] in line and covering
            if not good:
                wrong.append(f"bad search: {line}")
        if name != "page with probes" and any("CORRELATED" in line or "EXISTS" in line for line in lines):
            wrong.append("reads a set again for each item")
        found += [f"{querystring or 'no filter'}, {name}: {problem}" for problem in wrong]
    return found


def main() -> None:
    connection = sqlite3.connect(":memory:")
    for file in sorted(SCHEMA.glob("*.sql")):
        connection.executescript(file.read_text())
    connection.execute("""INSERT INTO albums(id, name, kind, created_at)
        VALUES (1, 'a', 'manual', ''), (2, 'b', 'manual', '')""")
    connection.execute(
        "INSERT INTO albums(id, name, kind, query, created_at) VALUES (50, 'c', 'query', ?, '')",
        ("type=video&tag=tag%202&sort=name",),
    )
    query.FEW = -1  # no set counts as small, so that all of them are read as lists
    found = [problem for querystring in FILTERS for problem in problems(connection, querystring)]
    if found:
        sys.exit("\n".join(found))
    print(f"The query plans of {len(FILTERS)} filters are good.")


if __name__ == "__main__":
    main()
