"""
Application configuration.
All environment-sensitive values live here.
Change MOCK_GPIO=True for development/testing on a non-Pi machine.
"""
import os

# ---------------------------------------------------------------------------
# GPIO
# ---------------------------------------------------------------------------
# Set MOCK_GPIO=1 in environment, or flip the default here for dev work.
MOCK_GPIO = os.environ.get("MOCK_GPIO", "0") == "1"

# BCM pin number for each zone ID.
# Pin assignments match the README hardware table.
ZONE_PINS: dict[int, int] = {
    1: 17,
    2: 27,
    3: 22,
    4:  5,
    5:  6,
    6: 13,
    7: 19,
    8: 26,
    9: 12
}

# SainSmart active-low relay board:
#   ACTIVE  = pull pin LOW  (relay energises, valve opens)
#   INACTIVE = pull pin HIGH (relay de-energises, valve closes)
RELAY_ACTIVE_LEVEL  = False   # LOW
RELAY_INACTIVE_LEVEL = True   # HIGH

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///sprinkler.db")

# ---------------------------------------------------------------------------
# Zone defaults
# ---------------------------------------------------------------------------
DEFAULT_MAX_DURATION_S = 1800   # 30 minutes
ABSOLUTE_MAX_DURATION_S = 3600  # hard ceiling regardless of per-zone setting

# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------
DEBUG = os.environ.get("DEBUG", "0") == "1"
HOST  = os.environ.get("HOST", "0.0.0.0")
PORT  = int(os.environ.get("PORT", "5000"))
TIMEZONE = os.environ.get("TIMEZONE", "America/Denver")
