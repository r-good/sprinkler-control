"""
Scheduler — wraps APScheduler to manage irrigation cron jobs.

Each Schedule row in the database maps 1:1 to an APScheduler job.
Job IDs follow the convention "schedule_<id>" so they're stable across restarts.

This layer:
  - Validates cron expressions (via validate_cron) before touching DB or APScheduler
  - Delegates all zone activation to ZoneManager — no GPIO access here
  - Swallows ZoneBusyError (and all other errors) inside job callables so a
    missed run never kills APScheduler's worker thread

Raises:
  InvalidCronError        — bad cron string (code: INVALID_CRON)
  ScheduleNotFoundError   — unknown schedule_id (code: SCHEDULE_NOT_FOUND)
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session

from models import Schedule

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Custom exceptions
# ---------------------------------------------------------------------------

class SchedulerError(Exception):
    code: str = "SCHEDULER_ERROR"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class InvalidCronError(SchedulerError):
    code = "INVALID_CRON"


class ScheduleNotFoundError(SchedulerError):
    code = "SCHEDULE_NOT_FOUND"


# ---------------------------------------------------------------------------
# Standalone cron validator (used by routes too)
# ---------------------------------------------------------------------------

def validate_cron(cron_expr: str) -> None:
    """
    Validate a 5-field cron expression.
    Raises InvalidCronError if the expression is malformed or out of range.
    Returns None on success.
    """
    try:
        CronTrigger.from_crontab(cron_expr)
    except Exception as exc:
        raise InvalidCronError(
            f"Invalid cron expression {cron_expr!r}: {exc}"
        ) from exc


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

_JOB_ID_PREFIX = "schedule_"


class Scheduler:
    """
    Manages APScheduler cron jobs for irrigation schedules.

    Parameters
    ----------
    session : sqlalchemy.orm.Session
        Database session for reading Schedule rows.
    zone_manager : ZoneManager
        Called when a job fires — the only path to zone activation.
    job_store : str
        "memory"  → MemoryJobStore (tests)
        "sqlalchemy" → SQLAlchemyJobStore (production, persists across reboots)
    """

    def __init__(
        self,
        session: Session,
        zone_manager,
        job_store: str = "sqlalchemy",
    ) -> None:
        self._session    = session
        self._zone_manager = zone_manager
        self._job_funcs: dict[int, callable] = {}   # schedule_id → callable

        job_stores = self._build_job_stores(job_store)
        self._scheduler = BackgroundScheduler(
            jobstores=job_stores,
            timezone="UTC",
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._scheduler.running

    def start(self) -> None:
        if not self._scheduler.running:
            self._scheduler.start()

    def shutdown(self, wait: bool = False) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=wait)

    # ------------------------------------------------------------------
    # Job CRUD
    # ------------------------------------------------------------------

    def add_job(self, schedule_id: int) -> None:
        """
        Register an APScheduler cron job for an existing Schedule row.
        Uses replace_existing=True so calling add_job twice is safe.
        Does NOT modify the Schedule DB row.
        """
        row = self._session.get(Schedule, schedule_id)
        if row is None:
            raise ScheduleNotFoundError(
                f"Schedule {schedule_id} does not exist."
            )

        validate_cron(row.cron_expr)   # raises InvalidCronError if bad
        trigger = CronTrigger.from_crontab(row.cron_expr, timezone="UTC")
        func    = self._make_job_func(schedule_id)

        self._scheduler.add_job(
            func=func,
            trigger=trigger,
            id=_job_id(schedule_id),
            replace_existing=True,
            misfire_grace_time=60,
        )
        self._job_funcs[schedule_id] = func

    def remove_job(self, schedule_id: int) -> None:
        """
        Remove the APScheduler job for a schedule.
        Safe no-op if the job was never registered or schedule doesn't exist.
        Does NOT delete the Schedule DB row.
        """
        jid = _job_id(schedule_id)
        if self._scheduler.get_job(jid) is not None:
            self._scheduler.remove_job(jid)
        self._job_funcs.pop(schedule_id, None)

    def pause_job(self, schedule_id: int) -> None:
        """
        Suspend a job without removing it.
        Raises ScheduleNotFoundError if the schedule row doesn't exist.
        """
        self._require_schedule(schedule_id)
        jid = _job_id(schedule_id)
        if self._scheduler.get_job(jid) is not None:
            self._scheduler.pause_job(jid)

    def resume_job(self, schedule_id: int) -> None:
        """
        Resume a paused job.
        Raises ScheduleNotFoundError if the schedule row doesn't exist.
        """
        self._require_schedule(schedule_id)
        jid = _job_id(schedule_id)
        if self._scheduler.get_job(jid) is not None:
            self._scheduler.resume_job(jid)

    def load_schedules(self) -> int:
        """
        Register jobs for all *enabled* Schedule rows in the DB.
        Disabled schedules are skipped.
        Called once at startup after the scheduler is started.
        Returns the number of jobs registered.
        """
        rows = self._session.query(Schedule).filter(Schedule.enabled == True).all()
        count = 0
        for row in rows:
            try:
                self.add_job(row.id)
                count += 1
            except Exception as exc:
                logger.warning("Could not register schedule %s: %s", row.id, exc)
        return count

    # ------------------------------------------------------------------
    # Query helpers
    # ------------------------------------------------------------------

    def is_job_registered(self, schedule_id: int) -> bool:
        return self._scheduler.get_job(_job_id(schedule_id)) is not None

    def is_job_paused(self, schedule_id: int) -> bool:
        """A paused APScheduler job has next_run_time=None."""
        job = self._scheduler.get_job(_job_id(schedule_id))
        return job is not None and job.next_run_time is None

    def get_next_run_at(self, schedule_id: int) -> Optional[datetime]:
        """
        Return the next scheduled fire time as a naive UTC datetime,
        or None if the job is not registered or is paused.
        """
        job = self._scheduler.get_job(_job_id(schedule_id))
        if job is None or job.next_run_time is None:
            return None
        return job.next_run_time.replace(tzinfo=None)

    def get_job_info(self, schedule_id: int) -> Optional[dict]:
        """Return raw APScheduler job metadata for inspection (primarily used in tests)."""
        job = self._scheduler.get_job(_job_id(schedule_id))
        if job is None:
            return None
        return {
            "trigger":       job.trigger,
            "next_run_time": job.next_run_time,
            "id":            job.id,
        }

    # ------------------------------------------------------------------
    # Test helper
    # ------------------------------------------------------------------

    def fire_job_now(self, schedule_id: int) -> None:
        """
        Directly invoke the callable registered for a job.
        Only for use in tests — bypasses APScheduler's cron trigger entirely.
        """
        func = self._job_funcs.get(schedule_id)
        if func is not None:
            func()

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _make_job_func(self, schedule_id: int) -> callable:
        """
        Return a callable that reads fresh schedule data from the DB and
        calls zone_manager.activate().

        All exceptions are caught and logged — nothing propagates to the
        APScheduler worker thread.
        """
        def _run() -> None:
            try:
                # Re-read from DB every time so stale closures can't bite us
                self._session.expire_all()
                row = self._session.get(Schedule, schedule_id)
                if row is None:
                    logger.warning("Schedule %s not found at execution time", schedule_id)
                    return
                if not row.enabled:
                    logger.info("Schedule %s is disabled — skipping", schedule_id)
                    return

                self._zone_manager.activate(
                    zone_id=schedule_id and row.zone_id,   # read fresh
                    duration_s=row.duration_s,
                    triggered_by="schedule",
                    schedule_id=schedule_id,
                )
            except Exception as exc:
                # ZoneBusyError is expected (another zone running) — just log.
                # Any other error must also not propagate or APScheduler dies.
                logger.warning(
                    "Schedule %s job suppressed exception: %s: %s",
                    schedule_id, type(exc).__name__, exc,
                )

        return _run

    def _require_schedule(self, schedule_id: int) -> Schedule:
        """Load a schedule row or raise ScheduleNotFoundError."""
        row = self._session.get(Schedule, schedule_id)
        if row is None:
            raise ScheduleNotFoundError(
                f"Schedule {schedule_id} does not exist."
            )
        return row

    def _build_job_stores(self, job_store: str) -> dict:
        if job_store == "memory":
            return {"default": MemoryJobStore()}

        # Production: SQLAlchemy job store sharing the app's DB
        from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
        import config
        return {"default": SQLAlchemyJobStore(url=config.DATABASE_URL)}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _job_id(schedule_id: int) -> str:
    return f"{_JOB_ID_PREFIX}{schedule_id}"
