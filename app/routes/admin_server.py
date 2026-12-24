from __future__ import annotations

from fastapi import APIRouter
from .. import main as core

router = APIRouter()

class ServerSettingsIn(core.BaseModel):
    max_storage_gb: int = core.Field(
        ge=core.SERVER_STORAGE_MIN_GB,
        le=core.SERVER_STORAGE_MAX_GB,
        description="Whole-number XACIONA file-storage quota in GB (1 to 1,048,576).",
    )

@router.get("/api/admin/server/dashboard")
def admin_server_dashboard(admin: dict = core.Depends(core.admin_user)):
    with core.db() as c:
        storage = core._storage_snapshot(c)
        limit_gb = storage["limit_bytes"] // 1024**3
        users = core._admin_user_overview(c)
    return {
        "storage": storage,
        "max_storage_gb": int(limit_gb),
        "min_storage_gb": core.SERVER_STORAGE_MIN_GB,
        "max_allowed_storage_gb": core.SERVER_STORAGE_MAX_GB,
        "storage_step_gb": core.SERVER_STORAGE_STEP_GB,
        "reserve_gb": core.SERVER_STORAGE_RESERVE_GB,
        "monitor": core._server_monitor_snapshot(),
        "users": users,
    }

@router.get("/api/admin/server/metrics")
def admin_server_metrics(admin: dict = core.Depends(core.admin_user)):
    with core.db() as c:
        storage = core._storage_snapshot(c)
    return {"storage": storage, "monitor": core._server_monitor_snapshot()}

@router.get("/api/admin/server/security")
def admin_server_security(response: core.Response, admin: dict = core.Depends(core.admin_user)):
    """Read-only, global-admin-only view of persistent rate-limit activity."""
    summary = core.rate_limit_dashboard_summary()
    response.headers["Cache-Control"] = "no-store"
    return summary

@router.patch("/api/admin/server/settings")
def update_server_settings(body: ServerSettingsIn, request: core.Request, admin: dict = core.Depends(core.admin_user)):
    core._require_step_up(request, admin, "admin.server.settings.update")
    with core.db() as c:
        if core.get_database_backend().name == "postgresql":
            c.execute("SELECT xaciona.pg7_set_storage_limit_gb(?,?,?)",
                      (str(body.max_storage_gb), core.now(), int(admin["id"])))
        else:
            c.execute(
                "INSERT INTO server_settings (key,value,updated_at,updated_by_user_id) VALUES ('storage_limit_gb',?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at,"
                "updated_by_user_id=excluded.updated_by_user_id",
                (str(body.max_storage_gb), core.now(), admin["id"]),
            )
        storage = core._storage_snapshot(c)
        core._audit_security_event(c, request, event_type="admin_server_settings_updated", result="success",
                              actor_user_id=int(admin["id"]), action_scope="admin.server.settings.update",
                              metadata={"max_storage_gb": body.max_storage_gb})
    return {"ok": True, "max_storage_gb": body.max_storage_gb, "storage": storage}
