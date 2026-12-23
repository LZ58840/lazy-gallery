load("//defs/cache.star", "BIG", "SMALL")
load("//defs/recipe.star", "BROWSER", "PYTHON")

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
    resources = {
        "cpu": heph.core.resource("cpu"),
        "exclusive": 1,
    },
    timeout = "20m",
    run = PYTHON + """
exec 9>/tmp/lazy-gallery-gate.lock; /usr/bin/flock 9
echo "load: $(cat /proc/loadavg)"
"$py" "$ws/scripts/bench_query.py" "$ws/bench/seed" "$TMPDIR/seed"
""",
    cache = False,
)

# The page in a browser with a slower CPU and network, and the same 100,000 items.
target(
    name = "scale",
    labels = ["gate"],
    deps = [
        ":seed_100k",
        file("web/e2e/scale.spec.ts", abs = True),
        glob(
            "web/e2e/**/*.ts",
            exclude = ["web/e2e/**/*.spec.ts"],
            abs = True,
        ),
        file("web/package.json", abs = True),
        file("web/tsconfig.json", abs = True),
        file("web/playwright.config.ts", abs = True),
        glob("server/lazy_gallery/**/*", abs = True),
        "//web:build",
        "//web:node_modules",
        "//:sandbox_parents",
        "//tools:python",
        "//third_party/py:site",
    ],
    tools = [
        "//tools:node",
        "//tools:ffmpeg",
        "//tools:fonts",
        "//tools:chromium",
    ],
    resources = {
        "cpu": heph.core.resource("cpu"),
        "exclusive": 1,
    },
    timeout = "20m",
    run = BROWSER + """
exec 9>/tmp/lazy-gallery-gate.lock; /usr/bin/flock 9
echo "load: $(cat /proc/loadavg)"
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ws/server:$ws/third_party/py/site" LG_PYTHON="$ws/tools/python/bin/python3"
export LG_DIST="$ws/web/dist" LG_SEED="$ws/bench/seed" LG_BROWSER=chromium LG_BROWSER_PATH="$(command -v chromium)"
cd "$ws/web"
node node_modules/@playwright/test/cli.js test --config "$ws/web/playwright.config.ts" e2e/scale.spec.ts & wait $!
echo "load: $(cat /proc/loadavg)"
""",
    cache = False,
)

# C25: a video that must be converted plays within 5 seconds, also while 10,000 thumbnails wait.
target(
    name = "start",
    labels = ["gate"],
    deps = [
        file("web/e2e/playback.timing.spec.ts", abs = True),
        glob(
            "web/e2e/**/*.ts",
            exclude = ["web/e2e/**/*.spec.ts"],
            abs = True,
        ),
        file("web/package.json", abs = True),
        file("web/tsconfig.json", abs = True),
        file("web/playwright.config.ts", abs = True),
        glob("server/lazy_gallery/**/*", abs = True),
        "//fixtures:mpeg2_long",
        "//web:build",
        "//web:node_modules",
        "//:sandbox_parents",
        "//tools:python",
        "//third_party/py:site",
    ],
    tools = [
        "//tools:node",
        "//tools:ffmpeg",
        "//tools:fonts",
        "//tools:chromium",
    ],
    resources = {
        "cpu": heph.core.resource("cpu"),
        "exclusive": 1,
    },
    timeout = "20m",
    run = BROWSER + """
exec 9>/tmp/lazy-gallery-gate.lock; /usr/bin/flock 9
echo "load: $(cat /proc/loadavg)"
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ws/server:$ws/third_party/py/site" LG_PYTHON="$ws/tools/python/bin/python3"
export LG_DIST="$ws/web/dist" LG_FIXTURES="$ws/fixtures" LG_BROWSER=chromium LG_BROWSER_PATH="$(command -v chromium)"
cd "$ws/web"
node node_modules/@playwright/test/cli.js test --config "$ws/web/playwright.config.ts" e2e/playback.timing.spec.ts & wait $!
echo "load: $(cat /proc/loadavg)"
""",
    cache = False,
)
