"""Round 47 regression tests for STD-47-02 and SPEC-47-01."""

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


class Round47Regressions(unittest.IsolatedAsyncioTestCase):
    async def test_std47_02_unrecoverable_malformed_cancel_on_clean_tombstone_escalates(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        a1_id = "https://api.weather.gov/alerts/std4702-a1"
        c_mal = {
            "type": "Feature",
            "id": "https://api.weather.gov/alerts/std4702-cmal",
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "headline": 123,
                "references": [{"@id": a1_id}],
            },
        }
        s1_feat = _make_feat(t0, "std4702-s1", -30, kind="Alert")
        srv = Services()
        hass = types.SimpleNamespace(
            data={},
            services=srv,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord = mod.SituarenessCoordinator(
            hass,
            live_cfg,
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )
        payload1 = json.dumps(
            {"type": "FeatureCollection", "features": [c_mal, s1_feat]}
        ).encode()
        col1 = await collector.fetch(Session(Response(payload1)), ["NY"])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col1),
        ):
            h1 = await coord._async_update_data()
        self.assertFalse(h1["evidence_degraded"])
        self.assertEqual([c[2]["data"]["url"] for c in srv.calls], [s1_feat["id"]])

        # Poll 2: Same valid target plus an invalid reference makes the malformed Cancel
        # unrecoverable; collector.unrecoverable_cancel_ids must prevent benign replay bypass.
        Clock.current = t0 + timedelta(seconds=30)
        c_mal_unrec = {
            "type": "Feature",
            "id": c_mal["id"],
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "headline": 123,
                "references": [{"@id": a1_id}, {"@id": "https://evil.test/bad"}],
            },
        }
        payload2 = json.dumps(
            {"type": "FeatureCollection", "features": [c_mal_unrec]}
        ).encode()
        col2 = await collector.fetch(Session(Response(payload2)), ["NY"])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col2),
        ):
            h2 = await coord._async_update_data()
        self.assertTrue(h2["evidence_degraded"])
        self.assertEqual(h2["degraded_reason"], "conflicting_cancellation")

    async def test_spec47_01_empty_uncertain_targets_sentinel_with_refs_or_non_cancel_latches_conflict(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        for spec_case in (
            "norm_cancel_with_cap_refs_empty_targets",
            "norm_non_cancel_empty_targets",
            "mal_non_cancel_empty_targets",
        ):
            with self.subTest(case=spec_case):
                Clock.current = t0
                cid = f"https://api.weather.gov/alerts/spec4701-{spec_case}"
                a_prev = _make_feat(
                    t0, f"spec4701-prev-{spec_case}", -180, kind="Alert"
                )
                a_prev_norm = d.normalize(a_prev)
                b_new = _make_feat(t0, f"spec4701-new-{spec_case}", -10, kind="Alert")
                is_cancel_rec = spec_case == "norm_cancel_with_cap_refs_empty_targets"
                persisted = {
                    "initialized": True,
                    "was_live": True,
                    "records": {
                        cid: {
                            "state": "cancelled" if is_cancel_rec else "quarantined",
                            "actions": {},
                            "affected": [],
                            "lineage": [cid, a_prev["id"]],
                            "cap_identity": [
                                "nws@example.test",
                                cid.rsplit("/", 1)[-1],
                                (t0 - timedelta(seconds=90)).isoformat(),
                            ],
                            "cap_references": [a_prev_norm["cap_identity"]],
                            "cancel_message": is_cancel_rec,
                            "cancellation_expired": False,
                            "uncertain_targets": [],
                            "reasons": ["conflicting cancellation evidence"],
                            "inactive_since": t0.isoformat(),
                            "updated": t0.isoformat(),
                        }
                    },
                }
                srv = Services()
                hass = types.SimpleNamespace(
                    data={},
                    services=srv,
                    async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                    config_entries=types.SimpleNamespace(
                        async_update_entry=lambda ent, data=None: setattr(
                            ent, "data", data
                        )
                    ),
                )
                coord = mod.SituarenessCoordinator(hass, live_cfg, Store(), persisted)
                Clock.current = t0 + timedelta(seconds=30)
                if spec_case == "mal_non_cancel_empty_targets":
                    mal_feat = {
                        "type": "Feature",
                        "id": cid,
                        "properties": {
                            "status": "Actual",
                            "messageType": "Cancel",
                            "headline": 123,
                            "references": [{"@id": b_new["id"]}],
                        },
                    }
                    payload = json.dumps(
                        {"type": "FeatureCollection", "features": [mal_feat]}
                    ).encode()
                    poll1_val = await collector.fetch(
                        Session(Response(payload)), ["NY"]
                    )
                else:
                    c_norm = _make_feat(
                        t0, cid.rsplit("/", 1)[-1], -30, refs=[b_new], kind="Cancel"
                    )
                    poll1_val = [d.normalize(c_norm)]
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=poll1_val),
                ):
                    health = await coord._async_update_data()
                self.assertTrue(health["evidence_degraded"])
                self.assertEqual(health["degraded_reason"], "conflicting_cancellation")
                self.assertEqual(coord.records[cid]["uncertain_targets"], [])
                self.assertEqual(srv.calls, [])

                # Poll 2: target b_new must remain quarantined/blocked, never delivering live.
                Clock.current = t0 + timedelta(seconds=60)
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=[d.normalize(b_new)]),
                ):
                    await coord._async_update_data()
                self.assertEqual(srv.calls, [])
