"""Unit tests for Phase 5 Home Assistant modules (HA-001 through HA-005)."""

from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest

from test_domain import PACKAGE, config as base_config, feature

ROOT = Path(__file__).resolve().parents[2]


def _load(name: str, rel_path: str):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


relay = _load(f"{PACKAGE}.relay", "custom_components/situareness/relay.py")
http_api = _load(f"{PACKAGE}.http_api", "custom_components/situareness/http_api.py")
nwws = _load(f"{PACKAGE}.nwws", "custom_components/situareness/nwws.py")
level2 = _load(f"{PACKAGE}.level2", "custom_components/situareness/level2.py")
cfg_mod = _load(f"{PACKAGE}.config", "custom_components/situareness/config.py")

NOW = datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc)

NYC_CAP_XML = """<?xml version="1.0" encoding="UTF-8"?>
<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
  <identifier>urn-oid-2-49-0-1-840-0-nyc-001</identifier>
  <sender>w-nws.webmaster@noaa.gov</sender>
  <sent>2026-12-18T17:58:00+00:00</sent>
  <status>Actual</status>
  <msgType>Alert</msgType>
  <info>
    <event>Tornado Warning</event>
    <urgency>Immediate</urgency>
    <severity>Extreme</severity>
    <certainty>Observed</certainty>
    <effective>2026-12-18T17:58:00+00:00</effective>
    <onset>2026-12-18T17:58:00+00:00</onset>
    <expires>2026-12-18T18:45:00+00:00</expires>
    <instruction>TAKE COVER NOW! Move to an interior room on the lowest floor.</instruction>
    <area>
      <areaDesc>New York City Sample</areaDesc>
      <polygon>40.65,-74.08 40.65,-73.92 40.80,-73.92 40.80,-74.08 40.65,-74.08</polygon>
      <geocode>
        <valueName>UGC</valueName>
        <value>NYZ072</value>
      </geocode>
    </area>
  </info>
</alert>
"""


def _nyc_dc_config(**overrides):
    cfg = cfg_mod.validate(
        {
            **base_config(),
            "locations": {
                "nyc_sample": {
                    "name": "New York City Sample",
                    "point": [-74.006, 40.7128],
                    "speakers": ["media_player.nyc_living"],
                    "same_codes": ["036061"],
                },
                "washington_dc_sample": {
                    "name": "Washington, DC Sample",
                    "point": [-77.0369, 38.9072],
                    "speakers": ["media_player.dc_office"],
                    "same_codes": ["011001"],
                },
            },
        }
    )
    cfg.update(overrides)
    return cfg


class _MockResponse:
    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def read(self):
        return self._body


class _MockSession:
    def __init__(self, response: _MockResponse):
        self._response = response
        self.calls: list[tuple[str, dict]] = []

    def get(self, url: str, headers: dict | None = None):
        self.calls.append((url, dict(headers or {})))
        return self._response


class Ha001RelayTests(unittest.IsolatedAsyncioTestCase):
    def test_defaults_disabled_and_native_backstop_active(self):
        defaults = cfg_mod.validate({})
        self.assertIsNone(defaults["appliance_url"])
        self.assertFalse(relay.relay_enabled(defaults))
        self.assertTrue(relay.native_poll_backstop_active(defaults))
        self.assertEqual(relay.NATIVE_POLL_INTERVAL_SECONDS, 60)

    def test_accepts_verbatim_cap_xml_and_validates_footprint_independently(self):
        cfg = _nyc_dc_config()
        envelope = {
            "kind": "cap_xml",
            "provenance": "originator",
            "raw_xml": NYC_CAP_XML,
            # Spoofed appliance verdict must be ignored; HA recomputes independently.
            "affected": ["washington_dc_sample"],
        }
        ev = relay.parse_relay_envelope(envelope, cfg, now=NOW)
        self.assertEqual(ev["affected"], ["nyc_sample"])
        self.assertEqual(ev["provenance"], "originator")
        self.assertEqual(
            ev["dedup_key"],
            (
                "w-nws.webmaster@noaa.gov",
                "urn-oid-2-49-0-1-840-0-nyc-001",
                "2026-12-18T17:58:00+00:00",
            ),
        )

    def test_accepts_cap_geojson_and_deduplicates_sender_identifier_sent(self):
        cfg = _nyc_dc_config()
        feat = feature()
        feat["properties"]["sent"] = (NOW - timedelta(minutes=2)).isoformat()
        feat["properties"]["effective"] = (NOW - timedelta(minutes=2)).isoformat()
        feat["properties"]["onset"] = (NOW - timedelta(minutes=1)).isoformat()
        feat["properties"]["expires"] = (NOW + timedelta(minutes=30)).isoformat()
        feat["properties"]["ends"] = (NOW + timedelta(minutes=30)).isoformat()
        env = {
            "kind": "cap_geojson",
            "provenance": "authorized_distributor",
            "feature": feat,
        }
        batch = relay.ingest_relay_batch([env, env], cfg, now=NOW)
        self.assertEqual(len(batch["accepted"]), 1)
        self.assertEqual(batch["duplicates"], 1)
        self.assertEqual(batch["rejected"], [])
        self.assertTrue(batch["native_poll_backstop_active"])

    def test_same_header_requires_3_burst_votes_and_matches_fips(self):
        cfg = _nyc_dc_config()
        header = "ZCZC-WXR-TOR-036061+0030-3521758-KOKX/NWS-"
        valid_env = {
            "kind": "same_header",
            "provenance": "originator",
            "header": header,
            "burst_votes": 3,
            "received_at": (NOW - timedelta(seconds=30)).isoformat(),
        }
        ev = relay.parse_relay_envelope(valid_env, cfg, now=NOW)
        self.assertEqual(ev["status"], "Actual")
        self.assertEqual(ev["affected"], ["nyc_sample"])

        # < 3 burst votes rejected.
        with self.assertRaises(ValueError):
            relay.parse_relay_envelope({**valid_env, "burst_votes": 2}, cfg, now=NOW)

        # Weekly test code tagged as Test, never Actual.
        test_header = "ZCZC-WXR-RWT-011001+0015-3521758-KLWX/NWS-"
        test_ev = relay.parse_relay_envelope(
            {**valid_env, "header": test_header}, cfg, now=NOW
        )
        self.assertEqual(test_ev["status"], "Test")
        self.assertEqual(test_ev["affected"], ["washington_dc_sample"])

    def test_structurally_rejects_disallowed_provenance_and_xxe(self):
        cfg = _nyc_dc_config()
        for bad_prov in (
            "auto_stt",
            "osint_estimate",
            "secondary_aggregator",
            "scraper",
            "unknown",
        ):
            with self.subTest(provenance=bad_prov), self.assertRaises(ValueError):
                relay.parse_relay_envelope(
                    {
                        "kind": "cap_xml",
                        "provenance": bad_prov,
                        "raw_xml": NYC_CAP_XML,
                    },
                    cfg,
                    now=NOW,
                )

        xxe_xml = (
            '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>' + NYC_CAP_XML
        )
        with self.assertRaises(ValueError):
            relay.parse_cap_xml(xxe_xml)

    async def test_fetch_relay_envelopes_disabled_by_default_and_authenticated_when_enabled(
        self,
    ):
        cfg_off = _nyc_dc_config()
        session = _MockSession(_MockResponse(200, b"{}"))
        res_off = await relay.fetch_relay_envelopes(session, cfg_off, now=NOW)
        self.assertFalse(res_off["relay_enabled"])
        self.assertEqual(session.calls, [])
        self.assertTrue(res_off["native_poll_backstop_active"])

        body = json.dumps(
            {
                "envelopes": [
                    {
                        "kind": "cap_xml",
                        "provenance": "originator",
                        "raw_xml": NYC_CAP_XML,
                    },
                    {
                        "kind": "cap_xml",
                        "provenance": "auto_stt",
                        "raw_xml": NYC_CAP_XML,
                    },
                ]
            }
        ).encode("utf-8")
        session_on = _MockSession(_MockResponse(200, body))
        cfg_on = _nyc_dc_config(appliance_url="http://127.0.0.1:8787")
        res_on = await relay.fetch_relay_envelopes(
            session_on,
            cfg_on,
            bearer_token="example-relay-bearer-token",
            now=NOW,
        )
        self.assertTrue(res_on["relay_enabled"])
        self.assertIsNone(res_on["error"])
        self.assertEqual(len(res_on["accepted"]), 1)
        self.assertEqual(len(res_on["rejected"]), 1)
        self.assertEqual(
            session_on.calls[0][0], "http://127.0.0.1:8787/api/v1/ha/envelopes"
        )
        self.assertEqual(
            session_on.calls[0][1]["Authorization"],
            "Bearer example-relay-bearer-token",
        )


class Ha002HealthBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_view_is_authenticated_readonly_and_sanitized(self):
        self.assertEqual(http_api.SituarenessHealthView.url, "/api/situareness/health")
        self.assertTrue(http_api.SituarenessHealthView.requires_auth)
        for write_method in ("post", "put", "patch", "delete"):
            self.assertFalse(hasattr(http_api.SituarenessHealthView, write_method))

        cfg = _nyc_dc_config(
            appliance_token="placeholder-secret-token",
            phones=["mobile_app_phone1"],
            tts_entity="tts.home",
        )
        coord = types.SimpleNamespace(
            config=cfg,
            data={
                "mode": "shadow",
                "evidence_degraded": False,
                "quarantine_ambiguous": False,
                "degraded_reason": None,
                "partial": False,
                "active_count": 1,
                "pending_count": 0,
                "deliverable_count": 0,
                "suspended_count": 0,
                "expired_unsent": 0,
                "last_success": NOW.isoformat(),
                "events": [{"instruction": "Private instruction text"}],
            },
        )
        registered = []
        hass = types.SimpleNamespace(
            data={"situareness": {"entry1": coord}},
            http=types.SimpleNamespace(register_view=lambda v: registered.append(v)),
        )
        self.assertTrue(http_api.register_health_view(hass))
        self.assertFalse(http_api.register_health_view(hass))
        self.assertEqual(len(registered), 1)

        resp = await registered[0].get(types.SimpleNamespace(app={"hass": hass}))
        body = resp["body"]
        self.assertEqual(body["status"], "SHADOW")
        self.assertEqual(body["mode"], "shadow")
        self.assertTrue(body["native_poll_backstop_active"])
        serialized = json.dumps(body)
        for secret in (
            "placeholder-secret-token",
            "mobile_app_phone1",
            "media_player.nyc_living",
            "40.7128",
            "-74.006",
            "New York City Sample",
            "Private instruction text",
        ):
            self.assertNotIn(secret, serialized)

    def test_health_status_transitions_shadow_armed_degraded(self):
        shadow_cfg = _nyc_dc_config(live_enabled=False, commissioning_passed=False)
        live_cfg = _nyc_dc_config(live_enabled=True, commissioning_passed=True)
        healthy = {
            "evidence_degraded": False,
            "quarantine_ambiguous": False,
            "degraded_reason": None,
            "expired_unsent": 0,
        }
        self.assertEqual(http_api.derive_health_status(healthy, shadow_cfg), "SHADOW")
        self.assertEqual(http_api.derive_health_status(healthy, live_cfg), "ARMED")
        self.assertEqual(
            http_api.derive_health_status(
                {**healthy, "evidence_degraded": True}, live_cfg
            ),
            "DEGRADED",
        )
        self.assertEqual(
            http_api.derive_health_status({**healthy, "expired_unsent": 1}, live_cfg),
            "DEGRADED",
        )


class Ha003NwwsTests(unittest.TestCase):
    def test_nwws_disabled_by_default_and_parses_stanza_and_wmo(self):
        self.assertFalse(nwws.nwws_enabled(cfg_mod.validate({})))
        self.assertTrue(nwws.nwws_enabled(cfg_mod.validate({"nwws_enabled": True})))

        stanza = (
            '<x xmlns="nwws-oi" cccc="KOKX" ttaaii="WFUS51" '
            'awipsid="TOROKX" issue="2026-12-18T17:58:00Z" id="stanza-1">'
            f"{NYC_CAP_XML.split('?>', 1)[1].strip()}"
            "</x>"
        )
        parsed = nwws.parse_nwws_product(stanza, provenance="originator", now=NOW)
        self.assertEqual(parsed["transport"], "nwws_oi")
        self.assertEqual(parsed["wmo"]["cccc"], "KOKX")
        self.assertEqual(parsed["wmo"]["awipsid"], "TOROKX")

        wmo_raw = f"WFUS51 KOKX 181758\n{NYC_CAP_XML}"
        parsed_wmo = nwws.parse_nwws_product(wmo_raw, now=NOW)
        self.assertEqual(parsed_wmo["wmo"]["ttaaii"], "WFUS51")
        self.assertEqual(parsed_wmo["wmo"]["ddhhmm"], "181758")

        with self.assertRaises(ValueError):
            nwws.parse_nwws_product(wmo_raw, provenance="osint_estimate", now=NOW)

    def test_official_zone_geometry_validator_and_arrival_delta_tracker(self):
        nyc_zone = {
            "zone_id": "NYZ072",
            "provenance": "originator",
            "source_url": "https://api.weather.gov/zones/forecast/NYZ072",
            "updated_at": (NOW - timedelta(days=2)).isoformat(),
            "geometry": {
                "type": "Polygon",
                "coordinates": [
                    [
                        [-74.08, 40.65],
                        [-73.92, 40.65],
                        [-73.92, 40.80],
                        [-74.08, 40.80],
                        [-74.08, 40.65],
                    ]
                ],
            },
        }
        hit = nwws.match_point_in_verified_zone([-74.006, 40.7128], nyc_zone, now=NOW)
        self.assertTrue(hit["verified"])
        self.assertTrue(hit["matched"])

        # Stale zone geometry rejected.
        stale = {**nyc_zone, "updated_at": (NOW - timedelta(days=45)).isoformat()}
        stale_res = nwws.match_point_in_verified_zone(
            [-74.006, 40.7128], stale, now=NOW
        )
        self.assertFalse(stale_res["verified"])
        self.assertFalse(stale_res["matched"])

        # Unofficial source URL rejected.
        unofficial = {**nyc_zone, "source_url": "https://example.invalid/NYZ072.json"}
        self.assertFalse(nwws.validate_zone_geometry(unofficial, now=NOW)["valid"])

        tracker = nwws.ArrivalDeltaTracker()
        tracker.record_nwws("alert-1", NOW)
        delta1 = tracker.record_api("alert-1", NOW + timedelta(seconds=18))
        self.assertEqual(delta1, 18.0)
        tracker.record_nwws("alert-2", NOW)
        tracker.record_api("alert-2", NOW + timedelta(seconds=6))
        summary = tracker.summary()
        self.assertEqual(summary["matched_count"], 2)
        self.assertEqual(summary["median_delta_seconds"], 12.0)
        self.assertEqual(summary["nwws_faster_count"], 2)


class Ha004AndHa005Level2Tests(unittest.TestCase):
    def test_level2_strictly_disabled_by_default_and_zero_horn_controls(self):
        defaults = cfg_mod.validate({})
        self.assertFalse(defaults["level2_opt_in"])
        self.assertFalse(level2.level2_enabled(defaults))

        # Enabling only 2 of 3 gates still keeps Level 2 disabled.
        partial_cfg = _nyc_dc_config(
            live_enabled=True, commissioning_passed=False, level2_opt_in=True
        )
        self.assertFalse(level2.level2_enabled(partial_cfg))

        full_cfg = _nyc_dc_config(
            live_enabled=True,
            commissioning_passed=True,
            level2_opt_in=True,
            level2_amber_entity="siren.hallway_horn",
            level2_ups_entity="alarm_control_panel.home",
        )
        self.assertIsNone(
            level2.build_amber_led_payload(full_cfg, incident_id="i1", domain="power")
        )
        self.assertIsNone(
            level2.build_ups_automation_payload(
                full_cfg, incident_id="i1", domain="power", reason="outage"
            )
        )

        # Valid amber light and UPS automation payloads when all 3 gates open.
        valid_cfg = {
            **full_cfg,
            "level2_amber_entity": "light.hallway_status",
            "level2_ups_entity": "automation.ups_graceful_shutdown",
        }
        amber = level2.build_amber_led_payload(
            valid_cfg, incident_id="i1", domain="power"
        )
        self.assertEqual(amber["domain"], "light")
        self.assertEqual(amber["data"]["rgb_color"], [251, 191, 36])
        ups = level2.build_ups_automation_payload(
            valid_cfg, incident_id="i1", domain="power", reason="regional blackout"
        )
        self.assertEqual(ups["domain"], "automation")
        self.assertEqual(ups["service"], "trigger")

    def test_level2_policy_provenance_cooldown_escalation_and_quiet_hours(self):
        engine = level2.Level2PolicyEngine()
        cfg = _nyc_dc_config(
            live_enabled=True,
            commissioning_passed=True,
            level2_opt_in=True,
            level2_amber_entity="input_boolean.situareness_amber",
            level2_quiet_hours={"enabled": True, "start": "22:00", "end": "07:00"},
        )
        # Reject auto_stt and osint_estimate.
        for bad_prov in ("auto_stt", "osint_estimate"):
            res = engine.evaluate(
                {"id": "l2-bad", "domain": "cyber", "provenance": bad_prov},
                cfg,
                now=NOW,
            )
            self.assertEqual(res["action"], "suppressed")
            self.assertEqual(res["reason"], "disallowed_provenance")

        # Daytime delivery succeeds.
        ev1 = {
            "id": "l2-cyber-1",
            "domain": "cyber",
            "provenance": "originator",
            "fingerprint": "fp-1",
            "summary": "CISA Emergency Directive issued",
        }
        r1 = engine.evaluate(ev1, cfg, now=NOW)
        self.assertEqual(r1["action"], "deliver")
        self.assertIn(level2.LEVEL2_ACTION_LABEL, r1["notification"]["title"])

        # Same incident without escalation/new fingerprint suppressed.
        r1_repeat = engine.evaluate(ev1, cfg, now=NOW + timedelta(minutes=10))
        self.assertEqual(r1_repeat["action"], "suppressed")
        self.assertEqual(r1_repeat["reason"], "escalation_only")

        # Distinct incident in same domain within 4h suppressed by domain cooldown.
        ev2 = {**ev1, "id": "l2-cyber-2", "fingerprint": "fp-2"}
        r2 = engine.evaluate(ev2, cfg, now=NOW + timedelta(hours=2))
        self.assertEqual(r2["action"], "suppressed")
        self.assertEqual(r2["reason"], "domain_cooldown")

        # After 4h cooldown, during quiet hours (23:00 UTC), queued instead of immediate push.
        quiet_now = datetime(2026, 12, 18, 23, 0, tzinfo=timezone.utc)
        r2_quiet = engine.evaluate(ev2, cfg, now=quiet_now)
        self.assertEqual(r2_quiet["action"], "queued_quiet_hours")
        self.assertEqual(engine.quiet_queue_size, 1)
        self.assertEqual(engine.flush_quiet_queue(cfg, now=quiet_now), [])

        # Morning release flushes queued items.
        morning = datetime(2026, 12, 19, 8, 0, tzinfo=timezone.utc)
        flushed = engine.flush_quiet_queue(cfg, now=morning)
        self.assertEqual(len(flushed), 1)
        self.assertEqual(engine.quiet_queue_size, 0)

    def test_ha005_household_ack_bounded_repeats_and_stale_collector_notices(self):
        ack = level2.HouseholdAckTracker(max_repeats=3, repeat_interval_seconds=120)
        self.assertTrue(ack.should_repeat("inc-1", now=NOW))
        ack.record_attempt("inc-1", now=NOW)
        # Attempt does not count as human acknowledgment.
        self.assertFalse(ack.status("inc-1")["acknowledged"])
        self.assertFalse(ack.should_repeat("inc-1", now=NOW + timedelta(seconds=60)))
        self.assertTrue(ack.should_repeat("inc-1", now=NOW + timedelta(seconds=120)))

        # Explicit acknowledgment stops repeats immediately.
        ack.acknowledge("inc-1", actor="nyc_admin", now=NOW + timedelta(seconds=125))
        self.assertFalse(ack.should_repeat("inc-1", now=NOW + timedelta(seconds=300)))

        # Unacknowledged incident stops after max_repeats (3).
        for step in range(3):
            ack.record_attempt("inc-2", now=NOW + timedelta(seconds=step * 120))
        self.assertFalse(ack.should_repeat("inc-2", now=NOW + timedelta(minutes=10)))

        # Stale collector monitor emits quiet maintenance notice and respects cooldown.
        mon = level2.StaleCollectorMonitor(maintenance_cooldown=timedelta(hours=1))
        mon.register_collector(
            "nws_api", expected_interval_seconds=60, stale_multiplier=3
        )
        mon.record_success("nws_api", now=NOW)
        self.assertEqual(mon.check(now=NOW + timedelta(seconds=120)), [])
        notices = mon.check(now=NOW + timedelta(seconds=240))
        self.assertEqual(len(notices), 1)
        self.assertTrue(notices[0]["quiet"])
        self.assertFalse(notices[0]["critical_push"])
        self.assertFalse(notices[0]["speaker_tts"])
        # Cooldown suppresses immediate repeat.
        self.assertEqual(mon.check(now=NOW + timedelta(seconds=300)), [])
        # Recovery clears stale flag.
        mon.record_success("nws_api", now=NOW + timedelta(seconds=310))
        self.assertEqual(mon.check(now=NOW + timedelta(seconds=360)), [])
