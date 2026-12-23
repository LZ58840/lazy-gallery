load("//defs/cache.star", "SMALL")
load("//defs/recipe.star", "PYTHON")

# //server:lint and //server:fmt_check read these files. Every new script is included.
target(
    name = "py",
    driver = "group",
    deps = [glob("**/*.py")],
)

# In-place targets can write only in their own package, so scripts/ has its own.
target(
    name = "fmt",
    labels = ["fix"],
    deps = [
        ":py",
        file("ruff.toml", abs = True),
        "//tools:python",
        "//third_party/py:site_dev",
    ],
    run = PYTHON + '"$ws/third_party/py/site_dev/bin/ruff" format --no-cache --config "$ws/ruff.toml" --no-respect-gitignore .',
    out = ["**/*.py"],
    codegen = "in_place",
    cache = SMALL,
)
