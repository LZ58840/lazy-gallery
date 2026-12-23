load("//defs/cache.star", "BIG", "SMALL")
load("//defs/recipe.star", "BROWSER", "SETUP", "no_paths")

# Every target that runs Node depends on //:sandbox_parents. //:build_rules checks it.
NODE_DEPS = [":node_modules", "//:sandbox_parents"]
CONFIG = [
    file("package.json"),
    file("tsconfig.json"),
    file("vite.config.ts"),
    file("svelte.config.js"),
]

# Also written into the worktree, for the editor and Vite.
target(
    name = "node_modules",
    labels = ["warm"],
    deps = [
        file("package.json"),
        file("package-lock.json"),
        "//:sandbox_parents",
    ],
    tools = ["//tools:node"],
    scratch = ["//tools:npm_cache"],
    run = SETUP + """
touch "$HOME/user.npmrc" "$HOME/global.npmrc"
export npm_config_userconfig="$HOME/user.npmrc" npm_config_globalconfig="$HOME/global.npmrc"
export PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1
npm --prefix "$ws/web" ci --ignore-scripts --no-audit --no-fund --no-update-notifier
""" + no_paths("node_modules"),
    out = "node_modules/",
    codegen = "copy",
    cache = BIG,
)

target(
    name = "check",
    labels = ["check"],
    deps = NODE_DEPS + CONFIG + [
        glob("src/**/*"),
        glob("e2e/**/*.ts"),
        file("playwright.config.ts"),
    ],
    tools = ["//tools:node"],
    run = SETUP + 'node node_modules/svelte-check/bin/svelte-check --workspace "$ws/web" --tsconfig "$ws/web/tsconfig.json" --fail-on-warnings',
    cache = SMALL,
)

target(
    name = "test",
    labels = ["check"],
    deps = NODE_DEPS + CONFIG + [glob("src/**/*")],
    tools = ["//tools:node"],
    run = SETUP + 'node node_modules/vitest/vitest.mjs run --config "$ws/web/vite.config.ts"',
    cache = SMALL,
)

target(
    name = "build",
    deps = NODE_DEPS + CONFIG + [
        file("index.html"),
        glob("public/**/*"),
        glob("src/**/*", exclude = ["src/**/*.test.ts"]),
    ],
    tools = ["//tools:node"],
    run = SETUP + 'node node_modules/vite/bin/vite.js build --config "$ws/web/vite.config.ts"' + no_paths("dist"),
    out = "dist/",
    cache = BIG,
)

# Vitest in watch mode, on the live files.
target(
    name = "vitest",
    entrypoint = True,
    args = True,
    workdir = "tree_package",
    deps = NODE_DEPS,
    tools = ["//tools:node"],
    run = 'exec node node_modules/vitest/vitest.mjs --config vite.config.ts "$@"',
)

# Browser specs: one row for each e2e/<name>.spec.ts. A spec without a row fails :e2e_drift.
#   fixtures  the families of //fixtures that it needs
#   timeout   if 5 minutes are not enough
#   media     True if it plays H.264 or AAC. It then runs only in browsers that can.
SPECS = {
    "albums": {},
    "bulk": {},
    "codecs": {
        "fixtures": ["direct"],
        "media": True,
    },
    "escaping": {},
    "filters": {"fixtures": ["direct"]},
    "folders": {},
    "grid": {},
    "layout": {},
    "playback": {
        "fixtures": [
            "direct",
            "remux",
            "mpeg4",
            "mpeg2_long",
            "edge_frame",
        ],
        "media": True,
    },
    "races": {},
    "scan": {},
    "slideshow": {
        "fixtures": ["direct", "remux", "mpeg4", "edge_frame"],
        "media": True,
        "timeout": "8m", # videos play to their end, so it takes 4 minutes
    },
    "stack": {
        "fixtures": ["direct", "mpeg4"],
        "media": True,
    },
    "tags": {},
    "url": {},
    "viewer": {"fixtures": ["photos"]},
}

# Timing gates. Their targets are in //bench.
GATES = ["playback.timing", "scale"]

# The browsers that passed gate G7, and if they play H.264 and AAC.
BROWSERS = {
    "chromium": True,
    "firefox": True,
    "webkit": False,
}

# Makes :e2e_<spec> for Chromium, and :e2e_firefox_<spec> and :e2e_webkit_<spec>.
# A spec finds its inputs in these variables:
#   LG_PYTHON, PYTHONPATH  start the server with: $LG_PYTHON -m lazy_gallery --home <temporary folder> --port 0
#   LG_DIST                the built page
#   LG_FIXTURES            one folder for each family
#   LG_BROWSER, LG_BROWSER_PATH  read by playwright.config.ts
[target(
    name = "e2e_" + ("" if browser == "chromium" else browser + "_") + spec,
    labels = ["check", "e2e"],
    deps = [
        file("e2e/%s.spec.ts" % spec),
        glob("e2e/**/*.ts", exclude = ["e2e/**/*.spec.ts"]),
        file("package.json"),
        file("tsconfig.json"),
        file("playwright.config.ts"),
        glob("server/lazy_gallery/**/*", abs = True),
        ":build",
        ":node_modules",
        "//:sandbox_parents",
        "//tools:python",
        "//third_party/py:site",
    ] + ["//fixtures:" + family for family in row.get("fixtures", [])],
    tools = [
        "//tools:node",
        "//tools:ffmpeg",
        "//tools:fonts",
        "//tools:" + browser,
    ],
    run = BROWSER + """
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ws/server:$ws/third_party/py/site" LG_PYTHON="$ws/tools/python/bin/python3"
export LG_DIST="$ws/web/dist" LG_FIXTURES="$ws/fixtures" LG_BROWSER={browser} LG_BROWSER_PATH="$(command -v {browser})"
node node_modules/@playwright/test/cli.js test --config "$ws/web/playwright.config.ts" "e2e/{spec}.spec.ts" & wait $!
""".format(browser = browser, spec = spec),
    failure_out = {"results": "test-results/"},
    resources = {"cpu": 2},
    timeout = row.get("timeout", "5m"),
    cache = SMALL,
) for (spec, row) in SPECS.items() for (browser, plays_media) in BROWSERS.items() if plays_media or not row.get("media")]

target(
    name = "e2e_drift",
    labels = ["check"],
    deps = [glob("e2e/**/*.spec.ts")],
    run = """
bad=0
for f in $(find . -name '*.spec.ts'); do
  s=$(basename "$f" .spec.ts)
  case " %s " in *" $s "*) ;; *) echo "$f has no row in SPECS or GATES in web/BUILD"; bad=1 ;; esac
done
[ "$bad" = 0 ]
""" % " ".join(list(SPECS.keys()) + GATES),
    cache = SMALL,
)
