load("//defs/cache.star", "BIG")

# The only source of tools. Change the commit to upgrade all of them.
# @playwright/test in web/package.json must match playwright-driver in this commit.
NIXPKGS = "github:NixOS/nixpkgs/1fbe61b5b2777efca71359c92e61e1a638760997" # nixos-26.11

# The nix driver does not accept history.
target(
    name = "node",
    driver = "nix",
    nixpkgs = NIXPKGS,
    packages = ["pkgs.nodejs_22"],
    programs = ["node", "npm"],
)

target(
    name = "uv",
    driver = "nix",
    nixpkgs = NIXPKGS,
    packages = ["pkgs.uv"],
    programs = ["uv"],
)

target(
    name = "ffmpeg",
    driver = "nix",
    nixpkgs = NIXPKGS,
    packages = ["pkgs.ffmpeg"],
    programs = ["ffmpeg", "ffprobe"],
)

target(
    name = "chromium",
    driver = "nix",
    nixpkgs = NIXPKGS,
    packages = ["pkgs.chromium"],
    programs = ["chromium"],
)

# Playwright's own builds of these two. pw_run.sh needs uname, which a target does not have.
target(
    name = "firefox",
    driver = "nix",
    nixpkgs = NIXPKGS,
    packages = [
        """(pkgs.writeShellScriptBin "firefox" ''
      LD_LIBRARY_PATH=${pkgs.ffmpeg.lib}/lib exec ${pkgs.playwright-driver.components.firefox}/firefox/firefox "$@"
    '')""",
    ],
    programs = ["firefox"],
)

target(
    name = "webkit",
    driver = "nix",
    nixpkgs = NIXPKGS,
    packages = [
        """(pkgs.writeShellScriptBin "webkit" ''
      export PATH=${pkgs.coreutils}/bin:$PATH LIBGL_ALWAYS_SOFTWARE=1 LIBGL_DRIVERS_PATH=${pkgs.mesa}/lib/dri
      export __EGL_VENDOR_LIBRARY_FILENAMES=${pkgs.mesa}/share/glvnd/egl_vendor.d/50_mesa.json
      exec ${pkgs.playwright-driver.components.webkit}/pw_run.sh "$@"
    '')""",
    ],
    programs = ["webkit"],
)

# Not the system Python: its SQLite has a corruption bug. Not Nix Python:
# prebuilt wheels do not find the C++ library there.
target(
    name = "python_dl",
    driver = "http_fetch",
    url = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.14.11%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
    sha256 = "af8720bd1e0d71d84f3da6cbf0d8ac93fc1bc381e868f173c880a3f134bd0b19",
    out = "python.tar.gz",
    cache = BIG,
)

target(
    name = "python",
    deps = [":python_dl"],
    run = "tar -xzf python.tar.gz",
    out = "python/",
    cache = BIG,
)

# Download caches, shared by all worktrees. One install uses a cache at a time.
target(
    name = "uv_cache",
    driver = "scratch",
    env = "UV_CACHE_DIR",
)

target(
    name = "npm_cache",
    driver = "scratch",
    env = "npm_config_cache",
)

# fonts-conf prints the path of a font configuration that names only fonts from the pinned
# commit. Without one Chromium draws no text or stops, and this machine has none:
#   export FONTCONFIG_FILE="$(fonts-conf)"
target(
    name = "fonts",
    driver = "nix",
    nixpkgs = NIXPKGS,
    packages = [
        """(pkgs.writeShellScriptBin "fonts-conf" "echo ${pkgs.makeFontsConf {
      fontDirectories = [ pkgs.dejavu_fonts ];
      impureFontDirectories = [ ];
      includes = [ "${pkgs.fontconfig.out}/etc/fonts/conf.d" ];
    }}")""",
    ],
    programs = ["fonts-conf"],
)
