import pytest

OLD = 9001  # the id of a merged item


@pytest.fixture
def items(db):
    """Two photos and two videos in two source folders, one day apart. The first also has the id OLD."""
    ids = []
    with db.write() as connection:
        for name in ("A", "B"):
            connection.execute(
                "INSERT INTO folders(name, name_key, path, state) VALUES (?1, lower(?1), '/none', 'ok')",
                (name,),
            )
        for number, media_type in enumerate(("photo", "photo", "video", "video"), 1):
            item = connection.execute(
                """INSERT INTO items(media_type, name, name_sort, taken_at, taken_from, created_at)
                   VALUES (?, 'x', 'x', ?, 'mtime', '')""",
                (media_type, f"2024-01-0{number}T00:00:00"),
            ).lastrowid
            connection.execute(
                "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns) VALUES (?, ?, ?, 1, 1)",
                (item, 1 + number % 2, f"{number}.x"),
            )
            ids.append(item)
        connection.execute("INSERT INTO item_redirects(old_id, item_id) VALUES (?, ?)", (OLD, ids[0]))
    return ids


def create(client, name="Album", kind="manual", **fields):
    return client.post("/api/albums", json={"name": name, "kind": kind, **fields})


def saved(client, query, name="Saved"):
    answer = create(client, name, "query", query=query)
    assert answer.status_code == 201, answer.json()
    return answer.json()


def change(client, album, **items):
    return client.post(f"/api/albums/{album['id']}/items", json=items)


def view(client, querystring):
    answer = client.get(f"/api/items?{querystring}").json()
    return [item["id"] for item in answer["items"]], [notice["code"] for notice in answer["notices"]]


def error(answer):
    return answer.status_code, answer.json()["error"]["code"]


def albums(client):
    return client.get("/api/albums").json()["albums"]


def test_create_rename_delete_keeps_items(client, db, items):
    before = db.change
    answer = create(client, " Trip ", item_ids=items[:2])
    assert answer.status_code == 201
    album = answer.json()
    assert album["created_at"].endswith("Z")
    assert album == {
        "id": album["id"],
        "name": "Trip",
        "kind": "manual",
        "query": None,
        "count": 2,
        "cover": {"id": items[1], "revision": 1},
        "created_at": album["created_at"],
    }
    assert db.change > before
    assert albums(client) == [album]

    renamed = client.patch(f"/api/albums/{album['id']}", json={"name": "Trip 2"})
    assert renamed.json() == {**album, "name": "Trip 2"}

    path = f"/api/albums/{album['id']}"
    assert (client.delete(path).status_code, client.delete(path).status_code) == (204, 404)
    assert albums(client) == []
    assert sorted(view(client, "")[0]) == items
    assert create(client).json()["id"] > album["id"]


def test_mixed_folders_and_many_albums(client, items):
    first = create(client, "first").json()
    second = create(client, "Second", item_ids=items[:1]).json()
    assert (first["count"], first["cover"]) == (0, None)
    assert change(client, first, add=items).json() == {"count": 4}
    assert change(client, first, add=items[:1], remove=items[2:]).json() == {"count": 2}
    # One item from each source folder, and one item in both albums.
    assert view(client, f"album={first['id']}")[0] == [items[1], items[0]]
    assert view(client, f"album={first['id']}&folder=A")[0] == [items[1]]
    details = client.get(f"/api/items/{items[0]}").json()
    assert details["albums"] == [
        {"id": second["id"], "name": "Second"},
        {"id": first["id"], "name": "first"},
    ]


def test_saved_query_updates(client, items):
    album = saved(client, "sort=date&tag=x&type=cat&type=video&order=desc&seconds=4")
    assert (album["query"], album["count"], album["cover"]) == ("type=video&tag=x", 0, None)
    client.post("/api/items/tags", json={"item_ids": items, "add": ["x"]})
    [listed] = albums(client)
    assert (listed["count"], listed["cover"]["id"]) == (2, items[3])
    assert view(client, f"album={album['id']}")[0] == [items[3], items[2]]
    client.post("/api/items/tags", json={"item_ids": items[3:], "remove": ["x"]})
    assert view(client, f"album={album['id']}")[0] == [items[2]]
    assert error(change(client, album, add=items)) == (409, "saved_query")


def test_both_kinds_in_one_list(client, items):
    create(client, "b", item_ids=items)
    saved(client, "", "A")
    saved(client, "type=video", "c")
    assert [(album["name"], album["kind"], album["count"]) for album in albums(client)] == [
        ("A", "query", 4),
        ("b", "manual", 4),
        ("c", "query", 2),
    ]


def test_missing_items_do_not_count(client, db, items):
    album = create(client, item_ids=items).json()
    with db.write() as connection:
        connection.execute("UPDATE items SET missing_since = '2025-01-01' WHERE id = ?", (items[3],))
    [listed] = albums(client)
    assert (listed["count"], listed["cover"]["id"]) == (3, items[2])
    assert change(client, album, add=items).json() == {"count": 3}


def test_deleted_album_in_a_saved_query(client, items):
    album = create(client, item_ids=items).json()
    outer = saved(client, f"album={album['id']}&type=video")
    assert outer["count"] == 2
    client.delete(f"/api/albums/{album['id']}")
    [listed] = albums(client)
    assert (listed["count"], listed["cover"]) == (0, None)
    assert view(client, f"album={outer['id']}") == ([], ["unknown_album"])


def test_saved_query_needs_an_existing_album(client, items):
    future = create(client).json()["id"] + 1
    for album in (future, future + 1):
        assert error(create(client, "x", "query", query=f"album={album}")) == (400, "invalid_album")
    album = future - 1
    for _ in range(9):
        album = saved(client, f"album={album}")["id"]
    assert len(albums(client)) == 10
    album = saved(client, f"album={album}")["id"]
    assert error(create(client, "x", "query", query=f"album={album}")) == (400, "invalid_album")


def test_saved_query_uses_at_most_50_tags(client, db, items):
    def tags(key, first, last):
        return "&".join(f"{key}=t{number}" for number in range(first, last + 1))

    message = "at most 50 tags"
    inner = saved(client, tags("tag", 1, 20) + "&" + tags("any", 21, 30))
    middle = saved(client, f"album={inner['id']}&" + tags("not", 31, 50))
    saved(client, f"album={middle['id']}&type=video")
    for query in (f"album={middle['id']}&tag=t51", tags("tag", 1, 51)):
        answer = create(client, "x", "query", query=query)
        assert error(answer) == (400, "invalid_album")
        assert message in answer.json()["error"]["message"]
    assert len(albums(client)) == 3
    # An album from before this limit still opens.
    with db.write() as connection:
        connection.execute("UPDATE albums SET query = query || '&any=t51' WHERE id = ?", (middle["id"],))
    assert view(client, f"album={middle['id']}")[1].count("unknown_album") == 0
    assert len(albums(client)) == 3


def test_edit_with_redirected_id(client, items):
    album = create(client, item_ids=[OLD, items[0]]).json()
    assert (album["count"], album["cover"]["id"]) == (1, items[0])
    assert change(client, album, remove=[OLD]).json() == {"count": 0}
    assert change(client, album, add=[OLD]).json() == {"count": 1}
    assert error(change(client, album, add=[OLD], remove=[items[0]])) == (400, "invalid_items")


def test_bad_requests_change_nothing(client, db, items):
    album = create(client).json()
    before = db.change
    for fields in (
        {"kind": "query"},
        {"kind": "query", "query": "", "item_ids": items},
        {"query": "type=photo"},
    ):
        assert error(create(client, **fields)) == (400, "invalid_album"), fields
    for name in ("", " ", "x" * 101, "a\tb"):
        assert error(create(client, name)) == (400, "invalid_name")
        assert error(client.patch(f"/api/albums/{album['id']}", json={"name": name})) == (400, "invalid_name")
    assert error(create(client, item_ids=[items[0], 12345])) == (404, "not_found")
    assert error(change(client, album, add=[items[0], 12345])) == (404, "not_found")
    assert error(change(client, album, add=list(range(1, 300)), remove=list(range(300, 600)))) == (
        400,
        "too_many_items",
    )
    assert error(create(client, kind="other")) == (422, "invalid_request")
    assert error(change(client, {"id": 99}, add=items)) == (404, "not_found")
    assert error(client.patch("/api/albums/99", json={"name": "x"})) == (404, "not_found")
    assert error(client.delete(f"/api/albums/{2**63}")) == (422, "invalid_request")
    assert ([entry["count"] for entry in albums(client)], db.change) == ([0], before)


def test_added_items_are_hashed_soon(client, db, items):
    create(client, item_ids=items[:1])
    with db.read() as connection:
        rows = connection.execute("SELECT dedupe_key, priority FROM jobs").fetchall()
    assert [tuple(row) for row in rows] == [(f"hash:{items[0]}:1", 5)]
