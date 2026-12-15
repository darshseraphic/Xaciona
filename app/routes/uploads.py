from __future__ import annotations

from fastapi import APIRouter
from .. import main as core
from ..file_policy import clean_upload_filename, evaluate_upload_policy

router = APIRouter()

def clean_filename(name: str) -> str:
    return clean_upload_filename(name)

class UploadIn(core.BaseModel):
    group_id: int
    name: str = core.Field(min_length=1, max_length=500)
    size: int = core.Field(ge=0)
    approval_request_id: str | None = core.Field(default=None, max_length=64)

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
    safe_name = clean_filename(body.name)
    file_policy = evaluate_upload_policy(safe_name)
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

        approval_row = None
        if file_policy["requires_approval"]:
            if not body.approval_request_id:
                raise core.HTTPException(
                    428,
                    "This file type requires administrator approval before its contents can be uploaded",
                    headers={"X-Xaciona-File-Approval": "required"},
                )
            approval_row = c.execute(
                "SELECT * FROM file_upload_approval_requests WHERE id=? AND user_id=?",
                (body.approval_request_id, user["id"]),
            ).fetchone()
            if (
                not approval_row
                or approval_row["status"] != "approved"
                or int(approval_row["group_id"]) != int(body.group_id)
                or str(approval_row["name"]) != safe_name
                or int(approval_row["size"]) != int(body.size)
                or int(approval_row["upload_expires_at"] or 0) <= core.now()
            ):
                raise core.HTTPException(403, "A valid, unused administrator approval matching this file is required")
        elif body.approval_request_id:
            raise core.HTTPException(422, "An approval request is only valid for a restricted file type")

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
        pending = c.execute("SELECT COALESCE(SUM(CASE WHEN size > received THEN size - received ELSE 0 END),0) FROM uploads").fetchone()[0] or 0
        free = core.shutil.disk_usage(core.DATA_DIR).free
        if body.size > max(0, free - int(pending) - core.MIN_FREE_DISK_BYTES):
            raise core.HTTPException(507, "The host disk does not have enough free space for this upload")

        uid = core.uuid.uuid4().hex
        if approval_row is not None:
            consumed = c.execute(
                "UPDATE file_upload_approval_requests SET status='consumed',consumed_at=?,upload_id=? "
                "WHERE id=? AND user_id=? AND status='approved' AND consumed_at IS NULL AND upload_expires_at>?",
                (core.now(), uid, body.approval_request_id, user["id"], core.now()),
            )
            if consumed.rowcount != 1:
                raise core.HTTPException(409, "This file approval has already been used or expired")
            core._audit_security_event(
                c, request, event_type="file_upload_started_with_approval", result="success",
                actor_user_id=int(user["id"]), action_scope="file.upload.approval.consume",
                metadata={"request_id": body.approval_request_id, "group_id": body.group_id,
                          "filename": safe_name, "extension": str(file_policy["extension"]), "size": body.size},
                severity="informational",
            )
        (core.TMP_DIR / uid).touch(exist_ok=False)
        c.execute("INSERT INTO uploads VALUES (?,?,?,?,?,0,?)",
                  (uid, user["id"], body.group_id, safe_name, body.size, core.now()))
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
        media_row = bool(selected_row["file_id"] and (
            selected_row["file_mime"] in core.INLINE_IMAGE_TYPES
            or str(selected_row["file_mime"] or "").startswith("video/")
        ))
        grouped = [selected_row] if media_row else []
        if media_row:
            left = index
            right = index
            while left > 0:
                prev, cur = rows[left - 1], rows[left]
                prev_is_media = prev["file_mime"] in core.INLINE_IMAGE_TYPES or str(prev["file_mime"] or "").startswith("video/")
                if prev["user_id"] != selected_row["user_id"] or not prev["file_id"] or not prev_is_media or cur["created_at"] - prev["created_at"] > 120:
                    break
                left -= 1
            while right + 1 < len(rows):
                cur, nxt = rows[right], rows[right + 1]
                next_is_media = nxt["file_mime"] in core.INLINE_IMAGE_TYPES or str(nxt["file_mime"] or "").startswith("video/")
                if nxt["user_id"] != selected_row["user_id"] or not nxt["file_id"] or not next_is_media or nxt["created_at"] - cur["created_at"] > 120:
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
            return core.FileResponse(archive_path, filename=f"xaciona-media-{message_id}.zip",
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

@router.get("/api/media")
def media_library(kind: str = "media", limit: int = 200, before_id: int | None = None,
                  user: dict = core.Depends(core.current_user)):
    """List attachments or links from conversations the signed-in user can access."""
    if kind not in {"media", "docs", "links"}:
        raise core.HTTPException(422, "Media category must be media, docs or links")
    core._request_budget_or_429("media_library_read_user", str(user["id"]), 60, 60)
    limit = max(1, min(int(limit), 200))
    timestamp = core.now()
    hidden_clause = (
        "AND NOT EXISTS (SELECT 1 FROM message_user_hidden mud "
        "WHERE mud.message_id=m.id AND mud.user_id=?) "
    )

    with core.db() as c:
        if kind in {"media", "docs"}:
            media_clause = (
                "(lower(f.mime) LIKE 'image/%' OR lower(f.mime) LIKE 'video/%')"
                if kind == "media" else
                "(lower(f.mime) NOT LIKE 'image/%' AND lower(f.mime) NOT LIKE 'video/%')"
            )
            scan_limit = min(800, limit * 4)
            cursor = max(1, int(before_id)) if before_id is not None else 2**62
            rows = c.execute(
                "SELECT m.id AS message_id,m.group_id,m.user_id,m.created_at, "
                "u.username,u.display_name,g.name AS group_name,g.kind AS group_kind, "
                "f.id AS file_id,f.name AS file_name,f.size AS file_size,f.mime AS file_mime "
                "FROM messages m JOIN files f ON f.id=m.file_id "
                "JOIN groups g ON g.id=m.group_id "
                "JOIN members me ON me.group_id=m.group_id AND me.user_id=? "
                "LEFT JOIN conversation_user_state cus ON cus.group_id=m.group_id AND cus.user_id=me.user_id "
                "JOIN users u ON u.id=m.user_id "
                "WHERE COALESCE(cus.hidden_at,0)=0 AND m.message_deleted_at IS NULL AND m.moderation_label IS NULL "
                "AND (m.expires_at IS NULL OR m.expires_at>?) " + hidden_clause +
                "AND " + media_clause + " AND m.id<? " +
                "ORDER BY m.id DESC LIMIT ?",
                (user["id"], timestamp, user["id"], cursor, scan_limit),
            ).fetchall()
            visible = []
            last_scanned_id = None
            has_more = len(rows) == scan_limit
            peer_cache: dict[int, int | None] = {}
            blocked_cache: dict[int, bool] = {}
            for index, row in enumerate(rows):
                last_scanned_id = int(row["message_id"])
                gid = int(row["group_id"])
                if row["group_kind"] == "dm":
                    if gid not in peer_cache:
                        peer = c.execute(
                            "SELECT user_id FROM members WHERE group_id=? AND user_id<>? LIMIT 1",
                            (gid, user["id"]),
                        ).fetchone()
                        peer_cache[gid] = int(peer["user_id"]) if peer else None
                    if gid not in blocked_cache:
                        peer_id = peer_cache[gid]
                        blocked_cache[gid] = bool(peer_id and core.is_blocked_between(c, user["id"], peer_id))
                    if blocked_cache[gid]:
                        continue
                file_path = core.FILES_DIR / row["file_id"]
                if not file_path.is_file():
                    continue
                group_title = row["group_name"]
                if row["group_kind"] == "dm":
                    peer_id = peer_cache.get(gid)
                    if peer_id:
                        peer = c.execute("SELECT display_name FROM users WHERE id=?", (peer_id,)).fetchone()
                        group_title = peer["display_name"] if peer else "Direct message"
                    else:
                        group_title = "Direct message"
                visible.append({
                    "id": int(row["message_id"]),
                    "group_id": gid,
                    "user_id": int(row["user_id"]),
                    "username": row["username"],
                    "display_name": row["display_name"],
                    "created_at": int(row["created_at"]),
                    "group_title": group_title,
                    "file": {
                        "id": row["file_id"],
                        "name": row["file_name"],
                        "size": int(row["file_size"]),
                        "mime": row["file_mime"],
                        "image": str(row["file_mime"] or "").lower().startswith("image/"),
                    },
                })
                if len(visible) >= limit:
                    has_more = has_more or index < len(rows) - 1
                    break
            return {"kind": kind, "items": visible,
                    "has_more": bool(has_more),
                    "next_before": last_scanned_id if has_more else None}

        scan_limit = min(4000, limit * 10)
        cursor = max(1, int(before_id)) if before_id is not None else 2**62
        messages = c.execute(
            "SELECT m.id AS message_id,m.group_id,m.user_id,m.body,m.created_at, "
            "u.username,u.display_name,g.name AS group_name,g.kind AS group_kind "
            "FROM messages m JOIN groups g ON g.id=m.group_id "
            "JOIN members me ON me.group_id=m.group_id AND me.user_id=? "
            "LEFT JOIN conversation_user_state cus ON cus.group_id=m.group_id AND cus.user_id=me.user_id "
            "JOIN users u ON u.id=m.user_id "
            "WHERE COALESCE(cus.hidden_at,0)=0 AND m.message_deleted_at IS NULL AND m.moderation_label IS NULL "
            "AND (m.expires_at IS NULL OR m.expires_at>?) " + hidden_clause +
            "AND m.body<>'' AND m.id<? ORDER BY m.id DESC LIMIT ?",
            (user["id"], timestamp, user["id"], cursor, scan_limit),
        ).fetchall()
        results = []
        seen: set[tuple[int, str]] = set()
        peer_cache: dict[int, int | None] = {}
        blocked_cache: dict[int, bool] = {}
        url_pattern = core.re.compile(r"https?://[^\s<>\"'`]+", core.re.IGNORECASE)
        last_scanned_id = None
        truncated = False
        for row in messages:
            last_scanned_id = int(row["message_id"])
            gid = int(row["group_id"])
            if row["group_kind"] == "dm":
                if gid not in peer_cache:
                    peer = c.execute(
                        "SELECT user_id FROM members WHERE group_id=? AND user_id<>? LIMIT 1",
                        (gid, user["id"]),
                    ).fetchone()
                    peer_cache[gid] = int(peer["user_id"]) if peer else None
                if gid not in blocked_cache:
                    peer_id = peer_cache[gid]
                    blocked_cache[gid] = bool(peer_id and core.is_blocked_between(c, user["id"], peer_id))
                if blocked_cache[gid]:
                    continue
                peer_id = peer_cache[gid]
                peer = c.execute("SELECT display_name FROM users WHERE id=?", (peer_id,)).fetchone() if peer_id else None
                group_title = peer["display_name"] if peer else "Direct message"
            else:
                group_title = row["group_name"]
            for match in url_pattern.findall(row["body"] or ""):
                url = match.rstrip(".,!?;:)]}\"")
                try:
                    parsed = core.urlparse(url)
                    hostname = parsed.hostname
                except ValueError:
                    continue
                if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or not hostname:
                    continue
                key = (int(row["message_id"]), url)
                if key in seen:
                    continue
                seen.add(key)
                results.append({
                    "id": int(row["message_id"]),
                    "message_id": int(row["message_id"]),
                    "group_id": gid,
                    "user_id": int(row["user_id"]),
                    "username": row["username"],
                    "display_name": row["display_name"],
                    "created_at": int(row["created_at"]),
                    "group_title": group_title,
                    "url": url,
                })
            if len(results) >= limit:
                truncated = True
                break
    has_more = truncated or len(messages) == scan_limit
    return {"kind": kind, "items": results,
            "has_more": bool(has_more),
            "next_before": last_scanned_id if has_more else None}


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
    inline_media_types = set(core.INLINE_IMAGE_TYPES) | {"video/mp4", "video/webm", "video/ogg"}
    show_inline = bool(inline) and f["mime"] in inline_media_types
    return core.FileResponse(
        path, filename=f["name"], media_type=f["mime"] if show_inline else "application/octet-stream",
        content_disposition_type="inline" if show_inline else "attachment",
        headers={"Content-Security-Policy": "sandbox", "Cache-Control": "private, max-age=3600"})
