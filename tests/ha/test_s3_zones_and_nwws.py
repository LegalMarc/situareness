"""Tests for S3 official NWS zone geometry qualification and NWWS-OI comparison."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sys
import types
import unittest

PACKAGE = "situareness_s3_test"
pkg = types.ModuleType(PACKAGE)
pkg.__path__ = [
    str(Path(__file__).resolve().parents[2] / "custom_components" / "situareness")
]
sys.modules[PACKAGE] = pkg
domain = importlib.import_module(PACKAGE + ".domain")
nwws = importlib.import_module(PACKAGE + ".nwws")
zones = importlib.import_module(PACKAGE + ".zones")


def _square(lon0=-74.1, lat0=40.6, lon1=-73.9, lat1=40.8):
    return [
        [
            [lon0, lat0],
            [lon1, lat0],
            [lon1, lat1],
            [lon0, lat1],
            [lon0, lat0],
        ]
    ]


class _FakeContent:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    async def iter_chunked(self, size: int):
        for i in range(0, len(self._payload), size):
            yield self._payload[i : i + size]


class _FakeResponse:
    def __init__(self, status: int, payload: bytes, headers=None) -> None:
        self.status = status
        self.content = _FakeContent(payload)
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self._response


class S3ZonesAndNwwsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

    def _zone_only_alert(self, zone_urls):
        sent = (self.now - timedelta(minutes=2)).isoformat()
        exp = (self.now + timedelta(minutes=40)).isoformat()
        feat = {
            "type": "Feature",
            "id": "https://api.weather.gov/alerts/zone-only-1",
            "geometry": None,
            "properties": {
                "id": "zone-only-1",
                "sender": "w-nws.webmaster@noaa.gov",
                "sent": sent,
                "effective": sent,
                "expires": exp,
                "event": "Tornado Warning",
                "status": "Actual",
                "messageType": "Alert",
                "urgency": "Immediate",
                "certainty": "Observed",
                "instruction": "Take shelter immediately.",
                "affectedZones": zone_urls,
                "references": [],
            },
        }
        return domain.normalize(feat)

    def test_zone_url_validation_rejects_county_and_ssrf_urls(self) -> None:
        self.assertIsNotNone(
            domain.valid_zone_url("https://api.weather.gov/zones/forecast/NYZ072")
        )
        self.assertIsNotNone(
            domain.valid_zone_url("https://api.weather.gov/zones/coastal/DCC001")
        )
        self.assertIsNone(
            domain.valid_zone_url("https://api.weather.gov/zones/county/NYC061")
        )
        self.assertIsNone(
            domain.valid_zone_url("https://evil.example/zones/forecast/NYZ072")
        )
        self.assertIsNone(
            domain.valid_zone_url("https://api.weather.gov/zones/forecast/NYZ072?x=1")
        )

    def test_zone_geometry_boundary_holes_ttl_and_qualify_gate(self) -> None:
        zone_url = "https://api.weather.gov/zones/forecast/NYZ072"
        poly_with_hole = {
            "type": "Polygon",
            "coordinates": [
                _square(-74.1, 40.6, -73.9, 40.8)[0],
                _square(-74.02, 40.68, -73.98, 40.72)[0],
            ],
        }
        cache = zones.ZoneGeometryCache(max_entries=2, ttl=timedelta(hours=24))
        record = {
            "zone_url": zone_url,
            "zone_type": "forecast",
            "zone_id": "NYZ072",
            "source": "api.weather.gov",
            "geometry": poly_with_hole,
            "fetched_at": (self.now - timedelta(hours=1)).isoformat(),
            "effective_date": (self.now - timedelta(days=5)).isoformat(),
            "expiration_date": (self.now + timedelta(days=5)).isoformat(),
        }
        self.assertTrue(cache.put(record, self.now))
        fresh, missing = cache.resolve_alert_zones(
            [zone_url, "https://api.weather.gov/zones/county/NYC061"], self.now
        )
        self.assertEqual(len(fresh), 1)
        self.assertEqual(missing, [])

        # Point inside outer ring & exact boundary match; hole interior & hole boundary fail closed.
        self.assertTrue(zones.match_point_in_zones([-74.05, 40.7], fresh, self.now))
        self.assertTrue(zones.match_point_in_zones([-74.1, 40.7], fresh, self.now))
        self.assertFalse(zones.match_point_in_zones([-74.0, 40.7], fresh, self.now))
        self.assertFalse(zones.match_point_in_zones([-74.02, 40.7], fresh, self.now))

        # Stale / expired / future-skewed records fail closed.
        stale = {**record, "fetched_at": (self.now - timedelta(hours=25)).isoformat()}
        self.assertFalse(zones.is_zone_fresh(stale, self.now))
        skewed = {
            **record,
            "fetched_at": (self.now + timedelta(minutes=10)).isoformat(),
        }
        self.assertFalse(zones.is_zone_fresh(skewed, self.now))
        expired = {
            **record,
            "expiration_date": (self.now - timedelta(minutes=1)).isoformat(),
        }
        self.assertFalse(zones.is_zone_fresh(expired, self.now))

        # qualify() fails closed by default and succeeds only with opt-in flag + alert's affectedZones.
        ev = self._zone_only_alert([zone_url])
        base_cfg = {
            "approved_rules": {"Tornado Warning": ["Take shelter immediately."]},
            "locations": {"site_a": {"point": [-74.05, 40.7]}},
        }
        self.assertFalse(
            domain.qualify(ev, base_cfg, self.now, {ev["id"]: fresh})["qualifies"]
        )
        opt_cfg = {**base_cfg, "allow_zone_geometry_qualification": True}
        decision = domain.qualify(ev, opt_cfg, self.now, {ev["id"]: fresh})
        self.assertTrue(decision["qualifies"])
        self.assertEqual(decision["affected"], ["site_a"])

        # Unrelated zone cache entry not listed in event.affected_zones never qualifies.
        other_ev = self._zone_only_alert(
            ["https://api.weather.gov/zones/forecast/DCZ001"]
        )
        self.assertFalse(
            domain.qualify(other_ev, opt_cfg, self.now, {other_ev["id"]: fresh})[
                "qualifies"
            ]
        )

    def test_fetch_zone_geometry_bounds_and_no_redirects(self) -> None:
        zone_url = "https://api.weather.gov/zones/forecast/NYZ072"
        payload = json.dumps(
            {
                "geometry": {"type": "Polygon", "coordinates": _square()},
                "properties": {"effectiveDate": "2026-01-01T00:00:00Z"},
            }
        ).encode()
        session = _FakeSession(
            _FakeResponse(200, payload, headers={"ETag": '"z-etag-1"'})
        )
        record = asyncio.run(zones.fetch_zone_geometry(session, zone_url, self.now))
        self.assertEqual(record["zone_id"], "NYZ072")
        self.assertEqual(record["etag"], '"z-etag-1"')
        self.assertFalse(session.calls[0][1]["allow_redirects"])
        with self.assertRaises(ValueError):
            asyncio.run(
                zones.fetch_zone_geometry(
                    session, "https://api.weather.gov/zones/county/NYC061", self.now
                )
            )

    def test_nwws_wmo_awips_parser_backoff_and_reconciliation(self) -> None:
        stanza = (
            "<x xmlns='nwws-oi' id='stanza-1' cccc='KOKX' ttaaii='WFUS51' "
            "awips_id='TOROKX' issue='2026-12-10T12:00:00Z'>"
            "/O.NEW.KOKX.TO.W.0001.261210T1200Z-261210T1245Z/\n"
            "NYZ072-101245-\nTAKE SHELTER NOW.</x>"
        )
        parsed = nwws.parse_wmo_awips_stanza(stanza, self.now)
        self.assertEqual(parsed["correlation_keys"], ["KOKX:TO:W:0001"])
        self.assertFalse(parsed["has_cancel_vtec"])
        self.assertFalse(parsed["cap_authoritative"])

        cancel_stanza = stanza.replace("O.NEW", "O.CAN").replace("stanza-1", "stanza-2")
        parsed_cancel = nwws.parse_wmo_awips_stanza(cancel_stanza, self.now)
        self.assertTrue(parsed_cancel["has_cancel_vtec"])
        self.assertFalse(parsed_cancel["cap_authoritative"])

        with self.assertRaises(ValueError):
            nwws.parse_wmo_awips_stanza(
                "<!DOCTYPE x [<!ENTITY lol 'x'>]><x/>", self.now
            )
        with self.assertRaises(ValueError):
            nwws.parse_wmo_awips_stanza("x" * (nwws.MAX_STANZA_BYTES + 1), self.now)

        # Connection backoff and degraded gap preservation without erasing CAP state.
        conn = nwws.NwwsConnectionState(enabled=True, credentials_configured=True)
        self.assertEqual(conn.mark_failure(self.now), 5)
        self.assertEqual(conn.mark_failure(self.now + timedelta(seconds=5)), 10)
        self.assertTrue(conn.health_snapshot()["nwws_degraded"])
        conn.mark_connected(self.now + timedelta(seconds=20))
        snap = conn.health_snapshot()
        self.assertEqual(snap["status"], "connected")
        self.assertEqual(snap["gap_count"], 1)

        # TransportComparator counts + cross-transport single lineage reconciliation.
        comp = nwws.TransportComparator()
        comp.record("KOKX:TO:W:0001", "nwws", self.now)
        comp.record("KOKX:TO:W:0001", "api", self.now + timedelta(seconds=8))
        comp.record("KOKX:FF:W:0002", "api", self.now + timedelta(seconds=12))
        summary = comp.summary()
        self.assertEqual(summary["nwws_first"], 1)
        self.assertEqual(summary["api_only_count"], 1)
        self.assertEqual(summary["missing_from_nwws"], ["KOKX:FF:W:0002"])
        self.assertEqual(summary["median_api_minus_nwws_ms"], 8000.0)

        # NWWS CAN cannot cancel without authoritative CAP Cancel; API Cancel reconciles one lineage.
        lineages = nwws.reconcile_cross_transport(
            api_events=[
                {
                    "id": "https://api.weather.gov/alerts/a1",
                    "correlation_key": "KOKX:TO:W:0001",
                    "message_type": "Alert",
                    "state": "active",
                }
            ],
            nwws_products=[parsed, parsed_cancel],
        )
        self.assertEqual(lineages["KOKX:TO:W:0001"]["state"], "active")
        self.assertEqual(
            set(lineages["KOKX:TO:W:0001"]["seen_transports"]), {"api", "nwws"}
        )
        lineages = nwws.reconcile_cross_transport(
            api_events=[
                {
                    "id": "https://api.weather.gov/alerts/c1",
                    "correlation_key": "KOKX:TO:W:0001",
                    "message_type": "Cancel",
                    "state": "cancelled",
                }
            ],
            nwws_products=[],
            existing_lineages=lineages,
        )
        self.assertEqual(lineages["KOKX:TO:W:0001"]["state"], "cancelled")
        self.assertEqual(len(lineages["KOKX:TO:W:0001"]["cap_ids"]), 2)
