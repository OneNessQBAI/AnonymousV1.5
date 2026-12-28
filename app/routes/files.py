"""Mission control: stopping a mission and moving its files.

Three things live here, and they belong together because they are all
operator-facing actions on a *running* mission:

* **STOP OP** halts the agents of one engagement without touching any other
  engagement that may be running beside it.  The transcript is kept, the
  findings are kept, and the Captain stands by for the next engage.
* **File pull** hands the operator the artifacts a mission produced: every
  command's captured output and every file an agent wrote.
* **File push** puts an operator's own file into the mission's working
  directory, where the agents can read it, in any format.

The console desk lives here too, on its own router.  It is the platform's
own working directory: it exists before the first engagement and outlives
every one of them, so the operator can hand a file over and take one back at
any time, and the chat box can offer the desk whether or not a mission is
running.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response

from ..config import get_settings
from ..db import Task, session_scope
from ..orchestrator.captain import get_captain

router = APIRouter(prefix="/api/tasks", tags=["mission"])

#: The console desk: the platform's own files, outside any mission.
desk_router = APIRouter(prefix="/api/desk", tags=["mission"])


def _require_task(task_id: str) -> None:
    """Refuse to act on a mission that does not exist."""

    with session_scope() as session:
        if session.get(Task, task_id) is None:
            raise HTTPException(status_code=404, detail="task not found")


def _zip_bytes(entries: list[dict[str, Any]], limit: int) -> bytes:
    """Pack a file listing into a zip archive.

    The archive is built in memory and its size is bounded, so a mission
    that has produced a lot of output cannot make the server hold an
    unbounded amount of it.  The files that do not fit are left out rather
    than making the whole download fail.
    """

    buffer = io.BytesIO()
    total = 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in entries:
            path = Path(str(entry.get("path", "")))
            if not path.is_file():
                continue
            try:
                size = path.stat().st_size
            except OSError:  # pragma: no cover - vanished mid-listing
                continue
            if total + size > limit:
                continue
            total += size
            archive.write(path, arcname=str(entry.get("name") or path.name))
    return buffer.getvalue()


def _zip_response(entries: list[dict[str, Any]], name: str) -> Response:
    """The zip archive of a file listing, as a download."""

    settings = get_settings()
    limit = max(1, int(settings.upload_max_bytes)) * 8
    payload = _zip_bytes(entries, limit)
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.post("/{task_id}/stop")
async def stop_mission(task_id: str) -> dict[str, Any]:
    """STOP OP: halt the agents on this mission and wait for the next engage.

    The stop is mission-scoped: the commands of every other engagement keep
    running untouched.
    """

    _require_task(task_id)
    return get_captain().stop(task_id)


@router.post("/{task_id}/resume")
async def resume_mission(task_id: str) -> dict[str, Any]:
    """Clear the stop flag so the next engage starts clean."""

    _require_task(task_id)
    return get_captain().resume(task_id)


@router.get("/{task_id}/files")
async def list_files(task_id: str) -> dict[str, Any]:
    """List the files this mission has produced, newest first."""

    _require_task(task_id)
    files = get_captain().files(task_id)
    return {
        "task_id": task_id,
        "count": len(files),
        "files": files,
    }


@router.get("/{task_id}/files.zip")
async def download_files_zip(task_id: str) -> Response:
    """Download every file this mission produced, as one zip archive.

    A mission produces a transcript line per command, and the operator does
    not want to pull them one at a time.  The archive holds the same files
    the listing offers, with their directories, so it unpacks as it was on
    the machine.
    """

    _require_task(task_id)
    files = get_captain().files(task_id)
    return _zip_response(files, f"{task_id}.zip")


@router.get("/{task_id}/files/{name:path}")
async def download_file(task_id: str, name: str) -> FileResponse:
    """Download one of the mission's files."""

    _require_task(task_id)
    path = get_captain().file_path(task_id, name)
    if path is None:
        raise HTTPException(status_code=404, detail="file not found")
    return FileResponse(path, filename=path.name)


@router.post("/{task_id}/files")
async def upload_file(task_id: str, file: UploadFile = File(...)) -> dict[str, Any]:
    """Put a file into the mission's working directory, in any format.

    The agents read the working directory, so an uploaded wordlist, script or
    capture file is available to them immediately.  The size is bounded so a
    runaway upload cannot fill the disk.
    """

    _require_task(task_id)
    settings = get_settings()
    limit = max(1, int(settings.upload_max_bytes))

    payload = await file.read(limit + 1)
    if len(payload) > limit:
        raise HTTPException(
            status_code=413,
            detail=f"file is larger than the {limit} byte upload limit",
        )

    captain = get_captain()
    entry = captain.store_upload(task_id, file.filename or "upload.bin", payload)
    captain.say(
        task_id,
        f"Received {entry['name']} ({entry['size']} bytes) from the operator. "
        "It is in the working directory and the specialists can read it.",
        phase="upload",
        persist=True,
    )
    return {
        "task_id": task_id,
        "file": entry,
        "files": captain.files(task_id),
    }


# -- the console desk ------------------------------------------------------
#
# The desk is the platform's own working directory.  It is not owned by a
# mission, so it is there before the first engagement and after the last
# one, and the operator's files survive every mission that follows.


@desk_router.get("")
async def list_desk_files() -> dict[str, Any]:
    """List the files on the console desk, newest first."""

    files = get_captain().desk_files()
    return {"count": len(files), "files": files}


@desk_router.get("/files.zip")
async def download_desk_zip() -> Response:
    """Download every file on the console desk, as one zip archive."""

    files = get_captain().desk_files()
    return _zip_response(files, "anonymous-v15-desk.zip")


@desk_router.get("/files/{name:path}")
async def download_desk_file(name: str) -> FileResponse:
    """Download one of the desk's files."""

    path = get_captain().desk_file_path(name)
    if path is None:
        raise HTTPException(status_code=404, detail="file not found")
    return FileResponse(path, filename=path.name)


@desk_router.post("")
async def upload_desk_file(file: UploadFile = File(...)) -> dict[str, Any]:
    """Put a file on the console desk.

    The desk is outside every mission, so a file put here is the operator's
    own: a wordlist for the next engagement, a script, a capture file.  The
    size is bounded so a runaway upload cannot fill the disk.
    """

    settings = get_settings()
    limit = max(1, int(settings.upload_max_bytes))

    payload = await file.read(limit + 1)
    if len(payload) > limit:
        raise HTTPException(
            status_code=413,
            detail=f"file is larger than the {limit} byte upload limit",
        )

    captain = get_captain()
    entry = captain.store_desk_upload(file.filename or "upload.bin", payload)
    return {
        "file": entry,
        "files": captain.desk_files(),
    }
