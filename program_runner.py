"""
ProgramRunner — executes multi-zone irrigation programs sequentially.

Execution model:
  1. start(program_id)         — activate zone[0], schedule one-shot advance job
  2. advance(program_id, step) — complete zone[step-1], activate zone[step],
                                 schedule next advance; or finish if step==len(zones)
  3. cancel()                  — deactivate current zone, remove pending job,
                                 mark RunLogs interrupted, clear state

Only one program may run at a time (ProgramBusyError).
Manual zone activation via zone_manager.activate() is independent — if a
manual run is in progress when start() is called, ZoneBusyError propagates.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from models import Program, ProgramZone, RunLog, Zone

logger = logging.getLogger(__name__)


# ─── Exceptions ───────────────────────────────────────────────────────────────

class ProgramRunnerError(Exception):
    code: str = "PROGRAM_RUNNER_ERROR"
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message
    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"

class ProgramNotFoundError(ProgramRunnerError):
    code = "PROGRAM_NOT_FOUND"

class ProgramConfigError(ProgramRunnerError):
    code = "PROGRAM_CONFIG_ERROR"

class ProgramBusyError(ProgramRunnerError):
    code = "PROGRAM_BUSY"


# ─── ProgramRunner ────────────────────────────────────────────────────────────

class ProgramRunner:
    """
    Parameters
    ----------
    session      : SQLAlchemy session
    zone_manager : ZoneManager instance
    scheduler    : Scheduler instance (used to register one-shot advance jobs)
    """

    # APScheduler job-id prefix for one-shot advance jobs
    _ADVANCE_PREFIX = "advance_prog_"

    def __init__(self, session: Session, zone_manager, scheduler) -> None:
        self._session      = session
        self._zone_manager = zone_manager
        self._scheduler    = scheduler
        self._lock         = threading.Lock()

        # Running state — all protected by _lock
        self._program_id:   Optional[int]      = None
        self._program_name: Optional[str]      = None
        self._step:         int                = 0
        self._zones:        list[ProgramZone]  = []   # ordered ProgramZone rows
        self._started_at:   Optional[datetime] = None
        self._step_started: Optional[datetime] = None
        self._step_duration: int               = 0

    # expose for tests
    @property
    def zone_manager(self):
        return self._zone_manager

    # ── Public API ────────────────────────────────────────────────────────────

    def start(self, program_id: int, *, force: bool = False) -> None:
        """Activate the first zone in a program and schedule the first advance.

        Parameters
        ----------
        force : If True, run even when the program is disabled (used for
                manual runs triggered via the API).
        """
        with self._lock:
            program = self._load_program(program_id)

            if not program.enabled and not force:
                logger.info("Program %s is disabled — skipping", program_id)
                return

            if not program.zones:
                raise ProgramConfigError(
                    f"Program {program_id} has no zones configured."
                )

            if self._program_id is not None:
                raise ProgramBusyError(
                    f"Program {self._program_id} is already running."
                )

            # May raise ZoneBusyError — let it propagate, nothing committed yet
            first_pz = program.zones[0]
            self._zone_manager.activate(
                zone_id=first_pz.zone_id,
                duration_s=first_pz.duration_s,
                triggered_by="program",
                program_id=program_id,
                schedule_auto_off=False,  # ProgramRunner manages its own timing
            )

            now = _utcnow()
            self._program_id    = program_id
            self._program_name  = program.name
            self._step          = 0
            self._zones         = list(program.zones)
            self._started_at    = now
            self._step_started  = now
            self._step_duration = first_pz.duration_s

            self._schedule_advance(program_id, step=1, delay_s=first_pz.duration_s)
            logger.info("Program %s started — step 0/%s zone %s",
                        program_id, len(self._zones), first_pz.zone_id)

    def advance(self, program_id: int, step: int) -> None:
        """
        Called by the one-shot APScheduler job.
        Completes the zone at step-1, starts the zone at step (or finishes).
        """
        with self._lock:
            # Ignore stale/duplicate firings
            if self._program_id != program_id or self._step != step - 1:
                logger.debug("advance(%s, %s) ignored — current state is prog=%s step=%s",
                             program_id, step, self._program_id, self._step)
                return

            # Complete the zone that just finished
            self._zone_manager.deactivate()
            self._complete_current_log()

            if step >= len(self._zones):
                # All zones done — program complete
                logger.info("Program %s complete after %s zones", program_id, len(self._zones))
                self._clear_state()
                return

            # Activate the next zone
            next_pz = self._zones[step]
            try:
                self._zone_manager.activate(
                    zone_id=next_pz.zone_id,
                    duration_s=next_pz.duration_s,
                    triggered_by="program",
                    program_id=program_id,
                    schedule_auto_off=False,  # ProgramRunner manages its own timing
                )
            except Exception as exc:
                logger.error("Program %s advance to step %s failed: %s", program_id, step, exc)
                self._interrupt_running_logs(program_id)
                self._clear_state()
                return

            now = _utcnow()
            self._step          = step
            self._step_started  = now
            self._step_duration = next_pz.duration_s

            self._schedule_advance(program_id, step=step + 1, delay_s=next_pz.duration_s)
            logger.info("Program %s step %s/%s zone %s",
                        program_id, step, len(self._zones), next_pz.zone_id)

    def cancel(self) -> None:
        """Cancel the running program.  Safe no-op if nothing is running."""
        with self._lock:
            if self._program_id is None:
                return

            program_id = self._program_id
            logger.info("Cancelling program %s at step %s", program_id, self._step)

            # Remove pending advance job
            job_id = self._advance_job_id(program_id)
            try:
                if self._scheduler._scheduler.get_job(job_id):
                    self._scheduler._scheduler.remove_job(job_id)
            except Exception:
                pass

            # Deactivate current zone
            try:
                self._zone_manager.deactivate()
            except Exception:
                pass

            # Mark any still-running logs as interrupted
            self._interrupt_running_logs(program_id)
            self._clear_state()

    def get_active_program(self) -> Optional[dict]:
        """Return info about the running program, or None."""
        with self._lock:
            if self._program_id is None:
                return None

            now     = _utcnow()
            elapsed = max(0, int((now - self._step_started).total_seconds()))
            remaining = max(0, self._step_duration - elapsed)

            current_pz = self._zones[self._step]
            zone = self._session.get(Zone, current_pz.zone_id)

            return {
                "program_id":    self._program_id,
                "program_name":  self._program_name,
                "step":          self._step,
                "total_steps":   len(self._zones),
                "zone_id":       current_pz.zone_id,
                "zone_name":     zone.name if zone else f"Zone {current_pz.zone_id}",
                "elapsed_s":     elapsed,
                "remaining_s":   remaining,
            }

    def advance_job_id(self, program_id: int) -> Optional[str]:
        """Return the APScheduler job id for the current advance job, or None."""
        jid = self._advance_job_id(program_id)
        if self._scheduler._scheduler.get_job(jid):
            return jid
        return None

    # ── Private helpers ───────────────────────────────────────────────────────

    def _advance_job_id(self, program_id: int) -> str:
        return f"{self._ADVANCE_PREFIX}{program_id}"

    def _load_program(self, program_id: int) -> Program:
        program = self._session.get(Program, program_id)
        if program is None:
            raise ProgramNotFoundError(f"Program {program_id} does not exist.")
        # Eagerly load zones so they're accessible after the get
        _ = program.zones
        return program

    def _schedule_advance(self, program_id: int, step: int, delay_s: int) -> None:
        """Register a one-shot DateTrigger job to fire after delay_s seconds."""
        from apscheduler.triggers.date import DateTrigger
        fire_at = datetime.now(timezone.utc) + timedelta(seconds=delay_s)
        job_id  = self._advance_job_id(program_id)

        # Capture runner reference for the closure
        runner = self

        def _advance_job():
            try:
                runner.advance(program_id=program_id, step=step)
            except Exception as exc:
                logger.error("Advance job error prog=%s step=%s: %s", program_id, step, exc)

        self._scheduler._scheduler.add_job(
            func=_advance_job,
            trigger=DateTrigger(run_date=fire_at),
            id=job_id,
            replace_existing=True,
            misfire_grace_time=300,
        )

    def _complete_current_log(self) -> None:
        """Mark the most-recent running RunLog for this program as completed."""
        now = _utcnow()
        log = (
            self._session.query(RunLog)
            .filter(
                RunLog.program_id == self._program_id,
                RunLog.status     == "running",
            )
            .order_by(RunLog.id.desc())
            .first()
        )
        if log:
            elapsed = max(0, int((now - log.started_at).total_seconds()))
            log.ended_at          = now
            log.actual_duration_s = elapsed
            log.status            = "completed"
            self._session.commit()

    def _interrupt_running_logs(self, program_id: int) -> None:
        now  = _utcnow()
        logs = (
            self._session.query(RunLog)
            .filter(RunLog.program_id == program_id, RunLog.status == "running")
            .all()
        )
        for log in logs:
            log.status   = "interrupted"
            log.ended_at = now
        if logs:
            self._session.commit()

    def _clear_state(self) -> None:
        self._program_id    = None
        self._program_name  = None
        self._step          = 0
        self._zones         = []
        self._started_at    = None
        self._step_started  = None
        self._step_duration = 0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)