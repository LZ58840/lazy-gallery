import pytest

from lazy_gallery.jobs import INTERRUPTED

OLD = 9001  # the id of a merged item


@pytest.fixture
def items(db):
    """Three items without a hash. The last one also has the old id OLD."""
    with db.write() as connection:
        ids = [add_item(connection, name) for name in ("a.jpg", "b.jpg", "c.jpg")]
        connection.execute("INSERT INTO item_redirects(old_id, item_id) VALUES (?, ?)", (OLD, ids[2]))
    return ids


def add_item(connection, name):
    return connection.execute(
        """INSERT INTO items(media_type, name, name_sort, taken_at, taken_from, created_at)
           VALUES ('photo', ?1, ?1, '2024-01-01T00:00:00', 'mtime', '')""",
        (name,),
    ).lastrowid


def change(client, item_ids, **tags):
    return client.post("/api/items/tags", json={"item_ids": item_ids, **tags})


def tags(client):
    return {tag["name"]: tag["count"] for tag in client.get("/api/tags").json()["tags"]}


def error(answer):
    return answer.status_code, answer.json()["error"]["code"]


def test_add_remove(client, db, items):
    before = db.change
    answer = change(client, items[:2], add=["  Beach ", "Anna", "BEACH"])
    assert (answer.status_code, answer.json()) == (200, {"updated": 2, "ids": {}})
    assert db.change > before
    assert tags(client) == {"Anna": 2, "Beach": 2}
    assert client.get("/api/items/count?tag=beach").json() == {"count": 2}

    # Again, now with another spelling and with one item that has it already.
    assert change(client, items[1:], add=["beach"], remove=["anna", "unknown"]).json()["updated"] == 2
    assert tags(client) == {"Anna": 1, "Beach": 3}

    # A tag without items is gone, so it can come back in another spelling.
    change(client, items, remove=["Beach"])
    assert tags(client) == {"Anna": 1}
    change(client, items[:1], add=["beach"])
    assert tags(client) == {"Anna": 1, "beach": 1}


def test_counts_leave_out_missing_items(client, db, items):
    change(client, items, add=["all"])
    change(client, items[:1], add=["gone"])
    with db.write() as connection:
        connection.execute("UPDATE items SET missing_since = '2025-01-01' WHERE id = ?", (items[0],))
    assert tags(client) == {"all": 2, "gone": 0}


@pytest.mark.parametrize("name", ["", "  ", "x" * 101, "a\nb", "a\0", "a\x7f", "a\u2028b"])
def test_bad_names_refused(client, items, name):
    for key in ("add", "remove"):
        assert error(change(client, items, **{key: ["good", name]})) == (400, "invalid_name")
    assert tags(client) == {}


def test_names_stay_data(client, items):
    names = ["x" * 100, "'; DROP TABLE tags; --", "50%", "👩‍👩‍👧", "a&b=c"]
    assert change(client, items[:1], add=names).status_code == 200
    assert set(tags(client)) == set(names)


def test_failed_request_changes_nothing(client, db, items):
    before = db.change
    assert error(change(client, [items[0], 12345], add=["x"])) == (404, "not_found")
    assert error(change(client, list(range(1, 502)), add=["x"])) == (400, "too_many_items")
    assert error(change(client, items, add=["x"], remove=["X "])) == (400, "invalid_tags")
    assert error(change(client, items, add=[str(n) for n in range(51)])) == (400, "invalid_tags")
    for bad in ([0], [2**63], ["1"], [True], None):
        assert error(change(client, bad, add=["x"])) == (422, "invalid_request")
    assert change(client, [], add=["x"]).json() == {"updated": 0, "ids": {}}
    assert (tags(client), db.change) == ({}, before)


def test_edit_with_redirected_id(client, items):
    answer = change(client, [OLD, items[2], items[0]], add=["x"])
    assert answer.json() == {"updated": 2, "ids": {str(OLD): items[2]}}
    found = client.get("/api/items?tag=x").json()["items"]
    assert [item["id"] for item in found] == [items[2], items[0]]
    assert change(client, [OLD], remove=["x"]).json() == {"updated": 1, "ids": {str(OLD): items[2]}}
    assert tags(client) == {"x": 1}


def test_a_hash_that_stopped_the_server_is_not_queued_again(client, db, items):
    with db.write() as connection:
        connection.execute(
            """INSERT INTO jobs(kind, dedupe_key, priority, payload, state, error, attempts, created_at)
               VALUES ('hash', ?, 30, '{}', 'failed', ?, 3, '')""",
            (f"hash:{items[0]}:1", INTERRUPTED),
        )
    change(client, items[:2], add=["x"])

    def queued():
        with db.read() as connection:
            return [
                row["dedupe_key"] for row in connection.execute("SELECT * FROM jobs WHERE state = 'queued'")
            ]

    assert queued() == [f"hash:{items[1]}:1"]
    with db.write() as connection:  # the file was changed
        connection.execute("UPDATE items SET revision = 2 WHERE id = ?", (items[0],))
    change(client, items[:1], add=["y"])
    assert queued() == [f"hash:{items[1]}:1", f"hash:{items[0]}:2"]


def test_changed_items_are_hashed_sooner(client, db):
    with db.write() as connection:
        ids = [add_item(connection, f"{number}.jpg") for number in range(500)]
        connection.execute("UPDATE items SET content_hash = x'00' WHERE id = ?", (ids[0],))
        connection.execute("UPDATE items SET missing_since = '2025-01-01' WHERE id = ?", (ids[1],))

    def hashes():
        with db.read() as connection:
            rows = connection.execute("SELECT dedupe_key, priority FROM jobs WHERE kind = 'hash'")
            return {int(row["dedupe_key"].split(":")[1]): row["priority"] for row in rows}

    change(client, ids, add=["x"])
    assert hashes() == dict.fromkeys(ids[2:], 25)
    change(client, ids[:50], add=["y"])
    assert hashes() == dict.fromkeys(ids[2:50], 5) | dict.fromkeys(ids[50:], 25)


def test_real_scan_after_a_bulk_tag(client, library, monkeypatch):
    """Like test_scan_now_not_delayed_by_bulk_tag in test_jobs.py, with the real routes, scan and hash."""
    folder = library.add("A")
    with library.db.write() as connection:
        connection.execute("DELETE FROM jobs")
        for number in range(1, 10_001):
            (library.root / f"A/{number}.jpg").write_text(f"old {number}")
            state = (library.root / f"A/{number}.jpg").stat()
            connection.execute(
                """INSERT INTO items(
                     id, media_type, name, name_sort, taken_at, taken_from, probe_json, created_at)
                   VALUES (?1, 'photo', ?2, ?2, '2024', 'metadata', '{}', '')""",
                (number, f"{number}.jpg"),
            )
            connection.execute(
                "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns) VALUES (?, ?, ?, ?, ?)",
                (number, folder, f"{number}.jpg", state.st_size, state.st_mtime_ns),
            )
    order = []

    def tag(first, count, name):
        change = {"item_ids": list(range(first, first + count)), "add": [name]}
        assert client.post("/api/items/tags", json=change).status_code == 200

    def scan(job, real=library.jobs._handlers["scan"]):
        order.append("scan starts")
        real(job)
        order.append("scan ends")

    def hash(job, real=library.jobs._handlers["hash"]):
        order.append("hash")
        if len(order) == 1:  # "Scan now" while the first hash runs
            assert client.post("/api/scans").status_code == 202
            tag(9000, 40, "small change")
            for number in range(1200):  # three batches of new files
                library.write(f"A/new/{number}.jpg", f"new {number}")
        real(job)

    monkeypatch.setitem(library.jobs._handlers, "scan", scan)
    monkeypatch.setitem(library.jobs._handlers, "hash", hash)
    for first in range(1, 10_001, 500):
        tag(first, 500, "bulk")
    while "scan ends" not in order:
        assert library.jobs.run_next("disk")
    assert order == ["hash", "scan starts", "hash", "hash", "hash", "scan ends"]
    assert library.value("SELECT count(*) FROM items") == 11_200
