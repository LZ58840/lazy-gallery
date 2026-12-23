"""Measures the API for lists of items with 100,000 items. Section 7.4 of the plan, C20.

Usage: bench_query.py <home from seed_100k.py> <empty folder for a copy>

It starts the real server and fails if the 95th percentile of a request is over the limit.
"""

import http.client
import json
import math
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

LIMIT_MS = 300
REPEATS = 40
HEADERS = {"X-Lazy-Gallery": "1", "Content-Type": "application/json"}

ALL_RULES = (
    "type=video&tag=tag%201&any=tag%202&any=tag%203&not=tag%204"
    "&from=2006-01-01&to=2022-12-31&sort=name&order=asc"
)
FILTERS = (
    "",
    "tag=tag%201",
    "tag=rare",
    "tag=unknown",
    "folder=Photos",
    "folder=Small",
    "folder=Photos/2012/07",
    "tag=tag%201&tag=tag%202",
    "any=tag%205&any=tag%20150&not=tag%201",
    "album=1",
    "album=50",
    "missing=1",
    f"{ALL_RULES}&folder=Photos",
    f"{ALL_RULES}&folder=Photos&album=2",
    # Large sets that have almost nothing, or nothing, in common.
    "folder=Photos&tag=rare",
    "folder=Photos&tag=tag%201&not=tag%201",
    "type=video&folder=Photos&sort=name",
)


class Api:
    def __init__(self, port: int):
        self._connection = http.client.HTTPConnection("127.0.0.1", port, timeout=60)

    def get(self, path: str) -> bytes:
        self._connection.request("GET", path, headers=HEADERS)
        answer = self._connection.getresponse()
        body = answer.read()
        if answer.status != 200:
            sys.exit(f"{path}: {answer.status} {body[:300]!r}")
        return body

    def json(self, path: str) -> dict:
        return json.loads(self.get(path))

    def p95(self, path: str) -> float:
        times = []
        for _ in range(REPEATS):
            start = time.perf_counter()
            self.get(path)
            times.append((time.perf_counter() - start) * 1000)
        return sorted(times)[math.ceil(REPEATS * 0.95) - 1]


def measure(api: Api, querystring: str) -> tuple[int, dict[str, float]]:
    total = api.json(f"/api/items/count?{querystring}")["count"]
    requests = {"page": f"/api/items?{querystring}", "count": f"/api/items/count?{querystring}"}
    first = api.json(requests["page"])
    if first["items"]:
        middle = first["items"][len(first["items"]) // 2]["id"]
        requests["around"] = f"/api/items?{querystring}&around={middle}"
        requests["middle"] = f"/api/items?{querystring}&position={total // 2}"
        requests["neighbors"] = f"/api/items/{middle}/neighbors?{querystring}"
    if cursor := first["next_cursor"]:
        requests["next page"] = f"/api/items?{querystring}&cursor={cursor}"
    return total, {name: api.p95(path) for name, path in requests.items()}


def run(api: Api) -> bool:
    # The first scan finds no source folder. It must not run during the measurement.
    while api.json("/api/status")["scan"]:
        time.sleep(0.2)
    card = api.json("/api/items?limit=1")["items"][0]
    if not api.get(f"/api/items/{card['id']}/thumb?r={card['revision']}").startswith(b"RIFF"):
        sys.exit("The thumbnail is not a WebP image.")
    kinds = ("page", "next page", "middle", "around", "neighbors", "count")
    print(f"95th percentile of {REPEATS} requests, in ms. The limit is {LIMIT_MS}.")
    print(*(f"{kind:>9}" for kind in kinds), f"{'items':>8}", " filter")
    good = True
    for querystring in FILTERS:
        total, times = measure(api, querystring)
        shown = [f"{times[kind]:9.1f}" if kind in times else f"{'-':>9}" for kind in kinds]
        slow = max(times.values()) > LIMIT_MS
        good = good and not slow
        print(*shown, f"{total:8}", f" {querystring or '(none)'}", "  TOO SLOW" * slow, flush=True)
    for path in ("/api/tags", "/api/albums"):
        milliseconds = api.p95(path)
        slow = milliseconds > LIMIT_MS
        good = good and not slow
        print(f"{milliseconds:9.1f}  {path}", "  TOO SLOW" * slow, flush=True)
    return good


def main() -> None:
    seed, home = Path(sys.argv[1]), Path(sys.argv[2])
    shutil.copytree(seed, home, symlinks=True, dirs_exist_ok=True)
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
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as server:
        try:
            match = re.search(r":(\d+)$", server.stdout.readline().strip())
            if not match:
                sys.exit("The server did not start.")
            good = run(Api(int(match[1])))
        finally:
            server.terminate()
    if not good:
        sys.exit("At least one request is too slow. If the machine was busy, repeat this on an idle one.")


if __name__ == "__main__":
    main()
