from __future__ import annotations

from . import main as core

try:
    import psutil
except ImportError:
    psutil = None

_monitor_lock = core.threading.Lock()

_net_previous = None

_gpu_cache = {"at": 0.0, "value": {"available": False, "name": None,
                                      "utilization_percent": None,
                                      "memory_used_bytes": None,
                                      "memory_total_bytes": None}}

def _storage_limit_bytes(c) -> int:
    row = c.execute("SELECT value FROM server_settings WHERE key='storage_limit_gb'").fetchone()
    try:
        gb = int(row["value"]) if row else core.SERVER_STORAGE_MIN_GB
    except (TypeError, ValueError):
        gb = core.SERVER_STORAGE_MIN_GB
    gb = min(core.SERVER_STORAGE_MAX_GB, max(core.SERVER_STORAGE_MIN_GB, gb))
    return gb * 1024**3

def _storage_snapshot(c) -> dict:
    file_row = c.execute("SELECT COALESCE(SUM(size),0) AS bytes, COUNT(*) AS count FROM files").fetchone()
    upload_row = c.execute(
        "SELECT COALESCE(SUM(size),0) AS reserved, COALESCE(SUM(CASE WHEN size > received THEN size - received ELSE 0 END),0) AS remaining, "
        "COUNT(*) AS count FROM uploads"
    ).fetchone()
    file_bytes = int(file_row["bytes"] or 0)
    pending_bytes = int(upload_row["reserved"] or 0)
    used = file_bytes + pending_bytes
    quota = _storage_limit_bytes(c)
    hard_limit = quota + core.SERVER_STORAGE_RESERVE_BYTES
    reserve_used = min(core.SERVER_STORAGE_RESERVE_BYTES, max(0, used - quota))
    physical = core.shutil.disk_usage(core.DATA_DIR)
    return {
        "file_bytes": file_bytes,
        "file_count": int(file_row["count"] or 0),
        "pending_upload_bytes": pending_bytes,
        "pending_upload_remaining_bytes": int(upload_row["remaining"] or 0),
        "pending_upload_count": int(upload_row["count"] or 0),
        "used_bytes": used,
        "limit_bytes": quota,
        "reserve_bytes": core.SERVER_STORAGE_RESERVE_BYTES,
        "hard_limit_bytes": hard_limit,
        "free_to_limit_bytes": max(0, quota - used),
        "reserve_used_bytes": reserve_used,
        "reserve_remaining_bytes": max(0, core.SERVER_STORAGE_RESERVE_BYTES - reserve_used),
        "warning_active": used > quota,
        "over_limit": used > hard_limit,
        "physical_total_bytes": physical.total,
        "physical_used_bytes": physical.used,
        "physical_free_bytes": physical.free,
    }

def _gpu_snapshot() -> dict:
    global _gpu_cache
    now_mono = core.time.monotonic()
    with _monitor_lock:
        if now_mono - _gpu_cache["at"] < 8:
            return dict(_gpu_cache["value"])
        value = {"available": False, "name": None, "utilization_percent": None,
                 "memory_used_bytes": None, "memory_total_bytes": None}
        try:
            flags = getattr(core.subprocess, "CREATE_NO_WINDOW", 0)
            result = core.subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=1.5, check=True,
                creationflags=flags,
            )
            line = next((x.strip() for x in result.stdout.splitlines() if x.strip()), "")
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 4:
                value = {
                    "available": True,
                    "name": parts[0],
                    "utilization_percent": max(0.0, min(100.0, float(parts[1]))),
                    "memory_used_bytes": int(float(parts[2]) * 1024**2),
                    "memory_total_bytes": int(float(parts[3]) * 1024**2),
                }
        except (OSError, core.subprocess.SubprocessError, ValueError, StopIteration):
            pass
        _gpu_cache = {"at": now_mono, "value": value}
        return dict(value)

def _server_monitor_snapshot() -> dict:
    global _net_previous
    timestamp = core.time.time()
    if psutil is None:
        return {"available": False, "captured_at": int(timestamp), "error": "Install psutil to enable system monitoring."}
    cpu = psutil.cpu_percent(interval=None)
    vm = psutil.virtual_memory()
    try:
        swap = psutil.swap_memory()
    except (OSError, NotImplementedError):
        swap = None
    except RuntimeError as exc:
        # Windows PDH can be unavailable even when other psutil metrics work.
        if "Pdh" not in str(exc) or "counter" not in str(exc).lower():
            raise
        swap = None
    process = psutil.Process(core.os.getpid())
    process_memory = process.memory_info().rss
    process_cpu = process.cpu_percent(interval=None)
    net = psutil.net_io_counters()
    monotonic_now = core.time.monotonic()
    with _monitor_lock:
        previous = _net_previous
        _net_previous = (monotonic_now, net.bytes_sent, net.bytes_recv)
    tx_rate = rx_rate = 0.0
    if previous:
        elapsed = max(0.001, monotonic_now - previous[0])
        tx_rate = max(0.0, (net.bytes_sent - previous[1]) / elapsed)
        rx_rate = max(0.0, (net.bytes_recv - previous[2]) / elapsed)
    return {
        "available": True,
        "captured_at": int(timestamp),
        "cpu_percent": round(float(cpu), 1),
        "process_cpu_percent": round(float(process_cpu), 1),
        "ram_total_bytes": int(vm.total),
        "ram_used_bytes": int(vm.used),
        "ram_available_bytes": int(vm.available),
        "ram_percent": round(float(vm.percent), 1),
        "swap_available": swap is not None,
        "swap_total_bytes": int(swap.total) if swap is not None else None,
        "swap_used_bytes": int(swap.used) if swap is not None else None,
        "swap_percent": round(float(swap.percent), 1) if swap is not None else None,
        "process_memory_bytes": int(process_memory),
        "network_rx_bytes_per_sec": round(rx_rate, 1),
        "network_tx_bytes_per_sec": round(tx_rate, 1),
        "network_rx_total_bytes": int(net.bytes_recv),
        "network_tx_total_bytes": int(net.bytes_sent),
        "gpu": _gpu_snapshot(),
    }

def _admin_user_overview(c) -> list[dict]:
    rows = c.execute(
        "SELECT u.id,u.username,u.display_name,u.is_admin,u.is_active,u.created_at, "
        "COALESCE(f.file_count,0) AS file_count,COALESCE(f.file_bytes,0) AS file_bytes, "
        "COALESCE(m.message_count,0) AS message_count "
        "FROM users u "
        "LEFT JOIN (SELECT uploader_id,COUNT(*) AS file_count,SUM(size) AS file_bytes "
        "FROM files GROUP BY uploader_id) f ON f.uploader_id=u.id "
        "LEFT JOIN (SELECT user_id,COUNT(*) AS message_count FROM messages GROUP BY user_id) m ON m.user_id=u.id "
        "ORDER BY u.username COLLATE NOCASE"
    ).fetchall()
    online_ids = set(core.hub.online_ids())
    result = []
    for user_row in rows:
        uid = user_row["id"]
        memberships = c.execute(
            "SELECT DISTINCT g.id,g.name,g.kind,peer.username AS peer_username "
            "FROM members m JOIN groups g ON g.id=m.group_id "
            "LEFT JOIN members pm ON pm.group_id=g.id AND pm.user_id<>m.user_id AND g.kind='dm' "
            "LEFT JOIN users peer ON peer.id=pm.user_id "
            "WHERE m.user_id=? ORDER BY g.name COLLATE NOCASE", (uid,)
        ).fetchall()
        group_names = []
        for membership in memberships:
            if membership["kind"] == "dm":
                label = f"DM: @{membership['peer_username']}" if membership["peer_username"] else "Direct message"
            else:
                label = membership["name"]
            group_names.append(label)
        result.append({
            "id": uid,
            "username": user_row["username"],
            "display_name": user_row["display_name"],
            "is_admin": bool(user_row["is_admin"]),
            "is_active": bool(user_row["is_active"]),
            "created_at": int(user_row["created_at"] or 0),
            "files_uploaded": int(user_row["file_count"] or 0),
            "file_bytes": int(user_row["file_bytes"] or 0),
            "messages_authored": int(user_row["message_count"] or 0),
            "groups": group_names,
            "activity": "online" if uid in online_ids and user_row["is_active"] else "offline",
        })
    return result
