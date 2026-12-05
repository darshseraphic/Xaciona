from __future__ import annotations

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

def clean_filename(name: str) -> str:
    name = core.re.sub(r"[\x00-\x1f\x7f]", "", name.replace("\\", "/").split("/")[-1]).strip()
    return name[:200] or "file"

class UploadIn(core.BaseModel):
    group_id: int
    name: str
    size: int = core.Field(ge=0)

def own_upload(c, upload_id: str, user: dict):
    u = c.execute("SELECT * FROM uploads WHERE id = ? AND user_id = ?", (upload_id, user["id"])).fetchone()
    if not u:
        raise core.HTTPException(404, "Upload not found")
    return u

@router.post("/api/uploads")
def start_upload(body: UploadIn, request: core.Request, user: dict = core.Depends(core.current_user)):
    core._request_budget_or_429("upload_start_user", str(user["id"]), 10, 60, core._request_ip(request))
    if body.size > core.MAX_FILE_BYTES:
        raise core.HTTPException(413, f"A single file cannot exceed {core.MAX_FILE_BYTES // 1024**3} GB")
    with core.db() as c:
        # Serialize reservations so parallel upload starts cannot overbook the
        # selected quota or its one-gigabyte emergency reserve.
        c.execute("BEGIN IMMEDIATE")
        g, role = core.require_member(c, body.group_id, user)
        if g["kind"] == "dm" and any(core.is_blocked_between(c, user["id"], peer_id)
                                      for peer_id in core.member_ids(c, body.group_id) if peer_id != user["id"]):
            raise core.HTTPException(403, "This direct conversation is unavailable")
        if not core.can_post(g, role, user):
            raise core.HTTPException(403, "You can't share files in this group")

        counts = c.execute(
            "SELECT COUNT(*) AS server_count, "
            "SUM(CASE WHEN user_id=? THEN 1 ELSE 0 END) AS user_count "
            "FROM uploads", (user["id"],)
        ).fetchone()
        if int(counts["user_count"] or 0) >= core.MAX_ACTIVE_UPLOADS_PER_USER:
            raise core.HTTPException(429, f"You can have at most {core.MAX_ACTIVE_UPLOADS_PER_USER} active uploads")
        if int(counts["server_count"] or 0) >= core.MAX_ACTIVE_UPLOADS_SERVER:
            raise core.HTTPException(503, "The server is handling too many active uploads. Try again later.")

        file_total = int(c.execute("SELECT COALESCE(SUM(size),0) FROM files").fetchone()[0] or 0)
        upload_total = int(c.execute("SELECT COALESCE(SUM(size),0) FROM uploads").fetchone()[0] or 0)
        used = file_total + upload_total
        quota = core._storage_limit_bytes(c)
        hard_limit = quota + core.SERVER_STORAGE_RESERVE_BYTES
        if used + body.size > hard_limit:
            if used > quota:
                detail = "The server's 1 GB emergency storage reserve is exhausted. An administrator must clean up storage."
            else:
                detail = "The configured server storage limit would be exceeded. An administrator can increase the limit or clean up files."
            raise core.HTTPException(507, detail)

        # Include the unwritten portions of all active uploads in the physical
        # disk reservation check. This keeps parallel sessions from promising
        # more bytes than the host disk can accept.
        pending = c.execute("SELECT COALESCE(SUM(MAX(size-received,0)),0) FROM uploads").fetchone()[0] or 0
        free = core.shutil.disk_usage(core.DATA_DIR).free
        if body.size > max(0, free - int(pending) - core.MIN_FREE_DISK_BYTES):
            raise core.HTTPException(507, "The host disk does not have enough free space for this upload")

        uid = core.uuid.uuid4().hex
        (core.TMP_DIR / uid).touch(exist_ok=False)
        c.execute("INSERT INTO uploads VALUES (?,?,?,?,?,0,?)",
                  (uid, user["id"], body.group_id, clean_filename(body.name), body.size, core.now()))
    return {"id": uid, "chunk_size": core.CHUNK_SIZE, "received": 0}

@router.get("/api/uploads/{upload_id}")
def upload_status(upload_id: str, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        u = own_upload(c, upload_id, user)
    return {"received": u["received"], "size": u["size"]}

def _write_chunk(path: core.Path, offset: int, data: bytes) -> None:
    with open(path, "r+b") as f:
        f.seek(offset)
        f.write(data)

async def _read_bounded_chunk(request: core.Request, maximum: int) -> bytes:
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > maximum:
            raise core.HTTPException(413, "Upload chunks are limited to 8 MiB and the declared remaining file size")
        data.extend(part)
    return bytes(data)

@router.put("/api/uploads/{upload_id}")
async def upload_chunk(upload_id: str, offset: int, request: core.Request, user: dict = core.Depends(core.current_user)):
    if offset < 0:
        raise core.HTTPException(400, "Upload offset must not be negative")
    declared_length = request.headers.get("content-length")
    if declared_length:
        try:
            if int(declared_length) > core.UPLOAD_CHUNK_BYTES:
                raise core.HTTPException(413, "Upload chunks are limited to 8 MiB")
        except ValueError:
            raise core.HTTPException(400, "Invalid Content-Length")

    # Reject unauthorized or out-of-order requests before reading their body.
    with core.db() as c:
        existing = own_upload(c, upload_id, user)
        if offset != existing["received"]:
            return core.JSONResponse({"detail": "Out of sync", "received": existing["received"]}, status_code=409)
        maximum = min(core.UPLOAD_CHUNK_BYTES, max(0, int(existing["size"]) - offset))

    # Stream the request and enforce the bound even when Content-Length is
    # absent, false, or supplied by an untrusted client.
    if core._upload_chunk_semaphore is not None:
        async with core._upload_chunk_semaphore:
            data = await _read_bounded_chunk(request, maximum)
    else:
        data = await _read_bounded_chunk(request, maximum)
    if not data and existing["size"] != offset:
        raise core.HTTPException(400, "Empty upload chunks are not allowed")

    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        u = own_upload(c, upload_id, user)
        if offset != u["received"]:
            return core.JSONResponse({"detail": "Out of sync", "received": u["received"]}, status_code=409)
        if offset + len(data) > u["size"]:
            raise core.HTTPException(400, "More data than the declared file size")
        await core.run_in_threadpool(_write_chunk, core.TMP_DIR / upload_id, offset, bytes(data))
        c.execute("UPDATE uploads SET received = ? WHERE id = ?", (offset + len(data), upload_id))
    return {"received": offset + len(data)}

@router.post("/api/uploads/{upload_id}/complete")
async def finish_upload(upload_id: str, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        c.execute("BEGIN IMMEDIATE")
        u = own_upload(c, upload_id, user)
        if u["received"] != u["size"]:
            raise core.HTTPException(409, "Upload isn't finished yet")
        g, role = core.require_member(c, u["group_id"], user)
        if g["kind"] == "dm" and any(core.is_blocked_between(c, user["id"], peer_id)
                                      for peer_id in core.member_ids(c, u["group_id"]) if peer_id != user["id"]):
            raise core.HTTPException(403, "This direct conversation is unavailable")
        if not core.can_post(g, role, user):
            raise core.HTTPException(403, "You can't share files in this group")
        temp_path = core.TMP_DIR / upload_id
        if not temp_path.is_file() or temp_path.stat().st_size != int(u["size"]):
            raise core.HTTPException(409, "The uploaded file is incomplete or its size does not match")
        mime = core.mimetypes.guess_type(u["name"])[0] or "application/octet-stream"
        c.execute("INSERT INTO files VALUES (?,?,?,?,?,?,?)",
                  (upload_id, u["group_id"], user["id"], u["name"], u["size"], mime, core.now()))
        core.os.replace(temp_path, core.FILES_DIR / upload_id)
        c.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
        message = core.store_message(c, u["group_id"], user["id"], "", upload_id)
        ids = core.member_ids(c, u["group_id"])
    await core.hub.send_to_users(ids, {"type": "message", "message": message})
    return message

@router.delete("/api/uploads/{upload_id}")
def cancel_upload(upload_id: str, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        own_upload(c, upload_id, user)
        c.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))
    (core.TMP_DIR / upload_id).unlink(missing_ok=True)
    return {"ok": True}

def cleanup_expired_messages() -> None:
    """Permanently remove expired disappearing messages and orphaned attachment blobs."""
    timestamp = core.now()
    with core.db() as c:
        expired_files = [r["file_id"] for r in c.execute(
            "SELECT DISTINCT file_id FROM messages WHERE expires_at IS NOT NULL AND expires_at <= ? AND file_id IS NOT NULL",
            (timestamp,)).fetchall()]
        c.execute("DELETE FROM messages WHERE expires_at IS NOT NULL AND expires_at <= ?", (timestamp,))
        for file_id in expired_files:
            still_used = c.execute("SELECT 1 FROM messages WHERE file_id=? LIMIT 1", (file_id,)).fetchone()
            if not still_used:
                c.execute("DELETE FROM files WHERE id=?", (file_id,))
                (core.FILES_DIR / file_id).unlink(missing_ok=True)

def cleanup_stale_uploads() -> None:
    cutoff = core.now() - core.UPLOAD_STALE_SECONDS
    with core.db() as c:
        stale = [r["id"] for r in c.execute("SELECT id FROM uploads WHERE created_at < ?", (cutoff,)).fetchall()]
        for upload_id in stale:
            (core.TMP_DIR / upload_id).unlink(missing_ok=True)
        c.execute("DELETE FROM uploads WHERE created_at < ?", (cutoff,))
        active_uploads = {r["id"] for r in c.execute("SELECT id FROM uploads").fetchall()}
        known_files = {r["id"] for r in c.execute("SELECT id FROM files").fetchall()}

    # Also remove old orphan blobs left behind by interrupted operations or
    # cascaded account removal. Never remove a file still represented in DB.
    for directory, known_names in ((core.TMP_DIR, active_uploads), (core.FILES_DIR, known_files)):
        for path in directory.iterdir():
            try:
                if path.is_file() and path.name not in known_names and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                continue

@router.get("/api/messages/{message_id}/download")
def download_message(message_id: int, user: dict = core.Depends(core.current_user)):
    cleanup_expired_messages()
    with core.db() as c:
        selected, group, _role = core._message_for_member(c, message_id, user)
        rows = c.execute(core.MESSAGE_SQL + "WHERE m.group_id=? ORDER BY m.id", (group["id"],)).fetchall()
        indexes = {r["id"]: i for i, r in enumerate(rows)}
        index = indexes.get(message_id)
        if index is None:
            raise core.HTTPException(404, "Message not found")
        selected_row = rows[index]
        image_row = bool(selected_row["file_id"] and selected_row["file_mime"] in core.INLINE_IMAGE_TYPES)
        grouped = [selected_row] if image_row else []
        if image_row:
            left = index
            right = index
            while left > 0:
                prev, cur = rows[left - 1], rows[left]
                if prev["user_id"] != selected_row["user_id"] or not prev["file_id"] or prev["file_mime"] not in core.INLINE_IMAGE_TYPES or cur["created_at"] - prev["created_at"] > 120:
                    break
                left -= 1
            while right + 1 < len(rows):
                cur, nxt = rows[right], rows[right + 1]
                if nxt["user_id"] != selected_row["user_id"] or not nxt["file_id"] or nxt["file_mime"] not in core.INLINE_IMAGE_TYPES or nxt["created_at"] - cur["created_at"] > 120:
                    break
                right += 1
            grouped = rows[left:right + 1]
        if len(grouped) > 1:
            archive_path = core.TMP_DIR / f"{core.uuid.uuid4().hex}.zip"
            try:
                with core.zipfile.ZipFile(archive_path, "w", compression=core.zipfile.ZIP_DEFLATED) as archive:
                    used_names = set()
                    for item in grouped:
                        path = core.FILES_DIR / item["file_id"]
                        if not path.is_file():
                            continue
                        name = item["file_name"] or f"image-{item['id']}"
                        candidate = name
                        suffix = 2
                        while candidate.casefold() in used_names:
                            stem, ext = core.os.path.splitext(name)
                            candidate = f"{stem} ({suffix}){ext}"
                            suffix += 1
                        used_names.add(candidate.casefold())
                        archive.write(path, arcname=candidate)
            except Exception:
                archive_path.unlink(missing_ok=True)
                raise
            return core.FileResponse(archive_path, filename=f"xaciona-images-{message_id}.zip",
                                media_type="application/zip",
                                background=core.BackgroundTask(lambda: archive_path.unlink(missing_ok=True)))
        if not selected["file_id"]:
            raise core.HTTPException(404, "This message has no downloadable attachment")
        file_row = c.execute("SELECT * FROM files WHERE id=?", (selected["file_id"],)).fetchone()
        if not file_row:
            raise core.HTTPException(404, "File not found")
        if group["kind"] == "dm" and any(core.is_blocked_between(c, user["id"], peer_id)
                                          for peer_id in core.member_ids(c, group["id"]) if peer_id != user["id"]):
            raise core.HTTPException(404, "File not found")
    path = core.FILES_DIR / file_row["id"]
    if not path.is_file():
        raise core.HTTPException(404, "File is missing on the server")
    return core.FileResponse(path, filename=file_row["name"], media_type="application/octet-stream")

@router.get("/api/files/{file_id}")
def download(file_id: str, inline: int = 0, user: dict = core.Depends(core.current_user)):
    with core.db() as c:
        f = c.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        if not f:
            raise core.HTTPException(404, "File not found")
        group, _role = core.require_member(c, f["group_id"], user)
        expired = c.execute("SELECT 1 FROM messages WHERE file_id=? AND expires_at IS NOT NULL AND expires_at<=? LIMIT 1",
                            (file_id, core.now())).fetchone()
        if expired:
            raise core.HTTPException(404, "File not found")
        if group["kind"] == "dm" and any(core.is_blocked_between(c, user["id"], peer_id)
                                          for peer_id in core.member_ids(c, f["group_id"]) if peer_id != user["id"]):
            raise core.HTTPException(404, "File not found")
    path = core.FILES_DIR / f["id"]
    if not path.exists():
        raise core.HTTPException(404, "File is missing on the server")
    show_inline = bool(inline) and f["mime"] in core.INLINE_IMAGE_TYPES
    return core.FileResponse(
        path, filename=f["name"], media_type=f["mime"] if show_inline else "application/octet-stream",
        content_disposition_type="inline" if show_inline else "attachment",
        headers={"Content-Security-Policy": "sandbox", "Cache-Control": "private, max-age=3600"})
