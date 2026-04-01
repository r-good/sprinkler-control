"""
GPIO hardware abstraction layer.

Two modes controlled by config.MOCK_GPIO (or MOCK_GPIO env var):
  - Mock mode (default in dev/test): records calls, no hardware touched
  - Real mode: drives RPi.GPIO pins directly

This module has NO knowledge of Flask, the database, or business rules.
It just maps zone_id → pin and drives it HIGH or LOW.
"""
import os
import config


class GpioManager:
    """
    Maps zone IDs to BCM GPIO pins and drives them.

    Parameters
    ----------
    zone_pins : dict[int, int]
        Mapping of {zone_id: bcm_pin_number}.
    mock : bool | None
        Override mock mode. If None, falls back to config.MOCK_GPIO.
    """

    def __init__(
        self,
        zone_pins: dict[int, int] | None = None,
        mock: bool | None = None,
    ) -> None:
        self._pins: dict[int, int] = zone_pins if zone_pins is not None else dict(config.ZONE_PINS)
        self._mock: bool = mock if mock is not None else config.MOCK_GPIO
        self._call_log: list[dict] = []

        if self._mock:
            # Track pin state in-memory; all start inactive
            self._state: dict[int, str] = {zid: "inactive" for zid in self._pins}
        else:
            self._setup_real_gpio()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def activate(self, zone_id: int) -> None:
        """Open the valve for zone_id (energise relay)."""
        self._check_registered(zone_id)
        pin = self._pins[zone_id]
        if self._mock:
            self._state[zone_id] = "active"
            self._log("activate", zone_id, pin)
        else:
            import RPi.GPIO as GPIO  # type: ignore
            GPIO.output(pin, config.RELAY_ACTIVE_LEVEL)
            self._log("activate", zone_id, pin)

    def deactivate(self, zone_id: int) -> None:
        """Close the valve for zone_id (de-energise relay)."""
        self._check_registered(zone_id)
        pin = self._pins[zone_id]
        if self._mock:
            self._state[zone_id] = "inactive"
            self._log("deactivate", zone_id, pin)
        else:
            import RPi.GPIO as GPIO  # type: ignore
            GPIO.output(pin, config.RELAY_INACTIVE_LEVEL)
            self._log("deactivate", zone_id, pin)

    def all_off(self) -> None:
        """Drive every registered pin to INACTIVE (safe state)."""
        self._log("all_off", None, None)
        for zone_id in list(self._pins.keys()):
            pin = self._pins[zone_id]
            if self._mock:
                self._state[zone_id] = "inactive"
            else:
                import RPi.GPIO as GPIO  # type: ignore
                GPIO.output(pin, config.RELAY_INACTIVE_LEVEL)

    def get_pin_state(self, zone_id: int) -> str:
        """
        Return "active" or "inactive" for a zone.
        Only meaningful in mock mode — real hardware state isn't read back.
        """
        self._check_registered(zone_id)
        if self._mock:
            return self._state[zone_id]
        # In real mode we don't read back; return based on last known state
        # (not tracked in real mode — this method is for testing only)
        raise RuntimeError("get_pin_state() is only available in mock mode")

    def get_call_log(self) -> list[dict]:
        """Return the log of calls made, for test introspection."""
        return list(self._call_log)

    def cleanup(self) -> None:
        """Release GPIO resources on shutdown (real mode only)."""
        if not self._mock:
            import RPi.GPIO as GPIO  # type: ignore
            GPIO.cleanup()

    # ------------------------------------------------------------------
    # Private
    # ------------------------------------------------------------------

    def _check_registered(self, zone_id: int) -> None:
        if zone_id not in self._pins:
            raise ValueError(
                f"Zone {zone_id} is not registered in this GpioManager. "
                f"Known zones: {sorted(self._pins.keys())}"
            )

    def _log(self, action: str, zone_id: int | None, pin: int | None) -> None:
        self._call_log.append({"action": action, "zone_id": zone_id, "pin": pin})

    def _setup_real_gpio(self) -> None:
        """Initialise RPi.GPIO and set all pins to INACTIVE."""
        if not config.MOCK_GPIO:
            import RPi.GPIO as GPIO  # type: ignore
            GPIO.setmode(GPIO.BCM)
            GPIO.setwarnings(False)
            for pin in self._pins.values():
                GPIO.setup(pin, GPIO.OUT, initial=config.RELAY_INACTIVE_LEVEL)
