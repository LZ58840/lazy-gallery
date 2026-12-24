import datetime
import io
import os
import re
import threading
from pathlib import Path

import pytest
from PIL import Image

from lazy_gallery.errors import ApiError
from lazy_gallery.jobs import INTERRUPTED
from lazy_gallery.library import metadata
from lazy_gallery.media import ffmpeg, thumbs
from lazy_gallery.media.thumbs import make_thumb

FIXTURES = Path(os.environ["LG_FIXTURES"])
OLD = 9001  # the id of a merged item
GONE = 9002  # never existed
COPY = "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns) VALUES (?, 1, ?, 8, 0)"


@pytest.fixture
def library(db, add_item):
    """Five photos, one day apart, and a video. The third photo has the old id OLD."""
    ids = [
        add_item(FIXTURES / "photos/exif_date.jpg", f"p{day}.jpg", f"2024-01-0{day}T10:00:00")
        for day in range(1, 6)
    ]
    ids.append(add_item(FIXTURES / "direct/h264_aac.mp4", None, "2024-02-01T10:00:00"))
    write(db, "INSERT INTO item_redirects(old_id, item_id) VALUES (?, ?)", OLD, ids[2])
    return ids


def write(db, sql, *values):
    with db.write() as connection:
        return connection.execute(sql, values).lastrowid


def read(db, sql, *values):
    with db.read() as connection:
        return [dict(row) for row in connection.execute(sql, values)]


def ids(answer):
    return [item["id"] for item in answer["items"]]


def test_page(client, library, db):
    answer = client.get("/api/items").json()
    assert ids(answer) == library[::-1]
    assert answer["items"][-1] == {
        "id": library[0],
        "revision": 1,
        "media_type": "photo",
        "name": "p1.jpg",
        "taken_at": "2024-01-01T10:00:00",
        "width": None,
        "height": None,
        "duration_ms": None,
        "copies": 1,
        "error": None,
        "missing": False,
    }
    del answer["items"]
    assert answer == {
        "prev_cursor": None,
        "next_cursor": None,
        "ignored": [],
        "notices": [],
        "sort": "date",
        "order": "desc",
    }


def test_pages_forward_and_back(client, library):
    view = {"type": "photo", "sort": "name", "order": "asc", "limit": 2}
    first = client.get("/api/items", params=view).json()
    assert (ids(first), first["sort"], first["order"]) == (library[:2], "name", "asc")
    second = client.get("/api/items", params={**view, "cursor": first["next_cursor"]}).json()
    assert ids(second) == library[2:4]
    back = client.get("/api/items", params={**view, "cursor": second["prev_cursor"]}).json()
    assert ids(back) == library[:2]


def test_limit(client, library):
    assert len(client.get("/api/items?limit=2").json()["items"]) == 2
    for wrong in ("x", "-1", "", "²"):
        assert len(client.get("/api/items", params={"limit": wrong}).json()["items"]) == 6
    assert len(client.get("/api/items?limit=0").json()["items"]) == 1
    assert len(client.get("/api/items?limit=99999").json()["items"]) == 6


def test_wrong_cursor(client, library):
    by_name = client.get("/api/items?sort=name&limit=2").json()["next_cursor"]
    for cursor in ("x", "é", by_name):
        answer = client.get("/api/items", params={"cursor": cursor})
        assert (answer.status_code, answer.json()["error"]["code"]) == (400, "invalid_cursor")


def test_ignored_and_notices(client, library):
    answer = client.get("/api/items?type=cat&x=1&tag=nobody&folder=Nowhere&album=77").json()
    assert answer["ignored"] == [{"key": "type", "value": "cat"}, {"key": "x", "value": "1"}]
    assert {notice["code"] for notice in answer["notices"]} == {
        "unknown_tag",
        "unknown_folder",
        "unknown_album",
    }
    assert all(notice["message"].endswith(".") for notice in answer["notices"])
    assert answer["items"] == []


def test_around(client, library):
    view = library[::-1]  # newest first
    for limit in (1, 2, 3, 4, 10):
        for position, item in enumerate(view):
            answer = client.get(f"/api/items?around={item}&limit={limit}").json()
            assert (answer["position"], answer["id"]) == (position, item)
            first = answer["first_position"]
            assert ids(answer) == view[first : first + len(answer["items"])]
            assert item in ids(answer)


def test_around_an_item_outside_the_view(client, library):
    answer = client.get(f"/api/items?type=photo&around={library[5]}&limit=2").json()
    assert (answer["position"], answer["first_position"]) == (None, 0)
    assert ids(answer) == [library[4]]
    assert client.get(f"/api/items?around={GONE}").status_code == 404
    assert client.get("/api/items?around=x").status_code == 404


def test_page_at_a_position(client, library):
    view = library[::-1]  # newest first
    for position in range(len(view)):
        answer = client.get(f"/api/items?position={position}&limit=2").json()
        assert (answer["first_position"], ids(answer)) == (position, view[position : position + 2])
        assert answer["ignored"] == []
    answer = client.get("/api/items?position=99&limit=2").json()
    assert (answer["first_position"], ids(answer)) == (4, view[4:])
    for wrong in ("x", "-1", "²", "9" * 30):
        answer = client.get(f"/api/items?position={wrong}&limit=2").json()
        assert ids(answer) == view[:2]
        assert "first_position" not in answer
    cursor = client.get("/api/items?limit=2").json()["next_cursor"]
    assert ids(client.get(f"/api/items?position=5&limit=2&cursor={cursor}").json()) == view[2:4]


def test_count(client, library):
    assert client.get("/api/items/count").json() == {"count": 6}
    assert client.get("/api/items/count?type=video").json() == {"count": 1}


def test_stack_is_one_entry(client, library, db):
    write(db, COPY, library[0], "sub/copy.jpg")
    assert client.get("/api/items/count").json() == {"count": 6}
    assert client.get("/api/items?folder=Media/sub").json()["items"][0]["copies"] == 2
    files = client.get(f"/api/items/{library[0]}").json()["files"]
    assert [file["rel_path"] for file in files] == ["p1.jpg", "sub/copy.jpg"]
    # The primary file is gone: the next one is first.
    write(db, "UPDATE files SET present = 0 WHERE rel_path = 'p1.jpg'")
    files = client.get(f"/api/items/{library[0]}").json()["files"]
    assert [(file["rel_path"], file["present"]) for file in files] == [
        ("sub/copy.jpg", True),
        ("p1.jpg", False),
    ]


def test_details_of_a_photo(client, library, db):
    item = library[0]
    write(db, "INSERT INTO tags(id, name, name_key) VALUES (1, 'Zoo', 'zoo'), (2, 'beach', 'beach')")
    write(db, "INSERT INTO item_tags(item_id, tag_id, created_at) VALUES (?1, 1, ''), (?1, 2, '')", item)
    write(db, "INSERT INTO albums(id, name, kind, created_at) VALUES (4, 'Best', 'manual', '')")
    write(db, "INSERT INTO album_items(album_id, item_id, added_at) VALUES (4, ?, '')", item)
    write(db, "UPDATE items SET content_hash = x'00ff' WHERE id = ?", item)
    answer = client.get(f"/api/items/{item}").json()
    size = (FIXTURES / "photos/exif_date.jpg").stat().st_size
    assert {key: answer[key] for key in answer if key not in client.get("/api/items").json()["items"][0]} == {
        "taken_from": "mtime",
        "content_hash": "00ff",
        "tags": ["beach", "Zoo"],
        "albums": [{"id": 4, "name": "Best"}],
        "files": [
            {
                "id": 1,
                "folder": "Media",
                "rel_path": "p1.jpg",
                "present": True,
                "size": size,
                "mtime": "2020-09-13T12:26:40Z",
            }
        ],
        "display_url": f"/api/items/{item}/original",
        "playback": None,
        "has_audio": False,
    }


def test_opened_item_is_probed_soon(client, library, db, app, run_jobs):
    item = library[5]
    assert client.get(f"/api/items/{item}").json()["playback"] is None
    [job] = read(db, "SELECT kind, dedupe_key, priority FROM jobs")
    assert job == {"kind": "probe", "dedupe_key": f"probe:{item}:1", "priority": 5}
    run_jobs(app.state.jobs)
    answer = client.get(f"/api/items/{item}").json()
    codecs = 'video/mp4; codecs="avc1.64001F, mp4a.40.2"'
    assert answer["playback"] == {
        "original_type": codecs,
        "remux_type": codecs,
        "duration_ms": answer["duration_ms"],
    }
    assert answer["has_audio"] is True
    assert (answer["width"], answer["height"]) == (1280, 720)
    assert read(db, "SELECT * FROM jobs") == []


def test_neighbors(client, library):
    view = library[::-1]
    for index, item in enumerate(view):
        answer = client.get(f"/api/items/{item}/neighbors").json()
        assert (answer["id"], answer["index"], answer["count"]) == (item, index, 6)
        for side, expected in (("previous", index - 1), ("next", index + 1)):
            other = answer[side]
            assert (other and other["id"]) == (view[expected] if 0 <= expected < 6 else None)
            if other:
                there = client.get(f"/api/items/{other['id']}/neighbors").json()
                assert other["position"] == there["position"]


def test_neighbors_after_the_item_left_the_view(client, library, db):
    item = library[2]
    position = client.get(f"/api/items/{item}/neighbors?type=photo").json()["position"]
    write(db, "UPDATE items SET media_type = 'video', taken_at = '2030-01-01T00:00:00' WHERE id = ?", item)
    answer = client.get(f"/api/items/{item}/neighbors", params={"type": "photo", "position": position}).json()
    assert (answer["previous"]["id"], answer["next"]["id"]) == (library[3], library[1])
    assert (answer["position"], answer["index"], answer["count"]) == (position, None, 4)
    assert client.get(f"/api/items/{item}/neighbors?position=x").status_code == 400


def test_thumb(client, library, db, app, run_jobs):
    url = f"/api/items/{library[0]}/thumb"
    with db.write() as connection:
        payload = {"item_id": library[0], "revision": 1}
        app.state.jobs.enqueue(connection, "thumb", f"thumb:{library[0]}:1", payload)
    waiting = client.get(f"{url}?r=1")
    assert (waiting.status_code, waiting.headers["retry-after"]) == (503, "2")
    assert waiting.json()["error"]["code"] == "not_ready"
    assert [job["priority"] for job in read(db, "SELECT priority FROM jobs")] == [5]
    run_jobs(app.state.jobs)
    ready = client.get(f"{url}?r=1")
    assert (ready.status_code, ready.headers["content-type"]) == (200, "image/webp")
    assert "immutable" in ready.headers["cache-control"]
    assert Image.open(io.BytesIO(ready.content)).size == (400, 300)
    for old in ("?r=0", "", "?r=x"):
        assert "immutable" not in client.get(url + old).headers["cache-control"]


def test_picture_that_cannot_be_made(client, library, db, app, run_jobs, monkeypatch):
    broken, unreadable = library[0], library[1]
    write(db, "UPDATE items SET error = 'The photo is damaged.' WHERE id = ?", broken)
    answer = client.get(f"/api/items/{broken}/thumb")
    assert (answer.status_code, answer.json()["error"]["message"]) == (404, "The photo is damaged.")
    # An error of the disk is tried again, but not at once.
    jobs = app.state.jobs
    monkeypatch.setitem(jobs._handlers, "thumb", lambda job: Path("/nonexistent").read_bytes())
    url = f"/api/items/{unreadable}/thumb"
    assert client.get(url).status_code == 503
    run_jobs(jobs)
    assert client.get(url).status_code == 404
    write(db, "UPDATE jobs SET finished_at = '2020-01-01T00:00:00+00:00'")
    assert client.get(url).status_code == 503
    monkeypatch.setitem(jobs._handlers, "thumb", lambda job: make_thumb(db, app.state.config, job))
    run_jobs(jobs)
    assert client.get(url).status_code == 200


@pytest.mark.parametrize("step", ["probe", "frame"])
def test_timeout_is_not_a_fault_of_the_video(client, library, db, app, run_jobs, monkeypatch, step):
    video = library[5]
    if step == "frame":
        client.get(f"/api/items/{video}")  # probes it
        run_jobs(app.state.jobs)
    runs = []

    def slow(command, real=ffmpeg._started, **options):
        runs.append(command[0])
        return real(["sleep", "30"], **options)

    monkeypatch.setattr(ffmpeg, "_started", slow)
    monkeypatch.setattr(metadata, "PROBE_SECONDS", 0)
    monkeypatch.setattr(thumbs, "FRAME_SECONDS", 0)
    url = f"/api/items/{video}/thumb"
    assert client.get(url).status_code == 503
    run_jobs(app.state.jobs)
    assert runs == ["ffprobe" if step == "probe" else "ffmpeg"] * 3
    answer = client.get(url)
    assert (answer.status_code, answer.json()["error"]["message"]) == (404, f"{runs[0]} took too long.")
    assert read(db, "SELECT error FROM items WHERE id = ?", video) == [{"error": None}]
    monkeypatch.undo()
    long_ago = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=61)
    write(db, "UPDATE jobs SET finished_at = ?", long_ago.isoformat())
    assert client.get(url).status_code == 503
    run_jobs(app.state.jobs)
    assert client.get(url).status_code == 200


def test_display(client, add_item, db, app, run_jobs):
    heic = add_item(FIXTURES / "photos/photo.heic")
    jpeg = add_item(FIXTURES / "photos/exif_date.jpg")
    url = client.get(f"/api/items/{heic}").json()["display_url"]
    assert url == f"/api/items/{heic}/display?r=1"
    waiting = client.get(url)
    assert (waiting.status_code, waiting.headers["retry-after"]) == (503, "2")
    run_jobs(app.state.jobs)
    ready = client.get(url)
    assert (ready.status_code, ready.headers["content-type"]) == (200, "image/jpeg")
    assert "immutable" in ready.headers["cache-control"]
    assert client.get(f"/api/items/{jpeg}/display").status_code == 404
    # The cache removes the copies that nobody has watched for the longest time.
    write(db, "UPDATE cache_entries SET last_watched_at = '2020-01-01T00:00:00Z'")
    client.get(url)
    assert read(db, "SELECT last_watched_at FROM cache_entries")[0]["last_watched_at"] > "2026"
    # The cache has removed the file.
    write(db, "DELETE FROM cache_entries")
    assert client.get(url).status_code == 503


def test_original(client, library):
    data = (FIXTURES / "direct/h264_aac.mp4").read_bytes()
    url = f"/api/items/{library[5]}/original"
    whole = client.get(url)
    assert (whole.status_code, whole.headers["content-type"], whole.content) == (200, "video/mp4", data)
    assert whole.headers["x-content-type-options"] == "nosniff"
    part = client.get(url, headers={"Range": "bytes=100-199"})
    assert (part.status_code, part.content) == (206, data[100:200])
    head = client.head(url)
    assert (head.status_code, head.content, head.headers["content-length"]) == (200, b"", str(len(data)))


def test_original_of_a_stack(client, library, db, tmp_path):
    item, root = library[0], tmp_path / "media"
    (root / "copy.png").write_bytes(b"the copy")
    copy = write(db, COPY, item, "copy.png")
    [first] = read(db, "SELECT id FROM files WHERE item_id = ? AND id <> ?", item, copy)
    url = f"/api/items/{item}/original"
    assert client.get(url).headers["content-type"] == "image/jpeg"
    named = client.get(f"{url}?file={copy}")
    assert (named.content, named.headers["content-type"]) == (b"the copy", "image/png")
    [foreign] = read(db, "SELECT id FROM files WHERE item_id = ?", library[1])
    for wrong in (foreign["id"], GONE, "x", "", "../p1.jpg"):
        assert client.get(url, params={"file": wrong}).status_code == 404
    # Without the primary file, the next one that opens is used. A named file has no substitute.
    (root / "p1.jpg").unlink()
    assert client.get(url).content == b"the copy"
    assert client.get(f"{url}?file={first['id']}").status_code == 404


def test_symlink_swapped_after_scan_is_refused(client, library, tmp_path):
    (tmp_path / "secret").write_text("secret")
    path = tmp_path / "media/p1.jpg"
    path.unlink()
    path.symlink_to(tmp_path / "secret")
    answer = client.get(f"/api/items/{library[0]}/original")
    assert answer.status_code == 404
    assert str(tmp_path) not in answer.text


def test_removed_source_folder(client, library, db, app, run_jobs):
    client.get(f"/api/items/{library[0]}/thumb")
    run_jobs(app.state.jobs)
    assert client.get(f"/api/items/{library[0]}/thumb").status_code == 200
    write(db, "UPDATE folders SET active = 0")
    write(db, "UPDATE files SET present = 0")
    for kind in ("thumb", "display", "original"):
        assert client.get(f"/api/items/{library[0]}/{kind}").status_code == 404
    assert read(db, "SELECT * FROM jobs") == []


def test_missing_item(client, library, db):
    write(db, "UPDATE items SET missing_since = '2026-01-01T00:00:00Z' WHERE id = ?", library[0])
    write(db, "UPDATE files SET present = 0 WHERE item_id = ?", library[0])
    assert client.get("/api/items/count").json() == {"count": 5}
    [card] = client.get("/api/items?missing=1").json()["items"]
    assert (card["missing"], card["copies"]) == (True, 0)
    answer = client.get(f"/api/items/{library[0]}").json()
    assert (answer["missing"], answer["files"][0]["present"]) == (True, False)
    assert client.get(f"/api/items/{library[0]}/thumb").status_code == 404
    assert read(db, "SELECT * FROM jobs") == []


ROUTES = [
    "/api/items?around={}",
    "/api/items/{}",
    "/api/items/{}/neighbors",
    "/api/items/{}/thumb",
    "/api/items/{}/display",
    "/api/items/{}/original",
]


def test_old_id_works_in_every_route(client, library, app, run_jobs):
    current = library[2]
    client.get(f"/api/items/{current}/thumb")
    run_jobs(app.state.jobs)
    for route in ROUTES:
        by_old, by_new = client.get(route.format(OLD)), client.get(route.format(current))
        assert (by_old.status_code, by_old.content) == (by_new.status_code, by_new.content), route
        if by_old.headers["content-type"] == "application/json" and by_old.status_code == 200:
            assert by_old.json()["id"] == current
        for wrong in (GONE, "x", "-1", "9" * 30, "²"):
            assert client.get(route.format(wrong)).status_code == 404, route


def test_every_item_route_is_in_the_list():
    """A new GET route for an item must be added to ROUTES."""
    from lazy_gallery.routes.items import router

    found = {re.sub(r"{\w+}", "{}", route.path) for route in router.routes if "GET" in route.methods}
    assert found - {"/api/items", "/api/items/count"} == set(ROUTES[1:])


def test_waiting_picture_needs_no_write(client, library, db):
    """Otherwise every request of a grid waits for the writer."""
    url = f"/api/items/{library[0]}"
    client.get(f"{url}/thumb")
    client.get(url)
    answers = []

    def ask():
        answers.extend(client.get(path).status_code for path in (f"{url}/thumb", url))

    thread = threading.Thread(target=ask)
    with db.write():
        thread.start()
        thread.join(5)
        assert answers == [503, 200]


def test_opened_item_whose_probe_failed_is_not_probed_again(client, library, db, app, run_jobs, monkeypatch):
    monkeypatch.setitem(app.state.jobs._handlers, "probe", lambda job: Path("/nonexistent").read_bytes())
    url = f"/api/items/{library[0]}"
    client.get(url)
    run_jobs(app.state.jobs)
    client.get(url)
    states = "SELECT state FROM jobs"
    assert read(db, states) == [{"state": "failed"}]
    write(db, "UPDATE jobs SET finished_at = '2020-01-01T00:00:00Z'")
    client.get(url)
    assert read(db, states) == [{"state": "failed"}, {"state": "queued"}]


def test_picture_that_stopped_the_server_is_not_made_again(client, library, db, app, run_jobs, monkeypatch):
    monkeypatch.setitem(app.state.jobs._handlers, "thumb", lambda job: Path("/nonexistent").read_bytes())
    url = f"/api/items/{library[0]}/thumb"
    client.get(url)
    run_jobs(app.state.jobs)
    write(db, "UPDATE jobs SET finished_at = '2020-01-01T00:00:00Z', error = ?", INTERRUPTED)
    assert client.get(url).status_code == 404


@pytest.mark.parametrize("attempts", [0, 2])  # after 2 crashes, the full cache meets the last attempt
def test_full_cache_delays_a_display_copy_only_shortly(
    client, add_item, db, app, run_jobs, monkeypatch, attempts
):
    runs = []
    cache = app.state.playback._cache

    def full(size):
        runs.append(size)
        raise ApiError(507, "cache_full", "The cache is full.")

    monkeypatch.setattr(cache, "make_room", full)
    url = f"/api/items/{add_item(FIXTURES / 'photos/photo.heic')}/display"
    client.get(url)
    write(db, "UPDATE jobs SET attempts = ?", attempts)
    run_jobs(app.state.jobs)
    assert len(runs) == 1
    monkeypatch.undo()
    for _ in range(2):
        waiting = client.get(url)
        assert (waiting.status_code, waiting.headers["retry-after"]) == (503, "30")
        assert waiting.json()["error"]["message"] == "The cache is full."
    assert [job["state"] for job in read(db, "SELECT state FROM jobs")] == ["failed"]
    long_ago = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=31)
    write(db, "UPDATE jobs SET finished_at = ?", long_ago.isoformat())
    assert client.get(url).json()["error"]["code"] == "not_ready"
    run_jobs(app.state.jobs)
    assert client.get(url).status_code == 200


def test_display_copy_never_removes_a_playing_video(client, add_item, db, app, run_jobs):
    """A request without a write can start it."""
    cache = app.state.playback._cache
    cache._limit = cache._grace = 10**6
    video = add_item(FIXTURES / "direct/h264_aac.mp4")
    session = cache.open(video, 1, "hls", "p", 2 * 10**6)
    client.get(f"/api/items/{add_item(FIXTURES / 'photos/photo.heic')}/display")
    run_jobs(app.state.jobs)
    assert read(db, "SELECT id, kind FROM cache_entries") == [{"id": session.entry_id, "kind": "hls"}]
    assert cache.touch(session.token)


@pytest.mark.parametrize("limit", ["9" * 19, "9" * 5000])
def test_very_long_limit(client, library, limit):
    assert len(client.get(f"/api/items?limit={limit}").json()["items"]) == 6
