"""
Tests for program_runner.py

Written BEFORE implementation.  These define the contract:

start(program_id):
  - Activates the first zone in the program
  - Schedules a one-shot APScheduler job to advance after duration_s
  - Creates RunLog row for zone 0 with triggered_by="program"
  - Raises if another program is already running
  - Raises if program is not found or has no zones
  - Is a no-op (safe) if program is disabled

advance(program_id, step):
  - Deactivates the previous zone (completes its RunLog)
  - Activates the next zone and schedules the next one-shot
  - When step == len(zones), just deactivates and clears state (program done)

cancel(program_id):
  - Deactivates the current zone
  - Removes the pending one-shot APScheduler job
  - Marks all in-progress RunLog rows for this program as interrupted
  - Clears running state

get_active_program():
  - Returns None when idle
  - Returns {program_id, program_name, step, total_steps,
             zone_id, zone_name, elapsed_s, remaining_s} when running

State rules:
  - Only one program at a time (ProgramBusyError)
  - Manual zone activation (zone_manager.activate directly) is allowed
    concurrently — the ZoneBusyError from zone_manager propagates
    and the program is cancelled gracefully
"""

import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch, call


# ─── Fixtures / helpers ───────────────────────────────────────────────────────


def make_runner(db, session, zone_manager=None):
    import program_runner as pr_mod
    from scheduler import Scheduler

    if zone_manager is None:
        # MagicMock that also writes RunLog rows so DB-state tests work
        zm = MagicMock()

        def _activate(
            zone_id,
            duration_s,
            triggered_by="manual",
            program_id=None,
            schedule_auto_off=True,
        ):
            from models import RunLog

            log = RunLog(
                zone_id=zone_id,
                program_id=program_id,
                triggered_by=triggered_by,
                started_at=datetime.now(timezone.utc).replace(tzinfo=None),
                status="running",
            )
            session.add(log)
            session.commit()

        zm.activate.side_effect = _activate
    else:
        zm = zone_manager

    sched = Scheduler(session=session, zone_manager=zm, job_store="memory")
    sched.start()
    runner = pr_mod.ProgramRunner(
        session=session,
        zone_manager=zm,
        scheduler=sched,
    )
    return runner, sched


def seed_program(
    session, *, program_id=1, name="Morning", cron="0 6 * * *", enabled=True, zones=None
):
    """Insert a Program with ProgramZone rows and return it."""
    from models import Program, ProgramZone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    p = Program(
        id=program_id,
        name=name,
        cron_expr=cron,
        enabled=enabled,
        created_at=now,
        updated_at=now,
    )
    session.add(p)
    session.flush()

    zone_specs = zones or [
        {"zone_id": 1, "duration_s": 300},
        {"zone_id": 2, "duration_s": 600},
    ]
    for i, spec in enumerate(zone_specs):
        session.add(
            ProgramZone(
                program_id=program_id,
                zone_id=spec["zone_id"],
                duration_s=spec["duration_s"],
                position=i,
            )
        )
    session.commit()
    session.refresh(p)
    return p


# ─── start() ─────────────────────────────────────────────────────────────────


class TestProgramRunnerStart:

    def test_start_activates_first_zone(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.zone_manager.activate.assert_called_once_with(
            zone_id=1,
            duration_s=300,
            triggered_by="program",
            program_id=1,
            schedule_auto_off=False,
        )
        sched.shutdown()

    def test_start_creates_run_log(self, db, session, two_zones):
        from models import RunLog

        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        log = session.query(RunLog).one()
        assert log.zone_id == 1
        assert log.program_id == 1
        assert log.triggered_by == "program"
        assert log.status == "running"
        sched.shutdown()

    def test_start_schedules_advance_job(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        # A one-shot advance job should be registered
        assert runner.advance_job_id(program_id=1) is not None
        advance_job = sched._scheduler.get_job(runner.advance_job_id(program_id=1))
        assert advance_job is not None
        sched.shutdown()

    def test_start_unknown_program_raises(self, db, session):
        from program_runner import ProgramNotFoundError

        runner, sched = make_runner(db, session)
        with pytest.raises(ProgramNotFoundError):
            runner.start(program_id=999)
        sched.shutdown()

    def test_start_empty_program_raises(self, db, session):
        from program_runner import ProgramConfigError
        from models import Program

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        p = Program(
            id=1,
            name="Empty",
            cron_expr="0 6 * * *",
            enabled=True,
            created_at=now,
            updated_at=now,
        )
        session.add(p)
        session.commit()
        runner, sched = make_runner(db, session)
        with pytest.raises(ProgramConfigError):
            runner.start(program_id=1)
        sched.shutdown()

    def test_start_disabled_program_is_noop(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session, enabled=False)
        runner.start(program_id=1)
        runner.zone_manager.activate.assert_not_called()
        sched.shutdown()

    def test_start_while_running_raises(self, db, session, two_zones):
        from program_runner import ProgramBusyError

        runner, sched = make_runner(db, session)
        seed_program(session, program_id=1)
        seed_program(session, program_id=2, zones=[{"zone_id": 1, "duration_s": 60}])
        runner.start(program_id=1)
        with pytest.raises(ProgramBusyError):
            runner.start(program_id=2)
        sched.shutdown()

    def test_start_sets_active_program(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        active = runner.get_active_program()
        assert active is not None
        assert active["program_id"] == 1
        assert active["step"] == 0
        assert active["total_steps"] == 2
        assert active["zone_id"] == 1
        sched.shutdown()

    def test_start_postconditions_are_all_met(self, db, session, two_zones):
        """After start() returns, three things must ALL be true simultaneously:
          1. zone_manager.activate was called (zone is on)
          2. an advance job is registered in the scheduler
          3. get_active_program() returns the running program

        Checking these together catches partial-commit bugs where one step
        succeeds but a later step raises, leaving the zone on with no timer
        (the symptom: zone runs indefinitely and can't be stopped cleanly)."""
        runner, sched = make_runner(db, session)
        seed_program(session)

        runner.start(program_id=1)

        # 1 — zone activated
        runner.zone_manager.activate.assert_called_once()

        # 2 — advance job is live in the scheduler
        job_id = runner.advance_job_id(program_id=1)
        assert job_id is not None, "advance job was not registered after start()"
        assert sched._scheduler.get_job(job_id) is not None, (
            "advance job id returned but job not found in scheduler — "
            "zone will run indefinitely"
        )

        # 3 — program state is consistent
        active = runner.get_active_program()
        assert active is not None, "get_active_program() is None after start()"
        assert active["program_id"] == 1
        assert active["step"] == 0

        sched.shutdown()


# ─── advance() ───────────────────────────────────────────────────────────────


class TestProgramRunnerAdvance:

    def test_advance_deactivates_previous_zone(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.zone_manager.reset_mock()
        runner.advance(program_id=1, step=1)
        runner.zone_manager.deactivate.assert_called_once()
        sched.shutdown()

    def test_advance_activates_next_zone(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.zone_manager.reset_mock()
        runner.advance(program_id=1, step=1)
        runner.zone_manager.activate.assert_called_once_with(
            zone_id=2,
            duration_s=600,
            triggered_by="program",
            program_id=1,
            schedule_auto_off=False,
        )
        sched.shutdown()

    def test_advance_completes_previous_run_log(self, db, session, two_zones):
        from models import RunLog

        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.advance(program_id=1, step=1)
        logs = session.query(RunLog).order_by(RunLog.id).all()
        # First log (zone 1) should be completed
        assert logs[0].status == "completed"
        assert logs[0].ended_at is not None
        sched.shutdown()

    def test_advance_creates_run_log_for_next_zone(self, db, session, two_zones):
        from models import RunLog

        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.advance(program_id=1, step=1)
        logs = session.query(RunLog).order_by(RunLog.id).all()
        assert len(logs) == 2
        assert logs[1].zone_id == 2
        assert logs[1].status == "running"
        sched.shutdown()

    def test_advance_schedules_next_advance_job(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        old_job_id = runner.advance_job_id(program_id=1)
        runner.advance(program_id=1, step=1)
        new_job_id = runner.advance_job_id(program_id=1)
        # A new one-shot job should have been scheduled
        assert new_job_id is not None
        assert sched._scheduler.get_job(new_job_id) is not None
        sched.shutdown()

    def test_advance_final_step_deactivates_and_clears(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.advance(program_id=1, step=1)
        runner.zone_manager.reset_mock()
        runner.advance(program_id=1, step=2)  # past last zone
        runner.zone_manager.deactivate.assert_called_once()
        assert runner.get_active_program() is None
        sched.shutdown()

    def test_advance_final_step_completes_last_run_log(self, db, session, two_zones):
        from models import RunLog

        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.advance(program_id=1, step=1)
        runner.advance(program_id=1, step=2)
        logs = session.query(RunLog).order_by(RunLog.id).all()
        assert all(l.status == "completed" for l in logs)
        sched.shutdown()

    def test_advance_updates_active_program_step(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.advance(program_id=1, step=1)
        active = runner.get_active_program()
        assert active["step"] == 1
        assert active["zone_id"] == 2
        sched.shutdown()

    def test_advance_stale_step_is_ignored(self, db, session, two_zones):
        """If advance() is called with an outdated step (e.g. duplicate fire), ignore it."""
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.advance(program_id=1, step=1)
        runner.zone_manager.reset_mock()
        runner.advance(program_id=1, step=1)  # duplicate — should be no-op
        runner.zone_manager.deactivate.assert_not_called()
        sched.shutdown()


# ─── cancel() ────────────────────────────────────────────────────────────────


class TestProgramRunnerCancel:

    def test_cancel_deactivates_current_zone(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.zone_manager.reset_mock()
        runner.cancel()
        runner.zone_manager.deactivate.assert_called_once()
        sched.shutdown()

    def test_cancel_removes_advance_job(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        job_id = runner.advance_job_id(program_id=1)
        runner.cancel()
        assert sched._scheduler.get_job(job_id) is None
        sched.shutdown()

    def test_cancel_marks_running_logs_interrupted(self, db, session, two_zones):
        from models import RunLog

        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.cancel()
        log = session.query(RunLog).one()
        assert log.status == "interrupted"
        assert log.ended_at is not None
        sched.shutdown()

    def test_cancel_clears_active_program(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.cancel()
        assert runner.get_active_program() is None
        sched.shutdown()

    def test_cancel_when_idle_is_noop(self, db, session):
        runner, sched = make_runner(db, session)
        runner.cancel()  # nothing running — must not raise
        sched.shutdown()

    def test_cancel_allows_new_program_to_start(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        runner.cancel()
        runner.zone_manager.reset_mock()
        runner.start(program_id=1)  # should not raise
        assert runner.get_active_program() is not None
        sched.shutdown()


# ─── get_active_program() ─────────────────────────────────────────────────────


class TestGetActiveProgram:

    def test_idle_returns_none(self, db, session):
        runner, sched = make_runner(db, session)
        assert runner.get_active_program() is None
        sched.shutdown()

    def test_returns_correct_shape(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        active = runner.get_active_program()
        for key in (
            "program_id",
            "program_name",
            "step",
            "total_steps",
            "zone_id",
            "zone_name",
            "elapsed_s",
            "remaining_s",
        ):
            assert key in active, f"missing key {key!r}"
        sched.shutdown()

    def test_elapsed_and_remaining_non_negative(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        active = runner.get_active_program()
        assert active["elapsed_s"] >= 0
        assert active["remaining_s"] >= 0
        sched.shutdown()

    def test_program_name_correct(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session, name="Dawn Cycle")
        runner.start(program_id=1)
        assert runner.get_active_program()["program_name"] == "Dawn Cycle"
        sched.shutdown()

    def test_zone_name_from_zone_record(self, db, session, two_zones):
        runner, sched = make_runner(db, session)
        seed_program(session)
        runner.start(program_id=1)
        active = runner.get_active_program()
        assert active["zone_name"] == "Front lawn"  # matches conftest fixture
        sched.shutdown()


# ─── ZoneBusyError propagation ────────────────────────────────────────────────


class TestZoneBusyHandling:

    def test_zone_busy_on_start_cancels_gracefully(self, db, session, two_zones):
        """If zone_manager raises ZoneBusyError (manual run in progress),
        start() should propagate it cleanly without leaving broken state."""
        from zone_manager import ZoneBusyError

        zm = MagicMock()
        zm.activate.side_effect = ZoneBusyError("zone busy")
        runner, sched = make_runner(db, session, zone_manager=zm)
        seed_program(session)
        with pytest.raises(ZoneBusyError):
            runner.start(program_id=1)
        # No active program should be recorded
        assert runner.get_active_program() is None
        sched.shutdown()
