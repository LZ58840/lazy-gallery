"""The app never writes to a source folder. Each test uses its own app home."""

import hashlib
import os
import shutil
from pathlib import Path

import pytest

FAMILIES = ("photos", "copies", "direct", "hostile", "remux", "mpeg4")


@pytest.fixture
def sources(tmp_path):
    """Two source folders with their own copy of the fixtures."""
    root = tmp_path / "sources"
    for family in FAMILIES:
        for name in ("one", "two"):
            shutil.copytree(Path(os.environ["LG_FIXTURES"]) / family, root / name / family)
    for number, path in enumerate(sorted(root.rglob("*"))):
        path.chmod(0o755 if path.is_dir() else 0o644)  # heph makes its files read-only
        os.utime(path, ns=(1_700_000_000_123_456_789 + number,) * 2)
    return root


def record(root):
    found = {}
    for path in [root, *root.rglob("*")]:
        status = path.lstat()
        digest = None if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest()
        found[str(path.relative_to(root))] = (status.st_mode, status.st_size, status.st_mtime_ns, digest)
    return found


def use_every_feature(app, client, run_jobs, sources):
    """Scan, probe, thumbnails, merges, a split, tags, albums, conversions, and changes of the folders."""

    def add(name):
        answer = client.post("/api/folders", json={"path": str(sources / name)})
        assert answer.status_code == 201
        run_jobs(app.state.jobs)
        return answer.json()["id"]

    one, two = add("one"), add("two")
    db = app.state.db
    with db.read() as connection:
        ids = {row["name"]: row["id"] for row in connection.execute("SELECT id, name FROM items")}
    tagging = {"item_ids": list(ids.values()), "add": ["tag"], "remove": []}
    assert client.post("/api/items/tags", json=tagging).status_code == 200
    for name, mode in (("h264_aac.flv", "remux"), ("mpeg4_mp3.avi", "hls")):
        opened = client.post(f"/api/items/{ids[name]}/playback", json={"mode": mode})
        assert opened.status_code == 201
        run_jobs(app.state.jobs)
        status = client.get(f"/api/playback/{opened.json()['token']}").json()
        assert status == {"state": "ready", "progress": None, "error": None}
    with db.write() as connection:
        connection.execute("INSERT INTO albums VALUES (1, 'album', 'manual', NULL, '')")
        connection.execute("INSERT INTO album_items SELECT 1, id, '' FROM items")
    with db.read() as connection:
        items, merged, files = connection.execute(
            """SELECT (SELECT count(*) FROM items), (SELECT count(*) FROM item_redirects),
                      (SELECT count(*) FROM files WHERE present = 1)"""
        ).fetchone()
        assert connection.execute("SELECT count(*) FROM items WHERE content_hash IS NULL").fetchone()[0] == 0
    assert merged > 0
    assert files >= 2 * items
    # The database says that one copy had other content, so the next scan sees an edit and splits the item.
    with db.write() as connection:
        connection.execute(
            """UPDATE items SET content_hash = x'00' WHERE id =
                 (SELECT item_id FROM files GROUP BY item_id HAVING count(*) > 1 LIMIT 1)"""
        )
        connection.execute(
            """UPDATE files SET size = 1 WHERE id =
                 (SELECT max(id) FROM files
                  WHERE item_id = (SELECT id FROM items WHERE content_hash = x'00'))"""
        )
    assert client.post("/api/scans").status_code == 202
    run_jobs(app.state.jobs)
    with db.read() as connection:
        assert connection.execute("SELECT count(*) FROM items").fetchone()[0] == items + 1
    assert client.patch(f"/api/folders/{one}", json={"name": "renamed"}).status_code == 200
    assert client.patch(f"/api/folders/{one}", json={"path": str(sources / "one/photos")}).status_code == 200
    run_jobs(app.state.jobs)
    assert client.delete(f"/api/folders/{two}").status_code == 200
    run_jobs(app.state.jobs)
    add("two")


def test_writable_sources_unchanged(app, client, run_jobs, sources):
    before = record(sources)
    assert len(before) > 20
    use_every_feature(app, client, run_jobs, sources)
    assert record(sources) == before


def test_works_without_write_permission(app, client, run_jobs, sources):
    for path in [sources, *sources.rglob("*")]:
        path.chmod(0o555 if path.is_dir() else 0o444)
    try:
        with pytest.raises(PermissionError):
            (sources / "one/new").touch()
        with pytest.raises(PermissionError):
            next(sources.rglob("*.png")).open("ab")
        before = record(sources)
        use_every_feature(app, client, run_jobs, sources)
        assert record(sources) == before
    finally:
        for path in [sources, *sources.rglob("*")]:
            path.chmod(0o755)
