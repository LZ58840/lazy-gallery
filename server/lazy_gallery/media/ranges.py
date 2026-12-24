"""Streams an open file, with HTTP ranges (RFC 9110). It never sees a path.

Size, ETag and date come from the open handle, because the file can change after a scan.
"""

import os
import re
from collections.abc import Iterator
from email.utils import formatdate
from typing import BinaryIO

from starlette.datastructures import Headers
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

CHUNK = 256 * 1024


class _FileResponse(StreamingResponse):
    """Reads in the thread pool, stops when the client goes away, and always closes the file."""

    def __init__(self, file: BinaryIO, start: int, length: int, status: int, headers: dict[str, str]):
        super().__init__(_read(file, start, length), status, headers)
        self.file = file

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.file.close()


def file_response(
    file: BinaryIO, content_type: str, request_headers: Headers, *, head: bool = False
) -> Response:
    """Answers a GET, or a HEAD, with the file or with the range that the request names. Closes the file."""
    found = os.fstat(file.fileno())
    size = found.st_size
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, no-cache",
        "Content-Type": content_type,
        "ETag": f'"{found.st_mtime_ns:x}-{size:x}"',
        "Last-Modified": formatdate(found.st_mtime, usegmt=True),
    }
    if headers["ETag"] in map(str.strip, request_headers.get("if-none-match", "").split(",")):
        file.close()
        return Response(status_code=304, headers=headers)

    start, end, status = 0, size - 1, 200
    if request_headers.get("if-range", headers["ETag"]) in (headers["ETag"], headers["Last-Modified"]):
        # Another form, such as several ranges, gets the full file.
        match = re.fullmatch(r"bytes=([0-9]{0,18})-([0-9]{0,18})", request_headers.get("range", ""), re.ASCII)
        first, last = match.groups() if match else ("", "")
        if first and not (last and int(last) < int(first)):
            start, end, status = int(first), min(int(last or size), size - 1), 206
        elif last and not first:
            start, status = max(0, size - int(last)), 206
        if status == 206 and (start >= size or start > end):
            file.close()
            return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
    length = end - start + 1
    headers["Content-Length"] = str(length)
    if status == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return _FileResponse(file, start, 0 if head else length, status, headers)


def _read(file: BinaryIO, start: int, length: int) -> Iterator[bytes]:
    file.seek(start)
    # If the file gets shorter meanwhile, the server closes the connection, because bytes are missing.
    while length and (chunk := file.read(min(CHUNK, length))):
        length -= len(chunk)
        yield chunk
