import os
import threading
import time

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from lazy_gallery.media import ranges
from lazy_gallery.media.ranges import file_response

DATA = bytes(range(256)) * 4
SIZE = len(DATA)


@pytest.fixture
def served(tmp_path):
    """A client for one file, and the list of the handles that were opened."""
    path = tmp_path / "file"
    path.write_bytes(DATA)
    handles = []

    def answer(request):
        handles.append(path.open("rb"))
        return file_response(handles[-1], "video/mp4", request.headers, head=request.method == "HEAD")

    client = TestClient(Starlette(routes=[Route("/", answer, methods=["GET", "HEAD"])]))
    yield client, handles, path
    assert all(handle.closed for handle in handles)


def get(client, **headers):
    return client.get("/", headers={name.replace("_", "-"): value for name, value in headers.items()})


def test_full_answer(served):
    client, _, _ = served
    answer = get(client)
    assert (answer.status_code, answer.content) == (200, DATA)
    assert answer.headers["content-length"] == str(SIZE)
    assert answer.headers["accept-ranges"] == "bytes"
    assert answer.headers["content-type"] == "video/mp4"
    assert "content-range" not in answer.headers


@pytest.mark.parametrize(
    ("value", "start", "end"),
    [
        ("bytes=0-0", 0, 0),
        ("bytes=10-19", 10, 19),
        ("bytes=1000-", 1000, SIZE - 1),
        ("bytes=0-", 0, SIZE - 1),
        ("bytes=1000-99999", 1000, SIZE - 1),
        ("bytes=-24", 1000, SIZE - 1),
        ("bytes=-99999", 0, SIZE - 1),
    ],
)
def test_range(served, monkeypatch, value, start, end):
    monkeypatch.setattr(ranges, "CHUNK", 7)
    client, _, _ = served
    answer = get(client, Range=value)
    assert (answer.status_code, answer.content) == (206, DATA[start : end + 1])
    assert answer.headers["content-range"] == f"bytes {start}-{end}/{SIZE}"
    assert answer.headers["content-length"] == str(end - start + 1)


@pytest.mark.parametrize("value", [f"bytes={SIZE}-", "bytes=99999-100000", "bytes=-0"])
def test_range_outside_the_file(served, value):
    answer = get(served[0], Range=value)
    assert (answer.status_code, answer.content) == (416, b"")
    assert answer.headers["content-range"] == f"bytes */{SIZE}"


@pytest.mark.parametrize(
    "value",
    ["bytes=0-1,5-6", "bytes=5-1", "bytes=-", "bytes=a-b", "items=0-1", "bytes=0-1x", "bytes=+1-2", ""],
)
def test_other_forms_get_the_full_file(served, value):
    answer = get(served[0], Range=value)
    assert (answer.status_code, answer.content) == (200, DATA)


def test_empty_file(served):
    client, _, path = served
    path.write_bytes(b"")
    assert (get(client).status_code, get(client).content) == (200, b"")
    assert get(client, Range="bytes=0-").status_code == 416


def test_if_range(served):
    client, _, path = served
    first = get(client)
    for value in (first.headers["etag"], first.headers["last-modified"]):
        assert get(client, Range="bytes=0-1", If_Range=value).status_code == 206
    for value in ('"other"', f"W/{first.headers['etag']}", "Thu, 01 Jan 1970 00:00:00 GMT"):
        assert get(client, Range="bytes=0-1", If_Range=value).content == DATA
    # The file changes: a player that continues with the old ETag gets the new file from its start.
    path.write_bytes(b"new")
    answer = get(client, Range="bytes=0-1", If_Range=first.headers["etag"])
    assert (answer.status_code, answer.content) == (200, b"new")


def test_same_size_and_new_time_is_a_new_file(served):
    client, _, path = served
    before = get(client).headers["etag"]
    os.utime(path, ns=(1, 1))
    assert get(client).headers["etag"] != before


def test_if_none_match(served):
    client, _, _ = served
    etag = get(client).headers["etag"]
    answer = get(client, If_None_Match=f'"other", {etag}')
    assert (answer.status_code, answer.content) == (304, b"")
    assert get(client, If_None_Match='"other"').status_code == 200


def test_head(served):
    answer = served[0].head("/")
    assert (answer.status_code, answer.content) == (200, b"")
    assert answer.headers["content-length"] == str(SIZE)


def test_client_that_leaves_stops_the_reading(tmp_path):
    """The file is read outside the event loop, and closed when the client goes away."""
    import anyio

    path = tmp_path / "file"
    path.write_bytes(bytes(ranges.CHUNK * 50))
    threads = set()

    class Slow:
        def __init__(self):
            self.file = path.open("rb")
            self.reads = 0

        def read(self, size):
            threads.add(threading.get_ident())
            self.reads += 1
            time.sleep(0.01)
            return self.file.read(size)

        def __getattr__(self, name):
            return getattr(self.file, name)

    slow = Slow()

    async def main():
        sent = anyio.Event()

        async def receive():
            await sent.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.body":
                sent.set()

        response = file_response(slow, "video/mp4", {})
        await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)

    anyio.run(main)
    assert slow.file.closed
    assert slow.reads < 50
    assert threading.get_ident() not in threads


def test_long_if_none_match_is_fast(served):
    started = time.monotonic()
    assert get(served[0], If_None_Match="a" + " " * 60_000 + "a").status_code == 200
    assert time.monotonic() - started < 1
