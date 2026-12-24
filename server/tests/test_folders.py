import os
import shutil
import threading
from pathlib import Path

import pytest

from lazy_gallery.library import scan
from lazy_gallery.query import compile_filter, page, parse


@pytest.fixture
def api(client, library, app):
    """The routes. The scans run with library.scan(), on the same database."""
    return client


def add(api, path, name=None):
    return api.post("/api/folders", json={"path": str(path)} | ({"name": name} if name else {}))


def scans(library):
    return library.rows("SELECT state FROM jobs WHERE kind = 'scan'")


def error(answer):
    return answer.status_code, answer.json()["error"]["code"]


def test_add(api, library):
    assert api.get("/api/folders").json() == {"folders": []}
    library.write("Photos/x.jpg", "x")
    answer = add(api, library.root / "Photos")
    assert answer.status_code == 201
    folder = answer.json()
    assert folder == {
        "id": folder["id"],
        "name": "Photos",
        "path": str(library.root / "Photos"),
        "state": "ok",
        "state_detail": None,
        "count": 0,
        "last_scan_at": None,
        "looks_empty": False,
    }
    assert scans(library) == [("queued",)]
    library.scan()
    [folder] = api.get("/api/folders").json()["folders"]
    assert folder["count"] == 1
    assert folder["last_scan_at"].endswith("Z")
    assert library.names() == ["x.jpg"]


def test_symlinks_in_a_folder_path_are_resolved(api, library):
    (library.root / "real").mkdir()
    (library.root / "link").symlink_to(library.root / "real")
    assert add(api, library.root / "link").json()["path"] == str(library.root / "real")
    assert add(api, library.root / "link", "again").status_code == 409


def test_invalid_folder_is_refused(api, library, config):
    library.write("Photos/sub/x.jpg", "x")
    (library.root / "closed").mkdir(mode=0)
    (library.root / "into_home").symlink_to(config.home)
    (library.root / "into_photos").symlink_to(library.root / "Photos/sub")
    for own in ("cache", "thumbs", "backups"):
        (config.home.parent / f"disk_{own}/sub").mkdir(parents=True)
        shutil.rmtree(config.home / own)
        (config.home / own).symlink_to(config.home.parent / f"disk_{own}/sub")
    assert add(api, library.root / "Photos").status_code == 201
    before = library.rows("SELECT * FROM folders"), library.rows("SELECT * FROM jobs")
    for path, status, word in (
        ("", 400, "absolute"),
        ("Photos", 400, "absolute"),
        ("../media/Photos", 400, "absolute"),
        (library.root / "none", 400, "does not exist"),
        (library.root / "Photos/sub/x.jpg", 400, "not a folder"),
        (library.root / "closed", 400, "not allowed"),
        ("/a\0b", 400, "not valid"),
        ("/a\ud800", 400, "not valid"),
        (config.home, 400, "app data"),
        (config.home / "cache", 400, "app data"),
        (config.home.parent, 400, "app data"),
        ("/", 400, "app data"),
        (library.root / "into_home", 400, "app data"),
        (config.home.parent / "disk_cache", 400, "app data"),
        (config.home.parent / "disk_thumbs/sub", 400, "app data"),
        (config.home.parent / "disk_backups", 400, "app data"),
        (library.root / "Photos", 409, "Photos"),
        (library.root / "Photos/sub", 409, "Photos"),
        (library.root / "Photos/../Photos/sub", 409, "Photos"),
        (library.root / "into_photos", 409, "Photos"),
        (library.root, 409, "Photos"),
    ):
        # Not json=, because it refuses to send half of a surrogate pair.
        text = str(path).replace("\0", "\\u0000").replace("\ud800", "\\ud800")
        answer = api.post("/api/folders", content=f'{{"path": "{text}", "name": "new"}}')
        found = answer.json()["error"]
        assert answer.status_code == status, (path, found)
        assert word in found["message"], path
        assert found.get("folder") == ("Photos" if status == 409 else None)
    assert (library.rows("SELECT * FROM folders"), library.rows("SELECT * FROM jobs")) == before


def test_similar_path_is_not_nested(api, library):
    for name in ("Photos", "Photos 2"):
        (library.root / name).mkdir()
        assert add(api, library.root / name).status_code == 201


def test_invalid_name_is_refused(api, library):
    for name in ("one", "two"):
        (library.root / name).mkdir()
    first = add(api, library.root / "one", "  Straße ").json()
    assert first["name"] == "Straße"
    for name in ("", "  ", "a/b", "a\nb"):
        answer = api.post("/api/folders", json={"path": str(library.root / "two"), "name": name})
        assert error(answer) == (400, "invalid_name")
    taken = add(api, library.root / "two", "STRASSE")
    assert error(taken) == (409, "name_taken")
    assert taken.json()["error"]["folder"] == "Straße"
    # Its own name in other letters is not taken.
    assert api.patch(f"/api/folders/{first['id']}", json={"name": "STRASSE"}).json()["name"] == "STRASSE"


def test_rename_updates_saved_queries(api, library):
    library.write("a/sub/x.jpg", "x")
    folder = add(api, library.root / "a", "Old name").json()
    library.scan()
    queries = ["folder=old%20name/sub&tag=t", "folder=Other", "type=photo"]
    for query in queries:
        library.run("INSERT INTO albums(name, kind, query, created_at) VALUES ('q', 'query', ?, '')", query)
    answer = api.patch(f"/api/folders/{folder['id']}", json={"name": "New"})
    assert answer.json()["name"] == "New"
    assert library.rows("SELECT query FROM albums ORDER BY id") == [
        ("folder=New/sub&tag=t",),
        ("folder=Other",),
        ("type=photo",),
    ]
    assert scans(library) == []  # a new name needs no scan
    with library.db.read() as connection:
        view = compile_filter(parse("folder=New/sub").filter, connection)
        assert page(connection, view, 10).ids == (library.item("New/sub/x.jpg"),)


def test_change_path(api, library):
    library.write("a/x.jpg", "x")
    folder = add(api, library.root / "a").json()
    library.scan()
    item = library.item("a/x.jpg")
    # Two changes before a scan: the items still belong to the first path.
    (library.root / "between").mkdir()
    for name in ("between", "disk"):
        if name == "disk":
            library.move("a", "disk")
        answer = api.patch(f"/api/folders/{folder['id']}", json={"path": str(library.root / name)})
        assert answer.json()["path"] == str(library.root / name)
    assert library.value("SELECT previous_path FROM folders") == str(library.root / "a")
    assert scans(library) == [("queued",)]
    library.scan()
    assert library.item("a/x.jpg") == item
    assert library.value("SELECT previous_path FROM folders") is None
    nowhere = api.patch(f"/api/folders/{folder['id']}", json={"path": str(library.root / "a")})
    assert error(nowhere) == (400, "invalid_folder")
    assert api.get("/api/folders").json()["folders"][0]["path"] == str(library.root / "disk")


def test_wider_path_keeps_items(api, library):
    library.write("disk/a/x.jpg", "x")
    library.write("disk/b/y.jpg", "y")
    folder = add(api, library.root / "disk/a").json()
    library.scan()
    item = library.item("a/x.jpg")
    api.patch(f"/api/folders/{folder['id']}", json={"path": str(library.root / "disk")})
    library.scan()
    assert library.item("a/a/x.jpg") == item
    assert library.names() == ["x.jpg", "y.jpg"]


def test_remove_and_add_again(api, library):
    library.write("a/only.jpg", "only")
    library.write("a/copy.jpg", "same")
    library.write("b/other name.jpg", "same")
    a = add(api, library.root / "a").json()
    add(api, library.root / "b")
    library.scan()
    library.hash_all()
    only, copy = library.item("a/only.jpg"), library.item("a/copy.jpg")
    library.tag("a/only.jpg", "t")
    source = (library.root / "a/only.jpg").stat()

    assert api.get(f"/api/folders/{a['id']}/removal").json() == {"hidden": 1}
    assert api.delete(f"/api/folders/{a['id']}").json() == {"hidden": 1}
    assert [folder["name"] for folder in api.get("/api/folders").json()["folders"]] == ["b"]
    assert library.names() == ["other name.jpg"]  # the remaining copy gives the name
    assert sorted(library.rows("SELECT item_id, present FROM files")) == sorted([(only, 0), (copy, 1)])
    assert (library.root / "a/only.jpg").stat() == source
    assert error(api.delete(f"/api/folders/{a['id']}")) == (404, "not_found")

    add(api, library.root / "a")
    library.scan()
    library.hash_all()
    assert library.item("a/only.jpg") == only
    assert library.item("a/copy.jpg") == library.item("b/other name.jpg") == copy
    assert library.tags(only) == "t"
    library.scan()
    assert library.value("SELECT count(*) FROM folders") == 2  # no file refers to the removed one


def test_change_cancels_the_running_scan(api, library, monkeypatch):
    library.write("a/x.jpg", "x")
    (library.root / "b").mkdir()
    add(api, library.root / "a")
    make_plan = scan.make_plan

    def add_meanwhile(comparison, hashes):
        monkeypatch.setattr(scan, "make_plan", make_plan)
        assert add(api, library.root / "b").status_code == 201
        return make_plan(comparison, hashes)

    monkeypatch.setattr(scan, "make_plan", add_meanwhile)
    library.scan()
    assert library.names() == []
    assert scans(library) == [("queued",)]
    library.scan()
    assert library.names() == ["x.jpg"]


def test_two_conflicting_requests_at_once(api, library, monkeypatch):
    """Both requests pass the checks on the disk before one of them writes."""
    from lazy_gallery.library import folders

    (library.root / "a/sub").mkdir(parents=True)
    together = threading.Barrier(2, timeout=10)
    resolve = folders.resolve_folder

    def slow_resolve(path, home):
        found = resolve(path, home)
        together.wait()
        return found

    monkeypatch.setattr(folders, "resolve_folder", slow_resolve)
    answers = []
    threads = [
        threading.Thread(target=lambda path=path: answers.append(add(api, path).status_code))
        for path in (library.root / "a", library.root / "a/sub")
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answers) == [201, 409]


def test_confirm_empty(api, library):
    library.write("a/x.jpg", "x")
    folder = add(api, library.root / "a").json()
    library.scan()
    (library.root / "a/x.jpg").unlink()
    library.scan()
    [shown] = api.get("/api/folders").json()["folders"]
    assert (shown["state"], shown["looks_empty"], shown["count"]) == ("unavailable", True, 1)
    job = api.post(f"/api/folders/{folder['id']}/confirm-empty").json()["job"]
    assert library.rows("SELECT id FROM jobs WHERE kind = 'scan'") == [(job,)]
    library.scan()
    [shown] = api.get("/api/folders").json()["folders"]
    assert (shown["state"], shown["looks_empty"], shown["count"]) == ("ok", False, 0)
    assert library.names() == []


def test_tree(api, library):
    for path in ("a/x.jpg", "a/B/y.jpg", "a/B/deep/z.jpg", "a/B/deep/z2.jpg", "a/B%/w.jpg", "a/c/v.jpg"):
        library.write(path, path)
    add(api, library.root / "a", "Name")
    library.scan()

    def tree(folder=None):
        answer = api.get("/api/folders/tree", params={"folder": folder} if folder else {})
        return [(entry["name"], entry["path"]) for entry in answer.json()["folders"]]

    assert tree() == [("Name", "Name")]
    assert tree("name") == [("B", "Name/B"), ("B%", "Name/B%"), ("c", "Name/c")]
    assert tree("Name/B") == [("deep", "Name/B/deep")]
    assert tree("Name/B/deep") == tree("Name/none") == []
    assert error(api.get("/api/folders/tree", params={"folder": "none"})) == (404, "not_found")


def test_unknown_folder(api):
    for method, path in (("PATCH", ""), ("DELETE", ""), ("GET", "/removal"), ("POST", "/confirm-empty")):
        body = {"json": {"name": "x"}} if method == "PATCH" else {}
        assert error(api.request(method, f"/api/folders/7{path}", **body)) == (404, "not_found")


def test_folder_browser(api, library, monkeypatch):
    for name in ("b", "A", ".hidden"):
        (library.root / name).mkdir()
    (library.root / "link").symlink_to(library.root / "b")
    (library.root / "file.jpg").write_text("x")
    answer = api.get("/api/server-folders", params={"path": str(library.root)}).json()
    assert answer == {
        "path": str(library.root),
        "parent": str(library.root.parent),
        "folders": [
            {"name": name, "path": str(library.root / name)} for name in (".hidden", "A", "b", "link")
        ],
        "truncated": False,
    }
    start = api.get("/api/server-folders").json()
    assert (start["path"], start["parent"]) == (None, None)
    paths = [folder["path"] for folder in start["folders"]]
    assert paths[0] == str(Path.home())
    assert paths[-1] == "/"
    assert api.get("/api/server-folders", params={"path": "/"}).json()["parent"] is None
    monkeypatch.setattr("lazy_gallery.routes.folders.MAX_SUBFOLDERS", 2)
    short = api.get("/api/server-folders", params={"path": str(library.root)}).json()
    assert (len(short["folders"]), short["truncated"]) == (2, True)
    for path in ("relative", str(library.root / "none"), str(library.root / "file.jpg"), "/a\0"):
        answer = api.get("/api/server-folders", params={"path": path})
        assert error(answer) == (400, "invalid_folder"), path


def test_large_removal_is_one_step(api, library):
    """Removal does not run a query for each item that has no copy."""
    folder = library.add("a")
    with library.db.write() as connection:
        for number in range(1, 5001):
            connection.execute(
                """INSERT INTO items(id, media_type, name, name_sort, taken_at, taken_from, created_at)
                   VALUES (?, 'photo', 'x', 'x', '', 'mtime', '')""",
                (number,),
            )
            connection.execute(
                "INSERT INTO files(item_id, folder_id, rel_path, size, mtime_ns) VALUES (?, ?, ?, 1, 1)",
                (number, folder, str(number)),
            )
    statements = []
    library.db._writer.sql.set_trace_callback(statements.append)
    assert api.delete(f"/api/folders/{folder}").json() == {"hidden": 5000}
    library.db._writer.sql.set_trace_callback(None)
    assert len(statements) < 50
    assert os.path.isdir(library.root / "a")
