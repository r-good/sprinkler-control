"""
Shared helpers for route handlers.
Import from here — don't copy envelope logic into each route file.
"""
from datetime import datetime, timezone

from flask import jsonify


# ---------------------------------------------------------------------------
# Response envelope
# ---------------------------------------------------------------------------

def ok(data, status: int = 200):
    """Success response: {"data": ..., "error": null}"""
    return jsonify({"data": data, "error": None}), status


def err(code: str, message: str, status: int):
    """Error response: {"data": null, "error": {"code": ..., "message": ...}}"""
    return jsonify({"data": None, "error": {"code": code, "message": message}}), status


# ---------------------------------------------------------------------------
# Serializers
# ---------------------------------------------------------------------------

def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.isoformat() + "Z"


def serialize_zone(zone, *, is_active: bool = False) -> dict:
    return {
        "id":             zone.id,
        "name":           zone.name,
        "pin":            zone.pin,
        "enabled":        zone.enabled,
        "max_duration_s": zone.max_duration_s,
        "is_active":      is_active,
        "created_at":     _iso(zone.created_at),
    }


def serialize_schedule(schedule, *, next_run_at=None) -> dict:
    return {
        "id":          schedule.id,
        "zone_id":     schedule.zone_id,
        "name":        schedule.name,
        "cron_expr":   schedule.cron_expr,
        "duration_s":  schedule.duration_s,
        "enabled":     schedule.enabled,
        "next_run_at": _iso(next_run_at),
        "created_at":  _iso(schedule.created_at),
        "updated_at":  _iso(schedule.updated_at),
    }


def serialize_run(run) -> dict:
    return {
        "id":                run.id,
        "zone_id":           run.zone_id,
        "schedule_id":       run.schedule_id,
        "triggered_by":      run.triggered_by,
        "started_at":        _iso(run.started_at),
        "ended_at":          _iso(run.ended_at),
        "actual_duration_s": run.actual_duration_s,
        "status":            run.status,
    }


# ---------------------------------------------------------------------------
# Exception → HTTP error mapping
# ---------------------------------------------------------------------------

def handle_zone_manager_error(exc) -> tuple:
    """
    Map ZoneManager exceptions to (error_response, http_status) tuples.
    Returns None if the exception is not a recognized ZoneManager error.
    """
    from zone_manager import (
        ZoneNotFoundError, ZoneDisabledError, ZoneBusyError, DurationError
    )
    mapping = {
        ZoneNotFoundError: 404,
        ZoneDisabledError: 409,
        ZoneBusyError:     409,
        DurationError:     400,
    }
    for exc_type, status in mapping.items():
        if isinstance(exc, exc_type):
            return err(exc.code, exc.message, status)
    return None


def handle_scheduler_error(exc) -> tuple:
    """Map Scheduler exceptions to HTTP error responses."""
    from scheduler import InvalidCronError, ScheduleNotFoundError
    mapping = {
        InvalidCronError:      400,
        ScheduleNotFoundError: 404,
    }
    for exc_type, status in mapping.items():
        if isinstance(exc, exc_type):
            return err(exc.code, exc.message, status)
    return None
