"""Sessions for videos that the browser cannot play as they are. The work is in media/playback.py.

A GET never starts anything without a token, and a token comes only from the protected POST.
"""

import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from starlette.responses import FileResponse, Response

from ..errors import ApiError
from ..media.playback import Mode

router = APIRouter()


class NewPlayback(BaseModel):
    mode: Mode
    start_seconds: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0
    prepare: bool = False


@router.post("/api/items/{item}/playback", status_code=201)
def open_playback(request: Request, item: str, new: NewPlayback) -> dict:
    playback = request.app.state.playback
    token = playback.open(_number(item), new.mode, new.start_seconds, new.prepare).session.token
    name = "index.m3u8" if new.mode == "hls" else "video.mp4"
    return {
        "token": token,
        "url": f"/api/playback/{token}/{name}",
        "state": playback.status(token)["state"],
    }


@router.get("/api/playback/{token}")
def status(request: Request, token: str) -> dict:
    return request.app.state.playback.status(token)


@router.delete("/api/playback/{token}", status_code=204)
def close(request: Request, token: str) -> None:
    request.app.state.playback.find(token)
    request.app.state.playback.close(token)


@router.post("/api/playback/{token}/activate", status_code=204)
def activate(request: Request, token: str) -> None:
    request.app.state.playback.activate(token)


@router.post("/api/playback/{token}/heartbeat", status_code=204)
def heartbeat(request: Request, token: str) -> None:
    request.app.state.playback.find(token)


@router.get("/api/playback/{token}/index.m3u8")
def playlist(request: Request, token: str) -> Response:
    return Response(
        request.app.state.playback.playlist(token),
        media_type="application/vnd.apple.mpegurl",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/api/playback/{token}/video.mp4")
def video(request: Request, token: str) -> Response:
    return _file(request.app.state.playback.remuxed(token), "video/mp4")


@router.get("/api/playback/{token}/{n}.ts")
async def segment(request: Request, token: str, n: str) -> Response:
    path = await request.app.state.playback.segment(token, _number(n), request.is_disconnected)
    return _file(path, "video/mp2t")


def _number(text: str) -> int:
    if not re.fullmatch(r"0|[1-9][0-9]{0,17}", text):
        raise ApiError(404, "not_found", "This does not exist.")
    return int(text)


def _file(path: Path, media_type: str) -> Response:
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "private, no-cache"})
