load("//defs/cache.star", "BIG", "SMALL")
load("//defs/recipe.star", "SETUP", "no_paths")

LOCK = [
    file("pyproject.toml", abs = True),
    file("uv.lock", abs = True),
]

def site(name, req, export_args):
    # A separate list: an edit in pyproject.toml that changes no package does not reinstall.
    target(
        name = req,
        deps = LOCK + ["//tools:python"],
        tools = ["//tools:uv"],
        run = SETUP + """
export UV_CACHE_DIR="$TMPDIR/uv"
uv --no-config --project "$ws" export --offline --locked --no-emit-project --no-header %s \
  --python "$ws/tools/python/bin/python3" --no-python-downloads -o %s.txt >/dev/null
""" % (export_args, req),
        out = req + ".txt",
        cache = SMALL,
    )

    # A plain folder for PYTHONPATH. heph rejects the absolute links of a virtual environment.
    target(
        name = name,
        deps = [":" + req, "//tools:python"],
        tools = ["//tools:uv"],
        scratch = ["//tools:uv_cache"],
        run = SETUP + """
uv --no-config pip install --python "$ws/tools/python/bin/python3" --no-python-downloads \
  --target {name} --require-hashes --only-binary :all: --link-mode copy -r {req}.txt
# Launcher scripts name a sandbox path, so remove them. Native programs such as ruff stay.
# Remove their hashes too, or the output differs in every checkout.
for f in {name}/bin/*; do
  if [ "$(head -c 2 "$f")" = '#!' ]; then rm "$f"; sed -i "/bin.$(basename "$f"),/d" {name}/*.dist-info/RECORD; fi
done
""".format(name = name, req = req) + no_paths(name),
        out = name + "/",
        cache = BIG,
    )

site("site", "req_runtime", "--no-dev")
site("site_dev", "req_dev", "--all-groups")
