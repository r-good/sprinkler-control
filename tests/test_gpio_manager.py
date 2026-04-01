"""
Tests for gpio_manager.py

Written BEFORE implementation. These define the contract:
  - GpioManager accepts a pin map and a mock flag
  - activate(zone_id) pulls the correct pin to ACTIVE level
  - deactivate(zone_id) pulls the correct pin to INACTIVE level
  - all_off() deactivates every registered pin
  - Using an unregistered zone_id raises a clear error
  - In mock mode, no real GPIO library is touched
  - In real mode, RPi.GPIO calls go to the right pin with the right level

Since tests always run with MOCK_GPIO=1 (set in conftest.py), we also
verify that the mock records state we can assert against.
"""
import pytest
import os

# Guarantee mock mode for every test in this file
os.environ["MOCK_GPIO"] = "1"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_gpio(pins: dict[int, int] | None = None):
    """Import-fresh GpioManager with provided pin map (or default 2-zone map)."""
    # Re-import to pick up MOCK_GPIO env var reliably
    import importlib
    import gpio_manager as gm_module
    importlib.reload(gm_module)
    GpioManager = gm_module.GpioManager
    if pins is None:
        pins = {1: 17, 2: 27}
    return GpioManager(zone_pins=pins)


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------

class TestGpioManagerInit:

    def test_all_pins_inactive_on_init(self):
        """All pins start in INACTIVE state (valves closed)."""
        gm = make_gpio({1: 17, 2: 27, 3: 22})
        for zone_id in [1, 2, 3]:
            assert gm.get_pin_state(zone_id) == "inactive", (
                f"Zone {zone_id} should start inactive"
            )

    def test_accepts_arbitrary_pin_map(self):
        """GpioManager stores whatever pin map it's given."""
        pins = {1: 17, 5: 6, 8: 26}
        gm = make_gpio(pins)
        # Should not raise
        gm.activate(5)
        assert gm.get_pin_state(5) == "active"

    def test_unknown_zone_raises_on_activate(self):
        """Activating an unregistered zone raises ValueError."""
        gm = make_gpio({1: 17})
        with pytest.raises(ValueError, match="not registered"):
            gm.activate(99)

    def test_unknown_zone_raises_on_deactivate(self):
        """Deactivating an unregistered zone raises ValueError."""
        gm = make_gpio({1: 17})
        with pytest.raises(ValueError, match="not registered"):
            gm.deactivate(99)


# ---------------------------------------------------------------------------
# Activate / Deactivate
# ---------------------------------------------------------------------------

class TestActivateDeactivate:

    def test_activate_sets_zone_active(self):
        gm = make_gpio()
        gm.activate(1)
        assert gm.get_pin_state(1) == "active"

    def test_deactivate_sets_zone_inactive(self):
        gm = make_gpio()
        gm.activate(1)
        gm.deactivate(1)
        assert gm.get_pin_state(1) == "inactive"

    def test_activating_one_zone_does_not_affect_others(self):
        """GPIO manager is dumb — it does NOT enforce one-zone-at-a-time.
        That's zone_manager's job. We just verify pin isolation."""
        gm = make_gpio()
        gm.activate(1)
        assert gm.get_pin_state(2) == "inactive"

    def test_deactivate_already_inactive_is_safe(self):
        """Deactivating a pin that's already low must not raise."""
        gm = make_gpio()
        gm.deactivate(1)   # never activated
        assert gm.get_pin_state(1) == "inactive"

    def test_activate_idempotent(self):
        """Calling activate twice on the same zone is safe."""
        gm = make_gpio()
        gm.activate(1)
        gm.activate(1)
        assert gm.get_pin_state(1) == "active"


# ---------------------------------------------------------------------------
# all_off
# ---------------------------------------------------------------------------

class TestAllOff:

    def test_all_off_deactivates_every_zone(self):
        gm = make_gpio({1: 17, 2: 27, 3: 22})
        gm.activate(1)
        gm.activate(2)
        gm.activate(3)
        gm.all_off()
        for zone_id in [1, 2, 3]:
            assert gm.get_pin_state(zone_id) == "inactive"

    def test_all_off_on_already_inactive_is_safe(self):
        gm = make_gpio({1: 17, 2: 27})
        gm.all_off()   # nothing was active
        for zone_id in [1, 2]:
            assert gm.get_pin_state(zone_id) == "inactive"


# ---------------------------------------------------------------------------
# Mock mode verification
# ---------------------------------------------------------------------------

class TestMockMode:

    def test_mock_mode_records_call_log(self):
        """In mock mode, a call log is available for test introspection."""
        gm = make_gpio()
        gm.activate(1)
        gm.deactivate(1)
        calls = gm.get_call_log()
        assert any(c["action"] == "activate"   and c["zone_id"] == 1 for c in calls)
        assert any(c["action"] == "deactivate" and c["zone_id"] == 1 for c in calls)

    def test_mock_mode_all_off_appears_in_log(self):
        gm = make_gpio({1: 17, 2: 27})
        gm.activate(1)
        gm.all_off()
        calls = gm.get_call_log()
        assert any(c["action"] == "all_off" for c in calls)
