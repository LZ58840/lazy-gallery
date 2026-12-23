import random
import sqlite3
from base64 import urlsafe_b64encode
from pathlib import Path

import pytest

from lazy_gallery import query
from lazy_gallery.query import Cursor, InvalidCursor, canonical, compile_filter, parse, rename_folder

SCHEMA = Path(__file__).parents[1] / "lazy_gallery/schema/001_initial.sql"
DAY = "2024-05-01"


class Library:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.executescript(SCHEMA.read_text())

    def insert(self, sql, *values):
        return self.conn.execute(sql, values).lastrowid

    def folder(self, name, active=1):
        return self.insert(
            "INSERT INTO folders(name, name_key, path, active, state) VALUES(?, ?, '/x', ?, 'ok')",
            name,
            query.name_key(name),
            active,
        )

    def item(self, name="a.jpg", *, type="photo", at=f"{DAY}T12:00:00", files=(), tags=(), missing=False):
        """`files` are pairs of folder id and relative path."""
        item_id = self.insert(
            "INSERT INTO items(media_type, name, name_sort, taken_at, taken_from, missing_since, created_at)"
            " VALUES(?, ?, ?, ?, 'mtime', ?, '')",
            type,
            name,
            name.casefold(),
            at,
            "2025-01-01T00:00:00" if missing else None,
        )
        for folder_id, path in files:
            self.insert(
                "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns, present)"
                " VALUES(?, ?, ?, 1, 1, ?)",
                item_id,
                folder_id,
                path,
                int(not missing),
            )
        for tag in tags:
            self.tag(tag)
            self.insert(
                "INSERT INTO item_tags(item_id, tag_id, created_at)"
                " SELECT ?, id, '' FROM tags WHERE name_key = ?",
                item_id,
                query.name_key(tag),
            )
        return item_id

    def tag(self, name):
        self.insert("INSERT OR IGNORE INTO tags(name, name_key) VALUES(?, ?)", name, query.name_key(name))

    def album(self, *item_ids):
        album_id = self.insert("INSERT INTO albums(name, kind, created_at) VALUES('a', 'manual', '')")
        for item_id in item_ids:
            self.insert("INSERT INTO album_items VALUES(?, ?, '')", album_id, item_id)
        return album_id

    def saved(self, querystring):
        return self.insert(
            "INSERT INTO albums(name, kind, query, created_at) VALUES('q', 'query', ?, '')", querystring
        )

    def view(self, querystring):
        return compile_filter(parse(querystring).filter, self.conn)

    def ids(self, querystring):
        """All items in view order. Both forms of the SQL and the count must agree."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(query, "FEW", -1)
            all_lists = self.view(querystring)
        view = self.view(querystring)
        lists, probes, mixed = (
            [row[1] for row in self.conn.execute(*statement)]
            for statement in (
                all_lists.select(10_000),
                all_lists.select(10_000, probe=True),
                view.select(10_000),
            )
        )
        assert lists == probes == mixed, querystring
        page = query.page(self.conn, view, 10_000)
        assert query.count(self.conn, view) == len(page.ids)
        assert page.previous is page.next is None
        return list(page.ids)

    def notices(self, querystring):
        return query.notices(self.conn, self.view(querystring))


@pytest.fixture(params=[(5000, 5000), (0, -1), (3, -1), (40, -1)], ids="walk{0[0]}-few{0[1]}".format)
def walk(request, monkeypatch):
    """Low limits, so that each form of the SQL is used. A set can never have -1 rows."""
    monkeypatch.setattr(query, "WALK", request.param[0])
    monkeypatch.setattr(query, "FEW", request.param[1])


@pytest.fixture
def library():
    library = Library()
    yield library
    library.conn.close()


def random_library(library, seed, count=300):
    """Rows for a plain Python filter, with many equal names and times."""
    rng = random.Random(seed)
    folders = {library.folder(name): name for name in ("Photos", "Phone")}
    paths = ("", "2024/", "2024/may/", "2024-b/", "20240/", "2024%/", "é_x/")
    tags = ("anna", "ben", "beach", "blurry", "new york")
    rows = []
    for number in range(count):
        row = {
            "name": rng.choice("abcXYZ") + rng.choice(("", "é", "ß")) + ".jpg",
            "type": rng.choice(("photo", "video")),
            "at": f"2024-05-{rng.randint(1, 9):02}T{rng.choice(('00:00:00', '12:00:00', '23:59:59'))}",
            "files": [
                (rng.choice(list(folders)), f"{rng.choice(paths)}{number}-{copy}.jpg")
                for copy in range(rng.choice((1, 1, 1, 2, 4)))
            ],
            "tags": {tag for tag in tags if rng.random() < 0.4},
            "missing": rng.random() < 0.2,
        }
        row["id"] = library.item(**row)
        row["places"] = [f"{folders[folder]}/{path}" for folder, path in row["files"]]
        rows.append(row)
    albums = {}
    for _ in range(3):
        members = [row["id"] for row in rows if rng.random() < 0.5]
        albums[library.album(*members)] = set(members)
    return rows, albums


def test_each_filter(library):
    photos, phone = library.folder("Photos"), library.folder("Phone")
    beach = library.item("b.jpg", files=[(photos, "2024/b.jpg"), (phone, "b.jpg")], tags=["Beach"])
    film = library.item("f.mp4", type="video", at="2024-05-02T00:00:00", files=[(photos, "f.mp4")])
    gone = library.item("g.jpg", files=[(photos, "2024/g.jpg")], tags=["Beach"], missing=True)
    album = library.album(beach, gone)
    saved = library.saved("type=video")

    assert library.ids("") == [film, beach]
    assert library.ids("type=photo") == [beach]
    assert library.ids("type=video") == [film]
    assert library.ids("folder=Photos") == [film, beach]
    assert library.ids("folder=%20pHOTOS%20/2024/") == [beach]
    assert library.ids("folder=Phone") == [beach]
    assert library.ids("folder=Photos/2024/b.jpg") == []
    assert library.ids(f"album={album}") == [beach]
    assert library.ids(f"album={saved}") == [film]
    assert library.ids("tag=beach") == [beach]
    assert library.ids("any=beach&any=other") == [beach]
    assert library.ids("not=beach") == [film]
    assert library.ids("from=2024-05-02") == [film]
    assert library.ids("to=2024-05-01") == [beach]
    assert library.ids("missing=1") == [gone]
    assert library.ids("missing=1&folder=Photos/2024") == [gone]
    assert library.ids("missing=1&folder=Phone") == []


def test_tag_rules_combined(library):
    items = {
        "ab": library.item(tags=["Anna", "Beach"]),
        "bb": library.item(tags=["Ben", "Beach"]),
        "abx": library.item(tags=["Anna", "Ben", "Beach", "Blurry"]),
        "b": library.item(tags=["Beach"]),
        "a": library.item(tags=["Anna"]),
        "none": library.item(),
    }

    def names(querystring):
        ids = library.ids(querystring)
        return {name for name, id in items.items() if id in ids}

    assert names("tag=beach&tag=anna") == {"ab", "abx"}
    assert names("any=anna&any=ben") == {"ab", "bb", "abx", "a"}
    assert names("not=blurry&not=ben") == {"ab", "b", "a", "none"}
    assert names("tag=beach&any=anna&any=ben&not=blurry") == {"ab", "bb"}
    assert names("tag=beach&not=beach") == set()
    # Unknown names: none of them may widen the view.
    assert names("tag=beach&tag=unknown") == set()
    assert names("any=unknown") == set()
    assert names("any=unknown&any=ben") == {"bb", "abx"}
    assert names("not=unknown") == set(items)


def test_tag_names_ignore_case_and_outer_spaces(library):
    street = library.item(tags=["  Straße "])
    assert library.ids("tag=STRASSE") == library.ids("any=+stra%C3%9Fe+") == [street]
    assert library.ids("not=strasse") == []
    assert parse("tag=B&tag=a&tag=+b+&tag=A").filter.tags == ("a", "B")


def matches(row, albums, values):
    """The rules of the grammar in plain Python. `values` has each single-value key at most once."""
    one = dict(values)
    every, some, no = ({value for key, value in values if key == name} for name in ("tag", "any", "not"))
    return (
        row["missing"] == ("missing" in one)
        and row["type"] == one.get("type", row["type"])
        and ("folder" not in one or any(place.startswith(one["folder"] + "/") for place in row["places"]))
        and ("album" not in one or row["id"] in albums[one["album"]])
        and one.get("from", "") <= row["at"][:10] <= one.get("to", "9999")
        and row["tags"] >= every
        and (not some or bool(row["tags"] & some))
        and not row["tags"] & no
    )


@pytest.mark.parametrize("seed", range(3))
def test_types_combine_with_and(library, seed):
    rows, albums = random_library(library, seed)
    rng = random.Random(seed)
    tags = ("anna", "ben", "beach", "blurry", "new york", "unknown")
    folders = ("Photos", "Phone", "Photos/2024", "Phone/2024/may", "Photos/2024%", "Phone/é_x", "Other")
    seen = 0

    def pick(values, chance=0.3):
        return rng.choice(list(values)) if rng.random() < chance else None

    def pick_tags():
        return rng.sample(tags, rng.choice((0, 0, 1, 2)))

    for _ in range(300):
        type, folder, album, missing = pick(("photo", "video")), pick(folders), pick(albums), pick("1", 0.2)
        first, last = pick(range(1, 10)), pick(range(1, 10))
        every, some, no = pick_tags(), pick_tags(), pick_tags()
        values = [
            ("type", type),
            ("folder", folder),
            ("album", album),
            *(("tag", tag) for tag in every),
            *(("any", tag) for tag in some),
            *(("not", tag) for tag in no),
            ("from", first and f"2024-05-{first:02}"),
            ("to", last and f"2024-05-{last:02}"),
            ("missing", missing),
        ]
        rng.shuffle(values)
        values = [pair for pair in values if pair[1] is not None]
        querystring = query.urlencode(values)

        expected = {row["id"] for row in rows if matches(row, albums, values)}
        assert set(library.ids(querystring)) == expected, querystring
        saved = library.saved(canonical(parse(querystring).filter))
        assert set(library.ids(f"album={saved}")) == expected, querystring
        seen += bool(expected)
    assert seen > 50


@pytest.mark.parametrize("sort", ["date", "name"])
@pytest.mark.parametrize("order", ["asc", "desc"])
def test_four_sort_orders(library, sort, order):
    rows, _ = random_library(library, 1)
    key = {
        "date": lambda row: (row["at"], row["id"]),
        "name": lambda row: (row["name"].casefold(), row["id"]),
    }
    present = [row for row in rows if not row["missing"]]
    expected = [row["id"] for row in sorted(present, key=key[sort], reverse=order == "desc")]
    assert library.ids(f"sort={sort}&order={order}") == expected
    if order == "desc":
        assert library.ids(f"sort={sort}") == expected
    if sort == "date":
        assert library.ids(f"order={order}") == expected


@pytest.mark.parametrize(
    "bad",
    [
        ("type", "cat"),
        ("type", "Photo"),
        ("type", ""),
        ("folder", ""),
        ("folder", "/2024"),
        ("folder", " / "),
        ("album", "x"),
        ("album", "-1"),
        ("album", "\u0661"),  # a digit, but not ASCII
        ("album", "9" * 30),
        ("tag", ""),
        ("any", "  "),
        ("not", ""),
        ("from", "2024-99-99"),
        ("from", "20240501"),
        ("to", "2023-02-29"),
        ("to", "2024-W01-1"),
        ("sort", "size"),
        ("order", "up"),
        ("missing", "0"),
        ("colour", "red"),
        ("TYPE", "photo"),
    ],
)
def test_invalid_values_ignored(library, bad):
    library.item()
    parsed = parse(query.urlencode([bad]))
    assert parsed.ignored == (bad,)
    assert parsed.filter == query.Filter()
    assert len(library.ids(query.urlencode([bad]))) == 1


def test_other_keys_are_not_reported():
    parsed = parse("seconds=5&at=3&cursor=x&limit=9&around=1&position=y&type=photo")
    assert parsed.ignored == ()
    assert canonical(parsed.filter) == "type=photo"


def test_repeated_key_uses_first_valid_value():
    parsed = parse("type=cat&type=video&type=photo&from=x&from=2024-01-02&from=2024-01-01")
    assert (parsed.filter.type, parsed.filter.first_day) == ("video", "2024-01-02")
    assert parsed.ignored == (("type", "cat"), ("from", "x"))


def test_many_tags_do_not_fail(library):
    item = library.item(tags=[f"t{n}" for n in range(query.MAX_TAGS)])
    tags = "&".join(f"{key}=t{n}" for key in ("tag", "any") for n in range(1000))
    parsed = parse(tags)
    assert len(parsed.filter.tags) == len(parsed.filter.any_tags) == query.MAX_TAGS
    assert len(parsed.ignored) == 2 * (1000 - query.MAX_TAGS)
    album = library.saved(tags)
    for _ in range(query.MAX_DEPTH - 1):
        album = library.saved(f"{tags}&album={album}")
    assert library.ids(f"{tags}&album={album}") == [item]


def test_days_include_both_ends(library):
    ids = [
        library.item(at=at)
        for at in ("2024-04-30T23:59:59", f"{DAY}T00:00:00", f"{DAY}T23:59:59.999", "2024-05-02T00:00:00")
    ]
    assert library.ids(f"from={DAY}&to={DAY}&order=asc") == ids[1:3]
    assert library.ids("to=9999-12-31&order=asc") == ids
    assert library.ids(f"from={DAY}&to=2024-04-30") == []


@pytest.mark.parametrize("name", ["100%", "a_b", "été 🏖", "Ünï", "it's", "a+b&c=d#e"])
def test_folder_prefix_is_exact(library, name):
    folder = library.folder("Pho%os")
    library.folder("Photos")
    inside = [
        library.item(files=[(folder, f"{name}/{path}")]) for path in ("a.jpg", "\U0010ffff.jpg", "z/z.jpg")
    ]
    for path in (
        f"{name}.jpg",
        f"{name}0/a.jpg",
        f"{name}-b/a.jpg",
        "100x/a.jpg",
        "axb/a.jpg",
        f"x/{name}/a.jpg",
    ):
        library.item(files=[(folder, path)])
    querystring = query.urlencode({"folder": f"Pho%os/{name}"})
    assert library.ids(querystring + "&order=asc") == inside
    assert library.ids(canonical(parse(querystring).filter) + "&order=asc") == inside


def test_removed_folder(library):
    old = library.folder("Photos", active=0)
    new = library.folder("photos")
    gone = library.item(files=[(old, "a.jpg")], missing=True)
    here = library.item(files=[(new, "a.jpg")])
    assert library.ids("folder=Photos") == [here]
    assert library.ids("folder=Photos&missing=1") == [gone]


def test_saved_query_sort(library):
    first = library.item("a.jpg", at="2024-01-02")
    second = library.item("b.jpg", at="2024-01-01")
    saved = library.saved("sort=name")
    assert library.ids(f"album={saved}") == [second, first]
    assert library.ids(f"album={saved}&order=asc") == [first, second]
    assert library.ids(f"album={saved}&sort=date") == [first, second]
    rising = library.saved("sort=name&order=asc")
    assert library.ids(f"album={rising}") == [first, second]
    assert library.ids(f"album={rising}&order=desc") == [second, first]
    assert library.ids(f"album={rising}&sort=name") == [second, first]
    # A saved query that overrides the sort of another one keeps the default value.
    outer = library.saved(canonical(parse(f"album={rising}&sort=date").filter))
    assert library.view(f"album={outer}").sort == "date"


def test_saved_query_with_missing(library):
    here = library.item(tags=["x"])
    gone = library.item(tags=["x"], missing=True)
    saved = library.saved("missing=1")
    assert library.ids(f"album={saved}&tag=x") == [gone]
    assert library.ids(f"missing=1&album={library.saved('tag=x')}") == [gone]
    assert library.ids(f"album={library.album(here, gone)}") == [here]


def test_nested_saved_queries(library):
    item = library.item(tags=["x", "y"])
    library.item(tags=["x"])
    album = library.saved("tag=x")
    for _ in range(query.MAX_DEPTH - 1):
        album = library.saved(f"tag=y&album={album}")
    assert library.ids(f"album={album}") == [item]
    too_deep = library.saved(f"album={album}")
    assert library.ids(f"album={too_deep}") == []
    assert len(library.notices(f"album={too_deep}")) == 1
    # A cycle can only come from a damaged database.
    library.conn.execute("UPDATE albums SET query = 'album=' || id WHERE id = ?", (album,))
    assert library.ids(f"album={album}") == []


def test_notices(library):
    photos = library.folder("Photos")
    library.item(files=[(photos, "2024/a.jpg")], tags=["x"])
    library.item(files=[(photos, "old/a.jpg")], missing=True)
    library.folder("Empty")
    manual = library.album()
    assert library.notices(f"folder=Photos/2024&tag=X&any=x&not=unknown&album={manual}") == ()
    assert library.notices("folder=Empty") == ()
    assert library.notices("folder=Old") == (("folder", "Old"),)
    assert library.notices("folder=Photos/old") == (("folder", "Photos/old"),)
    assert library.notices("folder=Photos/old&missing=1") == ()
    assert library.notices("tag=no&any=x&any=nor&album=99") == (
        ("tag", "no"),
        ("any", "nor"),
        ("album", "99"),
    )
    saved = library.saved("tag=no")
    assert library.notices(f"album={saved}&tag=no") == (("tag", "no"),)


@pytest.mark.parametrize(
    ("querystring", "stored"),
    [
        ("", ""),
        ("sort=date&order=desc", ""),
        ("order=asc&sort=date", "order=asc"),
        ("order=desc&sort=name", "sort=name"),
        ("album=007&sort=date&order=desc", "album=7&sort=date"),
        ("album=7&order=desc", "album=7&order=desc"),
        ("missing=1&to=2024-01-02&not=c&any=b&tag=z&tag=a+b&folder=P/%C3%A9&type=photo&x=1",
         "type=photo&folder=P/%C3%A9&tag=a%20b&tag=z&any=b&not=c&to=2024-01-02&missing=1"),
        ("tag=a%26b%3Dc%2Bd%25", "tag=a%26b%3Dc%2Bd%25"),
    ],
)  # fmt: skip
def test_canonical(querystring, stored):
    parsed = parse(querystring).filter
    assert canonical(parsed) == stored
    assert parse(stored) == query.Parsed(parsed, ())


def test_canonical_round_trip_on_random_data():
    rng = random.Random(4)
    texts = [
        "a",
        "A ",
        " é",
        "x/y//",
        "/",
        "%",
        "+",
        "&",
        "=",
        "#",
        "\0",
        "ß",
        "🏖",
        "2024-01-31",
        "1",
        "name",
        "asc",
    ]
    keys = ["type", "folder", "album", "tag", "any", "not", "from", "to", "sort", "order", "missing"]
    for _ in range(3000):
        pairs = [
            (rng.choice(keys), "".join(rng.choices(texts, k=rng.choice((1, 1, 2)))))
            for _ in range(rng.randint(0, 9))
        ]
        parsed = parse(query.urlencode(pairs)).filter
        assert parse(canonical(parsed)) == query.Parsed(parsed, ()), pairs


def test_rename_folder():
    assert rename_folder("folder=Photos/2024/a%25b&tag=x", "photos", "My & Pics") == (
        "folder=My%20%26%20Pics/2024/a%25b&tag=x"
    )
    assert rename_folder("folder=Photos", "Photos", "é%") == "folder=%C3%A9%25"
    for other in ("folder=Photos2/a", "folder=A/Photos", "tag=Photos", "folder=Photo", ""):
        assert rename_folder(other, "Photos", "New") == other


@pytest.mark.parametrize(
    "querystring",
    [
        "",
        "sort=name&order=asc",
        "tag=anna&sort=name",
        "folder=Photos&any=ben&any=anna&not=blurry&order=asc",
        "folder=Phone/2024&type=video",
        "missing=1&tag=ben",
        "tag=unknown",
    ],
)
def test_paging_forward_and_back(library, walk, querystring):
    random_library(library, 2)
    view = library.view(querystring)
    expected = library.ids(querystring)
    for limit in (1, 7, 100):
        page = query.page(library.conn, view, limit)
        assert page.previous is None
        pages = [page.ids]
        while page.next:
            page = query.page(library.conn, view, limit, Cursor.decode(page.next.encode()))
            pages.append(page.ids)
        assert [id for ids in pages for id in ids] == expected
        assert all(len(ids) == limit for ids in pages[:-1])
        for ids in reversed(pages[:-1]):
            page = query.page(library.conn, view, limit, Cursor.decode(page.previous.encode()))
            assert page.ids == ids
            assert page.next
        assert page.previous is None


def test_insert_and_delete_while_paging(library):
    ids = [library.item(at=f"2024-05-0{day}") for day in range(9, 0, -1)]
    view = library.view("")
    page = query.page(library.conn, view, 3)
    library.item(at="2024-06-01")
    library.conn.execute("DELETE FROM items WHERE id = ?", (ids[2],))
    assert query.page(library.conn, view, 3, page.next).ids == tuple(ids[3:6])


@pytest.mark.parametrize("querystring", ["", "sort=name&order=asc&any=ben", "missing=1", "folder=Phone/2024"])
def test_page_around(library, walk, querystring):
    random_library(library, 3)
    view = library.view(querystring)
    expected = library.ids(querystring)
    for position, item_id in enumerate(expected):
        page, found = query.page_around(library.conn, view, item_id, 11)
        start = max(0, position - 5)
        assert found == position
        assert page.ids == tuple(expected[start : position + 6])
        assert bool(page.previous) == (start > 0)
        assert bool(page.next) == (position + 6 < len(expected))
        if page.previous:
            before = query.page(library.conn, view, 11, page.previous).ids
            assert before == tuple(expected[max(0, start - 11) : start])
        if page.next:
            assert query.page(library.conn, view, 1, page.next).ids == (expected[position + 6],)
    assert query.page_around(library.conn, view, 10**9, 11) is None


@pytest.mark.parametrize("querystring", ["", "sort=name&order=asc&any=ben", "missing=1", "folder=Phone/2024"])
def test_page_at(library, walk, querystring):
    random_library(library, 3)
    view = library.view(querystring)
    expected = library.ids(querystring)
    for index in range(len(expected)):
        page, first = query.page_at(library.conn, view, index, 11)
        assert first == index
        assert page.ids == tuple(expected[index : index + 11])
        assert bool(page.previous) == (index > 0)
        assert bool(page.next) == (index + 11 < len(expected))
        if page.previous:
            before = query.page(library.conn, view, 11, page.previous).ids
            assert before == tuple(expected[max(0, index - 11) : index])
        if page.next:
            assert query.page(library.conn, view, 1, page.next).ids == (expected[index + 11],)
    # The view got shorter since the count: the last page.
    page, first = query.page_at(library.conn, view, 10**17, 11)
    assert (first, page.ids, page.next) == (max(0, len(expected) - 11), tuple(expected[-11:]), None)
    assert query.page_at(library.conn, library.view("tag=nobody"), 5, 11) == (query.Page((), None, None), 0)


def test_neighbors(library, walk):
    random_library(library, 5)
    querystring = "tag=anna&sort=name"
    view = library.view(querystring)
    expected = library.ids(querystring)
    for before, item_id, after in zip([None, *expected], expected, [*expected[1:], None], strict=False):
        found = query.neighbors(library.conn, view, item_id)
        assert (found.previous and found.previous.id, found.next and found.next.id) == (before, after)
        assert (found.index, found.total) == (expected.index(item_id), len(expected))
    assert query.neighbors(library.conn, view, 10**9) is None

    # The item leaves the view.
    library.conn.execute("DELETE FROM item_tags WHERE item_id = ?", (expected[5],))
    found = query.neighbors(library.conn, view, expected[5])
    assert (found.previous.id, found.next.id) == (expected[4], expected[6])
    assert (found.index, found.total) == (None, len(expected) - 1)

    # The place of item 10 stays valid when the item is gone, and the survivor is not its own neighbor.
    place = Cursor.decode(query.neighbors(library.conn, view, expected[9]).next.encode())
    assert place.id == expected[10]
    library.conn.execute("DELETE FROM item_tags WHERE item_id = ?", (place.id,))
    library.conn.execute("DELETE FROM album_items WHERE item_id = ?", (place.id,))
    library.conn.execute("DELETE FROM files WHERE item_id = ?", (place.id,))
    library.conn.execute("DELETE FROM items WHERE id = ?", (place.id,))
    found = query.neighbors(library.conn, view, expected[11], place)
    assert (found.previous.id, found.next.id) == (expected[9], expected[12])
    assert found.index == 10 - 1  # its own place, after items 5 and 10 left


@pytest.mark.parametrize(
    "token",
    [
        "",
        "x",
        "é",
        "%%%%",
        *(
            urlsafe_b64encode(text).decode()
            for text in (
                b"\xff\xfe",
                b"next date 1",
                b"side date 1 2024",
                b"next size 1 2024",
                b"next date x 2024",
                b"next date -1 2024",
                b"next date 99999999999999999999 2024",
            )
        ),
    ],
)
def test_invalid_cursor(token):
    with pytest.raises(InvalidCursor):
        Cursor.decode(token)


def test_cursor_of_another_sort(library):
    cursor = Cursor("name", "a b\0é", 1)
    assert Cursor.decode(cursor.encode()) == cursor
    with pytest.raises(InvalidCursor):
        query.page(library.conn, library.view(""), 10, cursor)


@pytest.mark.parametrize(
    "attack", ["' OR 1=1 --", '"; DROP TABLE items; --', "x') OR ('1'='1", "%", "_", "\0", "?"]
)
def test_values_stay_data(library, attack):
    folder = library.folder("Photos")
    library.item(files=[(folder, "a/a.jpg")], tags=["x"])
    tagged = library.item(files=[(folder, f"{attack}/a.jpg")], tags=[attack])
    for key, value in (("tag", attack), ("any", attack), ("folder", f"Photos/{attack}")):
        querystring = query.urlencode({key: value})
        assert library.ids(querystring) == [tagged]
        harmless = "Photos/a" if key == "folder" else "a"
        assert library.view(querystring).select(9)[0] == library.view(f"{key}={harmless}").select(9)[0]
    assert library.ids(query.urlencode({"folder": attack})) == []
    for key in ("type", "album", "from", "to", "sort", "order", "missing"):
        assert parse(query.urlencode({key: attack})).ignored == ((key, attack),)
    query.page(library.conn, library.view(""), 10, Cursor("date", attack, 1))
    assert len(library.ids("")) == 2


def plan(library, statement):
    sql, params = statement
    return [row[3] for row in library.conn.execute(f"EXPLAIN QUERY PLAN {sql}", params)]


@pytest.mark.parametrize("sort", ["date", "name"])
@pytest.mark.parametrize("order", ["asc", "desc"])
def test_plan_without_sort(library, sort, order):
    """A page walks the index in view order, without a sort and without a look at the table."""
    index = f"SEARCH i USING COVERING INDEX items_by_{sort} (missing_since=?"
    place = Cursor(sort, "m", 5)
    for filters in ("", "&type=photo", "&from=2024-01-01&type=photo&folder=P&tag=x&not=y"):
        view = library.view(f"sort={sort}&order={order}{filters}")
        for statement in (
            view.select(9),
            view.at(80_000, 9),
            view.select(9, place, back=True),
            view.select(9, place, probe=True),
            view.step(9, place, back=False),
        ):
            lines = plan(library, statement)
            assert lines[0].startswith(index)
            assert not any("TEMP B-TREE" in line for line in lines)


@pytest.mark.parametrize(
    ("querystring", "listed", "probed"),
    [
        ("folder=P", "files USING COVERING INDEX files_present_folder (folder_id=?)", "files EXISTS"),
        (
            "folder=P/a",
            "files USING COVERING INDEX files_present_items (folder_id=? AND rel_path>? AND rel_path<?)",
            "files EXISTS",
        ),
        (
            "folder=P/a&missing=1",
            "files USING COVERING INDEX files_missing_path (folder_id=? AND rel_path>? AND rel_path<?)",
            "files EXISTS",
        ),
        ("tag=x", "item_tags USING COVERING INDEX item_tags_by_tag (tag_id=?)", "item_tags EXISTS"),
        ("any=x&any=y", "item_tags USING COVERING INDEX item_tags_by_tag (tag_id=?)", "item_tags EXISTS"),
        ("not=x", "item_tags USING COVERING INDEX item_tags_by_tag (tag_id=?)", "item_tags"),
        ("album=1", "album_items USING PRIMARY KEY (album_id=?)", "album_items EXISTS"),
    ],
)
def test_plan_of_sets(library, monkeypatch, querystring, listed, probed):
    monkeypatch.setattr(query, "FEW", -1)
    library.album()
    view = library.view(querystring)
    place = Cursor("date", "2024", 5)
    for statement in (
        view.select(9),
        view.select(9, place),
        view.at(80_000, 9),
        view.measure(place),
        view.around(place, place, 9, 9),
    ):
        lines = plan(library, statement)
        assert f"SEARCH {listed}" in lines
        assert not any("CORRELATED" in line or "EXISTS" in line for line in lines)
    lines = plan(library, view.select(9, place, probe=True))
    index = {
        "files": "INDEX files_by_item (item_id=?)",
        "item_tags": "PRIMARY KEY (item_id=? AND tag_id=?)",
        "album_items": "COVERING INDEX album_items_by_item (item_id=? AND album_id=?)",
    }[probed.split()[0]]
    assert f"SEARCH {probed} USING {index}" in lines, lines


def test_small_set_is_read_first(library, monkeypatch):
    """The item with the small tag is found without a list of the large folder."""
    folder = library.folder("P")
    items = [library.item(files=[(folder, f"{n}.jpg")]) for n in range(5)]
    library.tag("x")
    library.conn.execute("INSERT INTO item_tags(item_id, tag_id, created_at) VALUES(?, 1, '')", (items[2],))
    monkeypatch.setattr(query, "FEW", 2)
    view = library.view("folder=P&tag=x&not=y")
    assert view.few
    lines = "\n".join(plan(library, view.select(9)))
    assert "files_present_folder" not in lines
    assert "SEARCH files EXISTS USING INDEX files_by_item (item_id=?)" in lines
    assert "item_tags_by_tag (tag_id=?)" in lines
    assert library.ids("folder=P&tag=x&not=y") == [items[2]]
    assert not library.view("folder=P&not=x").few
