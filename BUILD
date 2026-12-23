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

# Lock files: heph run //:uv -- add <package>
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
