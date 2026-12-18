"""Round 48 regression tests for ADV-47C-01 and ADV-47C-02."""

import asyncio
from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

from test_coordinator import HA_MODULES, Services, Store
from test_domain import PACKAGE, Response, Session, collector, config, d, feature


def _load_coordinator_module():
    path = (
        Path(__file__).resolve().parents[2]
        / "custom_components/situareness/__init__.py"
    )
    spec = importlib.util.spec_from_file_location(
        PACKAGE, path, submodule_search_locations=[str(path.parent)]
    )
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, HA_MODULES):
        spec.loader.exec_module(mod)
    return mod


def _make_clock(start):
    class Clock(datetime):
        current = start

        @classmethod
        def now(cls, tz=None):
            if tz is not None and cls.current.tzinfo is None:
                return cls.current.replace(tzinfo=tz)
            return cls.current

    return Clock


def _make_feat(now_dt, name, seconds, refs=(), kind="Update"):
    feat = feature()
    feat["id"] = f"https://api.weather.gov/alerts/{name}"
    feat["properties"]["id"] = name
    feat["properties"]["messageType"] = kind
    for field, delta in (
        ("sent", seconds),
        ("effective", -120),
        ("onset", -60),
        ("expires", 1800),
        ("ends", 1800),
    ):
        feat["properties"][field] = (now_dt + timedelta(seconds=delta)).isoformat()
    feat["properties"]["references"] = [
        {
            "@id": ref["id"],
            "identifier": ref["properties"]["id"],
            "sender": ref["properties"]["sender"],
            "sent": ref["properties"]["sent"],
        }
        for ref in refs
    ]
    return feat


def _make_hass(srv):
    return types.SimpleNamespace(
        data={},
        services=srv,
        async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        config_entries=types.SimpleNamespace(
            async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
        ),
    )


def _live_cfg():
    return {
        **config(),
        "live_enabled": True,
        "commissioning_passed": True,
        "phones": ["mobile_app_phone1"],
        "tts_entity": None,
    }


class Round48Regressions(unittest.IsolatedAsyncioTestCase):
    async def test_adv47c_01_direct_successors_respects_migration_blocked(self):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)
        Clock = _make_clock(t0)

        a0_feat = _make_feat(t0, "adv47c01-a0", -180, kind="Alert")
        a1_feat = _make_feat(t0, "adv47c01-a1", -120, refs=[a0_feat], kind="Update")
        c1_feat = _make_feat(t0, "adv47c01-c1", -60, refs=[a0_feat], kind="Cancel")
        a2_feat = _make_feat(
            t0, "adv47c01-a2", -30, refs=[a1_feat, c1_feat], kind="Update"
        )
        a0 = d.normalize(a0_feat)
        a1 = d.normalize(a1_feat)
        c1 = d.normalize(c1_feat)
        a2 = d.normalize(a2_feat)

        calls = []

        class FailOnceServices(Services):
            def __init__(self):
                super().__init__()
                self.failed = False

            async def async_call(self, domain, service, data, **kwargs):
                calls.append((domain, service, data["data"]["url"]))
                if not self.failed:
                    self.failed = True
                    raise RuntimeError("transient notify error")
                return await super().async_call(domain, service, data, **kwargs)

        srv = FailOnceServices()
        coord = mod.SituarenessCoordinator(
            _make_hass(srv),
            _live_cfg(),
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )

        # Poll 1: A0 + A1 arrive; A1 fails first delivery attempt and remains in outbox.
        Clock.current = t0
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a0, a1]),
        ):
            h1 = await coord._async_update_data()
        self.assertEqual(h1["pending_count"], 1)
        self.assertEqual(h1["delivery_failures"], 1)

        # Poll 2: C1 cancels A0; A1 becomes quarantined; renewal A2([A1, C1]) is delivered.
        Clock.current = t0 + timedelta(seconds=30)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a1, c1, a2]),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(coord.records[a0["id"]]["state"], "cancelled")
        self.assertEqual(coord.records[a1["id"]]["state"], "quarantined")
        self.assertEqual(coord.records[a2["id"]]["state"], "active")
        self.assertEqual(h2["planned_count"], 1)
        self.assertTrue(coord.outbox[0].get("migration_blocked"))

        # Poll 3: A1 and C1 leave feed; A1 -> ended_or_absent, A2 stays active.
        # Blocked A1 retry must NOT migrate onto already-delivered A2 via _direct_successors.
        Clock.current = t0 + timedelta(seconds=60)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a2]),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(coord.records[a1["id"]]["state"], "ended_or_absent")
        self.assertEqual(coord.records[a2["id"]]["state"], "active")
        self.assertEqual(h3["planned_count"], 0)
        self.assertEqual(h3["delivery_attempts"], 0)
        self.assertEqual(
            [url for _, _, url in calls],
            [a1["id"], a2["id"]],
        )

    async def test_adv47c_02_malformed_cancel_colliding_with_non_cancel_record(self):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)
        Clock = _make_clock(t0)

        a1_feat = _make_feat(t0, "adv47c02-a1", -120, kind="Alert")
        a1 = d.normalize(a1_feat)
        t1_id = "https://api.weather.gov/alerts/adv47c02-t1"

        async def _seed_alert():
            srv = Services()
            coord = mod.SituarenessCoordinator(
                _make_hass(srv),
                _live_cfg(),
                Store(),
                {"initialized": True, "was_live": True, "records": {}},
            )
            Clock.current = t0
            with (
                patch.object(mod, "datetime", Clock),
                patch.object(mod, "fetch", return_value=[a1]),
            ):
                await coord._async_update_data()
            self.assertIs(coord.records[a1["id"]]["cancel_message"], False)
            return coord, srv

        # (a) Unrecoverable malformed Actual Cancel colliding with persisted Alert A1
        # latches conflicting_cancellation (rank 4), not malformed_cancellation (rank 3).
        coord_a, _ = await _seed_alert()
        mal_unrec = {
            "type": "Feature",
            "id": a1["id"],
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "event": 12345,
                "references": [],
            },
        }
        payload_a = json.dumps(
            {"type": "FeatureCollection", "features": [mal_unrec]}
        ).encode()
        col_a = await collector.fetch(Session(Response(payload_a)), ["NY"])
        Clock.current = t0 + timedelta(seconds=30)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col_a),
        ):
            ha = await coord_a._async_update_data()
        self.assertTrue(ha["evidence_degraded"])
        self.assertEqual(ha["degraded_reason"], "conflicting_cancellation")
        self.assertEqual(
            coord_a.records[a1["id"]]["reasons"], ["conflicting cancellation evidence"]
        )

        # (a-ack) Acknowledging conflicting_cancellation via reload rejects re-latch.
        store_a = coord_a.store
        Clock.current = t0 + timedelta(seconds=45)
        ack_cfg = {**_live_cfg(), "acknowledge_degraded_at": Clock.current.isoformat()}
        with patch.object(mod, "datetime", Clock):
            coord_a_reloaded = mod.SituarenessCoordinator(
                _make_hass(Services()),
                ack_cfg,
                store_a,
                store_a.saved[-1],
            )
        self.assertFalse(coord_a_reloaded.degraded)
        Clock.current = t0 + timedelta(seconds=60)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col_a),
        ):
            ha_ack = await coord_a_reloaded._async_update_data()
        self.assertTrue(ha_ack["acknowledge_rejected"])
        self.assertEqual(ha_ack["degraded_reason"], "conflicting_cancellation")

        # (b) Recoverable malformed Actual Cancel colliding with persisted Alert A1
        # under concurrent 5,001-ID poll cap overflow latches conflicting_cancellation.
        coord_b, _ = await _seed_alert()
        mal_rec = {
            "type": "Feature",
            "id": a1["id"],
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "event": 12345,
                "references": [{"@id": t1_id}],
            },
        }
        filler_alerts = [
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/adv47c02-filler-{i}",
                "properties": {
                    "status": "Actual",
                    "messageType": "Alert",
                    "event": 12345,
                },
            }
            for i in range(5001)
        ]
        payload_b = json.dumps(
            {"type": "FeatureCollection", "features": [mal_rec, *filler_alerts]}
        ).encode()
        col_b = await collector.fetch(Session(Response(payload_b)), ["NY"])
        self.assertTrue(col_b.id_cap_overflow)
        Clock.current = t0 + timedelta(seconds=30)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col_b),
        ):
            hb = await coord_b._async_update_data()
        self.assertTrue(hb["evidence_degraded"])
        self.assertEqual(hb["degraded_reason"], "conflicting_cancellation")

        # (c) 5,001 other malformed cancel IDs fill seen_cancel_quarantine_ids BEFORE
        # the colliding malformed Actual Cancel; malformed_cancel_ids still preserves A1.
        coord_c, _ = await _seed_alert()
        filler_cancels = [
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/adv47c02-cfill-{i}",
                "properties": {
                    "status": "Actual",
                    "messageType": "Cancel",
                    "event": 12345,
                    "references": [
                        {"@id": f"https://api.weather.gov/alerts/adv47c02-ctarg-{i}"}
                    ],
                },
            }
            for i in range(5001)
        ]
        payload_c = json.dumps(
            {"type": "FeatureCollection", "features": [*filler_cancels, mal_rec]}
        ).encode()
        col_c = await collector.fetch(Session(Response(payload_c)), ["NY"])
        self.assertTrue(col_c.id_cap_overflow)
        self.assertIn(a1["id"], col_c.malformed_cancel_ids)
        Clock.current = t0 + timedelta(seconds=30)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col_c),
        ):
            hc = await coord_c._async_update_data()
        self.assertTrue(hc["evidence_degraded"])
        self.assertEqual(hc["degraded_reason"], "conflicting_cancellation")

    async def test_std48_01_unchanged_normalized_targetless_cancel_stays_malformed(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)
        Clock = _make_clock(t0)

        cancel_feat = _make_feat(t0, "std4801-c1", -60, refs=(), kind="Cancel")
        payload = json.dumps(
            {"type": "FeatureCollection", "features": [cancel_feat]}
        ).encode()
        col = await collector.fetch(Session(Response(payload)), ["NY"])
        self.assertNotIn(cancel_feat["id"], col.malformed_cancel_ids)

        coord = mod.SituarenessCoordinator(
            _make_hass(Services()),
            _live_cfg(),
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )
        for poll_idx in range(2):
            Clock.current = t0 + timedelta(seconds=30 * poll_idx)
            with (
                patch.object(mod, "datetime", Clock),
                patch.object(mod, "fetch", return_value=col),
            ):
                health = await coord._async_update_data()
            self.assertTrue(health["evidence_degraded"])
            self.assertEqual(health["degraded_reason"], "malformed_cancellation")
