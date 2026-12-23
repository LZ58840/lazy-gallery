"""Checks every request before any route sees it, and adds the security headers to every response.

The app has no login. These checks stop other websites, foreign host names and clients from the
internet. A write needs the header X-Lazy-Gallery: 1 and Content-Type: application/json.
Everything except GET and HEAD counts as a write.
"""

import ipaddress
import re
import socket
from collections.abc import Iterable

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import ApiError

WRITE_HEADER = "X-Lazy-Gallery"

HOME_NETWORKS = (
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "100.64.0.0/10",  # VPNs such as Tailscale
    "fc00::/7",
    "fe80::/10",
)

HEADERS = {
    # blob: is for hls.js. Inline styles in HTML are blocked too; styles set from scripts work.
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; worker-src 'self' blob:; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "same-origin",
    "X-Content-Type-Options": "nosniff",
}

HOST = re.compile(
    r"(?:\[(?P<v6>[0-9a-f:.]+)\]|(?P<name>[^:/\\@\[\]\s]+))(?::(?P<port>[0-9]{1,5}))?", re.ASCII
)


def is_address(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def split_host(value: str) -> tuple[str, str | None] | None:
    """Splits a Host value into a normal form of the name, and the port. Returns None if it is not valid."""
    match = HOST.fullmatch(value.lower())
    if not match:
        return None
    name = match["v6"] or match["name"].removesuffix(".")
    if is_address(name):
        return str(ipaddress.ip_address(name)), match["port"]
    return None if match["v6"] else (name, match["port"])


def same_origin(origin: str, host: str) -> bool:
    """Compares Origin, which leaves out the default port of its scheme, with Host."""
    scheme, separator, rest = origin.partition("://")
    default = {"http": "80", "https": "443"}.get(scheme.lower())
    ours, theirs = split_host(host), split_host(rest)
    if not (separator and default and ours and theirs):  # also Origin: null
        return False
    return (ours[0], ours[1] or default) == (theirs[0], theirs[1] or default)


def missing_header() -> ApiError:
    return ApiError(403, "missing_header", f"This request needs the header {WRITE_HEADER}: 1.")


class Security:
    """Plain ASGI, so that streamed responses pass through without a buffer."""

    def __init__(self, app: ASGIApp, allowed_hosts: Iterable[str], allowed_clients: Iterable[str]):
        self.app = app
        machine = socket.gethostname()
        names = ("localhost", machine, f"{machine}.local", *allowed_hosts)
        self.hosts = {name.lower().removesuffix(".") for name in names}
        self.clients = [ipaddress.ip_network(network) for network in (*HOME_NETWORKS, *allowed_clients)]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await send({"type": "websocket.close", "code": 1008})
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)

        if refused := self.refusal(scope):
            await refused.response()(scope, receive, send_with_headers)
        else:
            await self.app(scope, receive, send_with_headers)

    def refusal(self, scope: Scope) -> ApiError | None:
        client = scope["client"][0] if scope.get("client") else ""
        if not self.client_allowed(client):
            return ApiError(
                403,
                "client_not_allowed",
                f"The address {client} is not in the home network. "
                "To allow it, add it to allowed_clients in config.toml and restart the server.",
            )
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        host = split_host(hosts[0]) if len(hosts) == 1 else None
        if host is None:
            return ApiError(400, "invalid_host", "The Host header is missing or not valid.")
        if not is_address(host[0]) and host[0] not in self.hosts:
            return ApiError(
                403,
                "host_not_allowed",
                f"The host name {host[0]} is not allowed. "
                "To allow it, add it to allowed_hosts in config.toml and restart the server.",
            )
        if scope["method"] in ("GET", "HEAD"):
            return None
        if headers.getlist(WRITE_HEADER) != ["1"]:
            return missing_header()
        if any(not same_origin(origin, hosts[0]) for origin in headers.getlist("origin")):
            return ApiError(403, "foreign_origin", "Another website cannot write here.")
        if headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            return ApiError(415, "wrong_content_type", "A write needs Content-Type: application/json.")
        return None

    def client_allowed(self, client: str) -> bool:
        try:
            address = ipaddress.ip_address(client)
        except ValueError:
            return False
        if isinstance(address, ipaddress.IPv6Address):
            address = address.ipv4_mapped or address
        return any(address in network for network in self.clients)
