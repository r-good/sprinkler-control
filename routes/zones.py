"""
Zone routes: /api/zones/*, /api/health, /api/status
"""
from datetime import datetime, timezone

from flask import Blueprint, current_app, request

from models import RunLog, Zone
from routes._helpers import (
    err, ok, handle_zone_manager_error,
    serialize_run, serialize_zone,
)

zones_bp = Blueprint("zones", __name__)


def _zm():
    return current_app.config["ZONE_MANAGER"]


def _session():
    return current_app.config["SESSION"]


# ---------------------------------------------------------------------------
# Liveness / system
# ---------------------------------------------------------------------------

@zones_bp.get("/api/health")
def health():
    return ok("ok")


@zones_bp.get("/api/status")
def status():
    sess       = _session()
    zm         = _zm()
    scheduler  = current_app.config["SCHEDULER"]
    start_time = current_app.config["START_TIME"]

    zone_count = sess.query(Zone).count()
    active     = zm.get_active_zone()
    uptime_s   = int(
        (datetime.now(timezone.utc) - start_time).total_seconds()
    )

    return ok({
        "active_zone":       active,
        "scheduler_running": scheduler.running if scheduler else False,
        "zone_count":        zone_count,
        "uptime_s":          uptime_s,
    })


# ---------------------------------------------------------------------------
# Zone listing and detail
# ---------------------------------------------------------------------------

@zones_bp.get("/api/zones")
def list_zones():
    sess   = _session()
    active = _zm().get_active_zone()
    active_id = active["zone_id"] if active else None

    zones = sess.query(Zone).order_by(Zone.id).all()
    return ok([serialize_zone(z, is_active=(z.id == active_id)) for z in zones])


@zones_bp.get("/api/zones/active")
def active_zone():
    return ok(_zm().get_active_zone())


@zones_bp.get("/api/zones/<int:zone_id>")
def get_zone(zone_id):
    sess  = _session()
    zone  = sess.get(Zone, zone_id)
    if zone is None:
        return err("ZONE_NOT_FOUND", f"Zone {zone_id} not found.", 404)

    active    = _zm().get_active_zone()
    is_active = active is not None and active["zone_id"] == zone_id
    return ok(serialize_zone(zone, is_active=is_active))


@zones_bp.put("/api/zones/<int:zone_id>")
def update_zone(zone_id):
    sess = _session()
    zone = sess.get(Zone, zone_id)
    if zone is None:
        return err("ZONE_NOT_FOUND", f"Zone {zone_id} not found.", 404)

    body = request.get_json(silent=True) or {}

    # Silently ignore pin — it's read-only after creation
    if "name" in body:
        zone.name = str(body["name"])
    if "enabled" in body:
        zone.enabled = bool(body["enabled"])
    if "max_duration_s" in body:
        val = body["max_duration_s"]
        if not isinstance(val, int) or val <= 0:
            return err("INVALID_VALUE", "max_duration_s must be a positive integer.", 400)
        zone.max_duration_s = val

    sess.commit()
    sess.refresh(zone)

    active    = _zm().get_active_zone()
    is_active = active is not None and active["zone_id"] == zone_id
    return ok(serialize_zone(zone, is_active=is_active))


# ---------------------------------------------------------------------------
# Zone activation / deactivation
# ---------------------------------------------------------------------------

@zones_bp.post("/api/zones/<int:zone_id>/activate")
def activate_zone(zone_id):
    body = request.get_json(silent=True) or {}

    if "duration_s" not in body:
        return err("MISSING_FIELD", "duration_s is required.", 400)

    duration_s = body["duration_s"]
    if not isinstance(duration_s, int):
        return err("INVALID_VALUE", "duration_s must be an integer.", 400)

    try:
        _zm().activate(zone_id=zone_id, duration_s=duration_s, triggered_by="manual")
    except Exception as exc:
        resp = handle_zone_manager_error(exc)
        if resp:
            return resp
        raise

    return ok({"zone_id": zone_id, "duration_s": duration_s})


@zones_bp.post("/api/zones/<int:zone_id>/deactivate")
def deactivate_zone(zone_id):
    # If a program is running, cancel the whole chain.
    # Otherwise just stop the current manual zone activation.
    runner = current_app.config.get("PROGRAM_RUNNER")
    if runner and runner.get_active_program():
        runner.cancel()
    else:
        _zm().deactivate()
    return ok({"zone_id": zone_id})


# ---------------------------------------------------------------------------
# Run history scoped to a zone
# ---------------------------------------------------------------------------

@zones_bp.get("/api/zones/<int:zone_id>/runs")
def zone_runs(zone_id):
    sess = _session()
    zone = sess.get(Zone, zone_id)
    if zone is None:
        return err("ZONE_NOT_FOUND", f"Zone {zone_id} not found.", 404)

    try:
        limit  = max(1, int(request.args.get("limit",  20)))
        offset = max(0, int(request.args.get("offset",  0)))
    except (TypeError, ValueError):
        return err("INVALID_VALUE", "limit and offset must be integers.", 400)

    query = (
        sess.query(RunLog)
        .filter(RunLog.zone_id == zone_id)
        .order_by(RunLog.id.desc())
    )
    total = query.count()
    runs  = query.offset(offset).limit(limit).all()

    return ok({
        "runs":   [serialize_run(r) for r in runs],
        "total":  total,
        "limit":  limit,
        "offset": offset,
    })
