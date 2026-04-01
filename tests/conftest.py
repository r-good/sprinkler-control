"""
Shared fixtures for all test modules.

Key design choices:
- Every test gets a fresh in-memory SQLite database.
- MOCK_GPIO is forced on so no hardware is ever touched.
- Zones are seeded with known, predictable values.
- Time can be frozen via the `freeze_time` fixture pattern.
"""
import os
import sys

# Force mock GPIO before any application import
os.environ["MOCK_GPIO"] = "1"

# Make sure the project root is importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
from datetime import datetime, timezone

import database
from models import Zone, Program, ProgramZone, RunLog


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

@pytest.fixture()
def db():
    """
    Fresh in-memory SQLite database per test.
    Re-initialises the global engine so tests are fully isolated.
    """
    database.init_db("sqlite:///:memory:")
    yield database
    # Teardown: reset module state so the next test starts clean
    database._engine = None
    database._SessionFactory = None


@pytest.fixture()
def session(db):
    """Open a session against the in-memory DB."""
    s = db.get_session()
    yield s
    s.close()


# ---------------------------------------------------------------------------
# Seed data helpers
# ---------------------------------------------------------------------------

def make_zone(session, *, zone_id=1, name="Front lawn", pin=17,
              enabled=True, max_duration_s=1800):
    """Insert a zone and return it."""
    z = Zone(id=zone_id, name=name, pin=pin,
             enabled=enabled, max_duration_s=max_duration_s,
             created_at=datetime.now(timezone.utc).replace(tzinfo=None))
    session.add(z)
    session.commit()
    session.refresh(z)
    return z


@pytest.fixture()
def zone(session):
    """A single enabled zone, Zone 1 on pin 17."""
    return make_zone(session)


@pytest.fixture()
def zone_disabled(session):
    """A disabled zone for testing rejection logic."""
    return make_zone(session, zone_id=2, name="Side yard", pin=27, enabled=False)


@pytest.fixture()
def two_zones(session):
    """Two enabled zones for concurrency tests."""
    z1 = make_zone(session, zone_id=1, name="Front lawn", pin=17)
    z2 = make_zone(session, zone_id=2, name="Back lawn",  pin=27)
    return z1, z2


# ---------------------------------------------------------------------------
# Flask application
# ---------------------------------------------------------------------------

@pytest.fixture()
def app(db, session):
    """
    Full Flask test app wired to the in-memory DB.
    ZoneManager and Scheduler use the same session as the test so assertions
    against DB state work without a second connection.
    """
    from zone_manager import ZoneManager
    from scheduler import Scheduler
    from program_runner import ProgramRunner
    from app import create_app

    zm     = ZoneManager(session=session)
    sched  = Scheduler(session=session, zone_manager=zm, job_store="memory")
    runner = ProgramRunner(session=session, zone_manager=zm, scheduler=sched)
    sched._program_runner = runner
    sched.start()

    flask_app = create_app(zone_manager=zm, scheduler=sched, program_runner=runner)
    flask_app.config["TESTING"] = True

    yield flask_app

    sched.shutdown()


@pytest.fixture()
def client(app):
    """Flask test client."""
    return app.test_client()


@pytest.fixture()
def client_with_zone(app, session):
    """Test client with one seeded zone ready to go."""
    make_zone(session)
    return app.test_client()


@pytest.fixture()
def client_with_two_zones(app, session):
    """Test client with two enabled zones."""
    make_zone(session, zone_id=1, name="Front lawn", pin=17)
    make_zone(session, zone_id=2, name="Back lawn",  pin=27)
    return app.test_client()
