load("//defs/cache.star", "SMALL")
load("//defs/recipe.star", "PYTHON")

RUFF = PYTHON + 'ruff="$ws/third_party/py/site_dev/bin/ruff"; cd "$ws"\n'
RUFF_ARGS = '--no-cache --config "$ws/ruff.toml" --no-respect-gitignore'
LINT_DEPS = [
    glob("**/*.py"),
    file("ruff.toml", abs = True),
    "//scripts:py",
    "//tools:python",
    "//third_party/py:site_dev",
]

target(
    name = "lint",
    labels = ["check", "lint"],
    deps = LINT_DEPS,
    # Ruff passes when it finds no files, so check that it finds some.
    run = RUFF + """
[ -n "$("$ruff" check --show-files {args} server scripts)" ] || {{ echo "ruff found no files"; exit 1; }}
"$ruff" check {args} server scripts
""".format(args = RUFF_ARGS),
    cache = SMALL,
)

target(
    name = "fmt_check",
    labels = ["check", "lint"],
    deps = LINT_DEPS,
    run = RUFF + '"$ruff" format --check --diff %s server scripts' % RUFF_ARGS,
    cache = SMALL,
)

# scripts/ has its own :fmt, because an in-place target can write only in its package.
target(
    name = "fmt",
    labels = ["fix"],
    deps = [
        glob("**/*.py"),
        file("ruff.toml", abs = True),
        "//tools:python",
        "//third_party/py:site_dev",
    ],
    run = RUFF + '"$ruff" format %s server' % RUFF_ARGS,
    out = ["**/*.py"],
    codegen = "in_place",
    cache = SMALL,
)

# Modules that several tests use.
DB = [
    "server/lazy_gallery/__init__.py",
    "server/lazy_gallery/config.py",
    "server/lazy_gallery/db.py",
    "server/lazy_gallery/schema/*.sql",
]
JOBS = DB + [
    "server/lazy_gallery/jobs.py",
    "server/lazy_gallery/schedule.py",
]
SERVER = [
    "server/lazy_gallery/**/*.py",
    "server/lazy_gallery/schema/*.sql",
]
MEDIA = JOBS + [
    "server/lazy_gallery/library/__init__.py",
    "server/lazy_gallery/library/item_files.py",
    "server/lazy_gallery/library/metadata.py",
    "server/lazy_gallery/library/source.py",
    "server/lazy_gallery/media/__init__.py",
    "server/lazy_gallery/media/ffmpeg.py",
]
CACHE = [
    "server/lazy_gallery/errors.py",
    "server/lazy_gallery/media/cache.py",
]

# One row for each tests/test_*.py. A test sees only the files in its row, so a missing
# entry fails with ModuleNotFoundError. A test file without a row fails :drift.
#   srcs      files or globs, from the workspace root
#   fixtures  families of //fixtures. A test finds them in $LG_FIXTURES/<family>.
#   labels    "unit" or "media"
#   deps, tools  other targets
TESTS = {
    "test_albums": {"srcs": SERVER},
    "test_backup": {"srcs": SERVER + ["README.md"]},
    "test_build_rules": {"srcs": ["scripts/check_build_rules.py"]},
    "test_cache": {"srcs": DB + CACHE + ["server/lazy_gallery/media/__init__.py"]},
    "test_db": {"srcs": DB + ["config.example.toml"]},
    "test_dev_home": {"srcs": ["scripts/check_dev_home.py"]},
    "test_environment": {
        "deps": ["//third_party/py:site"],
        "tools": ["//tools:ffmpeg"],
    },
    "test_folders": {"srcs": SERVER},
    "test_identity": {
        "srcs": [
            "server/lazy_gallery/__init__.py",
            "server/lazy_gallery/library/__init__.py",
            "server/lazy_gallery/library/identity.py",
        ],
    },
    "test_items": {
        "srcs": SERVER,
        "fixtures": ["direct", "photos"],
        "labels": ["media"],
        "tools": ["//tools:ffmpeg"],
    },
    "test_jobs": {"srcs": JOBS},
    "test_metadata": {
        "srcs": MEDIA,
        "fixtures": [
            "direct",
            "edge_frame",
            "edge_timing",
            "hevc_4k",
            "hostile",
            "mpeg4",
            "photos",
            "remux",
        ],
        "labels": ["media"],
        "tools": ["//tools:ffmpeg"],
    },
    "test_playback": {
        "srcs": SERVER,
        "fixtures": [
            "edge_frame",
            "edge_timing",
            "hevc_4k",
            "hostile",
            "mpeg4",
            "remux",
        ],
        "labels": ["media"],
        "tools": ["//tools:ffmpeg"],
    },
    "test_query": {
        "srcs": [
            "server/lazy_gallery/__init__.py",
            "server/lazy_gallery/query.py",
            "server/lazy_gallery/schema/*.sql",
        ],
    },
    "test_ranges": {
        "srcs": [
            "server/lazy_gallery/__init__.py",
            "server/lazy_gallery/media/__init__.py",
            "server/lazy_gallery/media/ranges.py",
        ],
    },
    "test_scan": {"srcs": SERVER},
    "test_schedule": {"srcs": JOBS},
    "test_security": {"srcs": SERVER},
    "test_source_readonly": {
        "srcs": SERVER,
        "fixtures": [
            "copies",
            "direct",
            "hostile",
            "mpeg4",
            "photos",
            "remux",
        ],
        "labels": ["media"],
        "tools": ["//tools:ffmpeg"],
    },
    "test_tags": {"srcs": SERVER},
    "test_thumbs": {
        "srcs": MEDIA + CACHE + ["server/lazy_gallery/media/thumbs.py"],
        "fixtures": [
            "direct",
            "edge_frame",
            "edge_timing",
            "hostile",
            "photos",
        ],
        "labels": ["media"],
        "tools": ["//tools:ffmpeg"],
    },
}

[target(
    name = name,
    labels = ["check"] + row.get("labels", ["unit"]),
    deps = [
        file("tests/%s.py" % name),
        glob("tests/conftest.py"),
        file("pytest.ini", abs = True),
        "//tools:python",
        "//third_party/py:site_dev",
    ] + [glob(src, abs = True) for src in row.get("srcs", [])] + ["//fixtures:" + family for family in row.get("fixtures", [])] + row.get("deps", []),
    tools = row.get("tools", []),
    run = PYTHON + """
export LG_FIXTURES="$ws/fixtures" LG_SITE="$ws/third_party/py/site"
"$py" -m pytest -c "$ws/pytest.ini" --rootdir "$ws" --confcutdir "$ws/server/tests" "$ws/server/tests/%s.py"
""" % name,
    cache = SMALL,
) for (name, row) in TESTS.items()]

target(
    name = "drift",
    labels = ["check"],
    deps = [glob("tests/**/test_*.py")],
    run = """
bad=0
for f in $(find . -name 'test_*.py'); do
  t=$(basename "$f" .py)
  case " %s " in *" $t "*) ;; *) echo "$f has no row in TESTS in server/BUILD"; bad=1 ;; esac
done
[ "$bad" = 0 ]
""" % " ".join(TESTS.keys()),
    cache = SMALL,
)

# The fast loop, on the live files: heph run //server:pytest -- server/tests/test_identity.py -k swapped
target(
    name = "pytest",
    entrypoint = True,
    args = True,
    workdir = "tree_root",
    deps = [
        "//tools:python",
        "//third_party/py:site",
        "//third_party/py:site_dev",
    ] + ["//fixtures:" + family for family in {f: None for row in TESTS.values() for f in row.get(
        "fixtures",
        [],
    )}],
    tools = ["//tools:ffmpeg"],
    run = """
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$HEPH_ROOT/server:$WORKSPACE_ROOT/third_party/py/site_dev"
export LG_FIXTURES="$WORKSPACE_ROOT/fixtures" LG_SITE="$WORKSPACE_ROOT/third_party/py/site"
exec "$WORKSPACE_ROOT/tools/python/bin/python3" -m pytest -c "$HEPH_ROOT/pytest.ini" --rootdir "$HEPH_ROOT" "$@"
""",
)
