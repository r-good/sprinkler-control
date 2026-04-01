# Testing Guide

> Add this section to the README, or keep as a standalone `TESTING.md` in the project root.

---

## 9. Testing

The test suite runs entirely on a development machine — no Raspberry Pi or relay hardware required. GPIO is replaced by a software mock, and SQLite runs in-memory so every test starts from a clean state.

### Prerequisites

Python 3.11 or later. Check with:

```bash
python --version
```

### Setup

```bash
# Clone / navigate to the project root
cd sprinkler/

# Create and activate a virtual environment
python -m venv venv
source venv/bin/activate          # macOS / Linux
# venv\Scripts\activate           # Windows

# Install application dependencies
pip install -r requirements.txt

# Install test dependencies
pip install -r requirements-dev.txt
```

> **RPi.GPIO is intentionally excluded from requirements.** It only installs on Raspberry Pi hardware. The test suite and full development workflow run without it — `MOCK_GPIO=1` is forced on by `tests/conftest.py`.

---

### Running the tests

**Full suite (recommended):**

```bash
python -m pytest tests/
```

Expected output:
```
170 passed in ~4s
```

**With verbose output** (shows every test name):

```bash
python -m pytest tests/ -v
```

**A single test file:**

```bash
python -m pytest tests/test_zone_manager.py -v
python -m pytest tests/test_scheduler.py -v
python -m pytest tests/test_routes_zones.py -v
python -m pytest tests/test_routes_schedules.py -v
```

**A single test class:**

```bash
python -m pytest tests/test_zone_manager.py::TestOneZoneAtATime -v
```

**A single test by name:**

```bash
python -m pytest tests/test_zone_manager.py::TestDurationCap::test_duration_exceeding_zone_max_raises -v
```

**Stop on first failure** (useful during development):

```bash
python -m pytest tests/ -x
```

**With coverage report:**

```bash
python -m pytest tests/ --cov=. --cov-report=term-missing
```

---

### Test file overview

| File | Tests | What it covers |
|---|---|---|
| `tests/test_gpio_manager.py` | 13 | Pin initialisation, activate/deactivate, all_off, mock call log |
| `tests/test_zone_manager.py` | 31 | One-zone-at-a-time safety, disabled zone rejection, duration cap, run log creation, deactivation, startup cleanup |
| `tests/test_scheduler.py` | 32 | Cron validation, job add/remove/pause/resume, load_schedules on startup, job callable fires zone_manager correctly |
| `tests/test_routes_zones.py` | 46 | HTTP contracts for all zone endpoints, status codes, response envelope shape, error codes |
| `tests/test_routes_schedules.py` | 48 | Schedule CRUD, cron validated before DB write, toggle syncs APScheduler, DELETE returns 204, run history pagination |

---

### Test design notes

Tests were written **before** their implementations (TDD). The goal of each test is to define what the system must do — not to confirm that existing code happens to pass.

A few specific patterns worth knowing:

**Every response has the envelope checked.** The helper `assert_envelope(resp)` in the route tests asserts that `data` and `error` keys are always present, success or failure, before inspecting the payload. This catches envelope regressions immediately.

**Rejection tests check side effects, not just the exception.** For example, `TestDisabledZoneRejection` has three tests: one verifies the exception is raised, one verifies `get_active_zone()` is still `None` after the rejection, and one verifies no `RunLog` row was written. A test that only checks "did it raise?" would miss state pollution.

**Duration boundary:** `test_duration_at_exact_max_is_allowed` verifies that requesting exactly `max_duration_s` succeeds. The `>` vs `>=` boundary is easy to get wrong silently.

**Startup cleanup:** `TestStartupCleanup` plants zombie `RunLog` rows with `status='running'` directly in the DB and verifies `startup_cleanup()` marks them `interrupted` without touching `completed` rows.

**Scheduler job callable:** `TestJobExecution` calls `fire_job_now()` directly rather than waiting for a cron trigger. It verifies the callable passes the right arguments to `zone_manager.activate()`, swallows `ZoneBusyError`, and swallows unexpected errors — both are safety requirements, not implementation details.

---

### Environment variables

| Variable | Default | Purpose |
|---|---|---|
| `MOCK_GPIO` | `1` | `1` = software mock (no hardware). `0` = real RPi.GPIO (Pi only). Forced to `1` by `conftest.py` for all tests. |
| `DATABASE_URL` | `sqlite:///sprinkler.db` | Override to use a different DB path or engine. Tests use `sqlite:///:memory:`. |
| `DEBUG` | `0` | Flask debug mode. Never enable in production. |

---

### Adding new tests

1. Write the test first, confirm it fails with `ModuleNotFoundError` or `AttributeError`.
2. Implement the minimum code to make it pass.
3. Run the full suite to confirm nothing regressed: `python -m pytest tests/`.

New test files go in `tests/`. Use the fixtures from `tests/conftest.py` — `db`, `session`, `zone`, `two_zones`, `client`, `client_with_zone`, `client_with_two_zones` — rather than setting up DB state manually.
