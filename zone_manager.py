"""
Zone manager — the single authority over which zone is active.

ALL activation and deactivation requests go through this layer.
There is no path to the GPIO that bypasses it.

Raises (all carry a .code attribute for API mapping):
  ZoneNotFoundError   → 404
  ZoneDisabledError   → 409
  ZoneBusyError       → 409
  DurationError       → 400
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.orm import Session

import config
from gpio_manager import GpioManager
from models import RunLog, Zone


# ---------------------------------------------------------------------------
# Custom exceptions — each carries a machine-readable code
# ---------------------------------------------------------------------------

class ZoneManagerError(Exception):
    """Base for all zone manager errors."""
    code: str = "ZONE_MANAGER_ERROR"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message

    def __str__(self) -> str:
        return f"[{self.code}] {self.message}"


class ZoneNotFoundError(ZoneManagerError):
    code = "ZONE_NOT_FOUND"


class ZoneDisabledError(ZoneManagerError):
    code = "ZONE_DISABLED"


class ZoneBusyError(ZoneManagerError):
    code = "ZONE_BUSY"


class DurationError(ZoneManagerError):
    code = "DURATION_EXCEEDED"


# ---------------------------------------------------------------------------
# ZoneManager
# ---------------------------------------------------------------------------

class ZoneManager:
    """
    Owns all business logic for zone activation.

    Parameters
    ----------
    session : sqlalchemy.orm.Session
        The database session to use for all queries and writes.
    gpio : GpioManager | None
        Hardware abstraction. If None, a default GpioManager is created
        (which will use config.MOCK_GPIO / config.ZONE_PINS).
    """

    def __init__(
        self,
        session: Session,
        gpio: Optional[GpioManager] = None,
    ) -> None:
        self._session = session
        self.gpio = gpio if gpio is not None else GpioManager()
        self._lock = threading.Lock()

        # In-memory state — single source of truth for current active zone
        self._active_zone_id: Optional[int]      = None
        self._active_started_at: Optional[datetime] = None
        self._active_duration_s: Optional[int]   = None
        self._active_run_log_id: Optional[int]   = None
        self._auto_off_timer: Optional[threading.Timer] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def activate(
        self,
        zone_id: int,
        duration_s: int,
        triggered_by: str = "manual",
        program_id: Optional[int] = None,
        schedule_auto_off: bool = True,
    ) -> int:
        """
        Activate a zone for *duration_s* seconds.

        Parameters
        ----------
        schedule_auto_off : If True (default), a timer is scheduled to call
            deactivate() automatically after duration_s seconds.  Pass False
            when the caller manages its own timing (e.g. ProgramRunner).

        Returns the RunLog.id for the started run.
        Raises ZoneNotFoundError, ZoneDisabledError, ZoneBusyError, DurationError.
        """
        with self._lock:
            # --- validations (no side effects before all checks pass) ---

            if duration_s <= 0:
                raise DurationError(
                    f"duration_s must be positive, got {duration_s}."
                )

            zone = self._session.get(Zone, zone_id)
            if zone is None:
                raise ZoneNotFoundError(f"Zone {zone_id} does not exist.")

            if not zone.enabled:
                raise ZoneDisabledError(
                    f"Zone {zone_id} ({zone.name!r}) is disabled."
                )

            if self._active_zone_id is not None:
                raise ZoneBusyError(
                    f"Zone {self._active_zone_id} is already active. "
                    "Deactivate it before starting another zone."
                )

            if duration_s > zone.max_duration_s:
                raise DurationError(
                    f"Requested {duration_s}s exceeds zone {zone_id} "
                    f"max of {zone.max_duration_s}s."
                )

            # --- commit side effects ---
            now = _utcnow()
            run_log = RunLog(
                zone_id=zone_id,
                program_id=program_id,
                triggered_by=triggered_by,
                started_at=now,
                ended_at=None,
                actual_duration_s=None,
                status="running",
            )
            self._session.add(run_log)
            self._session.commit()
            self._session.refresh(run_log)

            # Drive hardware — after DB write so a GPIO crash doesn't leave
            # us with invisible in-memory state.
            self.gpio.activate(zone_id)

            # Update in-memory state last (after everything else succeeded)
            self._active_zone_id    = zone_id
            self._active_started_at = now
            self._active_duration_s = duration_s
            self._active_run_log_id = run_log.id

            # Schedule auto-off unless caller manages its own timing
            if schedule_auto_off:
                t = threading.Timer(duration_s, self._auto_deactivate)
                t.daemon = True
                self._auto_off_timer = t
                t.start()

            return run_log.id

    def deactivate(self) -> Optional[int]:
        """
        Stop the currently running zone.

        Returns the RunLog.id that was closed, or None if nothing was running.
        """
        with self._lock:
            if self._active_zone_id is None:
                return None

            # Cancel pending auto-off timer if one is running
            if self._auto_off_timer is not None:
                self._auto_off_timer.cancel()
                self._auto_off_timer = None

            zone_id      = self._active_zone_id
            run_log_id   = self._active_run_log_id
            started_at   = self._active_started_at

            # Drive hardware first — ensure valve closes even if DB write fails
            self.gpio.deactivate(zone_id)

            # Clear in-memory state
            self._active_zone_id    = None
            self._active_started_at = None
            self._active_duration_s = None
            self._active_run_log_id = None

            # Update run log
            now = _utcnow()
            run_log = self._session.get(RunLog, run_log_id)
            if run_log is not None:
                elapsed = (now - started_at).total_seconds()
                run_log.ended_at = now
                run_log.actual_duration_s = max(0, int(elapsed))
                run_log.status = "completed"
                self._session.commit()

            return run_log_id

    def get_active_zone(self) -> Optional[dict]:
        """
        Return info about the currently running zone, or None.

        Returns a dict with keys:
            zone_id, zone_name, started_at, elapsed_s, remaining_s
        """
        with self._lock:
            if self._active_zone_id is None:
                return None

            zone = self._session.get(Zone, self._active_zone_id)
            now  = _utcnow()
            elapsed  = int((now - self._active_started_at).total_seconds())
            elapsed  = max(0, elapsed)
            remaining = max(0, self._active_duration_s - elapsed)

            return {
                "zone_id":    self._active_zone_id,
                "zone_name":  zone.name if zone else "Unknown",
                "started_at": self._active_started_at,
                "elapsed_s":  elapsed,
                "remaining_s": remaining,
            }

    def startup_cleanup(self) -> int:
        """
        Fix zombie run logs left by a crash or power outage.

        Any RunLog row where status='running' and ended_at IS NULL is
        marked 'interrupted'. All GPIO pins are driven to INACTIVE (safe state).

        Returns the number of zombie rows fixed.
        """
        self.gpio.all_off()

        zombies = (
            self._session.query(RunLog)
            .filter(RunLog.status == "running", RunLog.ended_at.is_(None))
            .all()
        )
        now = _utcnow()
        for log in zombies:
            log.status   = "interrupted"
            log.ended_at = now
        if zombies:
            self._session.commit()

        return len(zombies)

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _auto_deactivate(self) -> None:
        """Called by the threading.Timer when a zone's duration expires."""
        self.deactivate()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _utcnow() -> datetime:
    """Current UTC time as a naive datetime (for consistent DB storage)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)