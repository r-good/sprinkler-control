"""
Tests for scheduler.py

The scheduler now manages Program cron jobs, firing program_runner.start().
All schedule_id references replaced with program_id.
"""

import pytest
from datetime import datetime, timezone
from unittest.mock import MagicMock


# ─── Helpers ─────────────────────────────────────────────────────────────────


def make_scheduler(db, session, program_runner=None):
    from scheduler import Scheduler

    pr = program_runner or MagicMock()
    sched = Scheduler(session=session, program_runner=pr, job_store="memory")
    sched.start()
    return sched


def seed_program(
    session,
    *,
    program_id=1,
    name="Dawn run",
    cron_expr="0 6 * * *",
    duration_s=600,
    enabled=True
):
    from models import Program, ProgramZone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    p = Program(
        id=program_id,
        name=name,
        cron_expr=cron_expr,
        enabled=enabled,
        created_at=now,
        updated_at=now,
    )
    session.add(p)
    session.flush()
    session.add(
        ProgramZone(program_id=program_id, zone_id=1, duration_s=duration_s, position=0)
    )
    session.commit()
    session.refresh(p)
    return p


# ─── Cron validation ─────────────────────────────────────────────────────────


class TestCronValidation:

    def test_valid_cron_does_not_raise(self):
        from scheduler import validate_cron

        validate_cron("0 6 * * *")
        validate_cron("0 6 * * 1,3,5")
        validate_cron("*/15 * * * *")
        validate_cron("30 7 1 * *")

    def test_invalid_cron_raises(self):
        from scheduler import validate_cron, InvalidCronError

        with pytest.raises(InvalidCronError):
            validate_cron("not a cron")

    def test_wrong_field_count_raises(self):
        from scheduler import validate_cron, InvalidCronError

        with pytest.raises(InvalidCronError):
            validate_cron("0 6 *")

    def test_out_of_range_raises(self):
        from scheduler import validate_cron, InvalidCronError

        with pytest.raises(InvalidCronError):
            validate_cron("99 6 * * *")

    def test_empty_string_raises(self):
        from scheduler import validate_cron, InvalidCronError

        with pytest.raises(InvalidCronError):
            validate_cron("")

    def test_returns_none_on_success(self):
        from scheduler import validate_cron

        assert validate_cron("0 6 * * *") is None


# ─── add_job ─────────────────────────────────────────────────────────────────


class TestAddJob:

    def test_add_job_registers_for_valid_program(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        assert s.is_job_registered(program_id=1)
        s.shutdown()

    def test_add_job_unknown_program_raises(self, db, session, zone):
        from scheduler import ProgramNotFoundError

        s = make_scheduler(db, session)
        with pytest.raises(ProgramNotFoundError):
            s.add_job(program_id=999)
        s.shutdown()

    def test_add_job_does_not_write_db(self, db, session, zone):
        from models import Program

        p = seed_program(session)
        orig_updated = p.updated_at
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        s.shutdown()
        session.expire_all()
        assert session.get(Program, 1).updated_at == orig_updated

    def test_add_job_uses_correct_cron_expression(self, db, session, zone):
        seed_program(session, cron_expr="30 7 * * 1-5")
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        info = s.get_job_info(program_id=1)
        assert "7" in str(info["trigger"]) and "30" in str(info["trigger"])
        s.shutdown()

    def test_add_job_idempotent(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        s.add_job(program_id=1)
        assert s.is_job_registered(program_id=1)
        s.shutdown()


# ─── remove_job ──────────────────────────────────────────────────────────────


class TestRemoveJob:

    def test_remove_job_unregisters_it(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        s.remove_job(program_id=1)
        assert not s.is_job_registered(program_id=1)
        s.shutdown()

    def test_remove_job_does_not_delete_program_row(self, db, session, zone):
        from models import Program

        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        s.remove_job(program_id=1)
        s.shutdown()
        assert session.get(Program, 1) is not None

    def test_remove_job_noop_when_not_registered(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.remove_job(program_id=1)  # never added
        s.shutdown()

    def test_remove_job_unknown_program_is_noop(self, db, session):
        s = make_scheduler(db, session)
        s.remove_job(program_id=999)
        s.shutdown()


# ─── pause / resume ───────────────────────────────────────────────────────────


class TestPauseResumeJob:

    def test_pause_job_suspends_it(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        s.pause_job(program_id=1)
        assert s.is_job_paused(program_id=1)
        s.shutdown()

    def test_resume_job_unpauses_it(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        s.pause_job(program_id=1)
        s.resume_job(program_id=1)
        assert not s.is_job_paused(program_id=1)
        s.shutdown()

    def test_pause_job_unknown_program_raises(self, db, session):
        from scheduler import ProgramNotFoundError

        s = make_scheduler(db, session)
        with pytest.raises(ProgramNotFoundError):
            s.pause_job(program_id=999)
        s.shutdown()

    def test_resume_job_unknown_program_raises(self, db, session):
        from scheduler import ProgramNotFoundError

        s = make_scheduler(db, session)
        with pytest.raises(ProgramNotFoundError):
            s.resume_job(program_id=999)
        s.shutdown()

    def test_paused_job_next_run_at_is_none(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        s.pause_job(program_id=1)
        assert s.get_next_run_at(program_id=1) is None
        s.shutdown()

    def test_pause_does_not_modify_program_row(self, db, session, zone):
        from models import Program

        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        s.pause_job(program_id=1)
        s.shutdown()
        session.expire_all()
        assert session.get(Program, 1).enabled is True


# ─── load_programs ────────────────────────────────────────────────────────────


class TestLoadPrograms:

    def test_enabled_programs_registered_on_load(self, db, session, two_zones):
        seed_program(session, program_id=1)
        seed_program(session, program_id=2, cron_expr="0 8 * * *")
        s = make_scheduler(db, session)
        s.load_programs()
        assert s.is_job_registered(program_id=1)
        assert s.is_job_registered(program_id=2)
        s.shutdown()

    def test_disabled_programs_not_registered(self, db, session, zone):
        seed_program(session, enabled=False)
        s = make_scheduler(db, session)
        s.load_programs()
        assert not s.is_job_registered(program_id=1)
        s.shutdown()

    def test_mixed_enabled_disabled(self, db, session, two_zones):
        seed_program(session, program_id=1, enabled=True)
        seed_program(session, program_id=2, cron_expr="0 8 * * *", enabled=False)
        s = make_scheduler(db, session)
        s.load_programs()
        assert s.is_job_registered(program_id=1)
        assert not s.is_job_registered(program_id=2)
        s.shutdown()

    def test_load_programs_idempotent(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.load_programs()
        s.load_programs()
        assert s.is_job_registered(program_id=1)
        s.shutdown()

    def test_load_programs_returns_correct_count(self, db, session, two_zones):
        """load_programs() must return the exact number of jobs successfully
        registered.  A count of 0 for enabled programs means registration is
        silently failing (e.g. a job-store serialization error caught by the
        internal try/except)."""
        seed_program(session, program_id=1)
        seed_program(session, program_id=2, cron_expr="0 8 * * *")
        seed_program(session, program_id=3, enabled=False)
        s = make_scheduler(db, session)
        count = s.load_programs()
        assert count == 2  # only the two enabled ones; disabled is not an error
        s.shutdown()

    def test_load_programs_jobs_are_callable(self, db, session, zone):
        """Jobs registered by load_programs() must be end-to-end callable:
        load → fire → program_runner.start() is invoked.

        This is the regression test for the APScheduler job-store pickling bug.
        When closures couldn't be pickled, load_programs() swallowed the error
        and returned a count of 0, leaving _job_funcs empty so fire_job_now()
        was a silent no-op and the scheduler never ran anything."""
        pr = MagicMock()
        seed_program(session)
        s = make_scheduler(db, session, program_runner=pr)

        count = s.load_programs()
        assert (
            count == 1
        ), "load_programs() returned 0 — job registration is silently failing"

        s.fire_job_now(program_id=1)
        pr.start.assert_called_once_with(program_id=1)
        s.shutdown()


# ─── Job execution ────────────────────────────────────────────────────────────


class TestJobExecution:

    def test_job_calls_program_runner_start(self, db, session, zone):
        pr = MagicMock()
        seed_program(session)
        s = make_scheduler(db, session, program_runner=pr)
        s.add_job(program_id=1)
        s.fire_job_now(program_id=1)
        pr.start.assert_called_once_with(program_id=1)
        s.shutdown()

    def test_job_swallows_busy_error(self, db, session, zone):
        from program_runner import ProgramBusyError

        pr = MagicMock()
        pr.start.side_effect = ProgramBusyError("busy")
        seed_program(session)
        s = make_scheduler(db, session, program_runner=pr)
        s.add_job(program_id=1)
        s.fire_job_now(program_id=1)  # must not raise
        s.shutdown()

    def test_job_swallows_unexpected_errors(self, db, session, zone):
        pr = MagicMock()
        pr.start.side_effect = RuntimeError("hardware on fire")
        seed_program(session)
        s = make_scheduler(db, session, program_runner=pr)
        s.add_job(program_id=1)
        s.fire_job_now(program_id=1)  # must not raise
        s.shutdown()


# ─── get_next_run_at ──────────────────────────────────────────────────────────


class TestGetNextRunAt:

    def test_registered_job_has_next_run_at(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        assert isinstance(s.get_next_run_at(program_id=1), datetime)
        s.shutdown()

    def test_unregistered_returns_none(self, db, session, zone):
        seed_program(session)
        s = make_scheduler(db, session)
        assert s.get_next_run_at(program_id=1) is None
        s.shutdown()

    def test_next_run_at_is_future(self, db, session, zone):
        from datetime import timezone as tz

        seed_program(session, cron_expr="0 6 * * *")
        s = make_scheduler(db, session)
        s.add_job(program_id=1)
        result = s.get_next_run_at(program_id=1)
        assert result > datetime.now(tz.utc).replace(tzinfo=None)
        s.shutdown()
