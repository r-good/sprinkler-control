"""
Scheduler — wraps APScheduler to manage irrigation program cron jobs.

Each Program row in the database maps 1:1 to an APScheduler cron job.
Job IDs follow the convention "program_<id>" so they're stable across restarts.

When a cron fires, it calls program_runner.start(program_id).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.jobstores.memory import MemoryJobStore
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session

from models import Program

import config

logger = logging.getLogger(__name__)


# ─── Exceptions ───────────────────────────────────────────────────────────────


class SchedulerError(Exception):
    code: str = "SCHEDULER_ERROR"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class InvalidCronError(SchedulerError):
    code = "INVALID_CRON"


class ProgramNotFoundError(SchedulerError):
    code = "PROGRAM_NOT_FOUND"


# ─── Standalone validator ─────────────────────────────────────────────────────


def validate_cron(cron_expr: str) -> None:
    """Raise InvalidCronError if cron_expr is not a valid 5-field expression."""
    try:
        CronTrigger.from_crontab(cron_expr)
    except Exception as exc:
        raise InvalidCronError(f"Invalid cron expression {cron_expr!r}: {exc}") from exc


# ─── Scheduler ────────────────────────────────────────────────────────────────

_JOB_ID_PREFIX = "program_"


class Scheduler:
    """
    Parameters
    ----------
    session        : SQLAlchemy session
    zone_manager   : ZoneManager (kept for backward compat; not used directly here)
    program_runner : ProgramRunner — called when a cron job fires
    job_store      : "memory" (tests) or "sqlalchemy" (production)
    """

    def __init__(
        self,
        session: Session,
        zone_manager=None,
        program_runner=None,
        job_store: str = "memory",
    ) -> None:
        self._session = session
        self._zone_manager = zone_manager
        self._program_runner = program_runner
        self._job_funcs: dict[int, callable] = {}

        job_stores = self._build_job_stores(job_store)
        self._scheduler = BackgroundScheduler(
            jobstores=job_stores,
            timezone=config.TIMEZONE,
        )

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    @property
    def running(self) -> bool:
        return self._scheduler.running

    def start(self) -> None:
        if not self._scheduler.running:
            self._scheduler.start()

    def shutdown(self, wait: bool = False) -> None:
        if self._scheduler.running:
            self._scheduler.shutdown(wait=wait)

    # ── Job CRUD ──────────────────────────────────────────────────────────────

    def add_job(self, program_id: int) -> None:
        """Register an APScheduler cron job for an existing Program row."""
        row = self._session.get(Program, program_id)
        if row is None:
            raise ProgramNotFoundError(f"Program {program_id} does not exist.")

        validate_cron(row.cron_expr)
        trigger = CronTrigger.from_crontab(row.cron_expr, timezone=config.TIMEZONE)
        func = self._make_job_func(program_id)

        self._scheduler.add_job(
            func=func,
            trigger=trigger,
            id=_job_id(program_id),
            replace_existing=True,
            misfire_grace_time=60,
        )
        self._job_funcs[program_id] = func

    def remove_job(self, program_id: int) -> None:
        """Remove the APScheduler job.  Safe no-op if not registered."""
        jid = _job_id(program_id)
        if self._scheduler.get_job(jid) is not None:
            self._scheduler.remove_job(jid)
        self._job_funcs.pop(program_id, None)

    def pause_job(self, program_id: int) -> None:
        self._require_program(program_id)
        jid = _job_id(program_id)
        if self._scheduler.get_job(jid) is not None:
            self._scheduler.pause_job(jid)

    def resume_job(self, program_id: int) -> None:
        self._require_program(program_id)
        jid = _job_id(program_id)
        if self._scheduler.get_job(jid) is not None:
            self._scheduler.resume_job(jid)

    def load_programs(self) -> int:
        """Register jobs for all enabled Program rows.  Called at startup."""
        rows = self._session.query(Program).filter(Program.enabled == True).all()
        count = 0
        for row in rows:
            try:
                self.add_job(row.id)
                count += 1
            except Exception as exc:
                logger.warning("Could not register program %s: %s", row.id, exc)
        return count

    # ── Query helpers ─────────────────────────────────────────────────────────

    def is_job_registered(self, program_id: int) -> bool:
        return self._scheduler.get_job(_job_id(program_id)) is not None

    def is_job_paused(self, program_id: int) -> bool:
        job = self._scheduler.get_job(_job_id(program_id))
        return job is not None and job.next_run_time is None

    def get_next_run_at(self, program_id: int) -> Optional[datetime]:
        job = self._scheduler.get_job(_job_id(program_id))
        if job is None or job.next_run_time is None:
            return None
        return job.next_run_time.astimezone(timezone.utc).replace(tzinfo=None)

    def get_job_info(self, program_id: int) -> Optional[dict]:
        job = self._scheduler.get_job(_job_id(program_id))
        if job is None:
            return None
        return {
            "trigger": job.trigger,
            "next_run_time": job.next_run_time,
            "id": job.id,
        }

    # ── Test helper ───────────────────────────────────────────────────────────

    def fire_job_now(self, program_id: int) -> None:
        func = self._job_funcs.get(program_id)
        if func is not None:
            func()

    # ── Private ───────────────────────────────────────────────────────────────

    def _make_job_func(self, program_id: int) -> callable:
        def _run() -> None:
            try:
                self._session.expire_all()
                row = self._session.get(Program, program_id)
                if row is None or not row.enabled:
                    return
                if self._program_runner is not None:
                    self._program_runner.start(program_id=program_id)
            except Exception as exc:
                logger.warning(
                    "Program %s job suppressed exception: %s: %s",
                    program_id,
                    type(exc).__name__,
                    exc,
                )

        return _run

    def _require_program(self, program_id: int) -> Program:
        row = self._session.get(Program, program_id)
        if row is None:
            raise ProgramNotFoundError(f"Program {program_id} does not exist.")
        return row

    def _build_job_stores(self, job_store: str) -> dict:
        if job_store == "memory":
            return {"default": MemoryJobStore()}
        from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
        import config

        return {"default": SQLAlchemyJobStore(url=config.DATABASE_URL)}


def _job_id(program_id: int) -> str:
    return f"{_JOB_ID_PREFIX}{program_id}"
