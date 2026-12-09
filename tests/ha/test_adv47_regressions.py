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

    async def test_std47b_02_benign_tombstone_replay_preserves_reason_across_three_polls(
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
        a1_id = "https://api.weather.gov/alerts/std47b02-a1"
        c_mal = {
            "type": "Feature",
            "id": "https://api.weather.gov/alerts/std47b02-cmal",
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "headline": 123,
                "references": [{"@id": a1_id}],
            },
        }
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
        expected_urls = []
        for idx in range(3):
            Clock.current = t0 + timedelta(seconds=30 * idx)
            s_feat = _make_feat(Clock.current, f"std47b02-s{idx}", -15, kind="Alert")
            expected_urls.append(s_feat["id"])
            payload = json.dumps(
                {"type": "FeatureCollection", "features": [c_mal, s_feat]}
            ).encode()
            col = await collector.fetch(Session(Response(payload)), ["NY"])
            with (
                patch.object(mod, "datetime", Clock),
                patch.object(mod, "fetch", return_value=col),
            ):
                health = await coord._async_update_data()
            self.assertFalse(health["evidence_degraded"])
            self.assertIsNone(health["degraded_reason"])
            self.assertEqual(
                coord.records[c_mal["id"]]["reasons"],
                ["quarantined cancellation evidence"],
            )
        self.assertEqual([c[2]["data"]["url"] for c in srv.calls], expected_urls)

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
            "norm_cancel_no_cap_refs_empty_targets",
            "norm_non_cancel_empty_targets",
            "mal_non_cancel_empty_targets",
            "mal_non_cancel_update_empty_targets",
        ):
            with self.subTest(case=spec_case):
                Clock.current = t0
                cid = f"https://api.weather.gov/alerts/spec4701-{spec_case}"
                a_prev = _make_feat(
                    t0, f"spec4701-prev-{spec_case}", -180, kind="Alert"
                )
                a_prev_norm = d.normalize(a_prev)
                b_new = _make_feat(t0, f"spec4701-new-{spec_case}", -10, kind="Alert")
                is_cancel_rec = spec_case in (
                    "norm_cancel_with_cap_refs_empty_targets",
                    "norm_cancel_no_cap_refs_empty_targets",
                )
                no_refs = spec_case == "norm_cancel_no_cap_refs_empty_targets"
                persisted = {
                    "initialized": True,
                    "was_live": True,
                    "records": {
                        cid: {
                            "state": "cancelled" if is_cancel_rec else "quarantined",
                            "actions": {},
                            "affected": [],
                            "lineage": [cid] if no_refs else [cid, a_prev["id"]],
                            "cap_identity": (
                                None
                                if no_refs
                                else [
                                    "nws@example.test",
                                    cid.rsplit("/", 1)[-1],
                                    (t0 - timedelta(seconds=90)).isoformat(),
                                ]
                            ),
                            "cap_references": (
                                None if no_refs else [a_prev_norm["cap_identity"]]
                            ),
                            "cancel_message": is_cancel_rec,
                            "cancellation_expired": False,
                            "uncertain_targets": [],
                            "reasons": [
                                "quarantined cancellation evidence"
                                if no_refs
                                else "conflicting cancellation evidence"
                            ],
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
                if spec_case in (
                    "mal_non_cancel_empty_targets",
                    "mal_non_cancel_update_empty_targets",
                ):
                    msg_type = (
                        "Update"
                        if spec_case == "mal_non_cancel_update_empty_targets"
                        else "Cancel"
                    )
                    mal_feat = {
                        "type": "Feature",
                        "id": cid,
                        "properties": {
                            "status": "Actual",
                            "messageType": msg_type,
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
                    poll1_val = [d.normalize(c_norm), d.normalize(b_new)]
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=poll1_val),
                ):
                    health = await coord._async_update_data()
                self.assertTrue(health["evidence_degraded"])
                self.assertEqual(health["degraded_reason"], "conflicting_cancellation")
                self.assertEqual(coord.records[cid]["uncertain_targets"], [])
                self.assertEqual(
                    coord.records[cid]["reasons"],
                    ["conflicting cancellation evidence"],
                )
                self.assertEqual(srv.calls, [])
                if not spec_case.startswith("mal_"):
                    self.assertEqual(coord.records[b_new["id"]]["state"], "quarantined")
                    self.assertIn(
                        "cancellation scope uncertain",
                        coord.records[b_new["id"]]["reasons"],
                    )

                # Poll 2: target b_new must remain quarantined/blocked, never delivering live.
                Clock.current = t0 + timedelta(seconds=60)
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=[d.normalize(b_new)]),
                ):
                    await coord._async_update_data()
                self.assertEqual(srv.calls, [])

        # Direct domain.reconcile verification for SPEC-47B-01 & STD-47B-02:
        cid_norm = "https://api.weather.gov/alerts/spec47b01-direct"
        b_direct = d.normalize(_make_feat(t0, "spec47b01-b-direct", -10, kind="Alert"))
        c_direct = d.normalize(
            _make_feat(
                t0,
                "spec47b01-direct",
                -30,
                refs=[_make_feat(t0, "spec47b01-b-direct", -10, kind="Alert")],
                kind="Cancel",
            )
        )
        seeded_direct = {
            cid_norm: {
                "state": "cancelled",
                "actions": {},
                "affected": [],
                "lineage": [cid_norm],
                "cap_identity": None,
                "cap_references": None,
                "cancel_message": True,
                "cancellation_expired": False,
                "uncertain_targets": [],
                "reasons": ["quarantined cancellation evidence"],
                "inactive_since": t0.isoformat(),
                "updated": t0.isoformat(),
            }
        }
        rec_direct, plans_direct = d.reconcile(
            seeded_direct, [c_direct, b_direct], live_cfg, t0 + timedelta(seconds=30)
        )
        self.assertEqual(plans_direct, [])
        self.assertEqual(rec_direct[b_direct["id"]]["state"], "quarantined")
        self.assertEqual(rec_direct[cid_norm]["uncertain_targets"], [])

        seeded_non_cancel = {
            cid_norm: {
                "state": "quarantined",
                "actions": {},
                "affected": [],
                "lineage": [cid_norm],
                "cap_identity": None,
                "cap_references": None,
                "cancel_message": False,
                "cancellation_expired": False,
                "uncertain_targets": [],
                "reasons": ["conflicting cancellation evidence"],
                "inactive_since": t0.isoformat(),
                "updated": t0.isoformat(),
            }
        }
        rec_nc, _ = d.reconcile(
            seeded_non_cancel,
            [],
            live_cfg,
            t0 + timedelta(seconds=30),
            quarantine_lineages=[[cid_norm]],
        )
        self.assertEqual(
            rec_nc[cid_norm]["reasons"], ["conflicting cancellation evidence"]
        )
        self.assertEqual(rec_nc[cid_norm]["uncertain_targets"], [])

    async def test_adv47c_01_non_cancel_collision_on_cancel_does_not_suppress_valid_alert_or_poison_targets(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        a1 = d.normalize(_make_feat(t0, "adv47c01-a1", -600, kind="Alert"))
        c1 = d.normalize(
            _make_feat(
                t0,
                "adv47c01-c1",
                -300,
                refs=[_make_feat(t0, "adv47c01-a1", -600, kind="Alert")],
                kind="Cancel",
            )
        )
        a_valid_feat = _make_feat(t0, "adv47c01-valid", 0, kind="Alert")
        a_valid = d.normalize(a_valid_feat)

        r1, _ = d.reconcile({}, [a1], live_cfg, t0 - timedelta(minutes=10))
        r1, _ = d.reconcile(r1, [c1], live_cfg, t0 - timedelta(minutes=5))

        for status, mtype in (("Test", "Alert"), ("Actual", "Alert")):
            with self.subTest(status=status, mtype=mtype):
                coll_feat = _make_feat(
                    t0, "adv47c01-c1", 0, refs=[a_valid_feat], kind=mtype
                )
                coll_feat["properties"]["status"] = status
                coll = d.normalize(coll_feat)
                ce = collector.CollectedEvents([a_valid, coll], 0, [], False)
                _, conf, _, _, _ = mod._resolve_and_scan_candidates(
                    r1, ce, ce.all_events, t0
                )
                self.assertTrue(conf)

                r2, p2 = d.reconcile(r1, ce, live_cfg, t0, graph_events=ce.all_events)
                self.assertEqual(r2[a_valid["id"]]["state"], "active")
                self.assertEqual([p["id"] for p in p2], [a_valid["id"]])
                self.assertEqual(r2[c1["id"]].get("uncertain_targets"), [a1["id"]])

                r3, _ = d.reconcile(r2, [a_valid], live_cfg, t0 + timedelta(minutes=1))
                self.assertEqual(r3[a_valid["id"]]["state"], "active")

    def test_adv47c_02_renewal_update_referencing_absent_cancelled_target_and_cancel_qualifies(
        self,
    ):
        t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        a_abs_feat = _make_feat(t0, "adv47c02-absent", -600, kind="Alert")
        c2_feat = _make_feat(t0, "adv47c02-c2", -300, refs=[a_abs_feat], kind="Cancel")
        u2_feat = _make_feat(
            t0, "adv47c02-u2", 0, refs=[a_abs_feat, c2_feat], kind="Update"
        )
        c2 = d.normalize(c2_feat)
        u2 = d.normalize(u2_feat)

        rec, plans = d.reconcile({}, [c2, u2], live_cfg, t0)
        self.assertEqual(rec[u2["id"]]["state"], "active")
        self.assertEqual([p["id"] for p in plans], [u2["id"]])

        # Negative control: Pre-cancel Update referencing only the absent target without C2 stays quarantined.
        u_no_c2 = d.normalize(
            _make_feat(t0, "adv47c02-u-noc2", -400, refs=[a_abs_feat], kind="Update")
        )
        rec_nc, plans_nc = d.reconcile({}, [c2, u_no_c2], live_cfg, t0)
        self.assertEqual(rec_nc[u_no_c2["id"]]["state"], "quarantined")
        self.assertEqual(plans_nc, [])

    def test_adv47c_03_active_alert_and_outbox_survive_1000_non_cancel_quarantine_and_evicted_outbox_accounts_expired(
        self,
    ):
        from test_domain import delivery

        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        a_valid = d.normalize(_make_feat(t0, "adv47c03-valid", 0, kind="Alert"))
        r1, p1 = d.reconcile({}, [a_valid], live_cfg, t0)
        self.assertEqual(len(p1), 1)
        ob1 = delivery.targets(p1[0], live_cfg, t0)
        ob1[0]["attempts"] = 1

        t2 = t0 + timedelta(minutes=1)
        bads = []
        for idx in range(1005):
            bad = d.normalize(_make_feat(t2, f"adv47c03-bad-{idx}", 0, kind="Alert"))
            bad["cap_identity"] = None
            bads.append(bad)

        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx:
            d.reconcile(r1, [a_valid, *bads], live_cfg, t2)
        r2 = ctx.exception.records
        p2 = ctx.exception.plans
        self.assertIn(a_valid["id"], r2)
        self.assertEqual(r2[a_valid["id"]]["state"], "active")
        _, ob2, exp_n, exp_out = mod._migrate_outbox_with_index(
            ob1, r2, [a_valid, *bads], t2, live_cfg, plans=p2, prior_records=r1
        )
        self.assertEqual(len(ob2), 1)
        self.assertEqual(exp_n, 0)
        self.assertEqual(exp_out, [])

        # Even if an active alert's record is evicted from records, outbox accounting
        # must record expired_unsent rather than silently dropping the pending item.
        _, ob_ev, exp_ev_n, exp_ev_out = mod._migrate_outbox_with_index(
            ob1, {}, [], t2, live_cfg, plans=[], prior_records=r1
        )
        self.assertEqual(ob_ev, [])
        self.assertEqual(exp_ev_n, 1)
        self.assertEqual(len(exp_ev_out), 1)
        self.assertTrue(exp_ev_out[0]["expired"])
