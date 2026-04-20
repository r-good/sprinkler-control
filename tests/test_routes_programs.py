"""
Tests for routes/programs.py

GET    /api/programs              list all
GET    /api/programs/active       running program state or null
GET    /api/programs/:id          single with zones, next_run_at, total_duration_s
POST   /api/programs              create
PUT    /api/programs/:id          atomic zone list replace
PATCH  /api/programs/:id/toggle   enable/disable
DELETE /api/programs/:id          204

All non-204 responses use {"data": ..., "error": ...} envelope.
"""
import pytest


# ─── Helpers ─────────────────────────────────────────────────────────────────

def jget(c, u):    return c.get(u)
def jpost(c, u, b=None): return c.post(u, json=b or {})
def jput(c, u, b=None):  return c.put(u, json=b or {})
def jpatch(c, u):  return c.patch(u)
def jdelete(c, u): return c.delete(u)

def envelope(r):
    d = r.get_json()
    assert d is not None
    assert "data"  in d
    assert "error" in d
    return d

def data(r): return envelope(r)["data"]
def err(r):  return envelope(r)["error"]

VALID_PROGRAM = {
    "name":      "Morning cycle",
    "cron_expr": "0 6 * * *",
    "zones": [
        {"zone_id": 1, "duration_s": 300},
        {"zone_id": 2, "duration_s": 600},
    ],
}


# ─── GET /api/programs ────────────────────────────────────────────────────────

class TestListPrograms:

    def test_list_200(self, client_with_two_zones):
        r = jget(client_with_two_zones, "/api/programs")
        assert r.status_code == 200

    def test_list_empty(self, client_with_two_zones):
        r = jget(client_with_two_zones, "/api/programs")
        assert data(r) == []

    def test_list_returns_created(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jget(client_with_two_zones, "/api/programs")
        assert len(data(r)) == 1

    def test_list_item_has_required_fields(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        item = data(jget(client_with_two_zones, "/api/programs"))[0]
        for f in ("id", "name", "cron_expr", "enabled",
                  "total_duration_s", "next_run_at", "zones"):
            assert f in item, f"missing field {f!r}"

    def test_list_total_duration_correct(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        item = data(jget(client_with_two_zones, "/api/programs"))[0]
        assert item["total_duration_s"] == 900   # 300 + 600


# ─── GET /api/programs/active ─────────────────────────────────────────────────

class TestActiveProgram:

    def test_active_null_when_idle(self, client_with_two_zones):
        r = jget(client_with_two_zones, "/api/programs/active")
        assert r.status_code == 200
        assert data(r) is None

    def test_active_returns_info_when_running(self, client_with_two_zones, app):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        runner = app.config["PROGRAM_RUNNER"]
        runner.start(program_id=1)
        r = jget(client_with_two_zones, "/api/programs/active")
        active = data(r)
        assert active is not None
        assert active["program_id"]   == 1
        assert active["step"]         == 0
        assert active["total_steps"]  == 2
        assert "zone_id"    in active
        assert "elapsed_s"  in active
        assert "remaining_s" in active

    def test_active_null_after_cancel(self, client_with_two_zones, app):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        runner = app.config["PROGRAM_RUNNER"]
        runner.start(program_id=1)
        runner.cancel()
        assert data(jget(client_with_two_zones, "/api/programs/active")) is None


# ─── GET /api/programs/:id ────────────────────────────────────────────────────

class TestGetProgram:

    def test_get_200(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jget(client_with_two_zones, "/api/programs/1")
        assert r.status_code == 200

    def test_get_shape(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        d = data(jget(client_with_two_zones, "/api/programs/1"))
        for f in ("id", "name", "cron_expr", "enabled",
                  "total_duration_s", "next_run_at", "zones",
                  "created_at", "updated_at"):
            assert f in d, f"missing field {f!r}"

    def test_get_zones_list(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        zones = data(jget(client_with_two_zones, "/api/programs/1"))["zones"]
        assert len(zones) == 2
        assert zones[0]["zone_id"]    == 1
        assert zones[0]["duration_s"] == 300
        assert zones[0]["position"]   == 0
        assert zones[1]["zone_id"]    == 2
        assert zones[1]["duration_s"] == 600
        assert zones[1]["position"]   == 1

    def test_get_zones_include_name(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        zones = data(jget(client_with_two_zones, "/api/programs/1"))["zones"]
        assert "zone_name" in zones[0]

    def test_get_404(self, client_with_two_zones):
        r = jget(client_with_two_zones, "/api/programs/999")
        assert r.status_code == 404
        assert err(r)["code"] == "PROGRAM_NOT_FOUND"

    def test_next_run_at_in_future(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        d = data(jget(client_with_two_zones, "/api/programs/1"))
        assert d["next_run_at"] is not None


# ─── POST /api/programs ───────────────────────────────────────────────────────

class TestCreateProgram:

    def test_create_201(self, client_with_two_zones):
        r = jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        assert r.status_code == 201

    def test_create_returns_object(self, client_with_two_zones):
        r = jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        d = data(r)
        assert d["name"]            == "Morning cycle"
        assert d["cron_expr"]       == "0 6 * * *"
        assert d["enabled"]         is True
        assert d["total_duration_s"] == 900

    def test_create_registers_apscheduler_job(self, client_with_two_zones, app):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        assert app.config["SCHEDULER"].is_job_registered(program_id=1)

    def test_create_invalid_cron_400(self, client_with_two_zones):
        bad = {**VALID_PROGRAM, "cron_expr": "not a cron"}
        r = jpost(client_with_two_zones, "/api/programs", bad)
        assert r.status_code == 400
        assert err(r)["code"] == "INVALID_CRON"

    def test_create_invalid_cron_no_db_write(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", {**VALID_PROGRAM, "cron_expr": "bad"})
        assert data(jget(client_with_two_zones, "/api/programs")) == []

    def test_create_missing_name_400(self, client_with_two_zones):
        bad = {k: v for k, v in VALID_PROGRAM.items() if k != "name"}
        assert jpost(client_with_two_zones, "/api/programs", bad).status_code == 400

    def test_create_missing_cron_400(self, client_with_two_zones):
        bad = {k: v for k, v in VALID_PROGRAM.items() if k != "cron_expr"}
        assert jpost(client_with_two_zones, "/api/programs", bad).status_code == 400

    def test_create_missing_zones_400(self, client_with_two_zones):
        bad = {k: v for k, v in VALID_PROGRAM.items() if k != "zones"}
        assert jpost(client_with_two_zones, "/api/programs", bad).status_code == 400

    def test_create_empty_zones_400(self, client_with_two_zones):
        bad = {**VALID_PROGRAM, "zones": []}
        assert jpost(client_with_two_zones, "/api/programs", bad).status_code == 400

    def test_create_unknown_zone_404(self, client_with_two_zones):
        bad = {**VALID_PROGRAM, "zones": [{"zone_id": 999, "duration_s": 300}]}
        r = jpost(client_with_two_zones, "/api/programs", bad)
        assert r.status_code == 404

    def test_create_zero_duration_400(self, client_with_two_zones):
        bad = {**VALID_PROGRAM, "zones": [{"zone_id": 1, "duration_s": 0}]}
        assert jpost(client_with_two_zones, "/api/programs", bad).status_code == 400

    def test_create_zone_order_preserved(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        zones = data(jget(client_with_two_zones, "/api/programs/1"))["zones"]
        assert [z["zone_id"] for z in zones] == [1, 2]


# ─── PUT /api/programs/:id ────────────────────────────────────────────────────

class TestUpdateProgram:

    def test_update_name_200(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jput(client_with_two_zones, "/api/programs/1", {"name": "Evening cycle"})
        assert r.status_code == 200
        assert data(r)["name"] == "Evening cycle"

    def test_update_cron_reregisters_job(self, client_with_two_zones, app):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jput(client_with_two_zones, "/api/programs/1", {"cron_expr": "0 20 * * *"})
        info = app.config["SCHEDULER"].get_job_info(program_id=1)
        assert "20" in str(info["trigger"])

    def test_update_invalid_cron_400(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jput(client_with_two_zones, "/api/programs/1", {"cron_expr": "bad"})
        assert r.status_code == 400
        assert err(r)["code"] == "INVALID_CRON"

    def test_update_invalid_cron_no_db_change(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jput(client_with_two_zones, "/api/programs/1", {"cron_expr": "bad"})
        assert data(jget(client_with_two_zones, "/api/programs/1"))["cron_expr"] == "0 6 * * *"

    def test_update_zones_replaces_atomically(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jput(client_with_two_zones, "/api/programs/1", {
            "zones": [{"zone_id": 2, "duration_s": 120}]
        })
        zones = data(jget(client_with_two_zones, "/api/programs/1"))["zones"]
        assert len(zones) == 1
        assert zones[0]["zone_id"] == 2

    def test_update_zones_recalculates_total_duration(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jput(client_with_two_zones, "/api/programs/1", {
            "zones": [{"zone_id": 1, "duration_s": 120}]
        })
        assert data(jget(client_with_two_zones, "/api/programs/1"))["total_duration_s"] == 120

    def test_update_empty_zones_400(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jput(client_with_two_zones, "/api/programs/1", {"zones": []})
        assert r.status_code == 400

    def test_update_404(self, client_with_two_zones):
        r = jput(client_with_two_zones, "/api/programs/999", {"name": "Ghost"})
        assert r.status_code == 404


# ─── PATCH /api/programs/:id/toggle ──────────────────────────────────────────

class TestToggleProgram:

    def test_toggle_disables(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jpatch(client_with_two_zones, "/api/programs/1/toggle")
        assert r.status_code == 200
        assert data(r)["enabled"] is False

    def test_toggle_enables(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpatch(client_with_two_zones, "/api/programs/1/toggle")
        r = jpatch(client_with_two_zones, "/api/programs/1/toggle")
        assert data(r)["enabled"] is True

    def test_toggle_pauses_apscheduler(self, client_with_two_zones, app):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpatch(client_with_two_zones, "/api/programs/1/toggle")
        assert app.config["SCHEDULER"].is_job_paused(program_id=1)

    def test_toggle_resumes_apscheduler(self, client_with_two_zones, app):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpatch(client_with_two_zones, "/api/programs/1/toggle")
        jpatch(client_with_two_zones, "/api/programs/1/toggle")
        assert not app.config["SCHEDULER"].is_job_paused(program_id=1)

    def test_toggle_disabled_next_run_null(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpatch(client_with_two_zones, "/api/programs/1/toggle")
        assert data(jget(client_with_two_zones, "/api/programs/1"))["next_run_at"] is None

    def test_toggle_404(self, client_with_two_zones):
        assert jpatch(client_with_two_zones, "/api/programs/999/toggle").status_code == 404


# ─── DELETE /api/programs/:id ─────────────────────────────────────────────────

class TestDeleteProgram:

    def test_delete_204(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jdelete(client_with_two_zones, "/api/programs/1")
        assert r.status_code == 204

    def test_delete_no_body(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        assert jdelete(client_with_two_zones, "/api/programs/1").data == b""

    def test_delete_removes_from_db(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jdelete(client_with_two_zones, "/api/programs/1")
        assert data(jget(client_with_two_zones, "/api/programs")) == []

    def test_delete_removes_apscheduler_job(self, client_with_two_zones, app):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jdelete(client_with_two_zones, "/api/programs/1")
        assert not app.config["SCHEDULER"].is_job_registered(program_id=1)

    def test_delete_404(self, client_with_two_zones):
        assert jdelete(client_with_two_zones, "/api/programs/999").status_code == 404

# ─── POST /api/programs/:id/run ───────────────────────────────────────────────

DISABLED_PROGRAM = {**VALID_PROGRAM, "enabled": False}

ONE_ZONE_PROGRAM = {
    "name":      "Single zone",
    "cron_expr": "0 7 * * *",
    "zones": [{"zone_id": 1, "duration_s": 300}],
}


class TestRunProgram:

    def test_run_200(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jpost(client_with_two_zones, "/api/programs/1/run")
        assert r.status_code == 200

    def test_run_returns_active_state(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        d = data(jpost(client_with_two_zones, "/api/programs/1/run"))
        assert d["program_id"]  == 1
        assert d["step"]        == 0
        assert d["total_steps"] == 2
        assert "zone_id"     in d
        assert "elapsed_s"   in d
        assert "remaining_s" in d

    def test_run_makes_program_active(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpost(client_with_two_zones, "/api/programs/1/run")
        active = data(jget(client_with_two_zones, "/api/programs/active"))
        assert active is not None
        assert active["program_id"] == 1

    def test_run_404_unknown_program(self, client_with_two_zones):
        r = jpost(client_with_two_zones, "/api/programs/999/run")
        assert r.status_code == 404
        assert err(r)["code"] == "PROGRAM_NOT_FOUND"

    def test_run_409_when_program_already_running(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpost(client_with_two_zones, "/api/programs/1/run")
        # Second run attempt while first is still active
        r = jpost(client_with_two_zones, "/api/programs/1/run")
        assert r.status_code == 409
        assert err(r)["code"] == "PROGRAM_BUSY"

    def test_run_409_when_zone_busy(self, client_with_two_zones, app):
        # Activate zone 1 manually so it's occupied when the program tries to start
        app.config["ZONE_MANAGER"].activate(zone_id=1, duration_s=60, triggered_by="manual")
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        r = jpost(client_with_two_zones, "/api/programs/1/run")
        assert r.status_code == 409
        assert err(r)["code"] == "ZONE_BUSY"

    def test_run_disabled_program_succeeds(self, client_with_two_zones):
        # Manual run should bypass the enabled flag
        jpost(client_with_two_zones, "/api/programs", DISABLED_PROGRAM)
        r = jpost(client_with_two_zones, "/api/programs/1/run")
        assert r.status_code == 200

    def test_run_disabled_program_makes_active(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", DISABLED_PROGRAM)
        jpost(client_with_two_zones, "/api/programs/1/run")
        assert data(jget(client_with_two_zones, "/api/programs/active")) is not None


# ─── POST /api/programs/active/cancel ────────────────────────────────────────

class TestCancelProgram:

    def test_cancel_200(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpost(client_with_two_zones, "/api/programs/1/run")
        r = jpost(client_with_two_zones, "/api/programs/active/cancel")
        assert r.status_code == 200

    def test_cancel_clears_active(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpost(client_with_two_zones, "/api/programs/1/run")
        jpost(client_with_two_zones, "/api/programs/active/cancel")
        assert data(jget(client_with_two_zones, "/api/programs/active")) is None

    def test_cancel_idle_is_safe_noop(self, client_with_two_zones):
        # No program running — cancel should still return 200
        r = jpost(client_with_two_zones, "/api/programs/active/cancel")
        assert r.status_code == 200

    def test_cancel_allows_immediate_rerun(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/programs", VALID_PROGRAM)
        jpost(client_with_two_zones, "/api/programs/1/run")
        jpost(client_with_two_zones, "/api/programs/active/cancel")
        r = jpost(client_with_two_zones, "/api/programs/1/run")
        assert r.status_code == 200