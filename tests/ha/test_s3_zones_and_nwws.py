"""Tests for S3 official NWS zone geometry qualification and NWWS-OI comparison."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import importlib
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

PACKAGE = "situareness_s3_test"
pkg = types.ModuleType(PACKAGE)
pkg.__path__ = [
    str(Path(__file__).resolve().parents[2] / "custom_components" / "situareness")
]
sys.modules[PACKAGE] = pkg
config = importlib.import_module(PACKAGE + ".config")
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
    def __init__(self, response) -> None:
        self._responses = (
            list(response) if isinstance(response, (list, tuple)) else [response]
        )
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        resp = (
            self._responses.pop(0) if len(self._responses) > 1 else self._responses[0]
        )
        if isinstance(resp, BaseException):
            raise resp
        return resp


def _load_coordinator_module():
    def _mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    class _BaseCoordinator:
        def __init__(self, hass, *args, **kwargs):
            self.hass = hass
            self.config_entry = kwargs.get("config_entry")
            self.data = None

    class _UpdateFailed(Exception):
        pass

    class _ConfigEntryNotReady(Exception):
        pass

    class _Store:
        def __init__(self, *args, **kwargs):
            self.saved = []

        async def async_save(self, value):
            self.saved.append(value)

    pn = _mod(
        "homeassistant.components.persistent_notification",
        async_create=lambda *args, **kwargs: None,
        async_dismiss=lambda *args, **kwargs: None,
    )
    ha_modules = {
        "homeassistant": _mod("homeassistant"),
        "homeassistant.components": _mod(
            "homeassistant.components", persistent_notification=pn
        ),
        "homeassistant.components.persistent_notification": pn,
        "homeassistant.const": _mod(
            "homeassistant.const", Platform=types.SimpleNamespace(SENSOR="sensor")
        ),
        "homeassistant.exceptions": _mod(
            "homeassistant.exceptions", ConfigEntryNotReady=_ConfigEntryNotReady
        ),
        "homeassistant.helpers": _mod("homeassistant.helpers"),
        "homeassistant.helpers.aiohttp_client": _mod(
            "homeassistant.helpers.aiohttp_client",
            async_get_clientsession=lambda hass: hass.session,
        ),
        "homeassistant.helpers.storage": _mod(
            "homeassistant.helpers.storage", Store=_Store
        ),
        "homeassistant.helpers.update_coordinator": _mod(
            "homeassistant.helpers.update_coordinator",
            DataUpdateCoordinator=_BaseCoordinator,
            UpdateFailed=_UpdateFailed,
        ),
    }
    coord_pkg = "situareness_s3_coord_test"
    init_path = (
        Path(__file__).resolve().parents[2]
        / "custom_components"
        / "situareness"
        / "__init__.py"
    )
    spec = importlib.util.spec_from_file_location(
        coord_pkg, init_path, submodule_search_locations=[str(init_path.parent)]
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[coord_pkg] = mod
    with patch.dict(sys.modules, ha_modules):
        spec.loader.exec_module(mod)
    importlib.import_module(coord_pkg + ".zones")
    return mod, _Store


def _make_hass(session):
    async def _exec(fn, *args):
        return await asyncio.to_thread(fn, *args)

    services = types.SimpleNamespace(calls=[])

    async def _async_call(*args, **kwargs):
        services.calls.append((args, kwargs))

    services.async_call = _async_call
    config_entries = types.SimpleNamespace(
        async_update_entry=lambda entry, data=None: setattr(entry, "data", data)
    )
    return types.SimpleNamespace(
        session=session,
        async_add_executor_job=_exec,
        services=services,
        config_entries=config_entries,
        state="running",
    )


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
        fixture_path = (
            Path(__file__).resolve().parents[1]
            / "fixtures"
            / "sources"
            / "nws-zone-nyz072.json"
        )
        fixture_bytes = fixture_path.read_bytes()
        session = _FakeSession(
            [
                _FakeResponse(
                    200,
                    fixture_bytes,
                    headers=types.MappingProxyType({"etag": '"z-etag-1"'}),
                ),
                _FakeResponse(
                    304,
                    b"",
                    headers=types.MappingProxyType({"ETag": '"z-etag-2"'}),
                ),
            ]
        )
        record = asyncio.run(zones.fetch_zone_geometry(session, zone_url, self.now))
        self.assertEqual(record["zone_id"], "NYZ072")
        self.assertEqual(record["etag"], '"z-etag-1"')
        self.assertNotIn("timeout", session.calls[0][1])
        self.assertFalse(session.calls[0][1]["allow_redirects"])

        cache = zones.ZoneGeometryCache(max_entries=4, ttl=timedelta(hours=1))
        self.assertTrue(cache.put(record, self.now))

        # After TTL expiration, get_fresh fails closed while get_stale keeps ETag for 304 refresh.
        later = self.now + timedelta(hours=2)
        self.assertIsNone(cache.get_fresh(zone_url, later))
        stale = cache.get_stale(zone_url)
        self.assertIsNotNone(stale)
        self.assertEqual(stale["etag"], '"z-etag-1"')

        not_mod = asyncio.run(
            zones.fetch_zone_geometry(session, zone_url, later, etag=stale["etag"])
        )
        self.assertTrue(not_mod["not_modified"])
        self.assertEqual(session.calls[1][1]["headers"]["If-None-Match"], '"z-etag-1"')
        refreshed = cache.refresh_ttl(zone_url, later, etag=not_mod["etag"])
        self.assertIsNotNone(refreshed)
        self.assertEqual(refreshed["etag"], '"z-etag-2"')
        self.assertIsNotNone(cache.get_fresh(zone_url, later))

        # Qualify Manhattan point against real nws-zone-nyz072.json fixture geometry.
        ev = self._zone_only_alert([zone_url])
        ev["expires"] = (later + timedelta(minutes=40)).isoformat()
        ev["ends"] = ev["expires"]
        opt_cfg = config.validate(
            {
                "approved_rules": {"Tornado Warning": ["Take shelter immediately."]},
                "locations": {"manhattan": {"point": [-74.006, 40.7128]}},
                "allow_zone_geometry_qualification": True,
            }
        )
        decision = domain.qualify(ev, opt_cfg, later, {ev["id"]: [refreshed]})
        self.assertTrue(decision["qualifies"])
        self.assertEqual(decision["affected"], ["manhattan"])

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
        initial_lineages = nwws.reconcile_cross_transport(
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
        self.assertEqual(initial_lineages["KOKX:TO:W:0001"]["state"], "active")
        self.assertEqual(
            set(initial_lineages["KOKX:TO:W:0001"]["seen_transports"]), {"api", "nwws"}
        )
        snapshot_cap_ids = list(initial_lineages["KOKX:TO:W:0001"]["cap_ids"])
        cancelled_lineages = nwws.reconcile_cross_transport(
            api_events=[
                {
                    "id": "https://api.weather.gov/alerts/c1",
                    "correlation_key": "KOKX:TO:W:0001",
                    "message_type": "Cancel",
                    "state": "cancelled",
                }
            ],
            nwws_products=[],
            existing_lineages=initial_lineages,
        )
        # Caller's existing_lineages lists are never mutated.
        self.assertEqual(
            initial_lineages["KOKX:TO:W:0001"]["cap_ids"], snapshot_cap_ids
        )
        self.assertEqual(cancelled_lineages["KOKX:TO:W:0001"]["state"], "cancelled")
        self.assertEqual(len(cancelled_lineages["KOKX:TO:W:0001"]["cap_ids"]), 2)

        # Terminal cancelled state is monotonic against stale active CAP events.
        replayed = nwws.reconcile_cross_transport(
            api_events=[
                {
                    "id": "https://api.weather.gov/alerts/a1",
                    "correlation_key": "KOKX:TO:W:0001",
                    "message_type": "Alert",
                    "state": "active",
                }
            ],
            nwws_products=[],
            existing_lineages=cancelled_lineages,
        )
        self.assertEqual(replayed["KOKX:TO:W:0001"]["state"], "cancelled")

    def test_transport_comparator_evicts_at_5000_cap(self) -> None:
        self.assertEqual(nwws.MAX_TRACKED_ARRIVALS, 5000)
        comp = nwws.TransportComparator()
        for idx in range(5000):
            comp.record(f"KOKX:TO:W:{idx:04d}", "api", self.now)
        # Touch key 0 so it moves to the MRU end; key 1 becomes the oldest LRU key.
        comp.record("KOKX:TO:W:0000", "nwws", self.now + timedelta(seconds=5))
        comp.record("KOKX:TO:W:5000", "api", self.now + timedelta(seconds=6))
        summary = comp.summary()
        self.assertEqual(summary["total_correlated"], 5000)
        self.assertNotIn("KOKX:TO:W:0001", summary["missing_from_nwws"])
        self.assertEqual(summary["api_first"], 1)

    def test_config_s3_validation_and_secret_redaction(self) -> None:
        defaults = config.validate({})
        self.assertFalse(defaults["allow_zone_geometry_qualification"])
        self.assertEqual(
            defaults["nwws_oi"],
            {"enabled": False, "credentials_configured": False},
        )
        with_creds = config.validate(
            {
                "allow_zone_geometry_qualification": True,
                "nwws_oi": {
                    "enabled": True,
                    "host": "nwws-oi.weather.gov",
                    "username": "op_user",
                    "password": "secret_password_value",
                },
            }
        )
        self.assertTrue(with_creds["allow_zone_geometry_qualification"])
        self.assertEqual(
            with_creds["nwws_oi"],
            {"enabled": True, "credentials_configured": True},
        )
        self.assertNotIn("password", json.dumps(with_creds))
        for bad in (
            {"allow_zone_geometry_qualification": "yes"},
            {"nwws_oi": "bad"},
            {"nwws_oi": {"enabled": "true"}},
            {"nwws_oi": {"credentials_configured": "true"}},
            {"nwws_oi": {"password": 123}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                config.validate(bad)

    def test_domain_normalize_extracts_vtec_and_matches_nwws(self) -> None:
        sent = (self.now - timedelta(minutes=2)).isoformat()
        exp = (self.now + timedelta(minutes=40)).isoformat()
        cap_feature = {
            "type": "Feature",
            "id": "https://api.weather.gov/alerts/cap-vtec-1",
            "geometry": {"type": "Polygon", "coordinates": _square()},
            "properties": {
                "id": "cap-vtec-1",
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
                "parameters": {
                    "VTEC": ["/O.NEW.KOKX.TO.W.0001.261210T1200Z-261210T1245Z/"]
                },
                "references": [],
            },
        }
        ev = domain.normalize(cap_feature)
        self.assertEqual(ev["correlation_key"], "KOKX:TO:W:0001")
        self.assertEqual(len(ev["vtec"]), 1)
        stanza = (
            "<x xmlns='nwws-oi' id='stanza-vtec-1' cccc='KOKX' ttaaii='WFUS51' "
            "awips_id='TOROKX' issue='2026-12-10T12:00:00Z'>"
            "/O.NEW.KOKX.TO.W.0001.261210T1200Z-261210T1245Z/</x>"
        )
        prod = nwws.parse_wmo_awips_stanza(stanza, self.now)
        self.assertEqual(prod["correlation_keys"], [ev["correlation_key"]])

    def test_coordinator_end_to_end_zone_qualification_and_failure_isolation(
        self,
    ) -> None:
        coord_mod, store_cls = _load_coordinator_module()
        fixture_bytes = (
            Path(__file__).resolve().parents[1]
            / "fixtures"
            / "sources"
            / "nws-zone-nyz072.json"
        ).read_bytes()
        zone_url = "https://api.weather.gov/zones/forecast/NYZ072"
        sent = (self.now - timedelta(minutes=2)).isoformat()
        exp = (self.now + timedelta(minutes=40)).isoformat()
        zone_alert = domain.normalize(
            {
                "type": "Feature",
                "id": "https://api.weather.gov/alerts/zone-only-e2e",
                "geometry": None,
                "properties": {
                    "id": "zone-only-e2e",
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
                    "affectedZones": [zone_url],
                    "parameters": {
                        "VTEC": ["/O.NEW.KOKX.TO.W.0001.261210T1200Z-261210T1245Z/"]
                    },
                    "references": [],
                },
            }
        )
        poly_alert = domain.normalize(
            {
                "type": "Feature",
                "id": "https://api.weather.gov/alerts/poly-e2e",
                "geometry": {"type": "Polygon", "coordinates": _square()},
                "properties": {
                    "id": "poly-e2e",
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
                    "references": [],
                },
            }
        )
        cfg = config.validate(
            {
                "states": ["NY"],
                "locations": {"manhattan": {"point": [-74.006, 40.7128]}},
                "approved_rules": {"Tornado Warning": ["Take shelter immediately."]},
                "phones": ["mobile_app_test"],
                "live_enabled": True,
                "commissioning_passed": True,
                "allow_zone_geometry_qualification": True,
                "nwws_oi": {
                    "enabled": True,
                    "host": "nwws-oi.weather.gov",
                    "username": "op",
                    "password": "pw",
                },
            }
        )
        session = _FakeSession(
            [
                _FakeResponse(
                    200,
                    fixture_bytes,
                    headers=types.MappingProxyType({"ETag": '"z-e2e"'}),
                )
            ]
        )
        hass = _make_hass(session)
        coord = coord_mod.SituarenessCoordinator(
            hass,
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
        )
        coord.record_nwws_stanza(
            "<x xmlns='nwws-oi' id='stanza-e2e' cccc='KOKX' ttaaii='WFUS51' "
            "awips_id='TOROKX' issue='2026-12-10T12:00:00Z'>"
            "/O.NEW.KOKX.TO.W.0001.261210T1200Z-261210T1245Z/</x>",
            self.now - timedelta(seconds=10),
        )

        class _FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.now if tz is None else self.now.astimezone(tz)

        async def _fake_fetch(*args, **kwargs):
            return [zone_alert]

        with (
            patch.object(coord_mod, "fetch", _fake_fetch),
            patch.object(coord_mod, "datetime", _FakeDatetime),
        ):
            snap = asyncio.run(coord._update_once())
        self.assertEqual(snap["active_count"], 1)
        self.assertEqual(snap["zone_cache_count"], 1)
        self.assertEqual(snap["nwws_status"], "connected")
        self.assertFalse(snap["nwws_degraded"])
        self.assertEqual(snap["transport_comparison"]["nwws_first"], 1)
        self.assertEqual(len(hass.services.calls), 1)
        self.assertEqual(coord.records[zone_alert["id"]]["state"], "active")

        # Transient zone fetch failure leaves CAP poll healthy without losing CAP state.
        failing_session = _FakeSession(_FakeResponse(503, b"unavailable"))
        hass2 = _make_hass(failing_session)
        coord2 = coord_mod.SituarenessCoordinator(
            hass2,
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
        )
        failing_zone_alert = {
            **zone_alert,
            "id": "https://api.weather.gov/alerts/zone-fail-e2e",
            "cap_identity": ["w-nws.webmaster@noaa.gov", "zone-fail-e2e", sent],
        }

        async def _fake_fetch_with_poly(*args, **kwargs):
            return [failing_zone_alert, poly_alert]

        with (
            patch.object(coord_mod, "fetch", _fake_fetch_with_poly),
            patch.object(coord_mod, "datetime", _FakeDatetime),
        ):
            snap2 = asyncio.run(coord2._update_once())
        self.assertFalse(coord2.degraded)
        self.assertEqual(snap2["active_count"], 1)
        self.assertEqual(coord2.records[poly_alert["id"]]["state"], "active")
        self.assertEqual(
            coord2.records[failing_zone_alert["id"]]["state"], "ineligible"
        )

    def test_zone_poll_fetch_cap_and_deadline_allow_inline_polygon_alerts(
        self,
    ) -> None:
        coord_mod, store_cls = _load_coordinator_module()
        self.assertEqual(coord_mod.MAX_ZONE_FETCHES_PER_POLL, 25)
        self.assertEqual(coord_mod.MAX_ZONE_POLL_SECONDS, 25.0)
        sent = (self.now - timedelta(minutes=2)).isoformat()
        exp = (self.now + timedelta(minutes=40)).isoformat()
        cfg = config.validate(
            {
                "states": ["NY"],
                "locations": {"manhattan": {"point": [-74.006, 40.7128]}},
                "approved_rules": {"Tornado Warning": ["Take shelter immediately."]},
                "phones": ["mobile_app_test"],
                "live_enabled": True,
                "commissioning_passed": True,
                "allow_zone_geometry_qualification": True,
            }
        )

        def _make_zone_alert(idx: int):
            return domain.normalize(
                {
                    "type": "Feature",
                    "id": f"https://api.weather.gov/alerts/zone-cap-{idx}",
                    "geometry": None,
                    "properties": {
                        "id": f"zone-cap-{idx}",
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
                        "affectedZones": [
                            f"https://api.weather.gov/zones/forecast/NYZ{idx:03d}"
                        ],
                        "references": [],
                    },
                }
            )

        poly_alert = domain.normalize(
            {
                "type": "Feature",
                "id": "https://api.weather.gov/alerts/poly-under-cap",
                "geometry": {"type": "Polygon", "coordinates": _square()},
                "properties": {
                    "id": "poly-under-cap",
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
                    "references": [],
                },
            }
        )

        class _FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.now if tz is None else self.now.astimezone(tz)

        # (1) Zone fetch count cap stops at MAX_ZONE_FETCHES_PER_POLL while inline polygon qualifies.
        zone_alerts = [_make_zone_alert(i) for i in range(30)]
        fetch_urls: list[str] = []

        async def _nonmatching_zone_fetch(session, url, now, etag=None):
            fetch_urls.append(url)
            return {
                "zone_url": url,
                "zone_type": "forecast",
                "zone_id": url.rsplit("/", 1)[-1],
                "source": "api.weather.gov",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": _square(-80.0, 35.0, -79.9, 35.1),
                },
                "fetched_at": now.isoformat(),
                "effective_date": None,
                "expiration_date": None,
                "etag": None,
            }

        async def _fake_fetch_many(*args, **kwargs):
            return [*zone_alerts, poly_alert]

        hass = _make_hass(_FakeSession(_FakeResponse(200, b"{}")))
        coord = coord_mod.SituarenessCoordinator(
            hass,
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
        )
        with (
            patch.object(coord_mod, "fetch", _fake_fetch_many),
            patch.object(coord_mod, "fetch_zone_geometry", _nonmatching_zone_fetch),
            patch.object(coord_mod, "datetime", _FakeDatetime),
        ):
            snap = asyncio.run(coord._update_once())
        self.assertEqual(len(fetch_urls), coord_mod.MAX_ZONE_FETCHES_PER_POLL)
        self.assertFalse(coord.degraded)
        self.assertEqual(snap["active_count"], 1)
        self.assertEqual(coord.records[poly_alert["id"]]["state"], "active")
        self.assertEqual(len(hass.services.calls), 1)

        # (2) Aggregate time bound stops slow zone fetches while inline polygon qualifies.
        slow_calls: list[str] = []

        async def _slow_zone_fetch(session, url, now, etag=None):
            slow_calls.append(url)
            await asyncio.sleep(5)
            raise AssertionError("slow zone fetch should have timed out")

        async def _fake_fetch_slow(*args, **kwargs):
            return [_make_zone_alert(101), _make_zone_alert(102), poly_alert]

        hass2 = _make_hass(_FakeSession(_FakeResponse(200, b"{}")))
        coord2 = coord_mod.SituarenessCoordinator(
            hass2,
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
        )
        with (
            patch.object(coord_mod, "fetch", _fake_fetch_slow),
            patch.object(coord_mod, "fetch_zone_geometry", _slow_zone_fetch),
            patch.object(coord_mod, "datetime", _FakeDatetime),
            patch.object(coord_mod, "MAX_ZONE_POLL_SECONDS", 0.03),
        ):
            snap2 = asyncio.run(coord2._update_once())
        self.assertEqual(len(slow_calls), 1)
        self.assertFalse(coord2.degraded)
        self.assertEqual(snap2["active_count"], 1)
        self.assertEqual(coord2.records[poly_alert["id"]]["state"], "active")
        self.assertEqual(len(hass2.services.calls), 1)

    def test_async_stop_cancels_stalled_zone_fetch_without_mutating_state(
        self,
    ) -> None:
        coord_mod, store_cls = _load_coordinator_module()
        zone_alert = self._zone_only_alert(
            ["https://api.weather.gov/zones/forecast/NYZ072"]
        )
        cfg = config.validate(
            {
                "states": ["NY"],
                "locations": {"manhattan": {"point": [-74.006, 40.7128]}},
                "approved_rules": {"Tornado Warning": ["Take shelter immediately."]},
                "phones": ["mobile_app_test"],
                "live_enabled": True,
                "commissioning_passed": True,
                "allow_zone_geometry_qualification": True,
            }
        )
        initial_records = {
            "https://api.weather.gov/alerts/existing": {
                "state": "active",
                "affected": ["manhattan"],
                "updated": (self.now - timedelta(minutes=1)).isoformat(),
            }
        }
        initial_outbox = [
            {
                "key": "k-existing",
                "incident_id": "https://api.weather.gov/alerts/existing",
                "fingerprint": "fp-existing",
                "kind": "phone",
                "target": "mobile_app_test",
                "created": (self.now - timedelta(minutes=1)).isoformat(),
                "event": "Tornado Warning",
                "instruction": "Take shelter immediately.",
                "source_url": "https://api.weather.gov/alerts/existing",
                "affected_names": ["manhattan"],
                "location": None,
                "attempts": 0,
            }
        ]

        class _FakeDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return self.now if tz is None else self.now.astimezone(tz)

        async def _fake_fetch(*args, **kwargs):
            return [zone_alert]

        async def _run():
            started = asyncio.Event()
            zone_cancelled = asyncio.Event()

            async def _stalled_zone_fetch(session, url, now, etag=None):
                started.set()
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    zone_cancelled.set()
                    raise

            store = store_cls()
            hass = _make_hass(_FakeSession(_FakeResponse(200, b"{}")))
            coord = coord_mod.SituarenessCoordinator(
                hass,
                cfg,
                store,
                {
                    "initialized": True,
                    "was_live": True,
                    "records": json.loads(json.dumps(initial_records)),
                    "outbox": json.loads(json.dumps(initial_outbox)),
                },
            )
            with (
                patch.object(coord_mod, "fetch", _fake_fetch),
                patch.object(coord_mod, "fetch_zone_geometry", _stalled_zone_fetch),
                patch.object(coord_mod, "datetime", _FakeDatetime),
            ):
                poll_task = asyncio.create_task(coord._async_update_data())
                await asyncio.wait_for(started.wait(), 2)
                self.assertIsNotNone(coord._fetch_task)
                self.assertFalse(coord._fetch_task.done())
                await asyncio.wait_for(coord.async_stop(), 2)
                result = await asyncio.wait_for(poll_task, 2)
            self.assertTrue(zone_cancelled.is_set())
            self.assertTrue(coord._stopping)
            self.assertFalse(coord.degraded)
            self.assertIsNone(coord._fetch_task)
            self.assertIsNone(result["active_count"])
            self.assertEqual(result["pending_count"], len(initial_outbox))
            self.assertEqual(coord.records, initial_records)
            self.assertEqual(coord.outbox, initial_outbox)
            self.assertEqual(store.saved, [])
            self.assertEqual(hass.services.calls, [])

            # External task cancellation during stalled zone fetch still raises CancelledError.
            started_ext = asyncio.Event()

            async def _stalled_ext(session, url, now, etag=None):
                started_ext.set()
                await asyncio.sleep(60)

            hass2 = _make_hass(_FakeSession(_FakeResponse(200, b"{}")))
            coord2 = coord_mod.SituarenessCoordinator(
                hass2,
                cfg,
                store_cls(),
                {"initialized": True, "was_live": True, "records": {}, "outbox": []},
            )
            with (
                patch.object(coord_mod, "fetch", _fake_fetch),
                patch.object(coord_mod, "fetch_zone_geometry", _stalled_ext),
                patch.object(coord_mod, "datetime", _FakeDatetime),
            ):
                ext_task = asyncio.create_task(coord2._async_update_data())
                await asyncio.wait_for(started_ext.wait(), 2)
                coord2._stopping = True
                ext_task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await asyncio.wait_for(ext_task, 2)
                self.assertIsNone(coord2._fetch_task)

        asyncio.run(_run())
