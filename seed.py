"""
seed.py — Populate the sprinkler database with zones from config.py.

Run this once after first install (or after wiping the DB).
Safe to run again — existing zones are left untouched; only missing ones are added.

Usage:
    python seed.py                      # uses DATABASE_URL from config.py
    DATABASE_URL=sqlite:///custom.db python seed.py
"""
import sys
import config
import database
from models import Zone
from datetime import datetime, timezone


ZONE_NAMES = {
    1: "Backyard West",
    2: "Backyard, Southwest",
    3: "Backyard, Plums",
    4: "Backyard, South-Maple",
    5: "Backyard, Grapes-Drip",
    6: "Front, North",
    7: "Front, South",
    8: "Front, Middle",
    9: "Front, Southeast-Apple"
}


def seed(db_url: str | None = None, zone_names: dict | None = None) -> int:
    """
    Seed zones from config.ZONE_PINS into the database.

    Parameters
    ----------
    db_url : str | None
        Database URL to use. Defaults to config.DATABASE_URL.
    zone_names : dict | None
        Override zone display names: {zone_id: "My Name"}.
        Defaults to "Zone 1" … "Zone 8".

    Returns
    -------
    int
        Number of zones actually inserted (0 if all already existed).
    """
    database.init_db(db_url)
    names   = {**ZONE_NAMES, **(zone_names or {})}
    created = 0

    with database.session_scope() as session:
        for zone_id, pin in sorted(config.ZONE_PINS.items()):
            existing = session.get(Zone, zone_id)
            if existing is not None:
                print(f"  skip  Zone {zone_id} ({existing.name})  already exists")
                continue

            name = names.get(zone_id, f"Zone {zone_id}")
            zone = Zone(
                id             = zone_id,
                name           = name,
                pin            = pin,
                enabled        = True,
                max_duration_s = config.DEFAULT_MAX_DURATION_S,
                created_at     = datetime.now(timezone.utc).replace(tzinfo=None),
            )
            session.add(zone)
            print(f"  add   Zone {zone_id} ({name})  GPIO {pin}")
            created += 1

    return created


if __name__ == "__main__":
    print(f"Database: {config.DATABASE_URL}")
    print(f"Seeding {len(config.ZONE_PINS)} zone(s) from config.ZONE_PINS …")
    n = seed()
    if n == 0:
        print("Nothing to do — all zones already present.")
    else:
        print(f"\nDone. {n} zone(s) added.")
    sys.exit(0)
