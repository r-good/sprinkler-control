"""
Program routes: /api/programs/*
"""

from datetime import datetime, timezone

from flask import Blueprint, current_app, request

from models import Program, ProgramZone, Zone
from routes._helpers import err, ok, serialize_run
from scheduler import validate_cron, InvalidCronError

programs_bp = Blueprint("programs", __name__)


def _session():
    return current_app.config["SESSION"]


def _scheduler():
    return current_app.config["SCHEDULER"]


def _runner():
    return current_app.config["PROGRAM_RUNNER"]


def _next_run(program_id):
    s = _scheduler()
    return s.get_next_run_at(program_id) if s else None


def _serialize_program(p, *, include_zones=False):
    d = {
        "id": p.id,
        "name": p.name,
        "cron_expr": p.cron_expr,
        "enabled": p.enabled,
        "total_duration_s": p.total_duration_s,
        "next_run_at": _iso(_next_run(p.id)),
        "created_at": _iso(p.created_at),
        "updated_at": _iso(p.updated_at),
    }
    if include_zones:
        d["zones"] = [_serialize_pz(pz) for pz in p.zones]
    else:
        d["zones"] = [_serialize_pz(pz) for pz in p.zones]
    return d


def _serialize_pz(pz):
    return {
        "id": pz.id,
        "zone_id": pz.zone_id,
        "zone_name": pz.zone.name if pz.zone else f"Zone {pz.zone_id}",
        "duration_s": pz.duration_s,
        "position": pz.position,
    }


def _iso(dt):
    if dt is None:
        return None
    return dt.isoformat() + "Z"


def _validate_zones(zone_specs, session):
    """Validate a zones array from request body. Returns error response or None."""
    if not zone_specs:
        return err("MISSING_FIELD", "zones must be a non-empty list.", 400)
    for spec in zone_specs:
        if "zone_id" not in spec or "duration_s" not in spec:
            return err("MISSING_FIELD", "Each zone needs zone_id and duration_s.", 400)
        if not isinstance(spec["duration_s"], int) or spec["duration_s"] <= 0:
            return err("INVALID_VALUE", "duration_s must be a positive integer.", 400)
        if session.get(Zone, spec["zone_id"]) is None:
            return err("ZONE_NOT_FOUND", f"Zone {spec['zone_id']} not found.", 404)
    return None


def _replace_zones(program, zone_specs, session):
    """Delete all existing ProgramZone rows and replace with zone_specs."""
    for pz in list(program.zones):
        session.delete(pz)
    session.flush()
    for i, spec in enumerate(zone_specs):
        session.add(
            ProgramZone(
                program_id=program.id,
                zone_id=spec["zone_id"],
                duration_s=spec["duration_s"],
                position=i,
            )
        )
    session.flush()
    session.refresh(program)


# ─── Routes ───────────────────────────────────────────────────────────────────


@programs_bp.get("/api/programs")
def list_programs():
    sess = _session()
    programs = sess.query(Program).order_by(Program.id).all()
    return ok([_serialize_program(p) for p in programs])


@programs_bp.get("/api/programs/active")
def active_program():
    runner = _runner()
    return ok(runner.get_active_program() if runner else None)


@programs_bp.get("/api/programs/<int:program_id>")
def get_program(program_id):
    p = _session().get(Program, program_id)
    if p is None:
        return err("PROGRAM_NOT_FOUND", f"Program {program_id} not found.", 404)
    return ok(_serialize_program(p))


@programs_bp.post("/api/programs")
def create_program():
    body = request.get_json(silent=True) or {}
    sess = _session()

    for field in ("name", "cron_expr", "zones"):
        if field not in body:
            return err("MISSING_FIELD", f"{field} is required.", 400)

    try:
        validate_cron(body["cron_expr"])
    except InvalidCronError as e:
        return err(e.code, e.message, 400)

    zone_err = _validate_zones(body["zones"], sess)
    if zone_err:
        return zone_err

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    p = Program(
        name=body["name"],
        cron_expr=body["cron_expr"],
        enabled=body.get("enabled", True),
        created_at=now,
        updated_at=now,
    )
    sess.add(p)
    sess.flush()
    _replace_zones(p, body["zones"], sess)
    sess.commit()
    sess.refresh(p)

    sched = _scheduler()
    if sched and p.enabled:
        try:
            sched.add_job(p.id)
        except Exception:
            pass

    return ok(_serialize_program(p), 201)


@programs_bp.put("/api/programs/<int:program_id>")
def update_program(program_id):
    sess = _session()
    p = sess.get(Program, program_id)
    if p is None:
        return err("PROGRAM_NOT_FOUND", f"Program {program_id} not found.", 404)

    body = request.get_json(silent=True) or {}

    if "cron_expr" in body:
        try:
            validate_cron(body["cron_expr"])
        except InvalidCronError as e:
            return err(e.code, e.message, 400)

    if "zones" in body:
        zone_err = _validate_zones(body["zones"], sess)
        if zone_err:
            return zone_err

    if "name" in body:
        p.name = str(body["name"])
    if "cron_expr" in body:
        p.cron_expr = body["cron_expr"]
    if "zones" in body:
        _replace_zones(p, body["zones"], sess)
    if "enabled" in body:
        p.enabled = bool(body["enabled"])

    p.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    sess.commit()
    sess.refresh(p)

    sched = _scheduler()
    if sched:
        try:
            sched.add_job(program_id)
        except Exception:
            pass

    return ok(_serialize_program(p))


@programs_bp.patch("/api/programs/<int:program_id>/toggle")
def toggle_program(program_id):
    sess = _session()
    p = sess.get(Program, program_id)
    if p is None:
        return err("PROGRAM_NOT_FOUND", f"Program {program_id} not found.", 404)

    p.enabled = not p.enabled
    p.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    sess.commit()
    sess.refresh(p)

    sched = _scheduler()
    if sched:
        try:
            if p.enabled:
                sched.resume_job(program_id)
            else:
                sched.pause_job(program_id)
        except Exception:
            pass

    return ok(_serialize_program(p))


@programs_bp.delete("/api/programs/<int:program_id>")
def delete_program(program_id):
    sess = _session()
    p = sess.get(Program, program_id)
    if p is None:
        return err("PROGRAM_NOT_FOUND", f"Program {program_id} not found.", 404)

    sched = _scheduler()
    if sched:
        sched.remove_job(program_id)

    sess.delete(p)
    sess.commit()
    return "", 204


# ─── Global run history ───────────────────────────────────────────────────────


@programs_bp.get("/api/runs")
def run_history():
    from models import RunLog
    from routes._helpers import serialize_run

    sess = _session()
    zone_id = request.args.get("zone_id", type=int)

    try:
        limit = max(1, int(request.args.get("limit", 20)))
        offset = max(0, int(request.args.get("offset", 0)))
    except (TypeError, ValueError):
        return err("INVALID_VALUE", "limit and offset must be integers.", 400)

    query = sess.query(RunLog).order_by(RunLog.id.desc())
    if zone_id is not None:
        query = query.filter(RunLog.zone_id == zone_id)

    total = query.count()
    runs = query.offset(offset).limit(limit).all()

    return ok(
        {
            "runs": [serialize_run(r) for r in runs],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
    )


@programs_bp.post("/api/programs/active/cancel")
def cancel_program():
    runner = _runner()
    if runner:
        runner.cancel()
    return ok(None)


@programs_bp.post("/api/programs/<int:program_id>/run")
def run_program(program_id):
    sess = _session()
    if sess.get(Program, program_id) is None:
        return err("PROGRAM_NOT_FOUND", f"Program {program_id} not found.", 404)

    runner = _runner()
    try:
        runner.start(program_id=program_id, force=True)
    except Exception as exc:
        from program_runner import ProgramBusyError, ProgramConfigError
        from zone_manager import ZoneBusyError, DurationError

        if isinstance(exc, ProgramBusyError):
            return err(exc.code, exc.message, 409)
        if isinstance(exc, ZoneBusyError):
            return err(exc.code, exc.message, 409)
        if isinstance(exc, ProgramConfigError):
            return err(exc.code, exc.message, 400)
        if isinstance(exc, DurationError):
            return err(exc.code, exc.message, 400)
        raise
    return ok(runner.get_active_program())
