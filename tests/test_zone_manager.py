"""
Tests for zone_manager.py — the core safety layer.

Written BEFORE implementation. These tests define the contract:

Safety rules (must NEVER be violated):
  1. Only one zone active at a time
  2. Disabled zones cannot be activated
  3. duration_s cannot exceed the zone's max_duration_s
  4. All paths to GPIO go through ZoneManager — no bypass

Activation behaviour:
  - activate() creates a RunLog row with status="running"
  - activate() records start time and zone identity
  - get_active_zone() reflects state immediately after activate()
  - Successful activation returns a run_log id

Deactivation behaviour:
  - deactivate() sets status="completed" and fills ended_at / actual_duration_s
  - deactivate() clears the in-memory active zone
  - Calling deactivate() when nothing is active is a safe no-op (returns None)

Startup cleanup:
  - Any RunLog rows with status="running" on startup are marked "interrupted"
  - All GPIO pins are set LOW (safe state) during cleanup

Error taxonomy (these must be distinct exception types or carry a code):
  - ZoneBusyError     — another zone already active
  - ZoneDisabledError — zone.enabled is False
  - ZoneNotFoundError — zone_id does not exist in DB
  - DurationError     — requested duration exceeds zone max
"""
import pytest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

# conftest seeds the DB and forces MOCK_GPIO=1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_zone_manager(db, session):
    """Import ZoneManager and return a fresh instance with the test DB session."""
    import importlib, zone_manager as zm_mod
    importlib.reload(zm_mod)
    return zm_mod.ZoneManager(session=session)


# ---------------------------------------------------------------------------
# Safety rule 1: one zone at a time
# ---------------------------------------------------------------------------

class TestOneZoneAtATime:

    def test_activate_first_zone_succeeds(self, db, session, zone):
        zm = make_zone_manager(db, session)
        result = zm.activate(zone_id=1, duration_s=60)
        assert result is not None   # returns run_log id or run_log object

    def test_activating_second_zone_while_one_is_running_raises(self, db, session, two_zones):
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=60)
        with pytest.raises(Exception) as exc_info:
            zm.activate(zone_id=2, duration_s=60)
        # Must carry a machine-readable code the API can convert to 409
        assert "ZONE_BUSY" in str(exc_info.value).upper() or \
               type(exc_info.value).__name__ == "ZoneBusyError"

    def test_after_deactivate_second_zone_can_activate(self, db, session, two_zones):
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=60)
        zm.deactivate()
        # Should not raise
        zm.activate(zone_id=2, duration_s=60)
        active = zm.get_active_zone()
        assert active["zone_id"] == 2

    def test_same_zone_cannot_activate_twice(self, db, session, zone):
        """Trying to re-activate the already-running zone is also a ZONE_BUSY."""
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=60)
        with pytest.raises(Exception) as exc_info:
            zm.activate(zone_id=1, duration_s=60)
        assert "ZONE_BUSY" in str(exc_info.value).upper() or \
               type(exc_info.value).__name__ == "ZoneBusyError"


# ---------------------------------------------------------------------------
# Safety rule 2: disabled zones rejected
# ---------------------------------------------------------------------------

class TestDisabledZoneRejection:

    def test_activating_disabled_zone_raises(self, db, session, zone_disabled):
        zm = make_zone_manager(db, session)
        with pytest.raises(Exception) as exc_info:
            zm.activate(zone_id=2, duration_s=60)
        assert "ZONE_DISABLED" in str(exc_info.value).upper() or \
               type(exc_info.value).__name__ == "ZoneDisabledError"

    def test_disabled_zone_rejection_does_not_pollute_state(self, db, session, zone, zone_disabled):
        """Rejected activation of disabled zone must not set anything as active."""
        zm = make_zone_manager(db, session)
        try:
            zm.activate(zone_id=2, duration_s=60)
        except Exception:
            pass
        assert zm.get_active_zone() is None

    def test_disabled_zone_rejection_creates_no_run_log(self, db, session, zone_disabled):
        """A rejected activation must not write a RunLog row."""
        from models import RunLog
        zm = make_zone_manager(db, session)
        try:
            zm.activate(zone_id=2, duration_s=60)
        except Exception:
            pass
        count = session.query(RunLog).count()
        assert count == 0


# ---------------------------------------------------------------------------
# Safety rule 3: duration cap enforced
# ---------------------------------------------------------------------------

class TestDurationCap:

    def test_duration_exceeding_zone_max_raises(self, db, session, zone):
        """zone.max_duration_s=1800; requesting 1801 must be rejected."""
        zm = make_zone_manager(db, session)
        with pytest.raises(Exception) as exc_info:
            zm.activate(zone_id=1, duration_s=1801)
        assert "DURATION" in str(exc_info.value).upper() or \
               type(exc_info.value).__name__ == "DurationError"

    def test_duration_at_exact_max_is_allowed(self, db, session, zone):
        """Requesting exactly max_duration_s must succeed."""
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=1800)   # should not raise
        assert zm.get_active_zone() is not None

    def test_duration_zero_is_rejected(self, db, session, zone):
        """Zero-second activations are nonsensical and must be rejected."""
        zm = make_zone_manager(db, session)
        with pytest.raises(Exception):
            zm.activate(zone_id=1, duration_s=0)

    def test_negative_duration_is_rejected(self, db, session, zone):
        zm = make_zone_manager(db, session)
        with pytest.raises(Exception):
            zm.activate(zone_id=1, duration_s=-10)

    def test_duration_rejection_creates_no_run_log(self, db, session, zone):
        from models import RunLog
        zm = make_zone_manager(db, session)
        try:
            zm.activate(zone_id=1, duration_s=9999)
        except Exception:
            pass
        assert session.query(RunLog).count() == 0


# ---------------------------------------------------------------------------
# Safety rule 4: zone not found
# ---------------------------------------------------------------------------

class TestZoneNotFound:

    def test_activating_nonexistent_zone_raises(self, db, session, zone):
        zm = make_zone_manager(db, session)
        with pytest.raises(Exception) as exc_info:
            zm.activate(zone_id=999, duration_s=60)
        assert "NOT_FOUND" in str(exc_info.value).upper() or \
               type(exc_info.value).__name__ == "ZoneNotFoundError"


# ---------------------------------------------------------------------------
# Activation: RunLog creation
# ---------------------------------------------------------------------------

class TestRunLogOnActivation:

    def test_activate_creates_run_log_row(self, db, session, zone):
        from models import RunLog
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=60)
        logs = session.query(RunLog).all()
        assert len(logs) == 1

    def test_run_log_has_correct_fields_on_activate(self, db, session, zone):
        from models import RunLog
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=60, triggered_by="manual")
        log = session.query(RunLog).one()
        assert log.zone_id == 1
        assert log.status == "running"
        assert log.triggered_by == "manual"
        assert log.started_at is not None
        assert log.ended_at is None          # still running

    def test_run_log_triggered_by_program(self, db, session, zone):
        from models import RunLog, Program, ProgramZone
        # Create a minimal program row
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        p = Program(name="Dawn run", cron_expr="0 5 * * *",
                    enabled=True, created_at=now, updated_at=now)
        session.add(p)
        session.flush()
        session.add(ProgramZone(program_id=p.id, zone_id=1, duration_s=300, position=0))
        session.commit()
        session.refresh(p)

        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=300, triggered_by="program", program_id=p.id)
        log = session.query(RunLog).one()
        assert log.triggered_by == "program"
        assert log.program_id == p.id


# ---------------------------------------------------------------------------
# Deactivation
# ---------------------------------------------------------------------------

class TestDeactivation:

    def test_deactivate_updates_run_log_to_completed(self, db, session, zone):
        from models import RunLog
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=60)
        zm.deactivate()
        log = session.query(RunLog).one()
        assert log.status == "completed"
        assert log.ended_at is not None

    def test_deactivate_records_actual_duration(self, db, session, zone):
        """actual_duration_s must be >= 0 and populated after deactivation."""
        from models import RunLog
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=60)
        zm.deactivate()
        log = session.query(RunLog).one()
        assert log.actual_duration_s is not None
        assert log.actual_duration_s >= 0

    def test_deactivate_clears_active_zone(self, db, session, zone):
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=60)
        zm.deactivate()
        assert zm.get_active_zone() is None

    def test_deactivate_with_no_active_zone_is_noop(self, db, session, zone):
        """Calling deactivate when nothing is running must not raise."""
        zm = make_zone_manager(db, session)
        result = zm.deactivate()   # nothing running
        assert result is None

    def test_deactivate_noop_creates_no_run_log(self, db, session, zone):
        from models import RunLog
        zm = make_zone_manager(db, session)
        zm.deactivate()
        assert session.query(RunLog).count() == 0


# ---------------------------------------------------------------------------
# get_active_zone
# ---------------------------------------------------------------------------

class TestGetActiveZone:

    def test_returns_none_when_nothing_active(self, db, session, zone):
        zm = make_zone_manager(db, session)
        assert zm.get_active_zone() is None

    def test_returns_correct_info_when_active(self, db, session, zone):
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=300)
        info = zm.get_active_zone()
        assert info is not None
        assert info["zone_id"] == 1
        assert info["zone_name"] == "Front lawn"
        assert "started_at" in info
        assert "elapsed_s" in info
        assert "remaining_s" in info

    def test_elapsed_and_remaining_are_non_negative(self, db, session, zone):
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=300)
        info = zm.get_active_zone()
        assert info["elapsed_s"] >= 0
        assert info["remaining_s"] >= 0

    def test_elapsed_plus_remaining_approximately_equals_duration(self, db, session, zone):
        """elapsed + remaining should sum to approximately the requested duration."""
        zm = make_zone_manager(db, session)
        zm.activate(zone_id=1, duration_s=300)
        info = zm.get_active_zone()
        total = info["elapsed_s"] + info["remaining_s"]
        # Allow 2s tolerance for test execution time
        assert abs(total - 300) <= 2


# ---------------------------------------------------------------------------
# Startup cleanup
# ---------------------------------------------------------------------------

class TestStartupCleanup:

    def test_cleanup_marks_zombie_runs_as_interrupted(self, db, session, zone):
        """Simulate runs that were 'running' when the process died."""
        from models import RunLog
        zombie = RunLog(
            zone_id=1, triggered_by="manual",
            started_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1),
            ended_at=None, status="running"
        )
        session.add(zombie)
        session.commit()

        import importlib, zone_manager as zm_mod
        importlib.reload(zm_mod)
        zm = zm_mod.ZoneManager(session=session)
        zm.startup_cleanup()

        session.expire_all()
        log = session.query(RunLog).one()
        assert log.status == "interrupted"
        assert log.ended_at is not None

    def test_cleanup_does_not_touch_completed_runs(self, db, session, zone):
        from models import RunLog
        completed = RunLog(
            zone_id=1, triggered_by="manual",
            started_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=1),
            ended_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=30),
            actual_duration_s=1800,
            status="completed"
        )
        session.add(completed)
        session.commit()

        import importlib, zone_manager as zm_mod
        importlib.reload(zm_mod)
        zm = zm_mod.ZoneManager(session=session)
        zm.startup_cleanup()

        session.expire_all()
        log = session.query(RunLog).one()
        assert log.status == "completed"   # unchanged

    def test_cleanup_multiple_zombies(self, db, session, two_zones):
        from models import RunLog
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for zone_id in [1, 2]:
            session.add(RunLog(
                zone_id=zone_id, triggered_by="schedule",
                started_at=now - timedelta(hours=1),
                ended_at=None, status="running"
            ))
        session.commit()

        import importlib, zone_manager as zm_mod
        importlib.reload(zm_mod)
        zm = zm_mod.ZoneManager(session=session)
        zm.startup_cleanup()

        session.expire_all()
        logs = session.query(RunLog).all()
        assert all(l.status == "interrupted" for l in logs)
        assert all(l.ended_at is not None for l in logs)


# ---------------------------------------------------------------------------
# GPIO interaction (via mock)
# ---------------------------------------------------------------------------

class TestGpioInteraction:

    def test_activate_calls_gpio_activate(self, db, session, zone):
        """ZoneManager must call gpio.activate() when a zone starts."""
        import importlib, zone_manager as zm_mod
        importlib.reload(zm_mod)
        zm = zm_mod.ZoneManager(session=session)

        zm.activate(zone_id=1, duration_s=60)
        calls = zm.gpio.get_call_log()
        assert any(c["action"] == "activate" and c["zone_id"] == 1 for c in calls)

    def test_deactivate_calls_gpio_deactivate(self, db, session, zone):
        import importlib, zone_manager as zm_mod
        importlib.reload(zm_mod)
        zm = zm_mod.ZoneManager(session=session)

        zm.activate(zone_id=1, duration_s=60)
        zm.deactivate()
        calls = zm.gpio.get_call_log()
        assert any(c["action"] == "deactivate" and c["zone_id"] == 1 for c in calls)

    def test_startup_cleanup_calls_all_off(self, db, session, zone):
        import importlib, zone_manager as zm_mod
        importlib.reload(zm_mod)
        zm = zm_mod.ZoneManager(session=session)

        from models import RunLog
        session.add(RunLog(
            zone_id=1, triggered_by="manual",
            started_at=datetime.now(timezone.utc).replace(tzinfo=None),
            ended_at=None, status="running"
        ))
        session.commit()
        zm.startup_cleanup()
        calls = zm.gpio.get_call_log()
        assert any(c["action"] == "all_off" for c in calls)

# ---------------------------------------------------------------------------
# Auto-off: zone deactivates automatically after duration_s
# ---------------------------------------------------------------------------

class TestAutoOff:
    """
    The ZoneManager must schedule a timer on manual activate() that calls
    deactivate() after duration_s seconds.  ProgramRunner passes
    schedule_auto_off=False and manages its own timing via APScheduler.
    """

    def _make_zm_with_capturing_timer(self, session):
        """
        Return (zm, captured_timers) where captured_timers accumulates every
        CapturingTimer instance created so tests can fire them manually.
        """
        import importlib
        import zone_manager as zm_mod
        importlib.reload(zm_mod)

        captured = []

        class CapturingTimer:
            def __init__(self, delay, fn):
                self.delay = delay
                self.fn    = fn
                self.cancelled = False
                captured.append(self)

            def start(self):   pass
            def cancel(self):  self.cancelled = True

        zm_mod.threading.Timer = CapturingTimer
        zm = zm_mod.ZoneManager(session=session)
        return zm, captured

    # ── Timer is created on activate ──────────────────────────────────────

    def test_timer_created_on_activate(self, db, session, zone):
        zm, captured = self._make_zm_with_capturing_timer(session)
        zm.activate(zone_id=1, duration_s=60)
        assert len(captured) == 1

    def test_timer_delay_matches_duration(self, db, session, zone):
        zm, captured = self._make_zm_with_capturing_timer(session)
        zm.activate(zone_id=1, duration_s=300)
        assert captured[0].delay == 300

    # ── Timer callback deactivates the zone ───────────────────────────────

    def test_auto_off_clears_active_zone(self, db, session, zone):
        zm, captured = self._make_zm_with_capturing_timer(session)
        zm.activate(zone_id=1, duration_s=60)
        captured[0].fn()          # simulate timer firing
        assert zm.get_active_zone() is None

    def test_auto_off_marks_run_log_completed(self, db, session, zone):
        from models import RunLog
        zm, captured = self._make_zm_with_capturing_timer(session)
        zm.activate(zone_id=1, duration_s=60)
        captured[0].fn()
        log = session.query(RunLog).one()
        assert log.status == "completed"
        assert log.ended_at is not None

    def test_auto_off_calls_gpio_deactivate(self, db, session, zone):
        zm, captured = self._make_zm_with_capturing_timer(session)
        zm.activate(zone_id=1, duration_s=60)
        captured[0].fn()
        calls = zm.gpio.get_call_log()
        assert any(c["action"] == "deactivate" and c["zone_id"] == 1 for c in calls)

    # ── Manual deactivate cancels the pending timer ───────────────────────

    def test_manual_deactivate_cancels_timer(self, db, session, zone):
        zm, captured = self._make_zm_with_capturing_timer(session)
        zm.activate(zone_id=1, duration_s=60)
        zm.deactivate()
        assert captured[0].cancelled

    def test_timer_not_created_when_schedule_auto_off_false(self, db, session, zone):
        zm, captured = self._make_zm_with_capturing_timer(session)
        zm.activate(zone_id=1, duration_s=60, schedule_auto_off=False)
        assert len(captured) == 0

    def test_deactivate_after_auto_off_is_safe_noop(self, db, session, zone):
        """If timer already fired, a subsequent manual deactivate must not raise."""
        zm, captured = self._make_zm_with_capturing_timer(session)
        zm.activate(zone_id=1, duration_s=60)
        captured[0].fn()          # auto-off fires
        result = zm.deactivate()  # nothing active now
        assert result is None