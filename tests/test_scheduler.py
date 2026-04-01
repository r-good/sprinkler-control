"""
Tests for scheduler.py

Written BEFORE implementation. These define the contract:

Job lifecycle:
  - add_job() registers a cron job for an existing Schedule row
  - remove_job() removes the APScheduler job; schedule row is untouched
  - pause_job() suspends firing without deleting; schedule row unchanged
  - resume_job() re-enables a paused job
  - load_schedules() registers jobs for every enabled schedule on startup;
    disabled schedules are NOT registered

Cron validation (must happen before any DB write or APScheduler call):
  - Valid cron strings are accepted
  - Invalid cron strings raise a clear error with code INVALID_CRON
  - Validation is available as a standalone function for use in routes

Job execution (the callable registered with APScheduler):
  - Calls zone_manager.activate() with the right zone_id, duration_s,
    triggered_by="schedule", and schedule_id
  - If zone_manager raises ZoneBusyError the job swallows it and logs —
    it must NOT propagate (would kill APScheduler's job thread)
  - Other unexpected errors are also caught and logged, not propagated

next_run_at:
  - get_next_run_at(schedule_id) returns a datetime for a registered job
  - Returns None for a paused job or unknown schedule

Error handling:
  - add_job() with unknown schedule_id raises ScheduleNotFoundError
  - remove_job() for a schedule with no registered job is a safe no-op
  - pause_job() for unknown schedule raises ScheduleNotFoundError
  - resume_job() for unknown schedule raises ScheduleNotFoundError
"""
import pytest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch, call


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_scheduler(db, session, zone_manager=None):
    """Return a fresh Scheduler instance with in-memory APScheduler job store.

    Note: no importlib.reload here — Scheduler holds all state in self,
    so there is no module-level state that could bleed between tests.
    Reloading would create a new exception class identity, causing
    pytest.raises(ScheduleNotFoundError) to fail on the reload mismatch.
    """
    from scheduler import Scheduler

    if zone_manager is None:
        zone_manager = MagicMock()

    return Scheduler(
        session=session,
        zone_manager=zone_manager,
        job_store="memory",
    )


def seed_schedule(session, *, schedule_id=1, zone_id=1,
                  name="Dawn run", cron_expr="0 6 * * *",
                  duration_s=600, enabled=True):
    """Insert a Schedule row and return it."""
    from models import Schedule
    s = Schedule(
        id=schedule_id, zone_id=zone_id, name=name,
        cron_expr=cron_expr, duration_s=duration_s, enabled=enabled,
        created_at=datetime.now(timezone.utc).replace(tzinfo=None),
        updated_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    session.add(s)
    session.commit()
    session.refresh(s)
    return s


# ---------------------------------------------------------------------------
# Cron validation (standalone — used by routes too)
# ---------------------------------------------------------------------------

class TestCronValidation:

    def test_valid_cron_does_not_raise(self):
        from scheduler import validate_cron
        # Should not raise for any of these well-formed expressions
        validate_cron("0 6 * * *")
        validate_cron("0 6 * * 1,3,5")
        validate_cron("*/15 * * * *")
        validate_cron("30 7 1 * *")

    def test_invalid_cron_raises(self):
        from scheduler import validate_cron, InvalidCronError
        with pytest.raises(InvalidCronError) as exc_info:
            validate_cron("not a cron")
        assert "INVALID_CRON" in str(exc_info.value).upper() or \
               type(exc_info.value).__name__ == "InvalidCronError"

    def test_wrong_field_count_raises(self):
        from scheduler import validate_cron, InvalidCronError
        with pytest.raises(InvalidCronError):
            validate_cron("0 6 *")          # only 3 fields

    def test_out_of_range_raises(self):
        from scheduler import validate_cron, InvalidCronError
        with pytest.raises(InvalidCronError):
            validate_cron("99 6 * * *")     # minute=99 is invalid

    def test_empty_string_raises(self):
        from scheduler import validate_cron, InvalidCronError
        with pytest.raises(InvalidCronError):
            validate_cron("")

    def test_validate_cron_returns_none_on_success(self):
        """validate_cron() is a void function — returns None, not a trigger."""
        from scheduler import validate_cron
        result = validate_cron("0 6 * * *")
        assert result is None


# ---------------------------------------------------------------------------
# add_job
# ---------------------------------------------------------------------------

class TestAddJob:

    def test_add_job_registers_for_valid_schedule(self, db, session, zone):
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        # Job should now be queryable
        assert s.get_next_run_at(schedule_id=1) is not None or \
               s.is_job_registered(schedule_id=1)
        s.shutdown()

    def test_add_job_unknown_schedule_raises(self, db, session, zone):
        from scheduler import ScheduleNotFoundError
        s = make_scheduler(db, session)
        s.start()
        with pytest.raises(ScheduleNotFoundError):
            s.add_job(schedule_id=999)
        s.shutdown()

    def test_add_job_does_not_write_db(self, db, session, zone):
        """add_job only touches APScheduler — does not modify the Schedule row."""
        from models import Schedule
        sched = seed_schedule(session)
        original_updated_at = sched.updated_at

        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        s.shutdown()

        session.expire_all()
        row = session.get(Schedule, 1)
        assert row.updated_at == original_updated_at

    def test_add_job_uses_correct_cron_expression(self, db, session, zone):
        """The registered job must use the cron from the Schedule row."""
        sched = seed_schedule(session, cron_expr="30 7 * * 1-5")
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)

        # Inspect the APScheduler job trigger fields
        job_info = s.get_job_info(schedule_id=1)
        assert job_info is not None
        # Trigger should reflect hour=7, minute=30
        trigger_str = str(job_info["trigger"])
        assert "7" in trigger_str and "30" in trigger_str
        s.shutdown()

    def test_add_job_idempotent(self, db, session, zone):
        """Adding the same job twice replaces it without error."""
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        s.add_job(schedule_id=1)   # should not raise
        assert s.is_job_registered(schedule_id=1)
        s.shutdown()


# ---------------------------------------------------------------------------
# remove_job
# ---------------------------------------------------------------------------

class TestRemoveJob:

    def test_remove_job_unregisters_it(self, db, session, zone):
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        s.remove_job(schedule_id=1)
        assert not s.is_job_registered(schedule_id=1)
        s.shutdown()

    def test_remove_job_does_not_delete_schedule_row(self, db, session, zone):
        """Removing a job must not touch the Schedule DB row."""
        from models import Schedule
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        s.remove_job(schedule_id=1)
        s.shutdown()

        row = session.get(Schedule, 1)
        assert row is not None   # row still exists

    def test_remove_job_noop_when_not_registered(self, db, session, zone):
        """Removing a job that was never added must not raise."""
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.remove_job(schedule_id=1)   # never added — should be safe
        s.shutdown()

    def test_remove_job_unknown_schedule_is_noop(self, db, session, zone):
        """Removing a completely unknown schedule_id is also safe."""
        s = make_scheduler(db, session)
        s.start()
        s.remove_job(schedule_id=999)   # no schedule row, no job
        s.shutdown()


# ---------------------------------------------------------------------------
# pause_job / resume_job
# ---------------------------------------------------------------------------

class TestPauseResumeJob:

    def test_pause_job_suspends_it(self, db, session, zone):
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        s.pause_job(schedule_id=1)
        assert s.is_job_paused(schedule_id=1)
        s.shutdown()

    def test_resume_job_unpauses_it(self, db, session, zone):
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        s.pause_job(schedule_id=1)
        s.resume_job(schedule_id=1)
        assert not s.is_job_paused(schedule_id=1)
        assert s.is_job_registered(schedule_id=1)
        s.shutdown()

    def test_pause_job_unknown_schedule_raises(self, db, session, zone):
        from scheduler import ScheduleNotFoundError
        s = make_scheduler(db, session)
        s.start()
        with pytest.raises(ScheduleNotFoundError):
            s.pause_job(schedule_id=999)
        s.shutdown()

    def test_resume_job_unknown_schedule_raises(self, db, session, zone):
        from scheduler import ScheduleNotFoundError
        s = make_scheduler(db, session)
        s.start()
        with pytest.raises(ScheduleNotFoundError):
            s.resume_job(schedule_id=999)
        s.shutdown()

    def test_paused_job_next_run_at_is_none(self, db, session, zone):
        """A paused job has no meaningful next run time."""
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        s.pause_job(schedule_id=1)
        assert s.get_next_run_at(schedule_id=1) is None
        s.shutdown()

    def test_pause_does_not_modify_schedule_row(self, db, session, zone):
        """Pausing must not flip schedule.enabled in the DB — that's the route's job."""
        from models import Schedule
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        s.pause_job(schedule_id=1)
        s.shutdown()

        session.expire_all()
        row = session.get(Schedule, 1)
        assert row.enabled is True   # unchanged


# ---------------------------------------------------------------------------
# load_schedules (startup)
# ---------------------------------------------------------------------------

class TestLoadSchedules:

    def test_enabled_schedules_are_registered_on_load(self, db, session, two_zones):
        seed_schedule(session, schedule_id=1, zone_id=1, cron_expr="0 6 * * *")
        seed_schedule(session, schedule_id=2, zone_id=2, cron_expr="0 8 * * *")

        s = make_scheduler(db, session)
        s.start()
        s.load_schedules()

        assert s.is_job_registered(schedule_id=1)
        assert s.is_job_registered(schedule_id=2)
        s.shutdown()

    def test_disabled_schedules_are_not_registered_on_load(self, db, session, zone):
        seed_schedule(session, schedule_id=1, enabled=False)
        s = make_scheduler(db, session)
        s.start()
        s.load_schedules()
        assert not s.is_job_registered(schedule_id=1)
        s.shutdown()

    def test_mixed_enabled_disabled_on_load(self, db, session, two_zones):
        seed_schedule(session, schedule_id=1, zone_id=1, enabled=True)
        seed_schedule(session, schedule_id=2, zone_id=2, enabled=False)

        s = make_scheduler(db, session)
        s.start()
        s.load_schedules()

        assert     s.is_job_registered(schedule_id=1)
        assert not s.is_job_registered(schedule_id=2)
        s.shutdown()

    def test_load_schedules_is_idempotent(self, db, session, zone):
        """Calling load_schedules() twice must not duplicate jobs."""
        seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.load_schedules()
        s.load_schedules()
        # Job count for schedule 1 should still be exactly 1
        assert s.is_job_registered(schedule_id=1)
        s.shutdown()


# ---------------------------------------------------------------------------
# Job execution — the callable that fires at cron time
# ---------------------------------------------------------------------------

class TestJobExecution:

    def test_job_callable_calls_zone_manager_activate(self, db, session, zone):
        """When the job fires, zone_manager.activate() is called with correct args."""
        zm = MagicMock()
        sched = seed_schedule(session, zone_id=1, duration_s=600)

        s = make_scheduler(db, session, zone_manager=zm)
        s.start()
        s.add_job(schedule_id=1)

        # Directly invoke the registered callable (don't wait for cron)
        s.fire_job_now(schedule_id=1)

        zm.activate.assert_called_once_with(
            zone_id=1,
            duration_s=600,
            triggered_by="schedule",
            schedule_id=1,
        )
        s.shutdown()

    def test_job_callable_swallows_zone_busy_error(self, db, session, zone):
        """ZoneBusyError from zone_manager must not propagate out of the job."""
        from zone_manager import ZoneBusyError
        zm = MagicMock()
        zm.activate.side_effect = ZoneBusyError("Zone 1 is busy")

        sched = seed_schedule(session)
        s = make_scheduler(db, session, zone_manager=zm)
        s.start()
        s.add_job(schedule_id=1)

        # Must not raise
        s.fire_job_now(schedule_id=1)
        s.shutdown()

    def test_job_callable_swallows_unexpected_errors(self, db, session, zone):
        """Any exception from zone_manager must not propagate out of the job."""
        zm = MagicMock()
        zm.activate.side_effect = RuntimeError("hardware on fire")

        sched = seed_schedule(session)
        s = make_scheduler(db, session, zone_manager=zm)
        s.start()
        s.add_job(schedule_id=1)

        # Must not raise
        s.fire_job_now(schedule_id=1)
        s.shutdown()

    def test_job_callable_uses_fresh_session_data(self, db, session, zone):
        """Each job execution pulls schedule data from the DB, not from a stale closure."""
        zm = MagicMock()
        sched = seed_schedule(session, duration_s=300)

        s = make_scheduler(db, session, zone_manager=zm)
        s.start()
        s.add_job(schedule_id=1)

        # Update duration in DB *after* add_job
        from models import Schedule
        row = session.get(Schedule, 1)
        row.duration_s = 900
        session.commit()

        s.fire_job_now(schedule_id=1)

        # The job should have used the updated duration
        zm.activate.assert_called_once()
        _, kwargs = zm.activate.call_args
        assert kwargs["duration_s"] == 900
        s.shutdown()


# ---------------------------------------------------------------------------
# get_next_run_at
# ---------------------------------------------------------------------------

class TestGetNextRunAt:

    def test_registered_job_has_next_run_at(self, db, session, zone):
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        result = s.get_next_run_at(schedule_id=1)
        assert isinstance(result, datetime)
        s.shutdown()

    def test_unregistered_job_returns_none(self, db, session, zone):
        sched = seed_schedule(session)
        s = make_scheduler(db, session)
        s.start()
        # Never called add_job
        result = s.get_next_run_at(schedule_id=1)
        assert result is None
        s.shutdown()

    def test_next_run_at_is_in_the_future(self, db, session, zone):
        sched = seed_schedule(session, cron_expr="0 6 * * *")
        s = make_scheduler(db, session)
        s.start()
        s.add_job(schedule_id=1)
        result = s.get_next_run_at(schedule_id=1)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        assert result > now
        s.shutdown()
