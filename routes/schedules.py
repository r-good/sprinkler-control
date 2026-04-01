"""
Schedule routes: /api/schedules/*, /api/runs
"""
from datetime import datetime, timezone

from flask import Blueprint, current_app, request

from models import RunLog, Schedule, Zone
from routes._helpers import (
    err, ok, handle_scheduler_error,
    serialize_run, serialize_schedule,
)
from scheduler import validate_cron, InvalidCronError

schedules_bp = Blueprint("schedules", __name__)


def _session():
    return current_app.config["SESSION"]


def _scheduler():
    return current_app.config["SCHEDULER"]


def _next_run(schedule_id: int):
    """Return next_run_at for a schedule, or None if paused / not registered."""
    sched = _scheduler()
    if sched is None:
        return None
    return sched.get_next_run_at(schedule_id)


# ---------------------------------------------------------------------------
# List schedules
# ---------------------------------------------------------------------------

@schedules_bp.get("/api/schedules")
def list_schedules():
    sess    = _session()
    zone_id = request.args.get("zone_id", type=int)

    query = sess.query(Schedule).order_by(Schedule.id)
    if zone_id is not None:
        query = query.filter(Schedule.zone_id == zone_id)

    schedules = query.all()
    return ok([
        serialize_schedule(s, next_run_at=_next_run(s.id))
        for s in schedules
    ])


# ---------------------------------------------------------------------------
# Get single schedule
# ---------------------------------------------------------------------------

@schedules_bp.get("/api/schedules/<int:schedule_id>")
def get_schedule(schedule_id):
    sess = _session()
    s    = sess.get(Schedule, schedule_id)
    if s is None:
        return err("SCHEDULE_NOT_FOUND", f"Schedule {schedule_id} not found.", 404)

    return ok(serialize_schedule(s, next_run_at=_next_run(schedule_id)))


# ---------------------------------------------------------------------------
# Create schedule
# ---------------------------------------------------------------------------

@schedules_bp.post("/api/schedules")
def create_schedule():
    body = request.get_json(silent=True) or {}

    # Required field validation
    for field in ("zone_id", "cron_expr", "duration_s"):
        if field not in body:
            return err("MISSING_FIELD", f"{field} is required.", 400)

    zone_id    = body["zone_id"]
    cron_expr  = body.get("cron_expr", "")
    duration_s = body.get("duration_s")
    name       = body.get("name", "")

    if not isinstance(duration_s, int) or duration_s <= 0:
        return err("INVALID_VALUE", "duration_s must be a positive integer.", 400)

    # Validate cron BEFORE any DB write
    try:
        validate_cron(cron_expr)
    except InvalidCronError as exc:
        return err(exc.code, exc.message, 400)

    # Verify zone exists
    sess = _session()
    zone = sess.get(Zone, zone_id)
    if zone is None:
        return err("ZONE_NOT_FOUND", f"Zone {zone_id} not found.", 404)

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    s   = Schedule(
        zone_id=zone_id, name=name, cron_expr=cron_expr,
        duration_s=duration_s, enabled=body.get("enabled", True),
        created_at=now, updated_at=now,
    )
    sess.add(s)
    sess.commit()
    sess.refresh(s)

    # Register with APScheduler
    sched = _scheduler()
    if sched and s.enabled:
        try:
            sched.add_job(s.id)
        except Exception:
            pass   # Don't fail the request if APScheduler is unavailable

    return ok(serialize_schedule(s, next_run_at=_next_run(s.id)), 201)


# ---------------------------------------------------------------------------
# Update schedule
# ---------------------------------------------------------------------------

@schedules_bp.put("/api/schedules/<int:schedule_id>")
def update_schedule(schedule_id):
    sess = _session()
    s    = sess.get(Schedule, schedule_id)
    if s is None:
        return err("SCHEDULE_NOT_FOUND", f"Schedule {schedule_id} not found.", 404)

    body = request.get_json(silent=True) or {}

    # Validate cron BEFORE modifying anything
    if "cron_expr" in body:
        try:
            validate_cron(body["cron_expr"])
        except InvalidCronError as exc:
            return err(exc.code, exc.message, 400)

    if "duration_s" in body:
        val = body["duration_s"]
        if not isinstance(val, int) or val <= 0:
            return err("INVALID_VALUE", "duration_s must be a positive integer.", 400)

    # Apply updates
    if "name" in body:
        s.name = str(body["name"])
    if "cron_expr" in body:
        s.cron_expr = body["cron_expr"]
    if "duration_s" in body:
        s.duration_s = body["duration_s"]
    if "enabled" in body:
        s.enabled = bool(body["enabled"])

    s.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    sess.commit()
    sess.refresh(s)

    # Re-register job with updated cron
    sched = _scheduler()
    if sched:
        try:
            sched.add_job(schedule_id)   # replace_existing=True handles update
        except Exception:
            pass

    return ok(serialize_schedule(s, next_run_at=_next_run(schedule_id)))


# ---------------------------------------------------------------------------
# Toggle enabled/disabled
# ---------------------------------------------------------------------------

@schedules_bp.patch("/api/schedules/<int:schedule_id>/toggle")
def toggle_schedule(schedule_id):
    sess = _session()
    s    = sess.get(Schedule, schedule_id)
    if s is None:
        return err("SCHEDULE_NOT_FOUND", f"Schedule {schedule_id} not found.", 404)

    s.enabled    = not s.enabled
    s.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    sess.commit()
    sess.refresh(s)

    # Sync APScheduler state
    sched = _scheduler()
    if sched:
        try:
            if s.enabled:
                sched.resume_job(schedule_id)
            else:
                sched.pause_job(schedule_id)
        except Exception:
            pass

    return ok(serialize_schedule(s, next_run_at=_next_run(schedule_id)))


# ---------------------------------------------------------------------------
# Delete schedule
# ---------------------------------------------------------------------------

@schedules_bp.delete("/api/schedules/<int:schedule_id>")
def delete_schedule(schedule_id):
    sess = _session()
    s    = sess.get(Schedule, schedule_id)
    if s is None:
        return err("SCHEDULE_NOT_FOUND", f"Schedule {schedule_id} not found.", 404)

    # Remove APScheduler job first
    sched = _scheduler()
    if sched:
        sched.remove_job(schedule_id)

    sess.delete(s)
    sess.commit()

    return "", 204


# ---------------------------------------------------------------------------
# Global run history
# ---------------------------------------------------------------------------

@schedules_bp.get("/api/runs")
def run_history():
    sess    = _session()
    zone_id = request.args.get("zone_id", type=int)

    try:
        limit  = max(1, int(request.args.get("limit",  20)))
        offset = max(0, int(request.args.get("offset",  0)))
    except (TypeError, ValueError):
        return err("INVALID_VALUE", "limit and offset must be integers.", 400)

    query = sess.query(RunLog).order_by(RunLog.id.desc())
    if zone_id is not None:
        query = query.filter(RunLog.zone_id == zone_id)

    total = query.count()
    runs  = query.offset(offset).limit(limit).all()

    return ok({
        "runs":   [serialize_run(r) for r in runs],
        "total":  total,
        "limit":  limit,
        "offset": offset,
    })
