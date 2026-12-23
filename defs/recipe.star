# Shell lines that recipes share. A recipe starts with SETUP or PYTHON.

# $ws is the real path of the sandbox root. Tools get only $ws paths, because
# $WORKSPACE_ROOT can go through the .heph link of a worktree.
# HOME and TMPDIR are unset in a target, and tools would then use the real ones.
SETUP = """
ws=$(cd "$WORKSPACE_ROOT" && pwd -P)
export HOME="$PWD/.home" TMPDIR="$PWD/.tmp"
mkdir -p "$HOME" "$TMPDIR"
"""

# Needs //tools:python and //third_party/py:site_dev. Run "$py" script.py.
PYTHON = SETUP + """
export PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$ws/server:$ws/third_party/py/site_dev"
py="$ws/tools/python/bin/python3"
"""

def no_paths(folder):
    """Fails if an output folder names the sandbox. Such a result is wrong in every other worktree."""
    return """
rc=0; grep -rlF -e "$WORKSPACE_ROOT" -e "$ws" {} || rc=$?
[ "$rc" = 1 ] || {{ echo "absolute path in output, or grep failed"; exit 1; }}
""".format(folder)
