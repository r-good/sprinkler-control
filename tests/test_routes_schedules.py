"""
Tests for routes/schedules.py and GET /api/runs

Written BEFORE implementation. These define the HTTP contract:

  GET    /api/schedules             list all (with optional ?zone_id= filter)
  GET    /api/schedules/:id         single schedule with next_run_at
  POST   /api/schedules             create — validates cron before DB write
  PUT    /api/schedules/:id         update fields — re-registers APScheduler job
  PATCH  /api/schedules/:id/toggle  flip enabled without deleting
  DELETE /api/schedules/:id         remove schedule and APScheduler job → 204
  GET    /api/runs                  paginated global run history

Key invariants:
  - POST/PUT with bad cron → 400 INVALID_CRON before any DB write
  - DELETE returns 204 (no body)
  - Toggle updates schedule.enabled in DB AND pauses/resumes APScheduler job
  - next_run_at is present on single-schedule GET; null when paused/disabled
  - All non-204 responses use the {"data": ..., "error": ...} envelope
"""
import pytest
import json


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def jget(client, url):
    return client.get(url, content_type="application/json")


def jpost(client, url, body=None):
    return client.post(url, json=body or {})


def jput(client, url, body=None):
    return client.put(url, json=body or {})


def jpatch(client, url, body=None):
    return client.patch(url, json=body or {})


def jdelete(client, url):
    return client.delete(url)


def assert_envelope(resp):
    data = resp.get_json()
    assert data is not None, "Response is not JSON"
    assert "data"  in data, f"Missing 'data': {data}"
    assert "error" in data, f"Missing 'error': {data}"
    return data


VALID_SCHEDULE = {
    "zone_id":    1,
    "name":       "Morning front lawn",
    "cron_expr":  "0 6 * * *",
    "duration_s": 600,
}


# ---------------------------------------------------------------------------
# GET /api/schedules
# ---------------------------------------------------------------------------

class TestListSchedules:

    def test_list_schedules_200(self, client_with_zone):
        r = jget(client_with_zone, "/api/schedules")
        assert r.status_code == 200

    def test_list_schedules_empty(self, client_with_zone):
        r = jget(client_with_zone, "/api/schedules")
        d = assert_envelope(r)
        assert d["data"] == []

    def test_list_schedules_returns_created(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jget(client_with_zone, "/api/schedules")
        d = assert_envelope(r)
        assert len(d["data"]) == 1

    def test_list_schedules_zone_id_filter(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/schedules",
              {**VALID_SCHEDULE, "zone_id": 1})
        jpost(client_with_two_zones, "/api/schedules",
              {**VALID_SCHEDULE, "zone_id": 2, "name": "Zone 2 schedule"})

        r = jget(client_with_two_zones, "/api/schedules?zone_id=1")
        d = assert_envelope(r)
        assert len(d["data"]) == 1
        assert d["data"][0]["zone_id"] == 1

    def test_list_schedules_unknown_zone_filter_returns_empty(self, client_with_zone):
        r = jget(client_with_zone, "/api/schedules?zone_id=999")
        d = assert_envelope(r)
        assert d["data"] == []


# ---------------------------------------------------------------------------
# GET /api/schedules/:id
# ---------------------------------------------------------------------------

class TestGetSchedule:

    def test_get_schedule_200(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jget(client_with_zone, "/api/schedules/1")
        assert r.status_code == 200

    def test_get_schedule_shape(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jget(client_with_zone, "/api/schedules/1")
        d = assert_envelope(r)
        s = d["data"]
        for field in ("id", "zone_id", "name", "cron_expr", "duration_s",
                      "enabled", "next_run_at", "created_at", "updated_at"):
            assert field in s, f"Missing field {field!r}"

    def test_get_schedule_next_run_at_is_in_future(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jget(client_with_zone, "/api/schedules/1")
        d = assert_envelope(r)
        assert d["data"]["next_run_at"] is not None

    def test_get_nonexistent_schedule_404(self, client_with_zone):
        r = jget(client_with_zone, "/api/schedules/999")
        assert r.status_code == 404
        d = assert_envelope(r)
        assert d["error"]["code"] == "SCHEDULE_NOT_FOUND"


# ---------------------------------------------------------------------------
# POST /api/schedules
# ---------------------------------------------------------------------------

class TestCreateSchedule:

    def test_create_schedule_201(self, client_with_zone):
        r = jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        assert r.status_code == 201

    def test_create_schedule_returns_created_object(self, client_with_zone):
        r = jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        d = assert_envelope(r)
        s = d["data"]
        assert s["zone_id"]    == VALID_SCHEDULE["zone_id"]
        assert s["cron_expr"]  == VALID_SCHEDULE["cron_expr"]
        assert s["duration_s"] == VALID_SCHEDULE["duration_s"]
        assert s["enabled"]    is True

    def test_create_registers_apscheduler_job(self, client_with_zone, app):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        sched = app.config["SCHEDULER"]
        assert sched.is_job_registered(schedule_id=1)

    def test_create_invalid_cron_400(self, client_with_zone):
        bad = {**VALID_SCHEDULE, "cron_expr": "not a cron"}
        r = jpost(client_with_zone, "/api/schedules", bad)
        assert r.status_code == 400
        d = assert_envelope(r)
        assert d["error"]["code"] == "INVALID_CRON"

    def test_create_invalid_cron_does_not_write_db(self, client_with_zone):
        """Bad cron must be rejected before any DB write."""
        bad = {**VALID_SCHEDULE, "cron_expr": "bad expr"}
        jpost(client_with_zone, "/api/schedules", bad)
        r = jget(client_with_zone, "/api/schedules")
        d = assert_envelope(r)
        assert d["data"] == []   # nothing persisted

    def test_create_missing_zone_id_400(self, client_with_zone):
        bad = {k: v for k, v in VALID_SCHEDULE.items() if k != "zone_id"}
        r = jpost(client_with_zone, "/api/schedules", bad)
        assert r.status_code == 400

    def test_create_missing_cron_expr_400(self, client_with_zone):
        bad = {k: v for k, v in VALID_SCHEDULE.items() if k != "cron_expr"}
        r = jpost(client_with_zone, "/api/schedules", bad)
        assert r.status_code == 400

    def test_create_missing_duration_400(self, client_with_zone):
        bad = {k: v for k, v in VALID_SCHEDULE.items() if k != "duration_s"}
        r = jpost(client_with_zone, "/api/schedules", bad)
        assert r.status_code == 400

    def test_create_nonexistent_zone_404(self, client_with_zone):
        bad = {**VALID_SCHEDULE, "zone_id": 999}
        r = jpost(client_with_zone, "/api/schedules", bad)
        assert r.status_code == 404
        d = assert_envelope(r)
        assert d["error"]["code"] == "ZONE_NOT_FOUND"

    def test_create_duration_zero_400(self, client_with_zone):
        bad = {**VALID_SCHEDULE, "duration_s": 0}
        r = jpost(client_with_zone, "/api/schedules", bad)
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# PUT /api/schedules/:id
# ---------------------------------------------------------------------------

class TestUpdateSchedule:

    def test_update_name_200(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jput(client_with_zone, "/api/schedules/1", {"name": "Evening run"})
        assert r.status_code == 200

    def test_update_name_persists(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jput(client_with_zone, "/api/schedules/1", {"name": "Evening run"})
        r = jget(client_with_zone, "/api/schedules/1")
        d = assert_envelope(r)
        assert d["data"]["name"] == "Evening run"

    def test_update_cron_rerregisters_job(self, client_with_zone, app):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jput(client_with_zone, "/api/schedules/1", {"cron_expr": "0 8 * * *"})

        sched = app.config["SCHEDULER"]
        info = sched.get_job_info(schedule_id=1)
        # Trigger should now reflect hour=8
        assert "8" in str(info["trigger"])

    def test_update_invalid_cron_400(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jput(client_with_zone, "/api/schedules/1", {"cron_expr": "bad expr"})
        assert r.status_code == 400
        d = assert_envelope(r)
        assert d["error"]["code"] == "INVALID_CRON"

    def test_update_invalid_cron_does_not_change_db(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jput(client_with_zone, "/api/schedules/1", {"cron_expr": "bad expr"})
        r = jget(client_with_zone, "/api/schedules/1")
        d = assert_envelope(r)
        assert d["data"]["cron_expr"] == VALID_SCHEDULE["cron_expr"]  # unchanged

    def test_update_nonexistent_schedule_404(self, client_with_zone):
        r = jput(client_with_zone, "/api/schedules/999", {"name": "Ghost"})
        assert r.status_code == 404

    def test_update_duration_zero_400(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jput(client_with_zone, "/api/schedules/1", {"duration_s": 0})
        assert r.status_code == 400

    def test_update_partial_fields(self, client_with_zone):
        """Only the given field changes; others are untouched."""
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jput(client_with_zone, "/api/schedules/1", {"name": "New name"})
        r = jget(client_with_zone, "/api/schedules/1")
        d = assert_envelope(r)
        assert d["data"]["cron_expr"]  == VALID_SCHEDULE["cron_expr"]   # unchanged
        assert d["data"]["duration_s"] == VALID_SCHEDULE["duration_s"]  # unchanged


# ---------------------------------------------------------------------------
# PATCH /api/schedules/:id/toggle
# ---------------------------------------------------------------------------

class TestToggleSchedule:

    def test_toggle_disables_enabled_schedule(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jpatch(client_with_zone, "/api/schedules/1/toggle")
        assert r.status_code == 200
        d = assert_envelope(r)
        assert d["data"]["enabled"] is False

    def test_toggle_enables_disabled_schedule(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules",
              {**VALID_SCHEDULE, "enabled": False})
        r = jpatch(client_with_zone, "/api/schedules/1/toggle")
        d = assert_envelope(r)
        assert d["data"]["enabled"] is True

    def test_toggle_twice_returns_to_original_state(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jpatch(client_with_zone, "/api/schedules/1/toggle")
        r = jpatch(client_with_zone, "/api/schedules/1/toggle")
        d = assert_envelope(r)
        assert d["data"]["enabled"] is True

    def test_toggle_pauses_apscheduler_job(self, client_with_zone, app):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jpatch(client_with_zone, "/api/schedules/1/toggle")   # disable
        sched = app.config["SCHEDULER"]
        assert sched.is_job_paused(schedule_id=1)

    def test_toggle_resumes_apscheduler_job(self, client_with_zone, app):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jpatch(client_with_zone, "/api/schedules/1/toggle")   # pause
        jpatch(client_with_zone, "/api/schedules/1/toggle")   # resume
        sched = app.config["SCHEDULER"]
        assert not sched.is_job_paused(schedule_id=1)

    def test_toggle_disabled_schedule_next_run_at_null(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jpatch(client_with_zone, "/api/schedules/1/toggle")   # disable
        r = jget(client_with_zone, "/api/schedules/1")
        d = assert_envelope(r)
        assert d["data"]["next_run_at"] is None

    def test_toggle_nonexistent_schedule_404(self, client_with_zone):
        r = jpatch(client_with_zone, "/api/schedules/999/toggle")
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# DELETE /api/schedules/:id
# ---------------------------------------------------------------------------

class TestDeleteSchedule:

    def test_delete_schedule_204(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jdelete(client_with_zone, "/api/schedules/1")
        assert r.status_code == 204

    def test_delete_has_no_body(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        r = jdelete(client_with_zone, "/api/schedules/1")
        assert r.data == b""

    def test_delete_removes_from_db(self, client_with_zone):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jdelete(client_with_zone, "/api/schedules/1")
        r = jget(client_with_zone, "/api/schedules")
        d = assert_envelope(r)
        assert d["data"] == []

    def test_delete_removes_apscheduler_job(self, client_with_zone, app):
        jpost(client_with_zone, "/api/schedules", VALID_SCHEDULE)
        jdelete(client_with_zone, "/api/schedules/1")
        sched = app.config["SCHEDULER"]
        assert not sched.is_job_registered(schedule_id=1)

    def test_delete_nonexistent_schedule_404(self, client_with_zone):
        r = jdelete(client_with_zone, "/api/schedules/999")
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# GET /api/runs (global paginated history)
# ---------------------------------------------------------------------------

class TestRunHistory:

    def test_runs_200(self, client_with_zone):
        r = jget(client_with_zone, "/api/runs")
        assert r.status_code == 200

    def test_runs_empty(self, client_with_zone):
        r = jget(client_with_zone, "/api/runs")
        d = assert_envelope(r)
        assert d["data"]["runs"]  == []
        assert d["data"]["total"] == 0

    def test_runs_shape(self, client_with_zone):
        r = jget(client_with_zone, "/api/runs")
        d = assert_envelope(r)
        for key in ("runs", "total", "limit", "offset"):
            assert key in d["data"], f"Missing key {key!r}"

    def test_runs_default_limit(self, client_with_zone):
        r = jget(client_with_zone, "/api/runs")
        d = assert_envelope(r)
        assert d["data"]["limit"] == 20

    def test_runs_after_activity(self, client_with_zone, app):
        zm = app.config["ZONE_MANAGER"]
        zm.activate(zone_id=1, duration_s=1)
        zm.deactivate()
        r = jget(client_with_zone, "/api/runs")
        d = assert_envelope(r)
        assert d["data"]["total"] == 1

    def test_runs_limit_param(self, client_with_zone, app):
        zm = app.config["ZONE_MANAGER"]
        for _ in range(5):
            zm.activate(zone_id=1, duration_s=1)
            zm.deactivate()
        r = jget(client_with_zone, "/api/runs?limit=3")
        d = assert_envelope(r)
        assert len(d["data"]["runs"]) == 3
        assert d["data"]["total"]     == 5

    def test_runs_offset_param(self, client_with_zone, app):
        zm = app.config["ZONE_MANAGER"]
        for _ in range(4):
            zm.activate(zone_id=1, duration_s=1)
            zm.deactivate()
        r = jget(client_with_zone, "/api/runs?limit=2&offset=2")
        d = assert_envelope(r)
        assert len(d["data"]["runs"]) == 2
        assert d["data"]["offset"]    == 2

    def test_runs_zone_id_filter(self, client_with_two_zones, app):
        zm = app.config["ZONE_MANAGER"]
        zm.activate(zone_id=1, duration_s=1)
        zm.deactivate()
        zm.activate(zone_id=2, duration_s=1)
        zm.deactivate()
        r = jget(client_with_two_zones, "/api/runs?zone_id=1")
        d = assert_envelope(r)
        assert d["data"]["total"] == 1
        assert d["data"]["runs"][0]["zone_id"] == 1

    def test_run_object_fields(self, client_with_zone, app):
        zm = app.config["ZONE_MANAGER"]
        zm.activate(zone_id=1, duration_s=1)
        zm.deactivate()
        r = jget(client_with_zone, "/api/runs")
        d = assert_envelope(r)
        run = d["data"]["runs"][0]
        for field in ("id", "zone_id", "triggered_by", "started_at",
                      "ended_at", "actual_duration_s", "status"):
            assert field in run, f"Missing field {field!r} in run object"
