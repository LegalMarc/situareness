"""Round 49 regression tests for ADV-N10-01 and ADV-N10-02."""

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
    base = config()
    loc_name = next(iter(base["locations"]))
    return {
        **base,
        "live_enabled": True,
        "commissioning_passed": True,
        "phones": ["mobile_app_phone1"],
        "tts_entity": "tts.home",
        "locations": {
            **base["locations"],
            loc_name: {
                **base["locations"][loc_name],
                "speakers": ["media_player.living"],
            },
        },
    }


class Round49Regressions(unittest.IsolatedAsyncioTestCase):
    async def test_adv_n10_01_path_1a_migration_blocked_ended_or_absent_does_not_suppress_renewal(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)
        Clock = _make_clock(t0)

        r_feat = _make_feat(t0, "n1001a-r", -240, kind="Alert")
        a_feat = _make_feat(t0, "n1001a-a", -180, refs=[r_feat], kind="Update")
        c_feat = _make_feat(t0, "n1001a-c", -120, refs=[r_feat], kind="Cancel")
        b_feat = _make_feat(t0, "n1001a-b", -60, refs=[c_feat], kind="Update")
        a_ev = d.normalize(a_feat)
        c_ev = d.normalize(c_feat)
        b_ev = d.normalize(b_feat)

        state = {"fail": True, "calls": []}

        class ToggleServices(Services):
            async def async_call(self, domain, service, data, **kwargs):
                if state["fail"]:
                    raise RuntimeError("transient delivery failure")
                state["calls"].append((domain, service))
                return await super().async_call(domain, service, data, **kwargs)

        coord = mod.SituarenessCoordinator(
            _make_hass(ToggleServices()),
            _live_cfg(),
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )

        # Poll 1: A qualifies; phone + speaker fail attempt 1.
        Clock.current = t0
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a_ev]),
        ):
            h1 = await coord._async_update_data()
        self.assertEqual(h1["pending_count"], 2)
        self.assertEqual(h1["deliverable_count"], 2)

        # Poll 2: Cancel C arrives with A -> A becomes quarantined.
        Clock.current = t0 + timedelta(seconds=60)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a_ev, c_ev]),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(coord.records[a_ev["id"]]["state"], "quarantined")
        self.assertEqual(h2["deliverable_count"], 0)

        # Poll 3: Services healthy; A & C leave feed (A -> ended_or_absent,
        # migration_blocked=True); valid renewal B([C]) arrives with same fp.
        state["fail"] = False
        Clock.current = t0 + timedelta(seconds=120)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[b_ev]),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(coord.records[a_ev["id"]]["state"], "ended_or_absent")
        self.assertEqual(coord.records[b_ev["id"]]["state"], "active")
        self.assertEqual(h3["planned_count"], 1)
        self.assertEqual(h3["delivery_attempts"], 2)
        self.assertEqual(h3["deliverable_count"], 0)
        self.assertFalse(h3["partial"])
        self.assertEqual(len(state["calls"]), 2)

    async def test_adv_n10_01_path_1b_migration_blocked_ended_or_absent_does_not_overwrite_active_retry(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)
        Clock = _make_clock(t0)

        r_feat = _make_feat(t0, "n1001b-r", -240, kind="Alert")
        a_feat = _make_feat(t0, "n1001b-a", -180, refs=[r_feat], kind="Update")
        c_feat = _make_feat(t0, "n1001b-c", -120, refs=[r_feat], kind="Cancel")
        b_feat = _make_feat(t0, "n1001b-b", -60, refs=[c_feat], kind="Update")
        a_ev = d.normalize(a_feat)
        c_ev = d.normalize(c_feat)
        b_ev = d.normalize(b_feat)

        state = {"fail": True, "calls": []}

        class ToggleServices(Services):
            async def async_call(self, domain, service, data, **kwargs):
                if state["fail"]:
                    raise RuntimeError("transient delivery failure")
                state["calls"].append((domain, service))
                return await super().async_call(domain, service, data, **kwargs)

        coord = mod.SituarenessCoordinator(
            _make_hass(ToggleServices()),
            _live_cfg(),
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )

        # Poll 1: A fails attempt 1.
        Clock.current = t0
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a_ev]),
        ):
            await coord._async_update_data()

        # Poll 2: C arrives with A -> A quarantined.
        Clock.current = t0 + timedelta(seconds=60)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a_ev, c_ev]),
        ):
            await coord._async_update_data()

        # Poll 3: [A, B, C] arrive with failing delivery; B queued and fails attempt 1.
        Clock.current = t0 + timedelta(seconds=120)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a_ev, b_ev, c_ev]),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(h3["pending_count"], 4)
        self.assertEqual(h3["deliverable_count"], 2)

        # Poll 4: Services healthy; only [B] arrives (A -> ended_or_absent).
        # Suspended item(A) must NOT overwrite active retry item(B).
        state["fail"] = False
        Clock.current = t0 + timedelta(seconds=180)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[b_ev]),
        ):
            h4 = await coord._async_update_data()
        self.assertEqual(coord.records[a_ev["id"]]["state"], "ended_or_absent")
        self.assertEqual(coord.records[b_ev["id"]]["state"], "active")
        self.assertEqual(h4["delivery_attempts"], 2)
        self.assertEqual(h4["deliverable_count"], 0)
        self.assertFalse(h4["partial"])
        self.assertEqual(len(state["calls"]), 2)

    async def test_adv_n10_02_recoverable_malformed_cancel_on_non_cancel_stays_local_across_replays(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)
        Clock = _make_clock(t0)

        r1_feat = _make_feat(t0, "n1002-r1", -120, kind="Alert")
        r1_ev = d.normalize(r1_feat)
        unrelated_feat = _make_feat(t0, "n1002-unrelated", -30, kind="Alert")
        unrelated_ev = d.normalize(unrelated_feat)
        t1_id = "https://api.weather.gov/alerts/urn:oid:n1002-t1"

        srv = Services()
        coord = mod.SituarenessCoordinator(
            _make_hass(srv),
            _live_cfg(),
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )

        # Poll 1: Valid Actual Alert R1 persisted with cancel_message=False.
        Clock.current = t0
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[r1_ev]),
        ):
            h1 = await coord._async_update_data()
        self.assertFalse(h1["evidence_degraded"])
        self.assertIs(coord.records[r1_ev["id"]]["cancel_message"], False)

        # Poll 2: Recoverable malformed Actual Cancel colliding with R1 -> local scope.
        mal_rec = {
            "type": "Feature",
            "id": r1_ev["id"],
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "event": 12345,
                "references": [{"@id": t1_id}],
            },
        }
        payload_rec = json.dumps(
            {"type": "FeatureCollection", "features": [mal_rec]}
        ).encode()
        col_rec = await collector.fetch(Session(Response(payload_rec)), ["NY"])
        Clock.current = t0 + timedelta(seconds=60)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col_rec),
        ):
            h2 = await coord._async_update_data()
        self.assertFalse(h2["evidence_degraded"])
        self.assertFalse(h2["output_blocked"])
        self.assertIsNone(h2["degraded_reason"])
        self.assertTrue(h2["cancellation_uncertain"])
        self.assertTrue(h2["partial"])
        self.assertEqual(coord.records[r1_ev["id"]]["uncertain_targets"], [t1_id])

        # Poll 3: Identical replay + unrelated qualifying Actual Alert -> stays local,
        # unrelated alert delivers live.
        srv.calls.clear()
        payload_rec_plus = json.dumps(
            {"type": "FeatureCollection", "features": [mal_rec, unrelated_feat]}
        ).encode()
        col_rec_plus = await collector.fetch(
            Session(Response(payload_rec_plus)), ["NY"]
        )
        Clock.current = t0 + timedelta(seconds=120)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col_rec_plus),
        ):
            h3 = await coord._async_update_data()
        self.assertFalse(h3["evidence_degraded"])
        self.assertFalse(h3["output_blocked"])
        self.assertIsNone(h3["degraded_reason"])
        self.assertTrue(h3["cancellation_uncertain"])
        self.assertTrue(h3["partial"])
        self.assertEqual(coord.records[unrelated_ev["id"]]["state"], "active")
        self.assertEqual(h3["planned_count"], 1)
        self.assertGreaterEqual(len(srv.calls), 1)

        # Poll 4: Unrecoverable malformed Actual Cancel (refs=[]) on R1 DOES escalate.
        mal_unrec = {
            "type": "Feature",
            "id": r1_ev["id"],
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "event": 12345,
                "references": [],
            },
        }
        payload_unrec = json.dumps(
            {"type": "FeatureCollection", "features": [mal_unrec]}
        ).encode()
        col_unrec = await collector.fetch(Session(Response(payload_unrec)), ["NY"])
        Clock.current = t0 + timedelta(seconds=180)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col_unrec),
        ):
            h4 = await coord._async_update_data()
        self.assertTrue(h4["evidence_degraded"])
        self.assertTrue(h4["output_blocked"])
        self.assertEqual(h4["degraded_reason"], "conflicting_cancellation")
