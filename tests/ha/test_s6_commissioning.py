"""Tests for S6 health maintenance, acknowledgment, repeats, silences, and output stop."""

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

PACKAGE = "situareness_s6_test"
pkg = types.ModuleType(PACKAGE)
pkg.__path__ = [
    str(Path(__file__).resolve().parents[2] / "custom_components" / "situareness")
]
sys.modules[PACKAGE] = pkg
commissioning = importlib.import_module(PACKAGE + ".commissioning")
config = importlib.import_module(PACKAGE + ".config")
domain = importlib.import_module(PACKAGE + ".domain")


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

    notifications = {}
    pn = _mod(
        "homeassistant.components.persistent_notification",
        async_create=lambda hass, msg, title=None, notification_id=None: (
            notifications.__setitem__(notification_id, {"title": title, "message": msg})
        ),
        async_dismiss=lambda hass, notification_id: notifications.pop(
            notification_id, None
        ),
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
            async_get_clientsession=lambda hass: getattr(hass, "session", None),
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
    coord_pkg = "situareness_s6_coord_test"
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
    return mod, _Store, notifications


def _make_hass(*, fail_services=()):
    async def _exec(fn, *args):
        return await asyncio.to_thread(fn, *args)

    registered = {}
    calls = []

    def _has_service(domain_name, service_name):
        return (domain_name, service_name) in registered

    def _async_register(domain_name, service_name, handler):
        registered[(domain_name, service_name)] = handler

    def _async_remove(domain_name, service_name):
        registered.pop((domain_name, service_name), None)

    async def _async_call(domain_name, service_name, data=None, blocking=False):
        if (domain_name, service_name) in fail_services:
            raise RuntimeError(f"unavailable service {domain_name}.{service_name}")
        calls.append((domain_name, service_name, data))

    services = types.SimpleNamespace(
        calls=calls,
        registered=registered,
        has_service=_has_service,
        async_register=_async_register,
        async_remove=_async_remove,
        async_call=_async_call,
    )
    return types.SimpleNamespace(
        data={},
        services=services,
        async_add_executor_job=_exec,
        config_entries=types.SimpleNamespace(
            async_update_entry=lambda entry, data=None: setattr(entry, "data", data)
        ),
        state="running",
    )


class S6CommissioningUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

    def test_maintenance_notice_stale_degraded_cooldown_and_quiet_payload(self) -> None:
        self.assertIsNone(
            commissioning.evaluate_maintenance_notice(
                self.now - timedelta(seconds=60),
                self.now,
                False,
                None,
                stale_after_seconds=300,
            )
        )
        stale = commissioning.evaluate_maintenance_notice(
            self.now - timedelta(seconds=300),
            self.now,
            False,
            None,
            stale_after_seconds=300,
        )
        self.assertIsNotNone(stale)
        self.assertEqual(stale["channel"], "situareness_maintenance")
        self.assertTrue(stale["quiet"])
        self.assertEqual(stale["reason"], "stale_collector")
        serialized = json.dumps(stale).lower()
        self.assertNotIn("critical", serialized)
        self.assertNotIn("sound", serialized)
        self.assertNotIn("tts", serialized)

        # Cooldown suppresses repeated notice before cooldown_seconds elapses.
        self.assertIsNone(
            commissioning.evaluate_maintenance_notice(
                self.now - timedelta(seconds=600),
                self.now,
                False,
                None,
                stale_after_seconds=300,
                last_notice_at=self.now - timedelta(seconds=899),
                cooldown_seconds=900,
            )
        )
        after_cd = commissioning.evaluate_maintenance_notice(
            self.now - timedelta(seconds=1200),
            self.now,
            True,
            "journal_lost",
            stale_after_seconds=300,
            last_notice_at=self.now - timedelta(seconds=900),
            cooldown_seconds=900,
        )
        self.assertEqual(after_cd["reason"], "stale_collector")

        deg = commissioning.evaluate_maintenance_notice(
            self.now - timedelta(seconds=10),
            self.now,
            True,
            "malformed_cancellation",
        )
        self.assertEqual(deg["reason"], "degraded")
        self.assertTrue(deg["quiet"])

    def test_acknowledgment_registry_fingerprint_isolation_bounds_and_validation(
        self,
    ) -> None:
        reg = commissioning.AcknowledgmentRegistry()
        reg.acknowledge("inc-1", "fp-1", self.now, by="household_member")
        self.assertTrue(reg.is_acknowledged("inc-1", "fp-1"))
        self.assertFalse(reg.is_acknowledged("inc-1", "fp-escalated"))
        self.assertFalse(reg.is_acknowledged("inc-2", "fp-1"))

        # FIFO eviction at MAX_ACKNOWLEDGMENTS = 200.
        for idx in range(205):
            reg.acknowledge(f"inc-{idx}", "fp", self.now + timedelta(seconds=idx))
        self.assertEqual(len(reg), 200)
        self.assertFalse(reg.is_acknowledged("inc-1", "fp-1"))
        self.assertTrue(reg.is_acknowledged("inc-204", "fp"))

        restored = commissioning.AcknowledgmentRegistry.from_list(reg.to_list())
        self.assertEqual(restored.to_list(), reg.to_list())

        for bad in (
            "not-a-list",
            [
                {
                    "incident_id": "",
                    "fingerprint": "fp",
                    "acknowledged_at": self.now.isoformat(),
                }
            ],
            [{"incident_id": "inc", "fingerprint": "fp", "acknowledged_at": "bad-ts"}],
            [
                {
                    "incident_id": "inc\n",
                    "fingerprint": "fp",
                    "acknowledged_at": self.now.isoformat(),
                }
            ],
            [
                {
                    "incident_id": f"i{i}",
                    "fingerprint": "f",
                    "acknowledged_at": self.now.isoformat(),
                }
                for i in range(201)
            ],
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                commissioning.AcknowledgmentRegistry.from_list(bad)

    def test_repeat_policy_caps_intervals_and_gates(self) -> None:
        for bad_kwargs in (
            {"max_repeats": -1},
            {"max_repeats": 6},
            {"max_repeats": True},
            {"interval_seconds": 59},
            {"interval_seconds": 3601},
            {"interval_seconds": False},
        ):
            with self.subTest(bad=bad_kwargs), self.assertRaises(ValueError):
                commissioning.RepeatPolicy(**bad_kwargs)

        policy = commissioning.RepeatPolicy(max_repeats=2, interval_seconds=120)
        live_cfg = config.validate({"live_enabled": True, "commissioning_passed": True})
        shadow_cfg = config.validate(
            {"live_enabled": True, "commissioning_passed": False}
        )
        rec = {"state": "active", "fingerprint": "fp-1"}
        first_at = self.now - timedelta(seconds=120)

        # Shadow gate returns None.
        self.assertIsNone(
            commissioning.plan_repeats(
                policy,
                shadow_cfg,
                rec,
                "inc-1",
                "fp-1",
                first_at,
                0,
                self.now,
                False,
                False,
                False,
            )
        )
        # Before interval elapses -> None.
        self.assertIsNone(
            commissioning.plan_repeats(
                policy,
                live_cfg,
                rec,
                "inc-1",
                "fp-1",
                self.now - timedelta(seconds=119),
                0,
                self.now,
                False,
                False,
                False,
            )
        )
        # Due repeat 1 -> deterministic key with repeat_index.
        rep1 = commissioning.plan_repeats(
            policy,
            live_cfg,
            rec,
            "inc-1",
            "fp-1",
            first_at,
            0,
            self.now,
            False,
            False,
            False,
        )
        self.assertIsNotNone(rep1)
        self.assertEqual(rep1["repeat_index"], 1)
        # Repeat 2 requires 2 * interval_seconds.
        self.assertIsNone(
            commissioning.plan_repeats(
                policy,
                live_cfg,
                rec,
                "inc-1",
                "fp-1",
                first_at,
                1,
                self.now,
                False,
                False,
                False,
            )
        )
        rep2 = commissioning.plan_repeats(
            policy,
            live_cfg,
            rec,
            "inc-1",
            "fp-1",
            first_at,
            1,
            self.now + timedelta(seconds=120),
            False,
            False,
            False,
        )
        self.assertEqual(rep2["repeat_index"], 2)
        self.assertNotEqual(rep1["key"], rep2["key"])
        # At max_repeats -> None.
        self.assertIsNone(
            commissioning.plan_repeats(
                policy,
                live_cfg,
                rec,
                "inc-1",
                "fp-1",
                first_at,
                2,
                self.now + timedelta(seconds=600),
                False,
                False,
                False,
            )
        )
        # Suppressed by ack/silence/stop or inactive/mismatched record -> None.
        for kwargs in (
            {"acknowledged": True},
            {"silenced": True},
            {"stopped": True},
            {"record": {"state": "cancelled", "fingerprint": "fp-1"}},
            {"record": {"state": "active", "fingerprint": "fp-other"}},
        ):
            call_args = {
                "policy": policy,
                "config": live_cfg,
                "record": rec,
                "incident_id": "inc-1",
                "fingerprint": "fp-1",
                "first_delivered_at": first_at,
                "repeats_sent": 0,
                "now": self.now,
                "acknowledged": False,
                "silenced": False,
                "stopped": False,
                **kwargs,
            }
            self.assertIsNone(commissioning.plan_repeats(**call_args))

    def test_silence_registry_validation_matching_expiry_and_wildcards(self) -> None:
        reg = commissioning.SilenceRegistry()
        for args in (
            ("global", "all", 10),
            ("location", "", 10),
            ("location", "*", 10),
            ("location", "nyc*", 10),
            ("event", "Tornado ?", 10),
            ("incident", "inc", 0),
            ("incident", "inc", 1441),
            ("incident", "inc", True),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                reg.add(*args, self.now)

        added = reg.add(
            "location",
            "nyc_sample",
            15,
            self.now,
            reason="  maintenance\x00\nwindow  " + ("x" * 250),
        )
        self.assertLessEqual(len(added["reason"]), 200)
        self.assertNotIn("\x00", added["reason"])
        self.assertNotIn("\n", added["reason"])

        reg.add("event", "Flash Flood Warning", 5, self.now)
        reg.add("incident", "https://api.weather.gov/alerts/1", 10, self.now)

        self.assertTrue(
            reg.is_silenced("other", "Tornado Warning", "nyc_sample", self.now)
        )
        self.assertFalse(
            reg.is_silenced(
                "other", "Tornado Warning", ["nyc_sample", "dc_sample"], self.now
            )
        )
        self.assertTrue(
            reg.is_silenced("other", "Flash Flood Warning", "dc_sample", self.now)
        )
        self.assertTrue(
            reg.is_silenced(
                "https://api.weather.gov/alerts/1", "Other", "dc_sample", self.now
            )
        )

        # Expiry drops expired entries on active() and from_list().
        later = self.now + timedelta(minutes=6)
        self.assertFalse(
            reg.is_silenced("other", "Flash Flood Warning", "dc_sample", later)
        )
        restored = commissioning.SilenceRegistry.from_list(reg.to_list(), now=later)
        self.assertEqual(len(restored), 2)
        self.assertEqual(restored.clear("location", "nyc_sample"), 1)
        self.assertEqual(restored.clear("location", "nyc_sample"), 0)

    def test_output_stop_state_and_speaker_only_commands(self) -> None:
        cfg = config.validate(
            {
                "locations": {
                    "nyc_sample": {
                        "name": "New York",
                        "point": [-74.0, 40.7],
                        "speakers": [
                            "media_player.living_room",
                            "media_player.kitchen",
                        ],
                    },
                    "dc_sample": {
                        "name": "Washington, DC",
                        "point": [-77.0, 38.9],
                        "speakers": ["media_player.study"],
                    },
                },
                "phones": ["mobile_app_phone_a"],
            }
        )
        all_cmds = commissioning.build_stop_commands(cfg)
        self.assertEqual(
            [c["data"]["entity_id"] for c in all_cmds],
            ["media_player.living_room", "media_player.kitchen", "media_player.study"],
        )
        self.assertTrue(
            all(
                c["domain"] == "media_player" and c["service"] == "media_stop"
                for c in all_cmds
            )
        )
        filtered = commissioning.build_stop_commands(cfg, locations=["dc_sample"])
        self.assertEqual(
            filtered,
            [
                {
                    "domain": "media_player",
                    "service": "media_stop",
                    "data": {"entity_id": "media_player.study"},
                }
            ],
        )

        stops = commissioning.OutputStopState()
        stops.stop("inc-1", "fp-1", self.now)
        self.assertTrue(stops.is_stopped("inc-1", "fp-1"))
        self.assertFalse(stops.is_stopped("inc-1", "fp-2"))
        restored = commissioning.OutputStopState.from_list(stops.to_list())
        self.assertEqual(restored.to_list(), stops.to_list())

    def test_enrollment_readiness_and_config_validation(self) -> None:
        empty_cfg = config.validate({})
        empty_ready = commissioning.enrollment_readiness(empty_cfg)
        self.assertFalse(empty_ready["ready"])
        self.assertFalse(empty_ready["live_enabled"])
        self.assertFalse(empty_ready["commissioning_passed"])
        self.assertIn("physical tests", empty_ready["note"].lower())

        ready_cfg = config.validate(
            {
                "locations": {
                    "nyc_sample": {
                        "name": "Private Name",
                        "point": [-74.006, 40.7128],
                        "speakers": ["media_player.private_speaker"],
                    }
                },
                "phones": ["mobile_app_private_phone"],
                "tts_entity": "tts.cloud",
                "approved_rules": {"Tornado Warning": ["Take shelter immediately."]},
                "maintenance": {
                    "stale_after_seconds": 180,
                    "cooldown_seconds": 600,
                    "phones": ["mobile_app_admin"],
                },
                "repeat_policy": {"max_repeats": 3, "interval_seconds": 120},
            }
        )
        ready = commissioning.enrollment_readiness(ready_cfg)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["phones_configured"], 1)
        self.assertEqual(ready["locations_with_point"], 1)
        self.assertEqual(ready["speakers"], 1)
        self.assertTrue(ready["tts_configured"])
        raw_ready = json.dumps(ready)
        for secret in (
            "mobile_app_private_phone",
            "media_player.private_speaker",
            "tts.cloud",
            "-74.006",
            "40.7128",
            "Private Name",
        ):
            self.assertNotIn(secret, raw_ready)

        for bad in (
            {"maintenance": "bad"},
            {"maintenance": None},
            {"maintenance": {"stale_after_seconds": True}},
            {"maintenance": {"stale_after_seconds": 59}},
            {"maintenance": {"cooldown_seconds": 86401}},
            {"maintenance": {"phones": ["notify.bad"]}},
            {"repeat_policy": []},
            {"repeat_policy": {"max_repeats": True}},
            {"repeat_policy": {"max_repeats": 6}},
            {"repeat_policy": {"interval_seconds": 59}},
            {"repeat_policy": {"interval_seconds": 3601}},
        ):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                config.validate(bad)


class S6CoordinatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

    def _alert(self, suffix="1", *, instruction="Take shelter immediately."):
        sent = (self.now - timedelta(minutes=2)).isoformat()
        exp = (self.now + timedelta(minutes=45)).isoformat()
        return domain.normalize(
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/s6-{suffix}",
                "geometry": {"type": "Polygon", "coordinates": _square()},
                "properties": {
                    "id": f"s6-{suffix}",
                    "sender": "w-nws.webmaster@noaa.gov",
                    "sent": sent,
                    "effective": sent,
                    "expires": exp,
                    "event": "Tornado Warning",
                    "status": "Actual",
                    "messageType": "Alert",
                    "urgency": "Immediate",
                    "certainty": "Observed",
                    "instruction": instruction,
                    "references": [],
                },
            }
        )

    def _live_cfg(self, **extra):
        return config.validate(
            {
                "states": ["NY"],
                "locations": {
                    "nyc_sample": {
                        "name": "New York",
                        "point": [-74.0, 40.7],
                        "speakers": ["media_player.nyc_speaker"],
                    }
                },
                "approved_rules": {
                    "Tornado Warning": [
                        "Take shelter immediately",
                        "Move to a basement",
                    ]
                },
                "phones": ["mobile_app_test"],
                "tts_entity": "tts.piper",
                "live_enabled": True,
                "commissioning_passed": True,
                **extra,
            }
        )

    def test_persisted_store_validation_and_restart_round_trip(self) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        # Legacy store without S6 keys remains valid.
        self.assertTrue(
            mod._valid_persisted_store(
                {"initialized": True, "records": {}, "outbox": []}
            )
        )
        for bad_store in (
            {"records": {}, "acknowledgments": "bad"},
            {
                "records": {},
                "silences": [
                    {
                        "scope_type": "location",
                        "scope_value": "*",
                        "created_at": self.now.isoformat(),
                        "expires_at": (self.now + timedelta(minutes=5)).isoformat(),
                    }
                ],
            },
            {
                "records": {},
                "stopped_outputs": [
                    {
                        "incident_id": "",
                        "fingerprint": "fp",
                        "stopped_at": self.now.isoformat(),
                    }
                ],
            },
            {"records": {}, "last_maintenance_notice_at": "not-a-timestamp"},
        ):
            with self.subTest(bad=bad_store):
                self.assertFalse(mod._valid_persisted_store(bad_store))

        hass = _make_hass()
        coord = mod.SituarenessCoordinator(
            hass,
            self._live_cfg(),
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
        )
        now = datetime.now(timezone.utc)
        coord.acknowledgments.acknowledge("inc-1", "fp-1", now)
        coord.silences.add("location", "nyc_sample", 30, now, reason="test")
        coord.silences.add("event", "Old Event", 1, now - timedelta(minutes=10))
        coord.stopped_outputs.stop("inc-2", "fp-2", now)
        coord.last_maintenance_notice_at = now.isoformat()

        async def _save_now():
            await coord._save({}, [], [])

        asyncio.run(_save_now())
        saved = coord.store.saved[-1]
        self.assertTrue(mod._valid_persisted_store(saved))

        reloaded = mod.SituarenessCoordinator(
            hass, self._live_cfg(), store_cls(), saved
        )
        self.assertTrue(reloaded.acknowledgments.is_acknowledged("inc-1", "fp-1"))
        self.assertTrue(reloaded.silences.is_silenced("x", "Other", "nyc_sample", now))
        self.assertEqual(len(reloaded.silences), 1)
        self.assertTrue(reloaded.stopped_outputs.is_stopped("inc-2", "fp-2"))
        self.assertEqual(reloaded.last_maintenance_notice_at, now.isoformat())

    def test_stale_maintenance_notification_cooldown_recovery_and_missing_phone(
        self,
    ) -> None:
        mod, store_cls, notifications = _load_coordinator_module()
        cfg = self._live_cfg(
            maintenance={
                "stale_after_seconds": 300,
                "cooldown_seconds": 900,
                "phones": ["mobile_app_missing", "mobile_app_maint"],
            }
        )
        hass = _make_hass(fail_services={("notify", "mobile_app_missing")})
        coord = mod.SituarenessCoordinator(
            hass,
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
        )

        class _Clock(datetime):
            current = self.now

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        async def _ok_fetch(*args):
            return []

        async def _fail_fetch(*args):
            raise ConnectionError("NWS down")

        async def _run():
            with patch.object(mod, "datetime", _Clock):
                with patch.object(mod, "fetch", _ok_fetch):
                    snap0 = await coord._update_once()
                self.assertEqual(snap0["maintenance_status"], "ok")
                self.assertNotIn("situareness_maintenance", notifications)

                # Repeated UpdateFailed after stale_after_seconds raises quiet notice & notify.
                _Clock.current = self.now + timedelta(minutes=6)
                with patch.object(mod, "fetch", _fail_fetch):
                    with self.assertRaises(mod.UpdateFailed):
                        await coord._update_once()
                self.assertIn("situareness_maintenance", notifications)
                maint_calls = [
                    c for c in hass.services.calls if c[1] == "mobile_app_maint"
                ]
                self.assertEqual(len(maint_calls), 1)
                self.assertNotIn("data", maint_calls[0][2])

                # Within cooldown -> no duplicate notify.
                _Clock.current = self.now + timedelta(minutes=10)
                with patch.object(mod, "fetch", _fail_fetch):
                    with self.assertRaises(mod.UpdateFailed):
                        await coord._update_once()
                self.assertEqual(
                    len([c for c in hass.services.calls if c[1] == "mobile_app_maint"]),
                    1,
                )

                # Recovery clears situareness_maintenance.
                _Clock.current = self.now + timedelta(minutes=11)
                with patch.object(mod, "fetch", _ok_fetch):
                    snap1 = await coord._update_once()
                self.assertEqual(snap1["maintenance_status"], "ok")
                self.assertNotIn("situareness_maintenance", notifications)

        asyncio.run(_run())

    def test_withholding_ack_escalation_silence_stop_and_repeats(self) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        cfg = self._live_cfg(repeat_policy={"max_repeats": 2, "interval_seconds": 120})
        hass = _make_hass(fail_services={("tts", "speak")})
        entry = types.SimpleNamespace(entry_id="s6-e2e", data={})
        coord = mod.SituarenessCoordinator(
            hass,
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
            entry=entry,
        )
        hass.data[mod.DOMAIN] = {entry.entry_id: coord}
        mod._register_services(hass)

        ev1 = self._alert("1", instruction="Take shelter immediately.")
        fp1 = domain.fingerprint(ev1, domain.qualify(ev1, cfg, self.now))

        class _Clock(datetime):
            current = self.now

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        async def _run():
            # Poll 1: phone delivers, speaker fails (tts.speak raises) -> stays in outbox.
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev1]),
            ):
                snap1 = await coord._update_once()
            self.assertEqual(snap1["active_count"], 1)
            self.assertEqual(snap1["delivery_failures"], 1)
            self.assertEqual(len(coord.outbox), 1)
            phone_calls_before = len(
                [c for c in hass.services.calls if c[1] == "mobile_app_test"]
            )
            self.assertEqual(phone_calls_before, 1)

            # Acknowledge (ev1, fp1): pending speaker item is withheld without expired_unsent.
            ack_handler = hass.services.registered[("situareness", "acknowledge_alert")]
            await ack_handler(types.SimpleNamespace(data={"incident_id": ev1["id"]}))
            self.assertEqual(coord.records[ev1["id"]]["state"], "active")

            _Clock.current = self.now + timedelta(minutes=20)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev1]),
            ):
                snap2 = await coord._update_once()
            # No repeat and no retry sent; zero expired_unsent.
            self.assertEqual(snap2["expired_unsent"], 0)
            self.assertEqual(snap2["delivery_failures"], 0)
            self.assertEqual(snap2["acknowledged_count"], 1)
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 1
            )

            # Escalation to a different fingerprint delivers despite fp1 ack!
            esc_sent = (_Clock.current - timedelta(seconds=10)).isoformat()
            ev1_esc = self._alert(
                "1-esc",
                instruction="Move to a basement or interior room immediately.",
            )
            ev1_esc["sent"] = esc_sent
            ev1_esc["cap_identity"] = ["w-nws.webmaster@noaa.gov", "s6-1-esc", esc_sent]
            ev1_esc["references"] = [ev1["id"]]
            ev1_esc["reference_identities"] = [ev1["cap_identity"]]
            ev1_esc["cap_references_valid"] = True
            ev1_esc["message_type"] = "Update"
            ev1_esc["expires"] = (_Clock.current + timedelta(minutes=30)).isoformat()
            ev1_esc["ends"] = ev1_esc["expires"]
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev1_esc]),
            ):
                snap3 = await coord._update_once()
            self.assertEqual(snap3["active_count"], 1)
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 2
            )

            # Advance past repeat interval (120s) -> repeat 1 fires!
            _Clock.current = _Clock.current + timedelta(seconds=125)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev1_esc]),
            ):
                snap4 = await coord._update_once()
            self.assertTrue(snap4["repeat_policy_enabled"])
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 3
            )

            # stop_outputs drops remaining pending outbox without expired_unsent and calls media_player.media_stop.
            stop_handler = hass.services.registered[("situareness", "stop_outputs")]
            await stop_handler(types.SimpleNamespace(data={}))
            self.assertEqual(coord.outbox, [])
            self.assertEqual(coord.expired_unsent, 0)
            self.assertEqual(coord.records[ev1_esc["id"]]["state"], "active")
            stop_calls = [
                c
                for c in hass.services.calls
                if c[:2] == ("media_player", "media_stop")
            ]
            self.assertEqual(len(stop_calls), 1)
            self.assertEqual(
                stop_calls[0][2], {"entity_id": "media_player.nyc_speaker"}
            )

            # Silence stops further repeats on a fresh alert without expired_unsent.
            ev2 = self._alert("2", instruction="Take shelter immediately.")
            silence_handler = hass.services.registered[("situareness", "silence_scope")]
            await silence_handler(
                types.SimpleNamespace(
                    data={
                        "scope_type": "incident",
                        "scope_value": ev2["id"],
                        "duration_minutes": 30,
                        "reason": "testing",
                    }
                )
            )
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev2]),
            ):
                snap5 = await coord._update_once()
            self.assertEqual(snap5["active_silences_count"], 1)
            self.assertEqual(snap5["deliverable_count"], 0)
            self.assertEqual(snap5["expired_unsent"], 0)
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 3
            )

        asyncio.run(_run())
        self.assertEqual(fp1[:0], "")  # fp1 used above

    def test_shadow_stop_outputs_records_intent_without_calling_speakers(self) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        shadow_cfg = config.validate(
            {
                "states": ["NY"],
                "locations": {
                    "nyc_sample": {
                        "name": "New York",
                        "point": [-74.0, 40.7],
                        "speakers": ["media_player.nyc_speaker"],
                    }
                },
                "approved_rules": {"Tornado Warning": ["Take shelter immediately"]},
                "phones": ["mobile_app_test"],
                "tts_entity": "tts.piper",
                "live_enabled": False,
                "commissioning_passed": False,
            }
        )
        hass = _make_hass(fail_services={("media_player", "media_stop")})
        entry = types.SimpleNamespace(entry_id="s6-shadow", data={})
        coord = mod.SituarenessCoordinator(
            hass,
            shadow_cfg,
            store_cls(),
            {"initialized": True, "was_live": False, "records": {}, "outbox": []},
            entry=entry,
        )
        hass.data[mod.DOMAIN] = {entry.entry_id: coord}
        mod._register_services(hass)

        stop_handler = hass.services.registered[("situareness", "stop_outputs")]
        asyncio.run(stop_handler(types.SimpleNamespace(data={})))
        self.assertEqual(hass.services.calls, [])

        # Even if live and speaker raises, stop_outputs does not crash.
        live_hass = _make_hass(fail_services={("media_player", "media_stop")})
        live_coord = mod.SituarenessCoordinator(
            live_hass,
            self._live_cfg(),
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
            entry=entry,
        )
        live_hass.data[mod.DOMAIN] = {entry.entry_id: live_coord}
        mod._register_services(live_hass)
        live_stop = live_hass.services.registered[("situareness", "stop_outputs")]
        asyncio.run(live_stop(types.SimpleNamespace(data={})))
        stopped_snap = live_coord._stopped_health()
        for key in (
            "maintenance_status",
            "acknowledged_count",
            "active_silences_count",
            "output_stopped_count",
            "repeat_policy_enabled",
            "enrollment_ready",
        ):
            self.assertIn(key, stopped_snap)
        raw_snap = json.dumps(stopped_snap)
        self.assertNotIn("mobile_app_test", raw_snap)
        self.assertNotIn("media_player.nyc_speaker", raw_snap)

    def _update_alert(
        self,
        suffix,
        prior_events,
        *,
        sent_at,
        expires_at,
        instruction="Take shelter immediately.",
    ):
        ev = self._alert(suffix, instruction=instruction)
        ev["sent"] = sent_at.isoformat()
        ev["effective"] = ev["sent"]
        ev["expires"] = expires_at.isoformat()
        ev["ends"] = ev["expires"]
        ev["cap_identity"] = ["w-nws.webmaster@noaa.gov", f"s6-{suffix}", ev["sent"]]
        ev["references"] = [p["id"] for p in prior_events]
        ev["reference_identities"] = [p["cap_identity"] for p in prior_events]
        ev["cap_references_valid"] = True
        ev["message_type"] = "Update"
        return ev

    def test_spec_w4_01_lineage_inheritance_for_ack_stop_and_incident_silence(
        self,
    ) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        cfg = self._live_cfg(repeat_policy={"max_repeats": 2, "interval_seconds": 120})
        hass = _make_hass()
        entry = types.SimpleNamespace(entry_id="s6-w4-01", data={})
        coord = mod.SituarenessCoordinator(
            hass,
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
            entry=entry,
        )
        hass.data[mod.DOMAIN] = {entry.entry_id: coord}
        mod._register_services(hass)

        ev1 = self._alert("w4-1", instruction="Take shelter immediately.")
        ev2_equiv = self._update_alert(
            "w4-2",
            [ev1],
            sent_at=self.now + timedelta(minutes=2),
            expires_at=self.now + timedelta(minutes=50),
            instruction="Take shelter immediately.",
        )
        ev2_esc = self._update_alert(
            "w4-3",
            [ev1],
            sent_at=self.now + timedelta(minutes=4),
            expires_at=self.now + timedelta(minutes=55),
            instruction="Move to a basement or interior room immediately.",
        )

        class _Clock(datetime):
            current = self.now

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        async def _run():
            # Poll 1: initial alert delivers to phone + speaker.
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev1]),
            ):
                await coord._update_once()
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 1
            )

            # Acknowledge ev1 -> equivalent Update ev2_equiv must NOT deliver or repeat.
            ack_handler = hass.services.registered[("situareness", "acknowledge_alert")]
            await ack_handler(types.SimpleNamespace(data={"incident_id": ev1["id"]}))
            _Clock.current = self.now + timedelta(minutes=3)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev2_equiv]),
            ):
                snap_equiv = await coord._update_once()
            self.assertEqual(snap_equiv["delivery_attempts"], 0)
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 1
            )

            # Escalated fingerprint on ev2_esc still alerts!
            _Clock.current = self.now + timedelta(minutes=5)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev2_esc]),
            ):
                snap_esc = await coord._update_once()
            self.assertGreater(snap_esc["delivery_attempts"], 0)
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 2
            )

            # Stop outputs on ev2_esc -> equivalent Update ev3_after_stop is suppressed.
            stop_handler = hass.services.registered[("situareness", "stop_outputs")]
            await stop_handler(
                types.SimpleNamespace(data={"incident_id": ev2_esc["id"]})
            )
            ev3_after_stop = self._update_alert(
                "w4-4",
                [ev2_esc],
                sent_at=_Clock.current + timedelta(seconds=30),
                expires_at=_Clock.current + timedelta(minutes=60),
                instruction="Move to a basement or interior room immediately.",
            )
            _Clock.current = _Clock.current + timedelta(minutes=3)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev3_after_stop]),
            ):
                snap_stopped = await coord._update_once()
            self.assertEqual(snap_stopped["delivery_attempts"], 0)
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 2
            )

            # Incident silence on ev_sil_1 inherits across ev_sil_2 lineage (both outbox & repeats).
            ev_sil_1 = self._alert("w4-sil-1", instruction="Take shelter immediately.")
            silence_handler = hass.services.registered[("situareness", "silence_scope")]
            await silence_handler(
                types.SimpleNamespace(
                    data={
                        "scope_type": "incident",
                        "scope_value": ev_sil_1["id"],
                        "duration_minutes": 30,
                    }
                )
            )
            _Clock.current = _Clock.current + timedelta(minutes=1)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev_sil_1]),
            ):
                await coord._update_once()
            ev_sil_2 = self._update_alert(
                "w4-sil-2",
                [ev_sil_1],
                sent_at=_Clock.current + timedelta(seconds=10),
                expires_at=_Clock.current + timedelta(minutes=45),
                instruction="Move to a basement or interior room immediately.",
            )
            _Clock.current = _Clock.current + timedelta(minutes=3)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev_sil_2]),
            ):
                snap_sil = await coord._update_once()
            self.assertEqual(snap_sil["delivery_attempts"], 0)
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 2
            )

        asyncio.run(_run())

    def test_std_w4_01_multi_hop_repeat_state_monotonicity(self) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        cfg = self._live_cfg(repeat_policy={"max_repeats": 2, "interval_seconds": 120})
        hass = _make_hass()
        coord = mod.SituarenessCoordinator(
            hass,
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": {}, "outbox": []},
        )

        ev1 = self._alert("mh-1", instruction="Take shelter immediately.")
        ev2 = self._update_alert(
            "mh-2",
            [ev1],
            sent_at=self.now + timedelta(minutes=1),
            expires_at=self.now + timedelta(minutes=60),
            instruction="Take shelter immediately.",
        )
        ev3 = self._update_alert(
            "mh-3",
            [ev2],
            sent_at=self.now + timedelta(minutes=3),
            expires_at=self.now + timedelta(minutes=60),
            instruction="Take shelter immediately.",
        )
        ev4 = self._update_alert(
            "mh-4",
            [ev3],
            sent_at=self.now + timedelta(minutes=6),
            expires_at=self.now + timedelta(minutes=60),
            instruction="Take shelter immediately.",
        )

        class _Clock(datetime):
            current = self.now

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        async def _run():
            # T=0: initial delivery of ev1 (repeats_sent=0).
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev1]),
            ):
                await coord._update_once()
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 1
            )

            # T=125s: ev2 (Update of ev1, same fp) triggers repeat 1.
            _Clock.current = self.now + timedelta(seconds=125)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev2]),
            ):
                await coord._update_once()
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 2
            )

            # T=200s (< 240s): ev3 (Update of ev2, same fp) must NOT reset repeats_sent or fire early.
            _Clock.current = self.now + timedelta(seconds=200)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev3]),
            ):
                await coord._update_once()
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 2
            )

            # T=245s (>= 240s): ev3 triggers repeat 2 (not repeat 1).
            _Clock.current = self.now + timedelta(seconds=245)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev3]),
            ):
                await coord._update_once()
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 3
            )

            # T=600s: ev4 (Update of ev3, same fp) respects max_repeats=2 -> no repeat 3.
            _Clock.current = self.now + timedelta(seconds=600)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", return_value=[ev4]),
            ):
                await coord._update_once()
            self.assertEqual(
                len([c for c in hass.services.calls if c[1] == "mobile_app_test"]), 3
            )

        asyncio.run(_run())

    def test_std_w4_02_migrated_candidate_preserves_repeat_keys(self) -> None:
        mod, _, _ = _load_coordinator_module()
        cfg = self._live_cfg()
        plan_init = {
            "id": "https://api.weather.gov/alerts/old",
            "phones": ["mobile_app_test"],
            "affected": [],
            "instruction": "Take shelter immediately.",
            "event": "Tornado Warning",
            "fingerprint": "fp-1",
        }
        plan_rep1 = {**plan_init, "repeat_index": 1}
        plan_rep2 = {**plan_init, "repeat_index": 2}
        init_item = mod._plan_targets(plan_init, cfg, self.now)[0]
        rep1_item = mod._plan_targets(plan_rep1, cfg, self.now)[0]
        rep2_item = mod._plan_targets(plan_rep2, cfg, self.now)[0]

        succ = "https://api.weather.gov/alerts/new"
        mig_init = mod._migrated_candidate(init_item, succ)
        mig_rep1 = mod._migrated_candidate(rep1_item, succ)
        mig_rep2 = mod._migrated_candidate(rep2_item, succ)

        expected_rep1 = mod._plan_targets({**plan_rep1, "id": succ}, cfg, self.now)[0][
            "key"
        ]
        expected_rep2 = mod._plan_targets({**plan_rep2, "id": succ}, cfg, self.now)[0][
            "key"
        ]
        self.assertEqual(mig_rep1["key"], expected_rep1)
        self.assertEqual(mig_rep2["key"], expected_rep2)
        self.assertEqual(len({mig_init["key"], mig_rep1["key"], mig_rep2["key"]}), 3)

    def test_std_w4_03_cancelled_withheld_item_does_not_increment_expired_unsent(
        self,
    ) -> None:
        mod, _, _ = _load_coordinator_module()
        cfg = self._live_cfg()
        ev1 = self._alert("can-1", instruction="Take shelter immediately.")
        fp1 = domain.fingerprint(ev1, domain.qualify(ev1, cfg, self.now))
        item = {
            "key": "k-speaker",
            "incident_id": ev1["id"],
            "fingerprint": fp1,
            "kind": "speaker",
            "target": "media_player.nyc_speaker",
            "location": "nyc_sample",
            "event": "Tornado Warning",
            "instruction": "Take shelter immediately.",
            "affected_names": ["New York"],
            "source_url": ev1["id"],
            "created": self.now.isoformat(),
            "attempts": 0,
        }
        cancelled_rec = {
            "state": "cancelled",
            "fingerprint": None,
            "lineage": [ev1["id"]],
            "affected": [],
            "actions": {fp1: ["nyc_sample"]},
        }
        prior_rec = {
            "state": "active",
            "fingerprint": fp1,
            "lineage": [ev1["id"]],
            "affected": ["nyc_sample"],
            "actions": {fp1: ["nyc_sample"]},
        }

        acks = commissioning.AcknowledgmentRegistry()
        acks.acknowledge(ev1["id"], fp1, self.now)
        withholding_ack = mod._withholding_snapshot(
            acks,
            commissioning.SilenceRegistry(),
            commissioning.OutputStopState(),
            self.now,
        )
        _, migrated, expired_count, expired_outcomes = mod._migrate_outbox_with_index(
            [item],
            {ev1["id"]: cancelled_rec},
            [],
            self.now + timedelta(minutes=1),
            cfg,
            prior_records={ev1["id"]: prior_rec},
            withholding=withholding_ack,
        )
        self.assertEqual(migrated, [])
        self.assertEqual(expired_count, 0)
        self.assertEqual(expired_outcomes, [])

        silences = commissioning.SilenceRegistry()
        silences.add("incident", ev1["id"], 30, self.now)
        withholding_sil = mod._withholding_snapshot(
            commissioning.AcknowledgmentRegistry(),
            silences,
            commissioning.OutputStopState(),
            self.now,
        )
        _, _, expired_count_sil, expired_outcomes_sil = mod._migrate_outbox_with_index(
            [item],
            {ev1["id"]: cancelled_rec},
            [],
            self.now + timedelta(minutes=1),
            cfg,
            prior_records={ev1["id"]: prior_rec},
            withholding=withholding_sil,
        )
        self.assertEqual(expired_count_sil, 0)
        self.assertEqual(expired_outcomes_sil, [])

    def test_std_w4_05_service_handlers_do_not_mutate_state_when_save_fails(
        self,
    ) -> None:
        mod, store_cls, _ = _load_coordinator_module()

        class _FailingStore(store_cls):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.fail_saves = False

            async def async_save(self, value):
                if self.fail_saves:
                    raise OSError("disk full")
                await super().async_save(value)

        hass = _make_hass()
        entry = types.SimpleNamespace(entry_id="s6-w4-05", data={})
        store = _FailingStore()
        ev1 = self._alert("atom-1", instruction="Take shelter immediately.")
        fp1 = "fp-atom-1"
        pending_item = {
            "key": "k-atom",
            "incident_id": ev1["id"],
            "fingerprint": fp1,
            "kind": "speaker",
            "target": "media_player.nyc_speaker",
            "location": "nyc_sample",
            "event": "Tornado Warning",
            "instruction": "Take shelter immediately.",
            "affected_names": ["New York"],
            "source_url": ev1["id"],
            "created": self.now.isoformat(),
            "attempts": 0,
        }
        coord = mod.SituarenessCoordinator(
            hass,
            self._live_cfg(),
            store,
            {
                "initialized": True,
                "was_live": True,
                "records": {
                    ev1["id"]: {
                        "state": "active",
                        "fingerprint": fp1,
                        "affected": ["nyc_sample"],
                    }
                },
                "outbox": [pending_item],
            },
            entry=entry,
        )
        coord.silences.add("location", "nyc_sample", 30, self.now)
        hass.data[mod.DOMAIN] = {entry.entry_id: coord}
        mod._register_services(hass)

        async def _run():
            store.fail_saves = True
            with self.assertRaises(OSError):
                await hass.services.registered[("situareness", "acknowledge_alert")](
                    types.SimpleNamespace(data={"incident_id": ev1["id"]})
                )
            self.assertEqual(len(coord.acknowledgments), 0)

            with self.assertRaises(OSError):
                await hass.services.registered[("situareness", "silence_scope")](
                    types.SimpleNamespace(
                        data={
                            "scope_type": "event",
                            "scope_value": "Tornado Warning",
                            "duration_minutes": 15,
                        }
                    )
                )
            self.assertEqual(len(coord.silences), 1)
            self.assertTrue(
                coord.silences.is_silenced("other", "Other", "nyc_sample", self.now)
            )

            with self.assertRaises(OSError):
                await hass.services.registered[("situareness", "clear_silence")](
                    types.SimpleNamespace(
                        data={"scope_type": "location", "scope_value": "nyc_sample"}
                    )
                )
            self.assertEqual(len(coord.silences), 1)

            with self.assertRaises(OSError):
                await hass.services.registered[("situareness", "stop_outputs")](
                    types.SimpleNamespace(data={"incident_id": ev1["id"]})
                )
            self.assertEqual(len(coord.stopped_outputs), 0)
            self.assertEqual(len(coord.outbox), 1)
            self.assertEqual(hass.services.calls, [])

        asyncio.run(_run())

    def test_spec_w4_02_and_std_w4_06_last_success_at_restart_and_save_failures(
        self,
    ) -> None:
        mod, store_cls, notifications = _load_coordinator_module()
        self.assertFalse(
            mod._valid_persisted_store({"records": {}, "last_success_at": "bad-ts"})
        )
        self.assertFalse(
            mod._valid_persisted_store({"records": {}, "last_success_at": 123})
        )
        self.assertTrue(
            mod._valid_persisted_store(
                {"records": {}, "last_success_at": self.now.isoformat()}
            )
        )

        class _FailingStore(store_cls):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.fail_saves = False

            async def async_save(self, value):
                if self.fail_saves:
                    raise OSError("disk full")
                await super().async_save(value)

        cfg = self._live_cfg(
            maintenance={
                "stale_after_seconds": 300,
                "cooldown_seconds": 900,
                "phones": ["mobile_app_maint"],
            }
        )

        class _Clock(datetime):
            current = self.now

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        async def _ok_fetch(*args):
            return []

        async def _fail_fetch(*args):
            raise ConnectionError("NWS down")

        async def _run():
            # (a) Persist last_success_at, restart into outage, and detect stale_collector.
            hass1 = _make_hass()
            store1 = _FailingStore()
            coord1 = mod.SituarenessCoordinator(
                hass1,
                cfg,
                store1,
                {"initialized": True, "was_live": True, "records": {}, "outbox": []},
            )
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", _ok_fetch),
            ):
                await coord1._update_once()
            saved = store1.saved[-1]
            self.assertEqual(saved["last_success_at"], self.now.isoformat())

            notifications.clear()
            hass2 = _make_hass()
            coord2 = mod.SituarenessCoordinator(hass2, cfg, _FailingStore(), saved)
            self.assertEqual(coord2._last_success_at, self.now)

            _Clock.current = self.now + timedelta(minutes=6)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", _fail_fetch),
            ):
                with self.assertRaises(mod.UpdateFailed):
                    await coord2._update_once()
            self.assertIn("situareness_maintenance", notifications)
            self.assertEqual(
                len([c for c in hass2.services.calls if c[1] == "mobile_app_maint"]), 1
            )

            # (b) Repeated _save failures do NOT advance _last_success_at or mask stale_collector.
            notifications.clear()
            _Clock.current = self.now
            hass3 = _make_hass()
            store3 = _FailingStore()
            coord3 = mod.SituarenessCoordinator(
                hass3,
                cfg,
                store3,
                {"initialized": True, "was_live": True, "records": {}, "outbox": []},
            )
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", _ok_fetch),
            ):
                await coord3._update_once()
            self.assertEqual(coord3._last_success_at, self.now)

            store3.fail_saves = True
            _Clock.current = self.now + timedelta(minutes=4)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", _ok_fetch),
            ):
                with self.assertRaises(mod.UpdateFailed):
                    await coord3._update_once()
            self.assertEqual(coord3._last_success_at, self.now)
            self.assertNotIn("situareness_maintenance", notifications)

            _Clock.current = self.now + timedelta(minutes=6)
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", _ok_fetch),
            ):
                with self.assertRaises(mod.UpdateFailed):
                    await coord3._update_once()
            self.assertEqual(coord3._last_success_at, self.now)
            self.assertIn("situareness_maintenance", notifications)
            self.assertEqual(
                len([c for c in hass3.services.calls if c[1] == "mobile_app_maint"]), 1
            )

        asyncio.run(_run())

    def test_w4_finding1_acknowledge_degraded_preserves_operator_state(self) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        hass = _make_hass()
        ack_at = (self.now - timedelta(minutes=1)).isoformat()
        degraded_at = (self.now - timedelta(minutes=5)).isoformat()
        exp_at = (self.now - timedelta(minutes=4)).isoformat()
        until_iso = (self.now + timedelta(minutes=30)).isoformat()
        maint_at = (self.now - timedelta(minutes=2)).isoformat()
        ev1 = self._alert("f1")
        fp1 = domain.action_identity(ev1)
        acks = commissioning.AcknowledgmentRegistry()
        acks.acknowledge(ev1["id"], fp1, self.now - timedelta(minutes=3))
        silences = commissioning.SilenceRegistry()
        silences.add("location", "nyc_sample", 30, self.now - timedelta(minutes=3))
        stops = commissioning.OutputStopState()
        stops.stop(ev1["id"], fp1, self.now - timedelta(minutes=3))
        repeat_entry = {
            "incident_id": ev1["id"],
            "fingerprint": fp1,
            "first_delivered_at": (self.now - timedelta(minutes=3)).isoformat(),
            "repeats_sent": 1,
        }
        persisted = {
            "initialized": True,
            "was_live": True,
            "records": {},
            "outbox": [],
            "degraded": True,
            "degraded_reason": "malformed_cancellation",
            "degraded_at": degraded_at,
            "degraded_until": until_iso,
            "expired_unsent": 2,
            "expired_unsent_at": exp_at,
            "expired_unsent_until": until_iso,
            "expired_unsent_reasons": ["age"],
            "acknowledgments": acks.to_list(),
            "silences": silences.to_list(),
            "stopped_outputs": stops.to_list(),
            "last_maintenance_notice_at": maint_at,
            "repeat_state": [repeat_entry],
        }
        cfg = self._live_cfg(acknowledge_degraded_at=ack_at)

        class _Clock(datetime):
            current = self.now

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        with patch.object(mod, "datetime", _Clock):
            coord = mod.SituarenessCoordinator(hass, cfg, store_cls(), persisted)
        self.assertTrue(coord._ack_cleared_on_load)
        self.assertFalse(coord.degraded)
        self.assertEqual(coord.expired_unsent, 0)
        self.assertTrue(coord.acknowledgments.is_acknowledged(ev1["id"], fp1))
        self.assertTrue(
            coord.silences.is_silenced("other", "Other", "nyc_sample", self.now)
        )
        self.assertTrue(coord.stopped_outputs.is_stopped(ev1["id"], fp1))
        self.assertEqual(coord.last_maintenance_notice_at, maint_at)
        self.assertEqual(coord._repeat_state, {(ev1["id"], fp1): repeat_entry})

    def test_w4_finding2_transitive_cap_lineage_across_withholding_and_repeats(
        self,
    ) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        ev_a = self._alert("chain-a")
        ev_b = self._alert("chain-b")
        ev_c = self._alert("chain-c")
        ev_d = self._alert("chain-d")
        id_a, id_b, id_c, id_d = ev_a["id"], ev_b["id"], ev_c["id"], ev_d["id"]
        fp = domain.action_identity(ev_c)
        records = {
            id_a: {
                "state": "superseded",
                "fingerprint": fp,
                "lineage": [id_a],
                "affected": ["nyc_sample"],
            },
            id_b: {
                "state": "superseded",
                "fingerprint": fp,
                "lineage": [id_a, id_b],
                "affected": ["nyc_sample"],
            },
            id_c: {
                "state": "active",
                "fingerprint": fp,
                "lineage": [id_b, id_c],
                "affected": ["nyc_sample"],
            },
            id_d: {
                "state": "active",
                "fingerprint": fp,
                "lineage": [id_a, id_d],
                "affected": ["nyc_sample"],
            },
        }
        self.assertEqual(mod._lineage_candidates(id_c, records), [id_c, id_b, id_a])
        cyclic = {
            **records,
            id_a: {**records[id_a], "lineage": [id_c, id_a]},
        }
        self.assertEqual(mod._lineage_candidates(id_c, cyclic), [id_c, id_b, id_a])

        cfg = self._live_cfg(repeat_policy={"max_repeats": 2, "interval_seconds": 60})
        plan_c = {
            "id": id_c,
            "phones": list(cfg["phones"]),
            "affected": ["nyc_sample"],
            "instruction": ev_c["instruction"],
            "event": ev_c["event"],
            "fingerprint": fp,
        }
        item_c = {
            "key": "k-c",
            "incident_id": id_c,
            "fingerprint": fp,
            "kind": "phone",
            "target": "mobile_app_test",
            "location": None,
            "event": ev_c["event"],
            "instruction": ev_c["instruction"],
            "affected_names": ["New York"],
            "source_url": id_c,
            "created": self.now.isoformat(),
            "attempts": 0,
        }

        # Sibling D's ack/silence does not affect C.
        acks_d = commissioning.AcknowledgmentRegistry()
        acks_d.acknowledge(id_d, fp, self.now)
        sil_d = commissioning.SilenceRegistry()
        sil_d.add("incident", id_d, 30, self.now)
        rules_d = mod._withholding_snapshot(
            acks_d, sil_d, commissioning.OutputStopState(), self.now
        )
        self.assertFalse(mod._item_is_withheld(item_c, records, rules_d))

        # Inheriting A's acknowledgment, output stop, and incident silence across all 3 paths.
        for mode in ("ack", "stop", "silence"):
            acks = commissioning.AcknowledgmentRegistry()
            stops = commissioning.OutputStopState()
            silences = commissioning.SilenceRegistry()
            if mode == "ack":
                acks.acknowledge(id_a, fp, self.now)
            elif mode == "stop":
                stops.stop(id_a, fp, self.now)
            else:
                silences.add("incident", id_a, 30, self.now)
            rules = mod._withholding_snapshot(acks, silences, stops, self.now)
            self.assertTrue(mod._item_is_withheld(item_c, records, rules))
            _, planned, _, _ = mod._build_planned_items(
                [],
                records,
                [plan_c],
                cfg,
                {id_c: id_c},
                self.now,
                withholding=rules,
            )
            if mode in ("ack", "stop"):
                self.assertEqual(planned[0][1], [])

            coord = mod.SituarenessCoordinator(
                _make_hass(),
                cfg,
                store_cls(),
                {
                    "initialized": True,
                    "was_live": True,
                    "records": records,
                    "outbox": [],
                },
            )
            coord.acknowledgments = acks
            coord.stopped_outputs = stops
            coord.silences = silences
            coord._repeat_state = {
                (id_a, fp): {
                    "incident_id": id_a,
                    "fingerprint": fp,
                    "first_delivered_at": (self.now - timedelta(minutes=5)).isoformat(),
                    "repeats_sent": 0,
                }
            }
            rep_plans, rep_deltas = coord._plan_repeat_items(
                records, [ev_c, ev_d], self.now
            )
            self.assertEqual(rep_plans, [])
            self.assertIsNone(rep_deltas)

        # Without withholding, C inherits A's repeat state and schedules repeat 1.
        coord = mod.SituarenessCoordinator(
            _make_hass(),
            cfg,
            store_cls(),
            {"initialized": True, "was_live": True, "records": records, "outbox": []},
        )
        coord._repeat_state = {
            (id_a, fp): {
                "incident_id": id_a,
                "fingerprint": fp,
                "first_delivered_at": (self.now - timedelta(minutes=5)).isoformat(),
                "repeats_sent": 0,
            }
        }
        rep_plans, rep_deltas = coord._plan_repeat_items(records, [ev_c], self.now)
        self.assertEqual(len(rep_plans), 1)
        self.assertEqual(rep_plans[0]["id"], id_c)
        self.assertEqual(rep_plans[0]["repeat_index"], 1)
        self.assertEqual(list(rep_deltas), [(id_c, fp)])
        self.assertEqual(rep_deltas[(id_c, fp)]["repeats_sent"], 1)

    def test_w4_finding3_predrain_repeat_state_preserved_with_concurrent_repeats(
        self,
    ) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        phones = [f"mobile_app_{i}" for i in range(50)]
        cfg = self._live_cfg(
            phones=phones,
            tts_entity=None,
            repeat_policy={"max_repeats": 2, "interval_seconds": 60},
        )
        ev_init = self._alert("predrain-init", instruction="Move to a basement.")
        ev_rep = self._alert("predrain-rep", instruction="Take shelter immediately.")
        fp_init = domain.fingerprint(ev_init, domain.qualify(ev_init, cfg, self.now))
        fp_rep = domain.fingerprint(ev_rep, domain.qualify(ev_rep, cfg, self.now))
        id_init = domain.action_identity(ev_init)
        id_rep = domain.action_identity(ev_rep)

        def _make_new_alerts(count):
            items = []
            for i in range(count):
                ev = self._alert(
                    f"predrain-new-{i}",
                    instruction=f"Take shelter immediately zone {i}.",
                )
                items.append(ev)
            return items

        class _Clock(datetime):
            current = self.now

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        async def _run_case(new_alert_count, *, expect_repeat_survives):
            new_alerts = _make_new_alerts(new_alert_count)
            init_plan = {
                "id": ev_init["id"],
                "phones": phones,
                "affected": ["nyc_sample"],
                "instruction": ev_init["instruction"],
                "event": ev_init["event"],
                "fingerprint": fp_init,
            }
            init_outbox = mod._plan_targets(init_plan, cfg, self.now)
            records = {
                ev_init["id"]: {
                    "state": "active",
                    "fingerprint": fp_init,
                    "action_identity": id_init,
                    "lineage": [ev_init["id"]],
                    "affected": ["nyc_sample"],
                    "actions": {fp_init: ["nyc_sample"]},
                    "updated": self.now.isoformat(),
                },
                ev_rep["id"]: {
                    "state": "active",
                    "fingerprint": fp_rep,
                    "action_identity": id_rep,
                    "lineage": [ev_rep["id"]],
                    "affected": ["nyc_sample"],
                    "actions": {fp_rep: ["nyc_sample"]},
                    "updated": self.now.isoformat(),
                },
            }
            initial_repeat = {
                "incident_id": ev_rep["id"],
                "fingerprint": fp_rep,
                "first_delivered_at": (self.now - timedelta(minutes=3)).isoformat(),
                "repeats_sent": 0,
            }
            store = store_cls()
            hass = _make_hass()
            coord = mod.SituarenessCoordinator(
                hass,
                cfg,
                store,
                {
                    "initialized": True,
                    "was_live": True,
                    "records": records,
                    "outbox": init_outbox,
                    "repeat_state": [initial_repeat],
                },
            )
            feed = [ev_init, ev_rep, *new_alerts]

            async def _fetch(*args):
                return list(feed)

            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", _fetch),
            ):
                await coord._update_once()

            self.assertIn((ev_init["id"], fp_init), coord._repeat_state)
            self.assertEqual(
                coord._repeat_state[(ev_init["id"], fp_init)]["repeats_sent"], 0
            )
            self.assertIn((ev_rep["id"], fp_rep), coord._repeat_state)
            self.assertEqual(
                coord._repeat_state[(ev_rep["id"], fp_rep)]["repeats_sent"],
                1 if expect_repeat_survives else 0,
            )
            saved_keys = {
                (e["incident_id"], e["fingerprint"]): e["repeats_sent"]
                for e in store.saved[-1]["repeat_state"]
            }
            self.assertEqual(saved_keys[(ev_init["id"], fp_init)], 0)
            self.assertEqual(
                saved_keys[(ev_rep["id"], fp_rep)], 1 if expect_repeat_survives else 0
            )

        asyncio.run(_run_case(99, expect_repeat_survives=True))
        asyncio.run(_run_case(100, expect_repeat_survives=False))

    def test_w4_finding4_location_silenced_phone_suspended_does_not_expire_unsent(
        self,
    ) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        cfg = self._live_cfg()
        ev1 = self._alert("loc-susp")
        fp1 = domain.action_identity(ev1)
        phone_item = {
            "key": "k-phone-susp",
            "incident_id": ev1["id"],
            "fingerprint": fp1,
            "kind": "phone",
            "target": "mobile_app_test",
            "location": None,
            "event": ev1["event"],
            "instruction": ev1["instruction"],
            "affected_names": ["New York"],
            "source_url": ev1["id"],
            "created": self.now.isoformat(),
            "attempts": 0,
        }
        silences = commissioning.SilenceRegistry()
        silences.add("location", "nyc_sample", 30, self.now)
        rules = mod._withholding_snapshot(
            commissioning.AcknowledgmentRegistry(),
            silences,
            commissioning.OutputStopState(),
            self.now,
        )

        for susp_state in ("quarantined", "unconfirmed"):
            rec = domain.suspend_record(
                {
                    "state": "active",
                    "fingerprint": fp1,
                    "lineage": [ev1["id"]],
                    "affected": ["nyc_sample"],
                    "actions": {fp1: ["nyc_sample"]},
                    "updated": self.now.isoformat(),
                },
                susp_state,
                self.now + timedelta(minutes=1),
            )
            rec["affected"] = []
            records = {ev1["id"]: rec}
            self.assertTrue(mod._item_is_withheld(phone_item, records, rules))
            _, migrated, expired_count, expired_outcomes = (
                mod._migrate_outbox_with_index(
                    [phone_item],
                    records,
                    [],
                    self.now + timedelta(minutes=16),
                    cfg,
                    withholding=rules,
                )
            )
            self.assertEqual(migrated, [])
            self.assertEqual(expired_count, 0)
            self.assertEqual(expired_outcomes, [])

        # Full _update_once poll at +16m when unconfirmed record expires outbox.
        class _Clock(datetime):
            current = self.now + timedelta(minutes=16)

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        async def _empty_fetch(*args):
            return []

        async def _run():
            hass = _make_hass()
            store = store_cls()
            unconf_rec = domain.suspend_record(
                {
                    "state": "active",
                    "fingerprint": fp1,
                    "lineage": [ev1["id"]],
                    "affected": ["nyc_sample"],
                    "actions": {fp1: ["nyc_sample"]},
                    "updated": self.now.isoformat(),
                },
                "unconfirmed",
                self.now + timedelta(minutes=1),
            )
            unconf_rec["affected"] = []
            with patch.object(mod, "datetime", _Clock):
                coord = mod.SituarenessCoordinator(
                    hass,
                    cfg,
                    store,
                    {
                        "initialized": True,
                        "was_live": True,
                        "records": {ev1["id"]: unconf_rec},
                        "outbox": [phone_item],
                        "silences": silences.to_list(),
                    },
                )
            with (
                patch.object(mod, "datetime", _Clock),
                patch.object(mod, "fetch", _empty_fetch),
            ):
                health = await coord._update_once()
            self.assertEqual(coord.expired_unsent, 0)
            self.assertEqual(health["expired_unsent"], 0)

        asyncio.run(_run())

    def test_w4_finding5_refresh_snapshot_on_clear_silence_and_output_blocked(
        self,
    ) -> None:
        mod, store_cls, _ = _load_coordinator_module()
        ev1 = self._alert("snap-1")
        fp1 = domain.action_identity(ev1)
        pending_item = {
            "key": "k-snap-1",
            "incident_id": ev1["id"],
            "fingerprint": fp1,
            "kind": "speaker",
            "target": "media_player.nyc_speaker",
            "location": "nyc_sample",
            "event": ev1["event"],
            "instruction": ev1["instruction"],
            "affected_names": ["New York"],
            "source_url": ev1["id"],
            "created": self.now.isoformat(),
            "attempts": 0,
        }
        records = {
            ev1["id"]: {
                "state": "active",
                "fingerprint": fp1,
                "affected": ["nyc_sample"],
            }
        }

        class _Clock(datetime):
            current = self.now

            @classmethod
            def now(cls, tz=None):
                return cls.current if tz is None else cls.current.astimezone(tz)

        async def _run():
            # (a) clear_silence removing the last active silence recalculates deliverable_count > 0.
            hass1 = _make_hass()
            entry1 = types.SimpleNamespace(entry_id="entry-1", data={})
            coord1 = mod.SituarenessCoordinator(
                hass1,
                self._live_cfg(),
                store_cls(),
                {
                    "initialized": True,
                    "was_live": True,
                    "records": records,
                    "outbox": [pending_item],
                },
                entry=entry1,
            )
            coord1.silences.add("location", "nyc_sample", 30, self.now)
            coord1.data = {
                "pending_count": 1,
                "deliverable_count": 0,
                "suspended_count": 1,
                "output_blocked": False,
            }
            hass1.data[mod.DOMAIN] = {entry1.entry_id: coord1}
            mod._register_services(hass1)
            with patch.object(mod, "datetime", _Clock):
                await hass1.services.registered[("situareness", "clear_silence")](
                    types.SimpleNamespace(
                        data={"scope_type": "location", "scope_value": "nyc_sample"}
                    )
                )
            self.assertEqual(coord1.data["deliverable_count"], 1)
            self.assertEqual(coord1.data["suspended_count"], 0)

            # (b) silence_scope / acknowledge_alert / stop_outputs keep deliverable_count == 0 when output_blocked.
            for blocked_case in (
                {
                    "degraded": True,
                    "degraded_reason": "malformed_cancellation",
                    "output_blocked": True,
                },
                {
                    "degraded": False,
                    "degraded_reason": None,
                    "output_blocked": True,
                },
            ):
                hass2 = _make_hass()
                entry2 = types.SimpleNamespace(entry_id="entry-2", data={})
                coord2 = mod.SituarenessCoordinator(
                    hass2,
                    self._live_cfg(),
                    store_cls(),
                    {
                        "initialized": True,
                        "was_live": True,
                        "records": records,
                        "outbox": [pending_item],
                        "degraded": blocked_case["degraded"],
                        "degraded_reason": blocked_case["degraded_reason"],
                        "degraded_at": self.now.isoformat()
                        if blocked_case["degraded"]
                        else None,
                        "degraded_until": (self.now + timedelta(minutes=30)).isoformat()
                        if blocked_case["degraded"]
                        else None,
                    },
                    entry=entry2,
                )
                coord2.data = {
                    "pending_count": 1,
                    "deliverable_count": 0,
                    "suspended_count": 1,
                    "output_blocked": blocked_case["output_blocked"],
                }
                hass2.data[mod.DOMAIN] = {entry2.entry_id: coord2}
                mod._register_services(hass2)
                with patch.object(mod, "datetime", _Clock):
                    await hass2.services.registered[("situareness", "silence_scope")](
                        types.SimpleNamespace(
                            data={
                                "scope_type": "location",
                                "scope_value": "dc_sample",
                                "duration_minutes": 15,
                            }
                        )
                    )
                    self.assertEqual(coord2.data["deliverable_count"], 0)
                    await hass2.services.registered[
                        ("situareness", "acknowledge_alert")
                    ](
                        types.SimpleNamespace(
                            data={"incident_id": "other-inc", "fingerprint": "fp-other"}
                        )
                    )
                    self.assertEqual(coord2.data["deliverable_count"], 0)
                    await hass2.services.registered[("situareness", "stop_outputs")](
                        types.SimpleNamespace(
                            data={"incident_id": "other-inc", "fingerprint": "fp-other"}
                        )
                    )
                    self.assertEqual(coord2.data["deliverable_count"], 0)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
