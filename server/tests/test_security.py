import contextlib
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi.routing import iter_route_contexts
from pydantic import BaseModel
from starlette.responses import StreamingResponse
from starlette.testclient import TestClient

from lazy_gallery import __main__ as main_module
from lazy_gallery.app import create_app
from lazy_gallery.config import MARKER, Config, ConfigError
from lazy_gallery.errors import ApiError
from lazy_gallery.library.source import (
    OutsideSource,
    content_type,
    ffmpeg_input,
    list_folder,
    open_source,
)
from lazy_gallery.security import HEADERS, Security, same_origin

MACHINE = socket.gethostname()


def status(app, host="localhost", client="127.0.0.1"):
    client = TestClient(app, base_url="http://localhost", client=(client, 1))
    return client.get("/api/status", headers={"Host": host}).status_code


def test_foreign_host_refused(app):
    for host in (
        "evil.example",
        "evil.example:8420",
        "localhost.evil.example",
        "127.0.0.1.evil.example",
        f"{MACHINE}.evil.example",
        "2130706433",
        "local host",
        "localhost@evil.example",
        "evil.example/localhost",
        "localhost:80:80",
        "localhost:port",
        "[localhost]",
        "[::1",
        "::1",
        "",
    ):
        assert status(app, host) in (400, 403), host


def test_ip_and_configured_host_allowed(tmp_path):
    app = create_app(Config(home=tmp_path, allowed_hosts=("Gallery.Example.",)))
    for host in (
        "localhost",
        "LOCALHOST:8420",
        "localhost.",
        "localhost.:8420",
        "192.168.1.20:8420",
        "203.0.113.5",
        "[::1]",
        "[FE80::1]:8420",
        MACHINE.upper(),
        f"{MACHINE}.local:8420",
        "gallery.example",
        "gallery.example.:8420",
    ):
        assert status(app, host) == 200, host
    app.state.db.close()


def test_two_or_no_host_headers_refused():
    security = Security(None, (), ())
    for hosts in ([], [(b"host", b"localhost")] * 2):
        scope = {"type": "http", "method": "GET", "client": ("127.0.0.1", 1), "headers": hosts}
        assert security.refusal(scope).status == 400


def test_public_client_refused(app):
    for client in ("203.0.113.5", "172.32.0.1", "100.128.0.1", "2001:db8::1", "::ffff:203.0.113.5", "", "x"):
        assert status(app, client=client) == 403, client
    message = TestClient(app, base_url="http://localhost", client=("203.0.113.5", 1)).get("/").json()
    assert message["error"]["code"] == "client_not_allowed"
    assert "allowed_clients" in message["error"]["message"]


def test_forwarded_address_is_ignored(app):
    public = TestClient(app, base_url="http://localhost", client=("203.0.113.5", 1))
    assert public.get("/api/status", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403


def test_lan_and_vpn_clients_allowed(tmp_path):
    app = create_app(Config(home=tmp_path, allowed_clients=("203.0.113.0/24", "2001:db8::/32")))
    for client in (
        "127.0.0.1",
        "10.1.2.3",
        "172.16.0.1",
        "192.168.1.20",
        "169.254.1.1",
        "100.64.0.1",
        "::1",
        "fd00::1",
        "fe80::1",
        "fe80::1%eth0",
        "::ffff:192.168.1.20",
        "203.0.113.5",
        "2001:db8::1",
    ):
        assert status(app, client=client) == 200, client
    app.state.db.close()


WRITES = [
    ("POST", "/api/scans"),
    ("POST", "/api/folders"),
    ("PATCH", "/api/folders/{folder_id}"),
    ("DELETE", "/api/folders/{folder_id}"),
    ("POST", "/api/folders/{folder_id}/confirm-empty"),
    ("POST", "/api/items/tags"),
    ("POST", "/api/items/{item}/playback"),
    ("DELETE", "/api/playback/{token}"),
    ("POST", "/api/playback/{token}/activate"),
    ("POST", "/api/playback/{token}/heartbeat"),
    ("POST", "/api/albums"),
    ("PATCH", "/api/albums/{album_id}"),
    ("DELETE", "/api/albums/{album_id}"),
    ("POST", "/api/albums/{album_id}/items"),
]


def test_every_write_route_is_in_the_list(app):
    """A new write route must be added to WRITES."""
    found = {
        (method, route.path)
        for route in iter_route_contexts(app.routes)
        for method in route.methods or ()
        if method not in ("GET", "HEAD")
    }
    assert found == set(WRITES)


@pytest.mark.parametrize(("method", "path"), WRITES)
def test_cross_site_write_refused(app, method, path):
    good = {"X-Lazy-Gallery": "1", "Content-Type": "application/json", "Host": "localhost:8420"}

    def send(**changes):
        headers = {**good, **{name.replace("_", "-"): value for name, value in changes.items()}}
        plain = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 1))
        return plain.request(
            method, path, headers={name: value for name, value in headers.items() if value is not None}
        ).status_code

    for changes in (
        {"X_Lazy_Gallery": None},
        {"X_Lazy_Gallery": "0"},
        {"Content_Type": None},
        {"Content_Type": "text/plain"},
        {"Content_Type": "application/x-www-form-urlencoded"},
        {"Origin": "http://evil.example"},
        {"Origin": "http://localhost"},
        {"Origin": "http://localhost:8421"},
        {"Origin": "null"},
    ):
        assert send(**changes) in (403, 415), changes
    assert send(Origin="http://localhost:8420", Content_Type="application/json; charset=utf-8") not in (
        403,
        415,
    )
    assert send() not in (403, 415)


@pytest.mark.parametrize(
    ("origin", "host", "same"),
    [
        ("http://nas:8420", "nas:8420", True),
        ("http://NAS:8420", "nas.:8420", True),
        ("http://nas", "nas", True),
        ("http://nas", "nas:80", True),
        ("https://nas", "nas", True),  # behind a proxy that adds HTTPS
        ("http://[::1]:8420", "[::1]:8420", True),
        ("http://nas", "nas:8420", False),
        ("http://nas:8420", "nas", False),
        ("https://nas", "nas:80", False),
        ("http://nas.evil.example:8420", "nas:8420", False),
        ("http://nas:8420/path", "nas:8420", False),
        ("nas:8420", "nas:8420", False),
        ("file://nas:8420", "nas:8420", False),
        ("null", "nas:8420", False),
        ("", "nas:8420", False),
    ],
)
def test_same_origin(origin, host, same):
    assert same_origin(origin, host) is same


def test_get_without_session_starts_nothing(app, client, add_item, tmp_path):
    """Another website can make a browser send a GET, for example with an image tag."""
    source = tmp_path / "video.avi"
    source.write_bytes(b"not probed yet")
    item = add_item(source)
    unknown = "0" * 32
    for path in ("", "/index.m3u8", "/0.ts", "/video.mp4", "/activate", "/heartbeat"):
        assert client.get(f"/api/playback/{unknown}{path}").status_code in (404, 405), path
    for number in ("-1", "+1", "01", "1.0", "%201", "٣", "..%2F1", "9" * 30):
        assert client.get(f"/api/playback/{unknown}/{number}.ts").status_code == 404, number
    assert client.get(f"/api/items/{item}/playback").status_code == 405
    for path in ("", "/activate", "/heartbeat"):
        method = "POST" if path else "DELETE"
        assert client.request(method, f"/api/playback/{unknown}{path}").status_code == 404
    with app.state.db.read() as connection:
        assert connection.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM cache_entries").fetchone()[0] == 0
    assert not list(app.state.config.cache.glob("entry-*"))


def test_no_cross_origin_permission(client):
    preflight = client.options(
        "/api/scans", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"}
    )
    assert preflight.status_code == 403
    for response in (preflight, client.get("/api/status", headers={"Origin": "http://evil.example"})):
        assert not [name for name in response.headers if name.startswith("access-control-")]


def test_security_headers(app, client):
    answers = [
        client.get("/api/status"),
        client.get("/api/unknown"),
        client.get("/", headers={"Host": "evil"}),
    ]
    assert [answer.status_code for answer in answers] == [200, 404, 403]
    for answer in answers:
        for name, value in HEADERS.items():
            assert answer.headers[name] == value
    policy = HEADERS["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in policy
    assert "unsafe" not in policy


def test_every_error_has_one_format(app):
    class Body(BaseModel):
        name: str

    @app.post("/test/body")
    def body(body: Body):
        raise ApiError(409, "taken", "The name is taken.", folder="Photos")

    @app.get("/test/broken")
    def broken():
        raise RuntimeError("secret detail")

    client = TestClient(
        app,
        base_url="http://localhost",
        headers={"X-Lazy-Gallery": "1", "Content-Type": "application/json"},
        client=("127.0.0.1", 1),
        raise_server_exceptions=False,
    )
    taken = client.post("/test/body", json={"name": "a"})
    assert taken.status_code == 409
    assert taken.json() == {"error": {"code": "taken", "message": "The name is taken.", "folder": "Photos"}}
    for answer, status, code in (
        (client.post("/test/body", json={}), 422, "invalid_request"),
        (client.post("/test/body", content="{"), 422, "invalid_request"),
        (client.get("/test/broken"), 500, "internal_error"),
        (client.get("/api/unknown"), 404, "not_found"),
        (client.get("/api/scans"), 405, "method_not_allowed"),
        (client.post("/api/scans", headers={"X-Lazy-Gallery": "0"}), 403, "missing_header"),
        (client.get("/", headers={"Host": "evil.example"}), 403, "host_not_allowed"),
    ):
        assert answer.status_code == status
        assert answer.headers.items() >= {name.lower(): value for name, value in HEADERS.items()}.items()
        error = answer.json()["error"]
        assert (error["code"], error.keys()) == (code, {"code", "message"})
        assert "secret" not in answer.text


def test_page_and_its_paths(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("the page")
    (dist / "assets/index-1.js").write_text("the script")
    (tmp_path / "secret").write_text("secret")
    app = create_app(Config(home=tmp_path), dist)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 1))
    for path in ("/", "/item/5?tag=a", "/albums", "/%2e%2e/secret", "/..%2fsecret"):
        answer = client.get(path)
        assert (answer.status_code, answer.text) == (200, "the page"), path
        assert answer.headers["Cache-Control"] == "no-cache"
    script = client.get("/assets/index-1.js")
    assert (script.status_code, script.text) == (200, "the script")
    assert "immutable" in script.headers["Cache-Control"]
    for path in ("/assets/old.js", "/api/unknown", "/api"):
        assert client.get(path).status_code == 404, path
    app.state.db.close()


@contextlib.contextmanager
def running(app):
    sockets = main_module.open_sockets(("127.0.0.1",), 0)
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", ws="none"))
    thread = threading.Thread(target=server.run, args=(sockets,))
    thread.start()
    try:
        yield f"http://127.0.0.1:{sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)


def test_streamed_response_is_not_buffered(app):
    """Reads the first part of an answer whose second part waits for the reader."""
    received = threading.Event()

    @app.get("/stream")
    def stream():
        def parts():
            yield b"first"
            assert received.wait(10)
            yield b"second"

        return StreamingResponse(parts())

    with running(app) as address, urllib.request.urlopen(f"{address}/stream", timeout=10) as answer:
        started = time.monotonic()
        assert answer.read1() == b"first"
        assert time.monotonic() - started < 5
        received.set()
        assert answer.read() == b"second"
        assert answer.headers["X-Content-Type-Options"] == "nosniff"


def test_only_folder_routes_accept_a_path(app, client, library):
    """No other route opens or lists a path from a request."""
    parameters = {
        (route.path, parameter)
        for route in iter_route_contexts(app.routes)
        for parameter in re.findall("{([^}]+)}", route.path)
    }
    assert {name for _, name in parameters} <= {"album_id", "folder_id", "item", "item_id", "token", "n"}
    library.write("a/x.jpg", "x")
    library.write("secret/hidden.jpg", "secret")
    library.add("a")
    library.scan()
    for folder in ("a/../secret", str(library.root / "secret"), "a//", "../secret"):
        for path in ("/api/folders/tree", "/api/items"):
            answer = client.get(path, params={"folder": folder})
            assert "hidden" not in answer.text
            assert "secret" not in str(answer.json().get("folders", ""))


def test_folder_browser_lists_folders_only(client, tmp_path):
    (tmp_path / "folder").mkdir()
    (tmp_path / "secret.txt").write_text("secret")
    answer = client.get("/api/server-folders", params={"path": str(tmp_path)})
    assert answer.json()["folders"] == [
        {"name": name, "path": str(tmp_path / name)} for name in ("folder", "home")
    ]
    assert "secret" not in answer.text


def test_folder_browser_needs_header(app):
    plain = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 1))
    for headers in ({}, {"X-Lazy-Gallery": "0"}):
        answer = plain.get("/api/server-folders", params={"path": "/"}, headers=headers)
        assert (answer.status_code, answer.json()["error"]["code"]) == (403, "missing_header")
    assert plain.get("/api/server-folders", headers={"X-Lazy-Gallery": "1"}).status_code == 200


def test_symlink_escape_not_indexed(library):
    library.write("outside/secret.jpg", "secret")
    library.write("a/x.jpg", "x")
    (library.root / "a/file.jpg").symlink_to(library.root / "outside/secret.jpg")
    (library.root / "a/folder").symlink_to(library.root / "outside")
    (library.root / "a/loop").symlink_to(library.root / "a")
    os.mkfifo(library.root / "a/pipe.jpg")
    library.add("a")
    library.scan()
    assert library.names() == ["x.jpg"]


def test_symlink_swapped_after_scan_is_refused(library):
    library.write("outside/x.jpg", "x")
    library.write("a/sub/x.jpg", "x")
    library.add("a")
    library.scan()
    root = library.root / "a"
    with open_source(root, "sub/x.jpg") as file:
        assert file.read() == b"x"
    (root / "sub/x.jpg").unlink()
    (root / "sub/x.jpg").symlink_to(library.root / "outside/x.jpg")
    for refused in (open_source, ffmpeg_input):
        with pytest.raises(OutsideSource):
            refused(root, "sub/x.jpg")
    (root / "sub/x.jpg").unlink()
    (root / "sub").rmdir()
    (root / "sub").symlink_to(library.root / "outside")
    for refused in (open_source, ffmpeg_input, list_folder):
        with pytest.raises(OutsideSource):
            refused(root, "sub" if refused is list_folder else "sub/x.jpg")
    for path in ("../outside/x.jpg", str(library.root / "outside/x.jpg")):
        with pytest.raises(OutsideSource):
            open_source(root, path)
    library.hash_all()
    assert library.value("SELECT content_hash FROM items") is None


def test_hostile_filenames(library):
    names = ["-i.mp4", "a;b.mp4", "$(x).mp4", "%d.mp4", "new\nline.mp4", "<b>.mp4", "concat:x.mp4"]
    for name in names:
        library.write(f"a/{name}", name)
    library.add("a")
    library.scan()
    library.hash_all()
    assert library.names() == sorted(names)
    assert not library.failed()
    for name in names:
        # One argument, which starts with the protocol and an absolute path.
        assert ffmpeg_input(library.root / "a", name) == f"file:{library.root}/a/{name}"
        assert content_type(name) == "video/mp4"


def test_scan_and_status(app, client, library):
    empty = client.get("/api/status").json()
    change = empty.pop("change")
    assert empty == {
        "scan": None,
        "jobs": {},
        "failed_jobs": [],
        "issues": [],
        "issue_count": 0,
        "cache": {"bytes": 0, "limit_bytes": 50 * 10**9, "grace_bytes": 20 * 10**9},
        "folders": 0,
        "items": 0,
        "missing": 0,
        "slideshow_seconds": 5,
    }
    first = client.post("/api/scans")
    assert first.status_code == 202
    assert client.post("/api/scans").json() == first.json()
    status = client.get("/api/status").json()
    assert status["scan"] == {"state": "queued", "progress": None}
    assert status["jobs"] == {"scan": {"queued": 1, "running": 0, "failed": 0}}
    library.write("a/x.jpg", "x")
    library.write("a/zero.jpg", "")
    library.add("a")
    library.scan()
    library.run(
        "UPDATE jobs SET state = 'failed', error = 'broken', finished_at = 'then' WHERE kind = 'probe'"
    )
    status = client.get("/api/status").json()
    assert status["change"] > change
    assert (status["folders"], status["items"], status["scan"]) == (1, 1, None)
    assert status["failed_jobs"] == [
        {
            "kind": "probe",
            "item_id": library.item("a/x.jpg"),
            "name": "x.jpg",
            "error": "broken",
            "finished_at": "then",
        }
    ]
    [issue] = status["issues"]
    assert (issue["folder"], issue["rel_path"], issue["kind"]) == ("a", "zero.jpg", "empty_file")
    assert issue["first_seen_at"].endswith("Z")
    assert (status["issue_count"], issue["item_id"]) == (1, None)


def test_status_names_missing_items(client, library):
    library.write("a/x.jpg", "old")
    library.write("a/y.jpg", "content of y")
    library.add("a")
    library.scan()
    library.hash_all()
    lost = library.item("a/x.jpg")
    library.write("a/x.jpg", "content of y")
    library.scan()
    status = client.get("/api/status").json()
    assert (status["items"], status["missing"]) == (1, 1)
    [issue] = status["issues"]
    assert (issue["kind"], issue["item_id"]) == ("overwritten", lost)
    # The id of a merged item leads to the present one, and an unknown item has no link.
    library.run("INSERT INTO item_redirects(old_id, item_id) VALUES (900, ?)", lost)
    for text, expected in (("Item 900 is missing.", lost), ("Item 901 is missing.", None)):
        library.run("UPDATE scan_issues SET detail = ?", text)
        assert client.get("/api/status").json()["issues"][0]["item_id"] == expected


def start_server(home):
    command = [
        sys.executable,
        "-m",
        "lazy_gallery",
        "--home",
        str(home),
        "--host",
        "127.0.0.1",
        "--port",
        "0",
    ]
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_second_server_on_one_home_is_refused(tmp_path):
    first = start_server(tmp_path)
    try:
        assert first.stdout.readline().startswith("Lazy Gallery: http://")
        second = start_server(tmp_path)
        _, message = second.communicate(timeout=20)
        assert second.returncode == 1
        assert message.strip() == (
            f"Another Lazy Gallery server uses {tmp_path}. Stop it first, or use another --home."
        )
        # An update of the database works beside a server.
        update = [sys.executable, "-m", "lazy_gallery.db", str(tmp_path)]
        subprocess.run(update, check=True, timeout=20, stdout=subprocess.DEVNULL)
    finally:
        first.kill()  # also a crash frees the home
        first.communicate(timeout=20)
    third = start_server(tmp_path)
    try:
        assert third.stdout.readline().startswith("Lazy Gallery: http://")
    finally:
        third.terminate()
        third.communicate(timeout=20)


def test_both_sockets_use_one_port_and_the_real_address_is_printed(capsys):
    sockets = main_module.open_sockets(("0.0.0.0", "::"), 0)
    main_module.print_addresses(sockets)
    ports = {opened.getsockname()[1] for opened in sockets}
    for opened in sockets:
        opened.close()
    assert len(ports) == 1
    first = capsys.readouterr().out.splitlines()[0]
    assert re.fullmatch(r"Lazy Gallery: (http://127\.0\.0\.1:(\d+))", first)
    assert first.endswith(f":{ports.pop()}")


def test_missing_ipv6_is_not_an_error(monkeypatch, capsys):
    real = socket.socket

    def without_ipv6(family, kind):
        if family == socket.AF_INET6:
            raise OSError(main_module.errno.EAFNOSUPPORT, "not supported")
        return real(family, kind)

    monkeypatch.setattr(main_module.socket, "socket", without_ipv6)
    [opened] = main_module.open_sockets(("0.0.0.0", "::"), 0)
    opened.close()
    assert "no IPv6" in capsys.readouterr().err


def test_no_home_no_start(monkeypatch):
    monkeypatch.delenv("LAZY_GALLERY_HOME", raising=False)
    for arguments in ([], ["--home", ""]):
        monkeypatch.setattr("sys.argv", ["lazy_gallery", *arguments])
        with pytest.raises(SystemExit, match="There is no default"):
            main_module.main()


# Folders that the app deletes in


@pytest.mark.parametrize("own", ["cache", "thumbs", "backups"])
@pytest.mark.parametrize("linked", [True, False])
def test_start_refuses_a_folder_with_other_files(config, tmp_path, own, linked):
    folder = tmp_path / "disk" if linked else config.home / own
    for name in ("2023/5-1.webp", "entry-7/photo.jpg", "gallery-2020-01-01.db"):
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("mine")
    if linked:
        (config.home / own).symlink_to(folder)
    before = sorted(folder.rglob("*"))
    with pytest.raises(ConfigError, match="did not make"):
        create_app(config)
    assert sorted(folder.rglob("*")) == before


def test_own_folder_can_be_a_link_to_an_empty_folder(config, tmp_path):
    (tmp_path / "disk").mkdir()
    config.cache.symlink_to(tmp_path / "disk")
    for _ in range(2):  # the second start finds the marker
        app = create_app(config)
        (config.cache / "entry-7").mkdir(exist_ok=True)
        app.state.db.close()
    assert (tmp_path / "disk" / MARKER).is_file()


@pytest.mark.parametrize("own", ["cache", "thumbs", "backups"])
def test_two_homes_cannot_share_a_folder(tmp_path, own):
    shared = tmp_path / "disk"
    shared.mkdir()
    homes = [tmp_path / name for name in ("one", "two")]
    for home in homes:
        home.mkdir()
        (home / own).symlink_to(shared)
    create_app(Config(home=homes[0])).state.db.close()
    before = {file: file.read_bytes() for file in shared.rglob("*") if file.is_file()}
    with pytest.raises(ConfigError, match=re.escape(f"belongs to the app home {homes[0]}")):
        create_app(Config(home=homes[1]))
    assert {file: file.read_bytes() for file in shared.rglob("*") if file.is_file()} == before


def test_home_does_not_take_the_folder_of_a_home_inside_it(tmp_path):
    outer, inner = tmp_path / "outer", tmp_path / "outer/inner"
    inner.mkdir(parents=True)
    create_app(Config(home=inner)).state.db.close()
    (outer / "cache").symlink_to(inner / "cache")
    with pytest.raises(ConfigError, match=re.escape(f"belongs to the app home {inner}")):
        create_app(Config(home=outer))
    assert (inner / "cache" / MARKER).read_text().splitlines()[1] == str(inner)


def test_moved_home(tmp_path):
    old, new, disk = tmp_path / "old", tmp_path / "new", tmp_path / "disk"
    old.mkdir()
    disk.mkdir()
    create_app(Config(home=old)).state.db.close()
    old.rename(new)
    create_app(Config(home=new)).state.db.close()  # its folders are inside, so nothing is to do
    assert (new / "cache" / MARKER).read_text().splitlines()[1] == str(new)

    shutil.rmtree(new / "cache")
    (new / "cache").symlink_to(disk)
    create_app(Config(home=new)).state.db.close()
    new.rename(old)
    with pytest.raises(ConfigError, match="If you moved") as refused:
        create_app(Config(home=old))
    marker = disk / MARKER
    for text in (str(new), str(marker), f"second line with {old}"):
        assert text in str(refused.value)
    marker.write_text(marker.read_text().replace(str(new), f"{old}/"))
    create_app(Config(home=old)).state.db.close()


@pytest.mark.parametrize("text", ["", "Lazy Gallery made this folder and deletes old files in it.\n"])
def test_marker_without_a_home_gets_one(config, tmp_path, text):
    (tmp_path / "disk").mkdir()
    (tmp_path / "disk" / MARKER).write_text(text)
    (tmp_path / "disk/entry-7").mkdir()
    config.cache.symlink_to(tmp_path / "disk")
    create_app(config).state.db.close()
    assert (tmp_path / "disk" / MARKER).read_text().splitlines()[1] == str(config.home)


def test_link_to_a_disk_that_is_not_connected(config, tmp_path):
    config.cache.symlink_to(tmp_path / "disk")
    with pytest.raises(ConfigError, match="cannot be used"):
        create_app(config)


def test_start_refuses_a_cache_inside_a_source_folder(app, library, config, tmp_path):
    folder = library.add("a")
    shutil.rmtree(config.cache)
    (library.root / "a/new").mkdir()
    config.cache.symlink_to(library.root / "a/new")
    library.scan()
    [(state, detail)] = library.rows("SELECT state, state_detail FROM folders WHERE id = ?", folder)
    assert (state, "app data" in detail) == ("unavailable", True)
    with pytest.raises(ConfigError, match="source folder"):
        create_app(config)
    assert not list((library.root / "a/new").iterdir())


def test_source_folder_that_became_a_link_is_not_read(library, tmp_path):
    library.add("a")
    library.write("a/x.jpg", "x")
    library.scan()
    library.move("a", "real")
    (library.root / "a").symlink_to(library.root / "real")
    for read in (open_source, ffmpeg_input):
        with pytest.raises(OSError, match="outside"):
            read(str(library.root / "a"), "x.jpg")
    library.scan()
    assert library.rows("SELECT state, state_detail FROM folders") == [
        ("unavailable", "This folder was replaced by a link to another folder.")
    ]


def test_extreme_values_are_refused(client):
    for number in ("9" * 30, "9" * 5000):
        assert client.patch(f"/api/folders/{number}", json={"name": "x"}).status_code == 422
        assert client.delete(f"/api/folders/{number}").status_code == 422
        assert client.get(f"/api/folders/{number}/removal").status_code == 422
        assert client.post(f"/api/folders/{number}/confirm-empty", json={}).status_code == 422
    for query in ("tag=\\ud800", "folder=\\ud800", "nothing=\\ud800", "\\ud800=1"):
        body = f'{{"name": "a", "kind": "query", "query": "{query}"}}'
        answer = client.post("/api/albums", content=body)
        assert (answer.status_code, answer.json()["error"]["code"]) == (400, "invalid_album"), query


def test_status_counts_a_long_backlog_at_most_once_in_a_second(app, client, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("lazy_gallery.jobs.time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr("lazy_gallery.jobs.LONG_BACKLOG", 2)
    for number, later, seen in ((1, 0, 1), (2, 0, 2), (3, 0.9, 2), (4, 0.2, 4)):
        with app.state.db.write() as connection:
            app.state.jobs.enqueue(connection, "thumb", f"thumb:{number}:1")
        clock[0] += later
        jobs = client.get("/api/status").json()["jobs"]
        assert jobs == {"thumb": {"queued": seen, "running": 0, "failed": 0}}
