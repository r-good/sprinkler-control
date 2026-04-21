"""
Integration tests — full stack, real SQLite file, no mocks except GPIO.

These tests sit above the unit tests in scope. They:
  - Use a real SQLite file in a temp directory (not in-memory)
  - Boot the full application via create_app()
  - Seed zones via seed.py's seed() function
  - Exercise the system only through the HTTP API (black box)
  - Verify cross-layer behaviour that unit tests can't see:
      · zones seeded from config survive a re-open of the DB
      · run logs written by zone_manager are readable via /api/runs
      · schedule created via API is picked up by APScheduler
      · startup cleanup fixes zombie runs in a real DB file

GPIO is still mocked (MOCK_GPIO=1 from conftest.py) — that's correct
for local development. The Pi-hardware tests live in manual QA.
"""

import os
import tempfile
import shutil
import pytest
from datetime import datetime, timezone, timedelta


# ─── Fixtures ────────────────────────────────────────────────────────────────


@pytest.fixture()
def tmp_db_dir():
    """Temp directory that is deleted after each test."""
    d = tempfile.mkdtemp()
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture()
def real_db_url(tmp_db_dir):
    return f"sqlite:///{tmp_db_dir}/sprinkler_test.db"


@pytest.fixture()
def seeded_app(real_db_url):
    """
    Full Flask app + seeded zones + started scheduler.
    Uses a real file DB. Torn down after each test.
    """
    import database as db_mod

    # Reset module state so each test gets a clean engine
    db_mod._engine = None
    db_mod._SessionFactory = None

    import zone_manager as zm_mod
    import scheduler as sched_mod
    import program_runner as pr_mod
    import app as app_mod
    import seed as seed_mod

    # Seed zones from config into the real DB
    seed_mod.seed(db_url=real_db_url)

    # Re-open the session (seed() closed its own session_scope)
    db_mod.init_db(real_db_url)
    session = db_mod.get_session()

    zm = zm_mod.ZoneManager(session=session)
    sched = sched_mod.Scheduler(session=session, zone_manager=zm, job_store="memory")
    runner = pr_mod.ProgramRunner(session=session, zone_manager=zm, scheduler=sched)
    sched._program_runner = runner
    sched.start()

    flask_app = app_mod.create_app(
        zone_manager=zm,
        scheduler=sched,
        program_runner=runner,
        session=session,
    )
    flask_app.config["TESTING"] = True

    yield flask_app, session

    sched.shutdown()
    session.close()
    db_mod._engine = None
    db_mod._SessionFactory = None


@pytest.fixture()
def client(seeded_app):
    flask_app, _ = seeded_app
    return flask_app.test_client()


@pytest.fixture()
def app_session(seeded_app):
    _, session = seeded_app
    return session


# ─── Helpers ─────────────────────────────────────────────────────────────────


def jget(client, url):
    return client.get(url)


def jpost(client, url, body=None):
    return client.post(url, json=body or {})


def jput(client, url, body=None):
    return client.put(url, json=body or {})


def jpatch(client, url):
    return client.patch(url)


def jdelete(client, url):
    return client.delete(url)


def data(resp):
    return resp.get_json()["data"]


def err(resp):
    return resp.get_json()["error"]


# ─── Startup / seeding ───────────────────────────────────────────────────────


class TestSeedAndStartup:

    def test_zones_seeded_from_config(self, client):
        """seed() should have created 8 zones matching config.ZONE_PINS."""
        import config

        r = jget(client, "/api/zones")
        zones = data(r)
        assert len(zones) == len(config.ZONE_PINS)

    def test_zone_pins_match_config(self, client):
        import config

        r = jget(client, "/api/zones")
        zones = data(r)
        db_pins = {z["id"]: z["pin"] for z in zones}
        assert db_pins == config.ZONE_PINS

    def test_all_zones_enabled_by_default(self, client):
        r = jget(client, "/api/zones")
        zones = data(r)
        assert all(z["enabled"] for z in zones)

    def test_seed_idempotent_zone_count(self, real_db_url):
        """Running seed() twice must not duplicate zones."""
        import seed, config

        seed.seed(db_url=real_db_url)  # second run
        import database as db_mod

        db_mod.init_db(real_db_url)
        session = db_mod.get_session()
        from models import Zone

        count = session.query(Zone).count()
        assert count == len(config.ZONE_PINS)
        session.close()

    def test_health_endpoint_alive(self, client):
        r = jget(client, "/api/health")
        assert r.status_code == 200
        assert data(r) == "ok"

    def test_status_shows_correct_zone_count(self, client):
        import config

        r = jget(client, "/api/status")
        assert data(r)["zone_count"] == len(config.ZONE_PINS)

    def test_static_index_served(self, client):
        r = jget(client, "/")
        assert r.status_code == 200
        assert b"<html" in r.data.lower()

    def test_static_css_served(self, client):
        r = jget(client, "/style.css")
        assert r.status_code == 200
        assert "text/css" in r.content_type

    def test_static_js_served(self, client):
        r = jget(client, "/app.js")
        assert r.status_code == 200
        assert "javascript" in r.content_type


# ─── Zone activation workflow ─────────────────────────────────────────────────


class TestZoneActivationWorkflow:

    def test_activate_zone_via_api(self, client):
        r = jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        assert r.status_code == 200
        assert err(r) is None

    def test_active_zone_visible_after_activate(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 120})
        r = jget(client, "/api/zones/active")
        assert r.status_code == 200
        active = data(r)
        assert active is not None
        assert active["zone_id"] == 1
        assert active["remaining_s"] > 0

    def test_zone_is_active_in_zone_list(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        r = jget(client, "/api/zones")
        zones = data(r)
        zone1 = next(z for z in zones if z["id"] == 1)
        assert zone1["is_active"] is True

    def test_other_zones_not_active(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        r = jget(client, "/api/zones")
        zones = data(r)
        others = [z for z in zones if z["id"] != 1]
        assert all(not z["is_active"] for z in others)

    def test_run_log_created_on_activate(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        r = jget(client, "/api/zones/1/runs")
        runs = data(r)["runs"]
        assert len(runs) == 1
        assert runs[0]["status"] == "running"
        assert runs[0]["triggered_by"] == "manual"

    def test_deactivate_completes_run_log(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        jpost(client, "/api/zones/1/deactivate")
        r = jget(client, "/api/zones/1/runs")
        run = data(r)["runs"][0]
        assert run["status"] == "completed"
        assert run["ended_at"] is not None
        assert run["actual_duration_s"] is not None

    def test_active_zone_null_after_deactivate(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        jpost(client, "/api/zones/1/deactivate")
        r = jget(client, "/api/zones/active")
        assert data(r) is None

    def test_second_zone_blocked_while_first_running(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        r = jpost(client, "/api/zones/2/activate", {"duration_s": 60})
        assert r.status_code == 409
        assert err(r)["code"] == "ZONE_BUSY"

    def test_second_zone_activates_after_first_stops(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        jpost(client, "/api/zones/1/deactivate")
        r = jpost(client, "/api/zones/2/activate", {"duration_s": 60})
        assert r.status_code == 200
        active = data(jget(client, "/api/zones/active"))
        assert active["zone_id"] == 2

    def test_multiple_cycles_all_appear_in_history(self, client):
        for zone_id in [1, 2, 3]:
            jpost(client, f"/api/zones/{zone_id}/activate", {"duration_s": 1})
            jpost(client, f"/api/zones/{zone_id}/deactivate")
        r = jget(client, "/api/runs")
        resp = data(r)
        assert resp["total"] == 3
        assert all(run["status"] == "completed" for run in resp["runs"])


# ─── Zone update ─────────────────────────────────────────────────────────────


class TestZoneUpdate:

    def test_rename_zone_persists_across_requests(self, client):
        jput(client, "/api/zones/1", {"name": "Front Garden"})
        r = jget(client, "/api/zones/1")
        assert data(r)["name"] == "Front Garden"

    def test_disable_zone_prevents_activation(self, client):
        jput(client, "/api/zones/1", {"enabled": False})
        r = jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        assert r.status_code == 409
        assert err(r)["code"] == "ZONE_DISABLED"

    def test_re_enable_zone_allows_activation(self, client):
        jput(client, "/api/zones/1", {"enabled": False})
        jput(client, "/api/zones/1", {"enabled": True})
        r = jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        assert r.status_code == 200


# ─── Schedule lifecycle ───────────────────────────────────────────────────────


class TestProgramLifecycle:

    PROG = {
        "name": "Integration test program",
        "cron_expr": "0 6 * * *",
        "zones": [
            {"zone_id": 1, "duration_s": 300},
            {"zone_id": 2, "duration_s": 600},
        ],
    }

    def test_create_program_201(self, client):
        r = jpost(client, "/api/programs", self.PROG)
        assert r.status_code == 201
        assert err(r) is None

    def test_created_program_appears_in_list(self, client):
        jpost(client, "/api/programs", self.PROG)
        progs = data(jget(client, "/api/programs"))
        assert len(progs) == 1
        assert progs[0]["cron_expr"] == "0 6 * * *"

    def test_created_program_registered_with_apscheduler(self, client, seeded_app):
        jpost(client, "/api/programs", self.PROG)
        sched = client.application.config["SCHEDULER"]
        assert sched.is_job_registered(program_id=1)

    def test_next_run_at_populated(self, client):
        jpost(client, "/api/programs", self.PROG)
        assert data(jget(client, "/api/programs/1"))["next_run_at"] is not None

    def test_total_duration_correct(self, client):
        jpost(client, "/api/programs", self.PROG)
        assert data(jget(client, "/api/programs/1"))["total_duration_s"] == 900

    def test_invalid_cron_rejected_before_db_write(self, client):
        bad = {**self.PROG, "cron_expr": "not valid cron"}
        r = jpost(client, "/api/programs", bad)
        assert r.status_code == 400
        assert err(r)["code"] == "INVALID_CRON"
        assert data(jget(client, "/api/programs")) == []

    def test_toggle_disables_then_enables(self, client, seeded_app):
        jpost(client, "/api/programs", self.PROG)
        sched = client.application.config["SCHEDULER"]

        jpatch(client, "/api/programs/1/toggle")  # disable
        assert not data(jget(client, "/api/programs/1"))["enabled"]
        assert sched.is_job_paused(program_id=1)

        jpatch(client, "/api/programs/1/toggle")  # re-enable
        assert data(jget(client, "/api/programs/1"))["enabled"]
        assert not sched.is_job_paused(program_id=1)

    def test_delete_removes_from_db_and_scheduler(self, client, seeded_app):
        jpost(client, "/api/programs", self.PROG)
        sched = client.application.config["SCHEDULER"]

        r = jdelete(client, "/api/programs/1")
        assert r.status_code == 204
        assert data(jget(client, "/api/programs")) == []
        assert not sched.is_job_registered(program_id=1)

    def test_update_cron_updates_apscheduler_trigger(self, client, seeded_app):
        jpost(client, "/api/programs", self.PROG)
        jput(client, "/api/programs/1", {"cron_expr": "0 20 * * *"})
        info = client.application.config["SCHEDULER"].get_job_info(program_id=1)
        assert "20" in str(info["trigger"])

    def test_update_zones_replaces_atomically(self, client):
        jpost(client, "/api/programs", self.PROG)
        jput(client, "/api/programs/1", {"zones": [{"zone_id": 1, "duration_s": 120}]})
        zones = data(jget(client, "/api/programs/1"))["zones"]
        assert len(zones) == 1
        assert zones[0]["zone_id"] == 1


# ─── Program execution (manual run + cancel) ─────────────────────────────────


class TestProgramRun:
    """Integration tests for the /run and /cancel endpoints.

    These exercise the full Flask → ProgramRunner → ZoneManager → scheduler
    stack and are the integration-level regression fence for the job-store
    pickling bug: if start() silently fails to schedule the advance job, the
    zone stays on forever and these tests catch it via the cancel/state checks.
    """

    PROG = {
        "name": "Run test program",
        "cron_expr": "0 6 * * *",
        "zones": [
            {"zone_id": 1, "duration_s": 300},
            {"zone_id": 2, "duration_s": 600},
        ],
    }

    def test_run_returns_200_with_active_payload(self, client):
        jpost(client, "/api/programs", self.PROG)
        r = jpost(client, "/api/programs/1/run")
        assert r.status_code == 200
        active = data(r)
        assert active is not None
        assert active["program_id"] == 1
        assert active["step"] == 0
        assert active["total_steps"] == 2

    def test_run_registers_advance_job_in_scheduler(self, client, seeded_app):
        """The advance job must exist in APScheduler after a manual run.

        Before the job-store fix, _schedule_advance() would raise a pickling
        error, causing start() to propagate a 500 and leaving the zone on with
        no timer.  This test fails if that regression reappears."""
        flask_app, _ = seeded_app
        jpost(client, "/api/programs", self.PROG)
        r = jpost(client, "/api/programs/1/run")
        assert r.status_code == 200, (
            f"POST /run returned {r.status_code} — "
            "start() likely raised before scheduling the advance job"
        )

        runner = flask_app.config["PROGRAM_RUNNER"]
        job_id = runner.advance_job_id(program_id=1)
        assert (
            job_id is not None
        ), "advance_job_id() is None after /run — advance job was not registered"

    def test_run_makes_program_active(self, client):
        jpost(client, "/api/programs", self.PROG)
        jpost(client, "/api/programs/1/run")
        r = jget(client, "/api/programs/active")
        assert r.status_code == 200
        assert data(r) is not None
        assert data(r)["program_id"] == 1

    def test_cancel_clears_active_program_and_zone(self, client):
        jpost(client, "/api/programs", self.PROG)
        jpost(client, "/api/programs/1/run")
        r = jpost(client, "/api/programs/active/cancel")
        assert r.status_code == 200
        assert data(jget(client, "/api/programs/active")) is None

    def test_cancel_marks_run_log(self, client, app_session):
        from models import RunLog

        jpost(client, "/api/programs", self.PROG)
        jpost(client, "/api/programs/1/run")
        jpost(client, "/api/programs/active/cancel")
        logs = app_session.query(RunLog).filter(RunLog.program_id == 1).all()
        assert len(logs) == 1
        assert logs[0].status in ("completed", "interrupted")  # run was closed
        assert logs[0].ended_at is not None  # not left as a zombie

    def test_run_while_zone_manually_active_returns_409(self, client, seeded_app):
        flask_app, _ = seeded_app
        zm = flask_app.config["ZONE_MANAGER"]
        zm.activate(zone_id=1, duration_s=300, triggered_by="manual")
        jpost(client, "/api/programs", self.PROG)
        r = jpost(client, "/api/programs/1/run")
        assert r.status_code == 409
        assert err(r)["code"] == "ZONE_BUSY"

    def test_second_run_while_first_active_returns_409(self, client):
        jpost(client, "/api/programs", self.PROG)
        jpost(client, "/api/programs/1/run")
        r = jpost(client, "/api/programs/1/run")
        assert r.status_code == 409
        assert err(r)["code"] == "PROGRAM_BUSY"


# ─── Run history ──────────────────────────────────────────────────────────────


class TestRunHistory:

    def test_global_history_empty_on_fresh_db(self, client):
        r = jget(client, "/api/runs")
        assert data(r)["total"] == 0

    def test_history_records_manual_trigger(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 30})
        jpost(client, "/api/zones/1/deactivate")
        r = jget(client, "/api/runs")
        runs = data(r)["runs"]
        assert runs[0]["triggered_by"] == "manual"

    def test_history_pagination(self, client):
        for _ in range(6):
            jpost(client, "/api/zones/1/activate", {"duration_s": 1})
            jpost(client, "/api/zones/1/deactivate")

        page1 = data(jget(client, "/api/runs?limit=4&offset=0"))
        page2 = data(jget(client, "/api/runs?limit=4&offset=4"))

        assert page1["total"] == 6
        assert len(page1["runs"]) == 4
        assert len(page2["runs"]) == 2
        # No overlap
        ids1 = {r["id"] for r in page1["runs"]}
        ids2 = {r["id"] for r in page2["runs"]}
        assert ids1.isdisjoint(ids2)

    def test_history_zone_filter(self, client):
        jpost(client, "/api/zones/1/activate", {"duration_s": 1})
        jpost(client, "/api/zones/1/deactivate")
        jpost(client, "/api/zones/2/activate", {"duration_s": 1})
        jpost(client, "/api/zones/2/deactivate")

        r = jget(client, "/api/runs?zone_id=1")
        runs = data(r)["runs"]
        assert data(r)["total"] == 1
        assert all(run["zone_id"] == 1 for run in runs)


# ─── Startup cleanup (zombie runs) ───────────────────────────────────────────


class TestStartupCleanup:

    def test_cleanup_fixes_zombie_runs_on_boot(self, real_db_url):
        """
        Plant a zombie run in the DB, then boot a fresh app instance
        and call startup_cleanup() — the row must be marked interrupted.
        """
        import database as db_mod
        import seed as seed_mod
        from models import RunLog

        db_mod._engine = None
        db_mod._SessionFactory = None

        seed_mod.seed(db_url=real_db_url)
        db_mod.init_db(real_db_url)
        session = db_mod.get_session()

        # Plant the zombie
        zombie = RunLog(
            zone_id=1,
            triggered_by="manual",
            started_at=datetime.now(timezone.utc).replace(tzinfo=None)
            - timedelta(hours=1),
            ended_at=None,
            status="running",
        )
        session.add(zombie)
        session.commit()

        # Boot a fresh ZoneManager and run cleanup
        import zone_manager as zm_mod

        zm = zm_mod.ZoneManager(session=session)
        fixed = zm.startup_cleanup()

        assert fixed == 1
        session.expire_all()
        log = session.query(RunLog).one()
        assert log.status == "interrupted"
        assert log.ended_at is not None

        session.close()
        db_mod._engine = None
        db_mod._SessionFactory = None
