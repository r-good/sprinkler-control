"""
Tests for routes/zones.py — the HTTP boundary for zone operations.

Written BEFORE implementation. These define the HTTP contract:

Response envelope (every single response, success or error):
  {"data": <payload or null>, "error": null}
  {"data": null, "error": {"code": "...", "message": "..."}}

This file tests:
  GET  /api/zones                 list all zones
  GET  /api/zones/active          currently running zone or null
  GET  /api/zones/:id             single zone detail
  PUT  /api/zones/:id             update name / enabled / max_duration_s
  POST /api/zones/:id/activate    start a zone
  POST /api/zones/:id/deactivate  stop a zone
  GET  /api/zones/:id/runs        run history scoped to a zone
  GET  /api/health                liveness check
  GET  /api/status                system overview

Key invariants tested:
  - Every response has both "data" and "error" keys
  - Correct HTTP status codes for every outcome
  - Error responses carry a machine-readable "code" field
  - Route validations happen BEFORE the zone_manager is called
  - Pin is not exposed in PUT (read-only after creation)
  - Deactivate is always 200 — even when nothing is running
"""
import json
import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def jget(client, url):
    return client.get(url, content_type="application/json")


def jpost(client, url, body=None):
    return client.post(url, json=body or {}, content_type="application/json")


def jput(client, url, body=None):
    return client.put(url, json=body or {}, content_type="application/json")


def assert_envelope(resp):
    """Every response must have exactly the two envelope keys."""
    data = resp.get_json()
    assert data is not None, "Response body is not JSON"
    assert "data"  in data, f"Missing 'data' key: {data}"
    assert "error" in data, f"Missing 'error' key: {data}"
    return data


# ---------------------------------------------------------------------------
# GET /api/health
# ---------------------------------------------------------------------------

class TestHealth:

    def test_health_returns_200(self, client):
        r = jget(client, "/api/health")
        assert r.status_code == 200

    def test_health_envelope(self, client):
        r = jget(client, "/api/health")
        d = assert_envelope(r)
        assert d["error"] is None
        assert d["data"] == "ok"


# ---------------------------------------------------------------------------
# GET /api/status
# ---------------------------------------------------------------------------

class TestStatus:

    def test_status_returns_200(self, client_with_zone):
        r = jget(client_with_zone, "/api/status")
        assert r.status_code == 200

    def test_status_has_required_fields(self, client_with_zone):
        r = jget(client_with_zone, "/api/status")
        d = assert_envelope(r)
        payload = d["data"]
        assert "active_zone"       in payload
        assert "scheduler_running" in payload
        assert "zone_count"        in payload
        assert "uptime_s"          in payload

    def test_status_active_zone_null_when_idle(self, client_with_zone):
        r = jget(client_with_zone, "/api/status")
        d = assert_envelope(r)
        assert d["data"]["active_zone"] is None

    def test_status_zone_count_matches_db(self, client_with_two_zones):
        r = jget(client_with_two_zones, "/api/status")
        d = assert_envelope(r)
        assert d["data"]["zone_count"] == 2


# ---------------------------------------------------------------------------
# GET /api/zones
# ---------------------------------------------------------------------------

class TestListZones:

    def test_list_zones_200(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones")
        assert r.status_code == 200

    def test_list_zones_returns_array(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones")
        d = assert_envelope(r)
        assert isinstance(d["data"], list)

    def test_list_zones_count(self, client_with_two_zones):
        r = jget(client_with_two_zones, "/api/zones")
        d = assert_envelope(r)
        assert len(d["data"]) == 2

    def test_list_zones_empty_db(self, client):
        """No zones seeded — should return empty list, not 404."""
        r = jget(client, "/api/zones")
        d = assert_envelope(r)
        assert d["data"] == []

    def test_zone_object_has_required_fields(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones")
        d = assert_envelope(r)
        z = d["data"][0]
        for field in ("id", "name", "pin", "enabled", "max_duration_s",
                      "is_active", "created_at"):
            assert field in z, f"Missing field {field!r} in zone object"

    def test_is_active_false_when_idle(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones")
        d = assert_envelope(r)
        assert d["data"][0]["is_active"] is False


# ---------------------------------------------------------------------------
# GET /api/zones/active
# ---------------------------------------------------------------------------

class TestActiveZone:

    def test_active_returns_null_when_idle(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones/active")
        assert r.status_code == 200
        d = assert_envelope(r)
        assert d["data"] is None

    def test_active_returns_info_when_running(self, client_with_zone, app):
        # Activate zone 1 directly through ZoneManager
        zm = app.config["ZONE_MANAGER"]
        zm.activate(zone_id=1, duration_s=120)

        r = jget(client_with_zone, "/api/zones/active")
        d = assert_envelope(r)
        payload = d["data"]
        assert payload is not None
        assert payload["zone_id"]   == 1
        assert "elapsed_s"          in payload
        assert "remaining_s"        in payload
        assert "started_at"         in payload

    def test_active_remaining_is_non_negative(self, client_with_zone, app):
        zm = app.config["ZONE_MANAGER"]
        zm.activate(zone_id=1, duration_s=300)

        r = jget(client_with_zone, "/api/zones/active")
        d = assert_envelope(r)
        assert d["data"]["remaining_s"] >= 0


# ---------------------------------------------------------------------------
# GET /api/zones/:id
# ---------------------------------------------------------------------------

class TestGetZone:

    def test_get_existing_zone_200(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones/1")
        assert r.status_code == 200

    def test_get_zone_shape(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones/1")
        d = assert_envelope(r)
        z = d["data"]
        for field in ("id", "name", "pin", "enabled", "max_duration_s",
                      "is_active", "created_at"):
            assert field in z

    def test_get_nonexistent_zone_404(self, client):
        r = jget(client, "/api/zones/999")
        assert r.status_code == 404
        d = assert_envelope(r)
        assert d["error"]["code"] == "ZONE_NOT_FOUND"

    def test_get_zone_correct_data(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones/1")
        d = assert_envelope(r)
        z = d["data"]
        assert z["id"]   == 1
        assert z["name"] == "Front lawn"
        assert z["pin"]  == 17


# ---------------------------------------------------------------------------
# PUT /api/zones/:id
# ---------------------------------------------------------------------------

class TestUpdateZone:

    def test_update_name_200(self, client_with_zone):
        r = jput(client_with_zone, "/api/zones/1", {"name": "Backyard"})
        assert r.status_code == 200

    def test_update_name_persists(self, client_with_zone):
        jput(client_with_zone, "/api/zones/1", {"name": "Backyard"})
        r = jget(client_with_zone, "/api/zones/1")
        d = assert_envelope(r)
        assert d["data"]["name"] == "Backyard"

    def test_update_enabled_false(self, client_with_zone):
        r = jput(client_with_zone, "/api/zones/1", {"enabled": False})
        assert r.status_code == 200
        d = assert_envelope(r)
        assert d["data"]["enabled"] is False

    def test_update_max_duration(self, client_with_zone):
        r = jput(client_with_zone, "/api/zones/1", {"max_duration_s": 900})
        assert r.status_code == 200
        d = assert_envelope(r)
        assert d["data"]["max_duration_s"] == 900

    def test_update_nonexistent_zone_404(self, client):
        r = jput(client, "/api/zones/999", {"name": "Ghost"})
        assert r.status_code == 404

    def test_pin_cannot_be_updated(self, client_with_zone):
        """Pin is read-only after creation — silently ignored or rejected, but NOT changed."""
        r = jput(client_with_zone, "/api/zones/1", {"pin": 99})
        # Either 400 or 200 with pin unchanged — both are acceptable
        if r.status_code == 200:
            d = assert_envelope(r)
            assert d["data"]["pin"] == 17   # original pin unchanged
        else:
            assert r.status_code == 400

    def test_update_partial_fields_only_changes_given(self, client_with_zone):
        """Only specified fields change; others are untouched."""
        jput(client_with_zone, "/api/zones/1", {"name": "New name"})
        r = jget(client_with_zone, "/api/zones/1")
        d = assert_envelope(r)
        assert d["data"]["enabled"]        is True    # unchanged
        assert d["data"]["max_duration_s"] == 1800    # unchanged


# ---------------------------------------------------------------------------
# POST /api/zones/:id/activate
# ---------------------------------------------------------------------------

class TestActivateZone:

    def test_activate_success_200(self, client_with_zone):
        r = jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": 60})
        assert r.status_code == 200

    def test_activate_response_envelope(self, client_with_zone):
        r = jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": 60})
        d = assert_envelope(r)
        assert d["error"] is None

    def test_activate_zone_now_appears_in_active(self, client_with_zone):
        jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": 60})
        r = jget(client_with_zone, "/api/zones/active")
        d = assert_envelope(r)
        assert d["data"]["zone_id"] == 1

    def test_activate_missing_duration_400(self, client_with_zone):
        r = jpost(client_with_zone, "/api/zones/1/activate", {})
        assert r.status_code == 400

    def test_activate_duration_not_integer_400(self, client_with_zone):
        r = jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": "long time"})
        assert r.status_code == 400

    def test_activate_duration_zero_400(self, client_with_zone):
        r = jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": 0})
        assert r.status_code == 400

    def test_activate_duration_exceeds_max_400(self, client_with_zone):
        r = jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": 9999})
        assert r.status_code == 400
        d = assert_envelope(r)
        assert d["error"]["code"] == "DURATION_EXCEEDED"

    def test_activate_nonexistent_zone_404(self, client):
        r = jpost(client, "/api/zones/999/activate", {"duration_s": 60})
        assert r.status_code == 404
        d = assert_envelope(r)
        assert d["error"]["code"] == "ZONE_NOT_FOUND"

    def test_activate_disabled_zone_409(self, client, db, session):
        from tests.conftest import make_zone
        make_zone(session, zone_id=1, pin=17, enabled=False)
        r = jpost(client, "/api/zones/1/activate", {"duration_s": 60})
        assert r.status_code == 409
        d = assert_envelope(r)
        assert d["error"]["code"] == "ZONE_DISABLED"

    def test_activate_while_busy_409(self, client_with_two_zones):
        jpost(client_with_two_zones, "/api/zones/1/activate", {"duration_s": 60})
        r = jpost(client_with_two_zones, "/api/zones/2/activate", {"duration_s": 60})
        assert r.status_code == 409
        d = assert_envelope(r)
        assert d["error"]["code"] == "ZONE_BUSY"


# ---------------------------------------------------------------------------
# POST /api/zones/:id/deactivate
# ---------------------------------------------------------------------------

class TestDeactivateZone:

    def test_deactivate_running_zone_200(self, client_with_zone):
        jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": 60})
        r = jpost(client_with_zone, "/api/zones/1/deactivate")
        assert r.status_code == 200

    def test_deactivate_clears_active_zone(self, client_with_zone):
        jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": 60})
        jpost(client_with_zone, "/api/zones/1/deactivate")
        r = jget(client_with_zone, "/api/zones/active")
        d = assert_envelope(r)
        assert d["data"] is None

    def test_deactivate_when_idle_is_200_noop(self, client_with_zone):
        """Deactivating when nothing is running must return 200, not an error."""
        r = jpost(client_with_zone, "/api/zones/1/deactivate")
        assert r.status_code == 200

    def test_deactivate_noop_has_clean_envelope(self, client_with_zone):
        r = jpost(client_with_zone, "/api/zones/1/deactivate")
        d = assert_envelope(r)
        assert d["error"] is None


# ---------------------------------------------------------------------------
# GET /api/zones/:id/runs
# ---------------------------------------------------------------------------

class TestZoneRunHistory:

    def test_zone_runs_200(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones/1/runs")
        assert r.status_code == 200

    def test_zone_runs_empty_list(self, client_with_zone):
        r = jget(client_with_zone, "/api/zones/1/runs")
        d = assert_envelope(r)
        assert d["data"]["runs"] == []
        assert d["data"]["total"] == 0

    def test_zone_runs_after_activation(self, client_with_zone):
        jpost(client_with_zone, "/api/zones/1/activate", {"duration_s": 60})
        jpost(client_with_zone, "/api/zones/1/deactivate")
        r = jget(client_with_zone, "/api/zones/1/runs")
        d = assert_envelope(r)
        assert d["data"]["total"] == 1
        run = d["data"]["runs"][0]
        assert run["zone_id"]  == 1
        assert run["status"]   == "completed"

    def test_zone_runs_404_for_unknown_zone(self, client):
        r = jget(client, "/api/zones/999/runs")
        assert r.status_code == 404

    def test_zone_runs_respects_limit_param(self, client_with_zone, app):
        zm = app.config["ZONE_MANAGER"]
        for _ in range(5):
            zm.activate(zone_id=1, duration_s=1)
            zm.deactivate()
        r = jget(client_with_zone, "/api/zones/1/runs?limit=3")
        d = assert_envelope(r)
        assert len(d["data"]["runs"]) == 3
        assert d["data"]["total"]     == 5

    def test_zone_runs_newest_first(self, client_with_zone, app):
        """Results should be ordered newest-first."""
        zm = app.config["ZONE_MANAGER"]
        zm.activate(zone_id=1, duration_s=1)
        zm.deactivate()
        zm.activate(zone_id=1, duration_s=1)
        zm.deactivate()

        r = jget(client_with_zone, "/api/zones/1/runs")
        d = assert_envelope(r)
        runs = d["data"]["runs"]
        assert runs[0]["id"] > runs[1]["id"]   # higher ID = newer
