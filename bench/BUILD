load("//defs/cache.star", "BIG", "SMALL")
load("//defs/recipe.star", "PYTHON")

PYTHON_DEPS = ["//tools:python", "//third_party/py:site_dev"]

# An app home with 100,000 items. Copy it before you start a server with it.
target(
    name = "seed_100k",
    deps = PYTHON_DEPS + [
        file("scripts/seed_100k.py", abs = True),
        file("server/lazy_gallery/__init__.py", abs = True),
        file("server/lazy_gallery/config.py", abs = True),
        file("server/lazy_gallery/db.py", abs = True),
        glob("server/lazy_gallery/schema/*.sql", abs = True),
    ],
    run = PYTHON + '"$py" "$ws/scripts/seed_100k.py" "$ws/bench/seed"',
    out = "seed/",
    cache = BIG,
)

SERVER = [
    glob("server/lazy_gallery/**/*.py", abs = True),
    glob("server/lazy_gallery/schema/*.sql", abs = True),
]

target(
    name = "query_plans",
    labels = ["check"],
    deps = PYTHON_DEPS + [
        file("scripts/bench_query.py", abs = True),
        file("scripts/check_query_plans.py", abs = True),
        file("server/lazy_gallery/__init__.py", abs = True),
        file("server/lazy_gallery/query.py", abs = True),
        glob("server/lazy_gallery/schema/*.sql", abs = True),
    ],
    run = PYTHON + '"$py" "$ws/scripts/check_query_plans.py"',
    cache = SMALL,
)

# A timing gate is not cached and runs alone: in one heph run through its resources, and on the
# whole machine through the lock file. To see the numbers: heph run --raw //bench:query
target(
    name = "query",
    labels = ["gate"],
    deps = PYTHON_DEPS + SERVER + [
        ":seed_100k",
        file("scripts/bench_query.py", abs = True),
    ],
    tools = ["//tools:ffmpeg"],
    resources = {"cpu": heph.core.resource("cpu"), "exclusive": 1},
    timeout = "20m",
    run = PYTHON + """
exec 9>/tmp/lazy-gallery-gate.lock; /usr/bin/flock 9
echo "load: $(cat /proc/loadavg)"
"$py" "$ws/scripts/bench_query.py" "$ws/bench/seed" "$TMPDIR/seed"
""",
    cache = False,
)
