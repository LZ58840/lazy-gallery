load("//defs/cache.star", "BIG", "SMALL")
load("//defs/recipe.star", "SETUP", "no_paths")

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

# Browser specs: one row for each e2e/<name>.spec.ts, with the fixture families it needs,
# such as "codecs": ["direct"]. A spec without a row fails :e2e_drift.
SPECS = {}

# A spec finds its inputs in these variables:
#   LG_PYTHON, PYTHONPATH  start the server with: $LG_PYTHON -m lazy_gallery --home <temporary folder> --port 0
#   LG_DIST                the built page
#   LG_FIXTURES            one folder for each family
#   LG_CHROMIUM            read by playwright.config.ts
# TMPDIR is short, because the path of a browser socket has a length limit.
[target(
    name = "e2e_" + spec,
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
    ] + ["//fixtures:" + family for family in families],
    tools = [
        "//tools:node",
        "//tools:ffmpeg",
        "//tools:chromium",
        "//tools:fonts",
    ],
    run = SETUP + """
TMPDIR=$(mktemp -d -p /tmp lg.XXXXXX); export TMPDIR
trap 'rm -rf "$TMPDIR"' EXIT
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ws/server:$ws/third_party/py/site" LG_PYTHON="$ws/tools/python/bin/python3"
export LG_DIST="$ws/web/dist" LG_FIXTURES="$ws/fixtures" LG_CHROMIUM="$(command -v chromium)" FONTCONFIG_FILE="$(fonts-conf)"
node node_modules/@playwright/test/cli.js test --config "$ws/web/playwright.config.ts" "e2e/%s.spec.ts"
""" % spec,
    failure_out = {"results": "test-results/"},
    resources = {"cpu": 2},
    timeout = "5m",
    cache = SMALL,
) for (spec, families) in SPECS.items()]

target(
    name = "e2e_drift",
    labels = ["check"],
    deps = [glob("e2e/**/*.spec.ts")],
    run = """
bad=0
for f in $(find . -name '*.spec.ts'); do
  s=$(basename "$f" .spec.ts)
  case " %s " in *" $s "*) ;; *) echo "$f has no row in SPECS in web/BUILD"; bad=1 ;; esac
done
[ "$bad" = 0 ]
""" % " ".join(SPECS.keys()),
    cache = SMALL,
)
