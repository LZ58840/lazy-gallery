"""Source folders, and the browser of the server's folders. Only these routes accept a server path."""

import os
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Header, Request
from fastapi import Path as PathValue
from pydantic import BaseModel

from ..errors import ApiError
from ..library import folders
from ..library.source import subfolders
from ..security import missing_header

router = APIRouter()

MAX_SUBFOLDERS = 2000

type FolderId = Annotated[int, PathValue(ge=1, lt=2**63)]


class NewFolder(BaseModel):
    path: str
    name: str | None = None


class FolderChange(BaseModel):
    name: str | None = None
    path: str | None = None


@router.get("/api/folders")
def list_folders(request: Request) -> dict:
    with request.app.state.db.read() as connection:
        return {"folders": folders.list_folders(connection)}


@router.get("/api/folders/tree")
def tree(request: Request, folder: str | None = None) -> dict:
    with request.app.state.db.read() as connection:
        if folder is None:
            names = [entry["name"] for entry in folders.list_folders(connection)]
            return {"folders": [{"name": name, "path": name} for name in names]}
        return {"folders": folders.list_subfolders(connection, folder)}


@router.post("/api/folders", status_code=201)
def add(request: Request, new: NewFolder) -> dict:
    state = request.app.state
    folder_id = folders.add_folder(state.db, state.jobs, state.config.home, new.path, new.name)
    return _get(request, folder_id)


@router.patch("/api/folders/{folder_id}")
def edit(request: Request, folder_id: FolderId, change: FolderChange) -> dict:
    state = request.app.state
    folders.edit_folder(state.db, state.jobs, state.config.home, folder_id, change.name, change.path)
    return _get(request, folder_id)


@router.get("/api/folders/{folder_id}/removal")
def removal(request: Request, folder_id: FolderId) -> dict:
    with request.app.state.db.read() as connection:
        return {"hidden": folders.count_hidden(connection, folder_id)}


@router.delete("/api/folders/{folder_id}")
def remove(request: Request, folder_id: FolderId) -> dict:
    return {"hidden": folders.remove_folder(request.app.state.db, request.app.state.jobs, folder_id)}


@router.post("/api/folders/{folder_id}/confirm-empty")
def confirm_empty(request: Request, folder_id: FolderId) -> dict:
    return {"job": folders.confirm_empty(request.app.state.db, request.app.state.jobs, folder_id)}


@router.get("/api/server-folders")
def server_folders(path: str | None = None, x_lazy_gallery: Annotated[str | None, Header()] = None) -> dict:
    """Folder names only. The header stops other websites, which cannot send it."""
    if x_lazy_gallery != "1":
        raise missing_header()
    if path is None:
        starts = [str(Path.home()), "/media", "/mnt", "/"]
        found = [{"name": start, "path": start} for start in dict.fromkeys(starts) if os.path.isdir(start)]
        return {"path": None, "parent": None, "folders": found, "truncated": False}
    if not os.path.isabs(path):
        raise ApiError(400, "invalid_folder", "The path must be absolute.")
    try:
        path = os.path.realpath(path, strict=True)
        names = subfolders(path)
    except OSError, ValueError:
        raise ApiError(400, "invalid_folder", "This folder does not exist or cannot be read.") from None
    parent = os.path.dirname(path)
    return {
        "path": path,
        "parent": None if parent == path else parent,
        "folders": [{"name": name, "path": os.path.join(path, name)} for name in names[:MAX_SUBFOLDERS]],
        "truncated": len(names) > MAX_SUBFOLDERS,
    }


def _get(request: Request, folder_id: int) -> dict:
    with request.app.state.db.read() as connection:
        return folders.get_folder(connection, folder_id)
