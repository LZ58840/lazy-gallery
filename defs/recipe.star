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

# For a recipe that starts browsers or servers. Needs //tools:fonts.
# When the recipe ends, also after a failure, a timeout or Ctrl-C, it stops every process that is
# left. All of them inherit TMPDIR, also those that moved to another process group.
# Start the long command with: command & wait $!   Otherwise the shell handles a signal too late.
# After a signal it kills them at once, because heph does not wait long for the recipe.
# TMPDIR is short, because the path of a browser socket has a length limit.
BROWSER = SETUP + """
TMPDIR=$(mktemp -d -p /tmp lg.XXXXXX)
export TMPDIR FONTCONFIG_FILE="$(fonts-conf)"
stop_all() {
  rc=$?; set +e  # kill fails if a process has just ended, and the rest must still run
  trap '' TERM INT HUP; export -n TMPDIR
  for i in $(seq 40); do
    left=$(grep -slF "TMPDIR=$TMPDIR" /proc/[0-9]*/environ | cut -d/ -f3) || true
    [ -n "$left" ] || break
    if [ "$i" = 1 ]; then echo "stopping processes that are left:" $left; fi
    if [ "$rc" != 143 ] && [ "$i" -le 20 ]; then kill $left 2>/dev/null; else kill -9 $left 2>/dev/null; fi
    sleep 0.1
  done
  rm -rf "$TMPDIR"
  [ -z "$left" ] || { echo "cannot stop:" $left; exit 1; }
  exit "$rc"
}
trap stop_all EXIT
trap 'exit 143' TERM INT HUP
"""

def no_paths(folder):
    """Fails if an output folder names the sandbox. Such a result is wrong in every other worktree."""
    return """
rc=0; grep -rlF -e "$WORKSPACE_ROOT" -e "$ws" {} || rc=$?
[ "$rc" = 1 ] || {{ echo "absolute path in output, or grep failed"; exit 1; }}
""".format(folder)
