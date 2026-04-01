# Pi Sprinkler Controller
> Working design reference — update as implementation evolves

---

## Table of Contents
1. [Project Overview](#1-project-overview)
2. [Hardware](#2-hardware)
3. [Architecture](#3-architecture)
4. [Project Structure](#4-project-structure)
5. [Database Schema](#5-database-schema)
6. [API Specification](#6-api-specification)
7. [Key Design Decisions](#7-key-design-decisions)
8. [Dependencies](#8-dependencies)

---

## 1. Project Overview

A Raspberry Pi-based residential irrigation controller replacing a commercial timer. Controls up to 8 zones (expandable to 12) via a relay bank connected to 24VAC solenoid valves. Provides a web UI for schedule management and manual zone control, accessible on the local network.

**Goals**
- Replace existing RainBird timer with a network-accessible controller
- Web UI for schedule editing and manual zone triggering
- Persistent run history
- Survive power outages cleanly (auto-restart, startup cleanup)
- Expandable to 12 zones with additional relay bank

**Non-goals (v1)**
- Cloud connectivity or remote access outside home network
- Weather-based skip logic (architecture supports adding this later)
- Mobile app (responsive web UI is sufficient)

---

## 2. Hardware

### Controller Options

Both boards run the same code. The 3B+ is the recommended choice for a permanent install.

| Feature | Zero 2W | 3B+ |
|---|---|---|
| RAM | 512 MB | 1 GB |
| CPU | 4× A53 @ 1 GHz | 4× A53 @ 1.4 GHz |
| USB | 1× micro USB (OTG) | 4× full USB-A |
| Ethernet | WiFi only | Gigabit (capped ~300 Mbps) |
| Power draw (idle) | ~0.4 W | ~1.9 W |
| Boot time | Slower | Faster |

> **Recommendation:** 3B+ for wired Ethernet reliability and faster recovery after power outages. Code is identical on both.

Both boards use the same 40-pin GPIO header — same pinout, same 3.3 V logic, same current limits. A Python script written for one runs unchanged on the other.

### Component List

| Component | Notes |
|---|---|
| Raspberry Pi 3B+ (or Zero 2W) | Controller |
| Official USB-C power supply — 5 V 3 A | Use official Pi supply; cheap knockoffs cause SD card corruption |
| SainSmart 8-channel 5 V relay board (active-low) | Coil draw ~20 mA each; 8 coils = 160 mA total, within Pi 5 V pin budget |
| RainBird 24 VAC transformer | Existing — reused |
| 1 A fast-blow fuse + panel-mount holder | Inline on 24 VAC secondary output |
| 8× 1N4007 diodes | Flyback protection — one across each relay output terminal pair |
| 9-position screw terminal block | 8 zones + 1 common |
| 6"×4" ABS project enclosure | Houses Pi + relay board |
| 18 AWG wire | 24 VAC runs |
| 22 AWG Dupont female-to-female jumpers | GPIO → relay board |
| Strain relief grommets | Where wires exit enclosure |

### GPIO Pin Assignments (BCM numbering)

| Zone | BCM Pin | Physical Pin |
|---|---|---|
| Zone 1 | 17 | 11 |
| Zone 2 | 27 | 13 |
| Zone 3 | 22 | 15 |
| Zone 4 | 5 | 29 |
| Zone 5 | 6 | 31 |
| Zone 6 | 13 | 33 |
| Zone 7 | 19 | 35 |
| Zone 8 | 26 | 37 |

> Pin assignments are defined in `config.py` as `ZONE_PINS = {1: 17, 2: 27, ...}` and can be changed there without touching application logic.

### Wiring Notes

- **Power domains are separate:** Pi runs on 5 V DC from its own USB-C supply. The relay board's coils draw 5 V from the Pi's 5 V pin (pin 2). The 24 VAC valve side is electrically isolated from the DC side — this is the whole point of the relay.
- **Active-low board:** The SainSmart board triggers a relay when the GPIO pin goes LOW. This is the default assumed in `gpio_manager.py`. Reverse the logic constant in `config.py` if using an active-high board.
- **Flyback diodes:** Solder one 1N4007 directly across each relay's NO and COM terminals, cathode band toward COM. Protects against voltage spikes when the valve solenoid de-energises.
- **24 VAC common bus:** Bridge all relay COM terminals together. One wire from the RainBird transformer 24 VAC hot → fuse → COM bus. The transformer common (white) goes to the shared valve common terminal.
- **Wire routing:** Keep 24 VAC wiring on one side of the enclosure, DC/GPIO bundle on the other. Physical separation reduces interference.

---

## 3. Architecture

The application is a single Python process managed by systemd. It layers cleanly from HTTP down to hardware with a strict rule: **imports only flow downward**. No layer imports from a layer above it.

```
┌─────────────────────────────────────┐
│           Web browser               │  Schedule editor, manual control
└──────────────┬──────────────────────┘
               │ HTTP
┌──────────────▼──────────────────────┐
│     Web layer (Flask)               │  REST API, serves static UI
└──────────┬──────────────┬───────────┘
           │              │
┌──────────▼───┐  ┌───────▼───────────┐
│ Zone manager │  │    Scheduler       │
│ (core logic) │  │  (APScheduler)     │
└──────┬───────┘  └──────┬────────────┘
       │                 │
┌──────▼─────────────────▼────────────┐
│         Data layer (SQLite)         │  Schedules, zone config, run history
└──────────────┬──────────────────────┘
               │
┌──────────────▼──────────────────────┐
│          GPIO manager               │  Hardware abstraction / mock mode
└──────────────┬──────────────────────┘
               │
┌──────────────▼──────────────────────┐
│   GPIO pins → relay board → valves  │  Physical hardware
└─────────────────────────────────────┘
```

### Layer Responsibilities

**Web layer (`routes/`)** — HTTP only. Receives requests, validates input, delegates to zone manager or scheduler, returns responses. Has no knowledge of GPIO or relay state.

**Zone manager (`zone_manager.py`)** — All business logic and safety rules. Owns the single source of truth for which zone is active. Both manual triggers (from web routes) and scheduled triggers go through this layer. Enforces: one zone at a time, zone must be enabled, duration cannot exceed `max_duration_s`. Raises descriptive exceptions that the web layer catches and converts to HTTP error responses.

**Scheduler (`scheduler.py`)** — Wraps APScheduler. Loads active schedules from the database on startup and registers cron jobs. Each job calls `zone_manager.activate()`. Persists job state to SQLite so schedules survive reboots. Exposes `add_job`, `remove_job`, `list_jobs` for the web routes.

**Data layer (`models.py`, `database.py`)** — SQLAlchemy models and session management. No business logic. The single place that knows the database schema.

**GPIO manager (`gpio_manager.py`)** — Thin wrapper (~50 lines). Maps zone ID → GPIO pin, sets pin HIGH or LOW. Controlled by `GPIO_MOCK = True/False` in `config.py` (or `MOCK_GPIO` environment variable). In mock mode, prints to stdout instead of touching hardware — allows full development on a laptop.

**systemd service** — Wraps the whole Python process. Starts on boot, restarts automatically on crash. Configuration in `sprinkler.service`.

---

## 4. Project Structure

```
sprinkler/
├── app.py                  # Entry point — wires Flask, scheduler, DB together
├── config.py               # GPIO pin map, zone names, app settings, constants
├── models.py               # SQLAlchemy models: Zone, Schedule, RunLog
├── database.py             # DB init, session factory
├── gpio_manager.py         # Hardware abstraction — real GPIO or mock mode
├── zone_manager.py         # Business logic — on/off, safety rules, interlocks
├── scheduler.py            # APScheduler setup, job CRUD, cron triggers
├── routes/
│   ├── __init__.py
│   ├── zones.py            # GET/POST /api/zones — status, activate, deactivate
│   └── schedules.py        # GET/POST/PUT/DELETE /api/schedules
├── static/
│   ├── index.html          # Single-page UI — no build step
│   ├── app.js              # Vanilla JS — fetch API, update DOM
│   └── style.css
├── requirements.txt
└── sprinkler.service       # systemd unit file
```

### Import Dependency Rule

```
routes/ → zone_manager, scheduler, database
zone_manager → gpio_manager, database, models
scheduler → zone_manager, database, models
gpio_manager → config
database → models, config
models → (nothing)
config → (nothing)
```

Nothing imports from `routes/`. `gpio_manager` has no knowledge Flask exists. If you find yourself importing upward, the logic is in the wrong file.

---

## 5. Database Schema

Three tables. No ORM magic beyond basic relationships — keep it readable.

### `zones`

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | INTEGER | PK | Auto-increment |
| `name` | TEXT | NOT NULL | e.g. "Front lawn" |
| `pin` | INTEGER | NOT NULL, UNIQUE | BCM GPIO pin number |
| `enabled` | BOOLEAN | DEFAULT TRUE | Disabled zones reject activation |
| `max_duration_s` | INTEGER | DEFAULT 1800 | Per-zone safety cap (seconds) |
| `created_at` | DATETIME | NOT NULL | UTC |

> `pin` is UNIQUE at the database level — prevents accidental duplicate GPIO assignments.

### `schedules`

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | INTEGER | PK | Auto-increment |
| `zone_id` | INTEGER | FK → zones.id | |
| `name` | TEXT | NOT NULL | e.g. "Morning front lawn" |
| `cron_expr` | TEXT | NOT NULL | Standard 5-field cron: `0 6 * * 1,3,5` |
| `duration_s` | INTEGER | NOT NULL | Run duration in seconds |
| `enabled` | BOOLEAN | DEFAULT TRUE | Pauses APScheduler job when false |
| `created_at` | DATETIME | NOT NULL | UTC |
| `updated_at` | DATETIME | NOT NULL | UTC, updated on every write |

> `cron_expr` is passed directly to APScheduler — no translation layer needed.

### `run_logs`

| Column | Type | Constraints | Notes |
|---|---|---|---|
| `id` | INTEGER | PK | Auto-increment |
| `zone_id` | INTEGER | FK → zones.id | |
| `schedule_id` | INTEGER | FK → schedules.id, NULLABLE | NULL = manual trigger |
| `triggered_by` | TEXT | NOT NULL | `"manual"` or `"schedule"` |
| `started_at` | DATETIME | NOT NULL | UTC |
| `ended_at` | DATETIME | NULLABLE | NULL = currently running or interrupted |
| `actual_duration_s` | INTEGER | NULLABLE | May differ from scheduled duration |
| `status` | TEXT | NOT NULL | `"running"` \| `"completed"` \| `"interrupted"` \| `"error"` |

> `schedule_id` nullable — a NULL value means manual. `triggered_by` is denormalised so history queries don't need a join to answer "how was this started?"

> `ended_at` being NULL on startup means the zone was running when the process was killed. The startup cleanup routine handles this.

### Relationships

```
zones ──< schedules   (one zone has many schedules)
zones ──< run_logs    (one zone has many run log entries)
schedules ──< run_logs (one schedule triggers many runs; nullable)
```

---

## 6. API Specification

### Conventions

**Response envelope — every response uses this shape:**
```json
{ "data": { ... }, "error": null }
{ "data": null,    "error": { "code": "ZONE_BUSY", "message": "Zone 3 is already active" } }
```

**HTTP status codes:**

| Code | Meaning |
|---|---|
| 200 | Success with body |
| 201 | Resource created |
| 204 | Success, no body (DELETE) |
| 400 | Bad request — invalid field, bad cron expression, duration exceeds max |
| 404 | Resource not found |
| 409 | Conflict — zone already active, zone is disabled |
| 500 | Unexpected server error |

---

### Zones

#### `GET /api/zones`
List all zones with current active status and last run time.

**Response `data`:** array of Zone objects.

#### `GET /api/zones/:id`
Single zone detail.

**Response `data`:**
```json
{
  "id": 1,
  "name": "Front lawn",
  "pin": 17,
  "enabled": true,
  "max_duration_s": 1800,
  "is_active": false,
  "last_run_at": "2025-04-01T06:00:00Z",
  "created_at": "2025-01-01T00:00:00Z"
}
```

#### `PUT /api/zones/:id`
Update zone name, enabled flag, or max_duration_s.
> Pin is not editable after creation — change in `config.py` and re-seed.

**Request body:**
```json
{ "name": "Front lawn", "enabled": true, "max_duration_s": 900 }
```

#### `POST /api/zones/:id/activate`
Manually start a zone.

**Request body:**
```json
{ "duration_s": 300 }
```
**Errors:** `409` if another zone is already active; `409` if zone is disabled; `400` if `duration_s` exceeds `max_duration_s`.

#### `POST /api/zones/:id/deactivate`
Manually stop a running zone. No-op (200) if zone is not currently active.

#### `GET /api/zones/active`
Returns the currently running zone with elapsed/remaining time, or null.

**Response `data`:**
```json
{
  "zone_id": 3,
  "zone_name": "Back lawn",
  "started_at": "2025-04-01T06:03:00Z",
  "elapsed_s": 47,
  "remaining_s": 253
}
```
Returns `null` when no zone is active.

---

### Schedules

#### `GET /api/schedules`
List all schedules. Optional query param: `?zone_id=1`

**Response `data`:** array of Schedule objects.

#### `GET /api/schedules/:id`
Single schedule including computed `next_run_at`.

**Response `data`:**
```json
{
  "id": 1,
  "zone_id": 1,
  "name": "Morning front lawn",
  "cron_expr": "0 6 * * 1,3,5",
  "duration_s": 600,
  "enabled": true,
  "next_run_at": "2025-04-03T06:00:00Z",
  "created_at": "2025-01-01T00:00:00Z",
  "updated_at": "2025-01-01T00:00:00Z"
}
```

#### `POST /api/schedules`
Create a new schedule. Validates cron expression before saving. Registers APScheduler job immediately.

**Request body:**
```json
{ "zone_id": 1, "name": "Morning front lawn", "cron_expr": "0 6 * * 1,3,5", "duration_s": 600 }
```
**Errors:** `400` if cron expression is invalid; `404` if zone not found.

#### `PUT /api/schedules/:id`
Update schedule fields. Re-registers APScheduler job on save.

#### `PATCH /api/schedules/:id/toggle`
Enable or disable a schedule without deleting it. Pauses/resumes the APScheduler job, preserving the cron config.

#### `DELETE /api/schedules/:id`
Delete schedule and remove APScheduler job. Returns `204`.

---

### Run History

#### `GET /api/runs`
Paginated run history.

**Query params:** `?zone_id=1&limit=20&offset=0`

**Response `data`:**
```json
{
  "runs": [ { "id": 1, "zone_id": 1, "schedule_id": 1, "triggered_by": "schedule",
              "started_at": "...", "ended_at": "...", "actual_duration_s": 598, "status": "completed" } ],
  "total": 84,
  "limit": 20,
  "offset": 0
}
```

#### `GET /api/zones/:id/runs`
Run history scoped to a single zone, newest first. Accepts `?limit=` and `?offset=`.

---

### System

#### `GET /api/status`
Overall system state.

**Response `data`:**
```json
{
  "active_zone": null,
  "scheduler_running": true,
  "zone_count": 8,
  "uptime_s": 3600
}
```

#### `GET /api/health`
Lightweight liveness check — returns `200 OK` with `{ "data": "ok", "error": null }`.
Used by systemd or a monitoring script to detect crashes.

---

## 7. Key Design Decisions

### One zone at a time
`zone_manager` holds a single piece of in-process state: the currently active zone and its start time. All activation requests go through it. There is no path to the GPIO that bypasses this check — not from the web layer, not from the scheduler.

### GPIO mock mode
`gpio_manager.py` has two modes controlled by `MOCK_GPIO` in `config.py` (or the `MOCK_GPIO` environment variable). In mock mode, activating a zone prints to stdout instead of touching hardware. The rest of the application is completely unaware this distinction exists. This allows full development and testing on a laptop.

### Startup cleanup
On boot, `app.py` scans `run_logs` for rows where `ended_at IS NULL` and `status = 'running'`. These are zombie runs from a previous crash or power outage. It marks them `status = 'interrupted'` and sets all GPIO pins LOW. Without this, the UI can show a zone as "running" after a reboot.

### APScheduler + SQLite persistence
APScheduler is configured with a `SQLAlchemyJobStore` pointing at the same SQLite database. Scheduled jobs survive process restarts without any extra work. On startup, the scheduler reloads all persisted jobs automatically.

### No framework on the frontend
`static/` is plain HTML, vanilla JS, and CSS. No React, no build step, no npm on the Pi. Flask serves it directly. The UI makes `fetch()` calls to the API and updates the DOM. Deployable with a single `python app.py`.

### Cron expressions stored raw
`cron_expr` stores the standard 5-field cron string exactly as the user enters it. APScheduler accepts this directly via `CronTrigger.from_crontab()`. Validation on POST/PUT: if APScheduler rejects the expression, a `400` is returned before any DB write.

### Per-zone max duration
`zones.max_duration_s` is a per-zone safety cap. A drip zone can cap at 10 minutes while a lawn zone allows 30. Any activation request — manual or scheduled — that exceeds this cap is rejected with `400`.

### Response envelope
All responses use `{ "data": ..., "error": null }` or `{ "data": null, "error": { "code": "...", "message": "..." } }`. Error codes are machine-readable strings (`ZONE_BUSY`, `ZONE_DISABLED`, `INVALID_CRON`, etc.) for use in frontend logic and tests.

---

## 8. Dependencies

```
# requirements.txt
flask>=3.0
apscheduler>=3.10
sqlalchemy>=2.0
RPi.GPIO>=0.7        # Only needed on Pi hardware; excluded in mock/dev mode
```

**Python version:** 3.11+ (ships on current Raspberry Pi OS)

**OS:** Raspberry Pi OS (Bookworm, 32-bit or 64-bit — code is identical)

**systemd:** Included in all Raspberry Pi OS releases; used for process management and auto-restart.

---

## Appendix: `sprinkler.service` (systemd unit)

```ini
[Unit]
Description=Pi Sprinkler Controller
After=network.target

[Service]
Type=simple
User=pi
WorkingDirectory=/home/pi/sprinkler
ExecStart=/home/pi/sprinkler/venv/bin/python app.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Install with:
```bash
sudo cp sprinkler.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable sprinkler
sudo systemctl start sprinkler
```

---

*Last updated: initial design pass — pre-implementation*
