"""Starts the server: python -m lazy_gallery --home <folder>"""

import argparse
import contextlib
import errno
import os
import socket
import sys
from pathlib import Path
from typing import TextIO

import uvicorn
from fastapi import FastAPI

from .app import create_app
from .config import Config, ConfigError, load_config


def reload_app() -> FastAPI:
    """The app for --reload. A new process calls this after each change, so the home is in the environment."""
    return create_app(load_config(Path(os.environ["LAZY_GALLERY_HOME"])))


def lock_home(home: Path) -> TextIO:
    """Lets only one server use this home. The lock ends with the process, also after a crash.

    With --reload, the process that starts the others holds it. An update of the database with
    lazy_gallery.db does not need it.
    """
    file = (home / "server.lock").open("a")
    try:
        if os.name == "posix":
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            import msvcrt

            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        sys.exit(f"Another Lazy Gallery server uses {home}. Stop it first, or use another --home.")
    return file


def open_sockets(addresses: tuple[str, ...], port: int) -> list[socket.socket]:
    """Opens one socket for each address, all with the same port."""
    sockets = []
    for address in addresses:
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        try:
            opened = socket.socket(family, socket.SOCK_STREAM)
            if os.name == "posix":  # on Windows this option would let another program share the port
                opened.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                opened.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            # Connections inherit this. Without it, an answer can wait 40 ms for the client.
            opened.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            opened.bind((address, port))
        except OSError as error:
            no_ipv6 = error.errno in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL) and address == "::"
            if no_ipv6 and sockets:
                print("This machine has no IPv6. Using IPv4 only.", file=sys.stderr)
                continue
            sys.exit(f"Cannot listen on {address}, port {port}: {error.strerror}")
        opened.listen(2048)
        port = opened.getsockname()[1]
        sockets.append(opened)
    return sockets


def print_addresses(sockets: list[socket.socket]) -> None:
    """Tests read the first of these lines to find the port."""
    for opened in sockets:
        address, port = opened.getsockname()[:2]
        address = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(address, address)
        print(f"Lazy Gallery: http://{f'[{address}]' if ':' in address else address}:{port}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(prog="lazy_gallery", allow_abbrev=False)
    parser.add_argument("--home", default=os.environ.get("LAZY_GALLERY_HOME"), help="folder for the app data")
    parser.add_argument("--host", help="listen only on this address")
    parser.add_argument("--port", type=int, help="0 means any free port")
    parser.add_argument("--dist", type=Path, help="folder of the built page")
    parser.add_argument("--reload", action="store_true", help="restart after a change in the code")
    options = parser.parse_args()
    if options.reload and options.dist:
        parser.error("--reload serves only the API. Do not use it with --dist.")
    if not options.home:
        sys.exit("Name the folder for the app data with --home or LAZY_GALLERY_HOME. There is no default.")
    home = Path(options.home).resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        config = load_config(home)
    except ConfigError as error:
        sys.exit(str(error))
    lock = lock_home(home)
    sockets = open_sockets(
        (options.host,) if options.host else config.bind,
        config.port if options.port is None else options.port,
    )
    # The client address must be the real one, so forwarded-address headers are ignored.
    settings = {"proxy_headers": False, "server_header": False, "access_log": False, "ws": "none"}
    settings["timeout_graceful_shutdown"] = 5
    if options.reload:
        os.environ["LAZY_GALLERY_HOME"] = str(home)
        print_addresses(sockets)
        code = str(Path(__file__).parent)
        reloading = uvicorn.Config(
            "lazy_gallery.__main__:reload_app", factory=True, reload=True, reload_dirs=[code], **settings
        )
        uvicorn.supervisors.ChangeReload(reloading, uvicorn.Server(reloading).run, sockets).run()
        lock.close()
        return
    app = start(config, options.dist)
    print_addresses(sockets)
    # After Ctrl-C, uvicorn shuts down in order and then raises this.
    with contextlib.suppress(KeyboardInterrupt):
        uvicorn.Server(uvicorn.Config(app, **settings)).run(sockets)
    lock.close()


def start(config: Config, dist: Path | None) -> FastAPI:
    try:
        return create_app(config, dist)
    except (ConfigError, RuntimeError) as error:  # also: SQLite is too old, or the database is too new
        sys.exit(str(error))


if __name__ == "__main__":
    main()
