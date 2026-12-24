load("//defs/cache.star", "BIG")
load("//defs/recipe.star", "PYTHON")

# One target for each family in make_fixtures.py. The files are in fixtures/<family>/.
# heph does not keep modification times: a test that needs them sets them on its own copy.
FAMILIES = [
    "direct",
    "remux",
    "mpeg2_long",
    "mpeg4",
    "edge_timing",
    "edge_frame",
    "hevc_4k",
    "hostile",
    "photos",
    "copies",
]

[target(
    name = family,
    deps = [
        file("scripts/make_fixtures.py", abs = True),
        "//tools:python",
        "//third_party/py:site_dev",
    ],
    tools = ["//tools:ffmpeg"],
    run = PYTHON + '"$py" "$ws/scripts/make_fixtures.py" --family {family} --out "$ws/fixtures/{family}"'.format(family = family),
    out = family + "/",
    cache = BIG,
) for family in FAMILIES]
