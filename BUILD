load("//defs/cache.star", "SMALL")
load("//defs/recipe.star", "PYTHON")

# Everything a new worktree needs before its first command.
target(
    name = "warm",
    driver = "group",
    deps = [
        "//tools:node",
        "//tools:uv",
        "//tools:ffmpeg",
        "//tools:chromium",
        "//tools:firefox",
        "//tools:webkit",
        "//tools:fonts",
        "//tools:python",
        "//third_party/py:site",
        "//third_party/py:site_dev",
        "//web:node_modules",
        "//web:build",
    ],
)

# Rules for BUILD files that heph does not check itself.
target(
    name = "build_rules",
    labels = ["check"],
    deps = [
        glob("**/BUILD", abs = True),
        glob("defs/*.star", abs = True),
        file("scripts/check_build_rules.py", abs = True),
        "//tools:python",
        "//third_party/py:site_dev",
    ],
    run = PYTHON + '"$py" "$ws/scripts/check_build_rules.py" "$ws"',
    cache = SMALL,
)

# Node searches parent folders of the sandbox, which are the live files of the
# primary checkout. Never cached. Targets that run Node depend on this, so they
# do not run, and store no wrong result, while such a file is present.
target(
    name = "sandbox_parents",
    labels = ["check"],
    run = """
p=$(pwd -P); bad=0
while [ "$p" != / ]; do
  p=$(dirname "$p")
  case "$p" in */.heph/*) continue ;; esac
  for f in node_modules package.json tsconfig.json jsconfig.json uv.toml conftest.py .browserslistrc \
    postcss.config. vite.config. svelte.config.; do
    case "$f" in *.config.) set -- "$p/$f"* ;; *) set -- "$p/$f" ;; esac
    for x in "$@"; do
      if [ -e "$x" ] || [ -L "$x" ]; then echo "remove this file, tools in a sandbox can read it: $x"; bad=1; fi
    done
  done
done
[ "$bad" = 0 ]
echo ok > "$OUT"
""",
    out = "sandbox_parents.ok",
    cache = False,
)

# Commands on the live files. They use the app home and the ports in .env.
# check_dev_home.py refuses the real library.
DEV = """
set -eu
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HEPH_ROOT/server:$WORKSPACE_ROOT/third_party/py/site"
py="$WORKSPACE_ROOT/tools/python/bin/python3"
use_dev_home() {
  unset LAZY_GALLERY_HOME
  if [ -f "$HEPH_ROOT/.env" ]; then set -a; . "$HEPH_ROOT/.env"; set +a; fi
  "$py" "$HEPH_ROOT/scripts/check_dev_home.py"
}
"""

PYTHON_DEPS = ["//tools:python", "//third_party/py:site"]

# The server restarts after a change in the Python code, and the page updates itself.
# Both listen only on this machine, because the server cannot see the real client behind Vite.
target(
    name = "dev",
    entrypoint = True,
    workdir = "tree_root",
    deps = PYTHON_DEPS + ["//web:node_modules", ":sandbox_parents"],
    tools = ["//tools:node", "//tools:ffmpeg"],
    run = DEV + """
use_dev_home
trap 'kill $(jobs -p) 2>/dev/null; wait' EXIT
trap 'exit 130' INT TERM HUP
"$py" -m lazy_gallery --reload --host 127.0.0.1 --port "$LG_API_PORT" &
(cd web && exec node node_modules/vite/bin/vite.js --host 127.0.0.1 --port "$LG_PORT" --strictPort) &
wait -n
""",
)

# The built page and the real server. Only --home on the command line can open the real library:
# heph run //:serve -- --home <folder>
target(
    name = "serve",
    entrypoint = True,
    args = True,
    workdir = "tree_root",
    deps = PYTHON_DEPS + ["//web:build"],
    tools = ["//tools:ffmpeg"],
    run = DEV + """
case " $* " in
  *" --home "* | *" --home="*) ;;
  *) use_dev_home; set -- --home "$LAZY_GALLERY_HOME" --port "$LG_PORT" "$@" ;;
esac
exec "$py" -m lazy_gallery --dist "$WORKSPACE_ROOT/web/dist" "$@"
""",
)

target(
    name = "migrate",
    entrypoint = True,
    workdir = "tree_root",
    deps = PYTHON_DEPS,
    run = DEV + """
use_dev_home
exec "$py" -m lazy_gallery.db "$LAZY_GALLERY_HOME"
""",
)

SAMPLES = ["photos", "direct", "remux", "mpeg4", "copies"]

target(
    name = "seed_dev",
    entrypoint = True,
    workdir = "tree_root",
    deps = PYTHON_DEPS + ["//fixtures:" + family for family in SAMPLES],
    run = DEV + """
use_dev_home
cd "$WORKSPACE_ROOT/fixtures"
exec "$py" "$HEPH_ROOT/scripts/seed_dev.py" "$LAZY_GALLERY_HOME" "$HEPH_ROOT/.local/media" %s
""" % " ".join(SAMPLES),
)

# Lock files: heph run //:uv -- add --bounds exact <package>
target(
    name = "uv",
    entrypoint = True,
    args = True,
    workdir = "tree_root",
    deps = ["//tools:python"],
    tools = ["//tools:uv"],
    run = """
export UV_PYTHON="$WORKSPACE_ROOT/tools/python/bin/python3" UV_PYTHON_DOWNLOADS=never UV_NO_SYNC=1
exec uv --no-config --project "$HEPH_ROOT" "$@"
""",
)

# Lock files: heph run //:npm -- --prefix web install --package-lock-only <package>
target(
    name = "npm",
    entrypoint = True,
    args = True,
    workdir = "tree_root",
    deps = [":sandbox_parents"],
    tools = ["//tools:node"],
    run = """
export npm_config_userconfig=/dev/null npm_config_globalconfig=/dev/null/none
export npm_config_ignore_scripts=true npm_config_save_exact=true npm_config_fund=false npm_config_update_notifier=false
exec npm "$@"
""",
)
