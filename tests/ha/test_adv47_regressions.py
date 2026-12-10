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
        # must accurately classify expiry without collapsing distinct incidents or falsely
        # attributing superseded/ended/evicted alerts to target_removed.
        # 1) Truthful age expiry & distinct incident signature (STD-48-02 / SPEC-48-02):
        a2_valid = d.normalize(_make_feat(t0, "adv47c03-valid-2", 0, kind="Alert"))
        r1_two, p1_two = d.reconcile({}, [a_valid, a2_valid], live_cfg, t0)
        ob_two = delivery.targets(p1_two[0], live_cfg, t0) + delivery.targets(
            p1_two[1], live_cfg, t0
        )
        t_aged = t0 + timedelta(minutes=16)
        _, ob_ev, exp_ev_n, exp_ev_out = mod._migrate_outbox_with_index(
            ob_two,
            {},
            [],
            t_aged,
            live_cfg,
            plans=[],
            prior_records=r1_two,
            evicted_records=r1_two,
        )
        self.assertEqual(ob_ev, [])
        self.assertEqual(exp_ev_n, 2)
        self.assertEqual(len(exp_ev_out), 2)
        self.assertTrue(all(o["expired"] and o["reason"] == "age" for o in exp_ev_out))

        # 2) Non-vacuous superseded eviction at t_aged > MAX_AGE (SPEC-48B-01 / STD-48B-03):
        #    (a) Surviving active superseding update evicts predecessor via ineligible filler.
        inelig_1000 = []
        for idx in range(1000):
            ev_in = d.normalize(_make_feat(t2, f"adv47c03-in-{idx}", 0, kind="Alert"))
            ev_in["event"] = "Other Event"
            inelig_1000.append(ev_in)
        u_sup = d.normalize(
            _make_feat(
                t2,
                "adv47c03-sup",
                0,
                refs=[_make_feat(t0, "adv47c03-valid", 0, kind="Alert")],
                kind="Update",
            )
        )
        u_sup["instruction"] = "Take shelter in a basement now."
        ev_sup = {}
        r_sup, p_sup = d.reconcile(
            r1, [u_sup, *inelig_1000], live_cfg, t2, evicted_out=ev_sup
        )
        self.assertNotIn(a_valid["id"], r_sup)
        self.assertEqual(ev_sup[a_valid["id"]]["state"], "superseded")
        _, ob_sup, exp_sup_n, exp_sup_out = mod._migrate_outbox_with_index(
            ob1,
            r_sup,
            [u_sup, *inelig_1000],
            t_aged,
            live_cfg,
            plans=p_sup,
            prior_records=r1,
            evicted_records=ev_sup,
        )
        self.assertEqual(ob_sup, [])
        self.assertEqual(exp_sup_n, 0)
        self.assertEqual(exp_sup_out, [])

        #    (b) Both predecessor AND ineligible superseding update are evicted.
        u_sup_in = d.normalize(
            _make_feat(
                t2,
                "adv47c03-sup-inelig",
                0,
                refs=[_make_feat(t0, "adv47c03-valid", 0, kind="Alert")],
                kind="Update",
            )
        )
        u_sup_in["event"] = "Other Event"
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx_sup2:
            d.reconcile(r1, [u_sup_in, *bads], live_cfg, t2)
        r_sup2 = ctx_sup2.exception.records
        self.assertNotIn(a_valid["id"], r_sup2)
        self.assertNotIn(u_sup_in["id"], r_sup2)
        self.assertEqual(
            ctx_sup2.exception.evicted_records[a_valid["id"]]["state"], "superseded"
        )
        _, ob_sup2, exp_sup2_n, exp_sup2_out = mod._migrate_outbox_with_index(
            ob1,
            r_sup2,
            [u_sup_in, *bads],
            t_aged,
            live_cfg,
            plans=ctx_sup2.exception.plans,
            prior_records=r1,
            evicted_records=ctx_sup2.exception.evicted_records,
        )
        self.assertEqual(ob_sup2, [])
        self.assertEqual(exp_sup2_n, 0)
        self.assertEqual(exp_sup2_out, [])

        # 3) Cancelled-and-evicted record records reason="cancelled" (STD-48-01),
        #    and takes precedence over simultaneous renewal Update (STD-48B-01):
        c_ev_feat = _make_feat(
            t2,
            "adv47c03-cev",
            -10,
            refs=[_make_feat(t0, "adv47c03-valid", 0, kind="Alert")],
            kind="Cancel",
        )
        c_ev = d.normalize(c_ev_feat)
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx_cev:
            d.reconcile(r1, [c_ev, *bads], live_cfg, t2)
        r_cev = ctx_cev.exception.records
        self.assertNotIn(a_valid["id"], r_cev)
        self.assertEqual(
            ctx_cev.exception.evicted_records[a_valid["id"]]["state"], "cancelled"
        )
        _, ob_cev, exp_cev_n, exp_cev_out = mod._migrate_outbox_with_index(
            ob1,
            r_cev,
            [c_ev, *bads],
            t2,
            live_cfg,
            plans=[],
            prior_records=r1,
            evicted_records=ctx_cev.exception.evicted_records,
        )
        self.assertEqual(ob_cev, [])
        self.assertEqual(exp_cev_n, 1)
        self.assertEqual(exp_cev_out[0]["reason"], "cancelled")

        u_ren = d.normalize(
            _make_feat(
                t2,
                "adv47c03-ren",
                0,
                refs=[_make_feat(t0, "adv47c03-valid", 0, kind="Alert"), c_ev_feat],
                kind="Update",
            )
        )
        u_ren["instruction"] = "Take shelter in a basement now."
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx_cu:
            d.reconcile(r1, [c_ev, u_ren, *bads], live_cfg, t2)
        r_cu = ctx_cu.exception.records
        self.assertNotIn(a_valid["id"], r_cu)
        self.assertIn(c_ev["id"], r_cu)
        self.assertIn(u_ren["id"], r_cu)
        self.assertEqual(
            ctx_cu.exception.evicted_records[a_valid["id"]]["state"], "cancelled"
        )
        _, ob_cu, exp_cu_n, exp_cu_out = mod._migrate_outbox_with_index(
            ob1,
            r_cu,
            [c_ev, u_ren, *bads],
            t2,
            live_cfg,
            plans=ctx_cu.exception.plans,
            prior_records=r1,
            evicted_records=ctx_cu.exception.evicted_records,
        )
        self.assertEqual(ob_cu, [])
        self.assertEqual(exp_cu_n, 1)
        self.assertEqual(exp_cu_out[0]["reason"], "cancelled")

        # 4) Expiry precedence and degraded_delta age-freezing for evicted records
        #    (STD-48B-02 / SPEC-48B-03):
        _, ob_c_age, exp_c_age_n, exp_c_age_out = mod._migrate_outbox_with_index(
            ob1,
            r_cev,
            [c_ev, *bads],
            t_aged,
            live_cfg,
            plans=[],
            prior_records=r1,
            evicted_records=ctx_cev.exception.evicted_records,
        )
        self.assertEqual(ob_c_age, [])
        self.assertEqual(exp_c_age_n, 1)
        self.assertEqual(exp_c_age_out[0]["reason"], "age")

        no_phones_cfg = {**live_cfg, "phones": []}
        _, ob_c_tr, exp_c_tr_n, exp_c_tr_out = mod._migrate_outbox_with_index(
            ob1,
            r_cev,
            [c_ev, *bads],
            t2,
            no_phones_cfg,
            plans=[],
            prior_records=r1,
            evicted_records=ctx_cev.exception.evicted_records,
        )
        self.assertEqual(ob_c_tr, [])
        self.assertEqual(exp_c_tr_n, 1)
        self.assertEqual(exp_c_tr_out[0]["reason"], "target_removed")

        _, ob_c_deg, exp_c_deg_n, exp_c_deg_out = mod._migrate_outbox_with_index(
            ob1,
            r_cev,
            [c_ev, *bads],
            t_aged,
            live_cfg,
            degraded_delta=timedelta(minutes=15),
            plans=[],
            prior_records=r1,
            evicted_records=ctx_cev.exception.evicted_records,
        )
        self.assertEqual(ob_c_deg, [])
        self.assertEqual(exp_c_deg_n, 1)
        self.assertEqual(exp_c_deg_out[0]["reason"], "cancelled")

        _, ob_a_deg, exp_a_deg_n, exp_a_deg_out = mod._migrate_outbox_with_index(
            ob1,
            {},
            [],
            t_aged,
            live_cfg,
            degraded_delta=timedelta(minutes=15),
            plans=[],
            prior_records=r1,
            evicted_records=r1,
        )
        self.assertEqual(ob_a_deg, [])
        self.assertEqual(exp_a_deg_n, 0)
        self.assertEqual(exp_a_deg_out, [])

        # 5) Conflicted legacy Cancel must NOT be treated as confirmed "cancelled" (STD-48B-04 / SPEC-48B-02):
        leg_cid = "https://api.weather.gov/alerts/adv47c03-legc"
        r1_leg = {
            **r1,
            leg_cid: {
                "state": "cancelled",
                "actions": {},
                "affected": [],
                "lineage": [leg_cid, a_valid["id"]],
                "cap_identity": None,
                "cap_references": None,
                "cancel_message": True,
                "cancellation_expired": False,
                "reasons": [],
                "inactive_since": t0.isoformat(),
                "updated": t0.isoformat(),
            },
        }
        coll_leg = d.normalize(_make_feat(t2, "adv47c03-legc", 0, kind="Alert"))
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx_leg:
            d.reconcile(r1_leg, [coll_leg, *bads], live_cfg, t2)
        self.assertNotIn(a_valid["id"], ctx_leg.exception.records)
        self.assertEqual(
            ctx_leg.exception.evicted_records[a_valid["id"]]["state"], "quarantined"
        )
        _, ob_leg, exp_leg_n, exp_leg_out = mod._migrate_outbox_with_index(
            ob1,
            ctx_leg.exception.records,
            [coll_leg, *bads],
            t2,
            live_cfg,
            plans=ctx_leg.exception.plans,
            prior_records=r1_leg,
            evicted_records=ctx_leg.exception.evicted_records,
        )
        self.assertEqual(ob_leg, [])
        self.assertEqual(exp_leg_n, 0)
        self.assertEqual(exp_leg_out, [])

        # 6) >1,000 valid Actual Cancels evicting BOTH the Cancel AND its prior target (SPEC-48B-02(b)):
        c_low = d.normalize(
            _make_feat(
                t2,
                "adv47c03-clow",
                -10,
                refs=[_make_feat(t0, "adv47c03-valid", 0, kind="Alert")],
                kind="Cancel",
            )
        )
        many_cancels = [
            d.normalize(_make_feat(t2, f"adv47c03-c-{idx}", idx % 10, kind="Cancel"))
            for idx in range(1004)
        ] + [c_low]
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx_mc:
            d.reconcile(r1, many_cancels, live_cfg, t2)
        self.assertNotIn(c_low["id"], ctx_mc.exception.records)
        self.assertNotIn(a_valid["id"], ctx_mc.exception.records)
        self.assertEqual(
            ctx_mc.exception.evicted_records[a_valid["id"]]["state"], "cancelled"
        )
        _, ob_mc, exp_mc_n, exp_mc_out = mod._migrate_outbox_with_index(
            ob1,
            ctx_mc.exception.records,
            many_cancels,
            t2,
            live_cfg,
            plans=ctx_mc.exception.plans,
            prior_records=r1,
            evicted_records=ctx_mc.exception.evicted_records,
        )
        self.assertEqual(ob_mc, [])
        self.assertEqual(exp_mc_n, 1)
        self.assertEqual(exp_mc_out[0]["reason"], "cancelled")

        # 7) Naturally ended or ineligible evicted records must NOT latch expired_unsent (SPEC-48B-04):
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx_end:
            d.reconcile(r1, many_cancels[:-1], live_cfg, t2)
        self.assertNotIn(a_valid["id"], ctx_end.exception.records)
        self.assertEqual(
            ctx_end.exception.evicted_records[a_valid["id"]]["state"],
            "ended_or_absent",
        )
        _, ob_end, exp_end_n, exp_end_out = mod._migrate_outbox_with_index(
            ob1,
            ctx_end.exception.records,
            many_cancels[:-1],
            t_aged,
            live_cfg,
            plans=ctx_end.exception.plans,
            prior_records=r1,
            evicted_records=ctx_end.exception.evicted_records,
        )
        self.assertEqual(ob_end, [])
        self.assertEqual(exp_end_n, 0)
        self.assertEqual(exp_end_out, [])

        a_inel = d.normalize(_make_feat(t0, "adv47c03-valid", 0, kind="Alert"))
        a_inel["event"] = "Other Event"
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx_inel:
            d.reconcile(r1, [a_inel, *many_cancels[:-1]], live_cfg, t2)
        self.assertNotIn(a_valid["id"], ctx_inel.exception.records)
        self.assertEqual(
            ctx_inel.exception.evicted_records[a_valid["id"]]["state"], "ineligible"
        )
        _, ob_inel, exp_inel_n, exp_inel_out = mod._migrate_outbox_with_index(
            ob1,
            ctx_inel.exception.records,
            [a_inel, *many_cancels[:-1]],
            t_aged,
            live_cfg,
            plans=ctx_inel.exception.plans,
            prior_records=r1,
            evicted_records=ctx_inel.exception.evicted_records,
        )
        self.assertEqual(ob_inel, [])
        self.assertEqual(exp_inel_n, 0)
        self.assertEqual(exp_inel_out, [])

    async def test_adv47c_03_poll_wires_evicted_records_end_to_end(self):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        t2 = t0 + timedelta(minutes=1)

        class Clock(datetime):
            current = t2

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        from test_domain import delivery

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        a_valid = d.normalize(_make_feat(t0, "adv47c03-poll-a1", 0, kind="Alert"))
        r1, p1 = d.reconcile({}, [a_valid], live_cfg, t0)
        ob1 = delivery.targets(p1[0], live_cfg, t0)

        c_ev = d.normalize(
            _make_feat(
                t2,
                "adv47c03-poll-cev",
                -10,
                refs=[_make_feat(t0, "adv47c03-poll-a1", 0, kind="Alert")],
                kind="Cancel",
            )
        )
        bads = []
        for idx in range(1005):
            bad = d.normalize(
                _make_feat(t2, f"adv47c03-poll-bad-{idx}", 0, kind="Alert")
            )
            bad["cap_identity"] = None
            bads.append(bad)
        ce = collector.CollectedEvents([c_ev, *bads], len(bads), [], False)

        store = Store()
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord = mod.SituarenessCoordinator(
            hass,
            live_cfg,
            store,
            {
                "initialized": True,
                "was_live": True,
                "records": r1,
                "outbox": ob1,
                "outcomes": [],
            },
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce),
        ):
            health = await coord._async_update_data()

        self.assertEqual(health["degraded_reason"], "cancellation_evidence_overflow")
        self.assertEqual(coord.outbox, [])
        self.assertEqual(coord.expired_unsent, 1)
        self.assertTrue(coord.outcomes[-1]["expired"])
        self.assertEqual(coord.outcomes[-1]["reason"], "cancelled")
        self.assertEqual(store.saved[-1]["expired_unsent"], 1)

    def test_std48_03_non_cancel_prior_conflict_does_not_count_raw_refs_toward_quarantine_cap(
        self,
    ):
        t0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
        c1 = d.normalize(_make_feat(t0, "std4803-c1", -300, kind="Cancel"))
        prior = {
            c1["id"]: {
                "state": "cancelled",
                "cancel_message": True,
                "cap_identity": c1["cap_identity"],
                "cap_references": [],
                "lineage": [c1["id"]],
                "updated": t0.isoformat(),
            }
        }
        q_lineages = [
            [f"https://api.weather.gov/alerts/std4803-q-{i}"] for i in range(4999)
        ]
        refs = [_make_feat(t0, f"std4803-r-{i}", 0, kind="Alert") for i in range(5)]
        non_cancel_coll = d.normalize(
            _make_feat(t0, "std4803-c1", 0, refs=refs, kind="Alert")
        )
        q_info = d.classify_poll_quarantine(
            prior, [non_cancel_coll], t0, quarantine_lineages=q_lineages
        )
        self.assertFalse(q_info["quarantine_ambiguous"])
        self.assertFalse(q_info["conflicting_cancel_overflow"])

    async def test_adv48c_01_active_outbox_survives_1005_cancel_overflow(self):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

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
        a0_feat = _make_feat(t0, "adv48c01-a0", -120, kind="Alert")
        a0_feat["properties"]["expires"] = (t0 + timedelta(hours=2)).isoformat()
        a0_feat["properties"]["ends"] = (t0 + timedelta(hours=2)).isoformat()

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                self.calls.append(args)
                raise RuntimeError("transient push error")

        srv = FailingServices()
        store = Store()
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
            store,
            {"initialized": True, "was_live": True, "records": {}},
        )
        p1 = json.dumps({"type": "FeatureCollection", "features": [a0_feat]}).encode()
        c1 = await collector.fetch(Session(Response(p1)), ["NY"])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c1),
        ):
            h1 = await coord._async_update_data()
        self.assertEqual(h1["pending_count"], 1)
        self.assertEqual(h1["delivery_failures"], 1)
        self.assertEqual(h1["expired_unsent"], 0)

        # Poll 2 (+1m): 1,005 unrelated valid Cancels alongside active A0 cause
        # CancellationEvidenceOverflow, yet A0's pending outbox must keep A0 in records.
        Clock.current = t0 + timedelta(minutes=1)
        t2 = Clock.current
        cancels = [
            d.normalize(
                _make_feat(
                    t2,
                    f"adv48c01-c-{idx}",
                    0,
                    refs=[_make_feat(t2, f"adv48c01-t-{idx}", -600, kind="Alert")],
                    kind="Cancel",
                )
            )
            for idx in range(1005)
        ]
        ce2 = collector.CollectedEvents([d.normalize(a0_feat), *cancels], 0, [], False)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce2),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(h2["degraded_reason"], "cancellation_evidence_overflow")
        self.assertIn(a0_feat["id"], coord.records)
        self.assertEqual(coord.records[a0_feat["id"]]["state"], "active")
        self.assertEqual(h2["pending_count"], 1)
        self.assertEqual(h2["suspended_count"], 1)
        self.assertEqual(h2["expired_unsent"], 0)

        # Poll 3 (+20m): degraded_delta freezes created so A0 remains suspended > MAX_AGE.
        Clock.current = t0 + timedelta(minutes=21)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce2),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(h3["pending_count"], 1)
        self.assertEqual(h3["suspended_count"], 1)
        self.assertEqual(h3["expired_unsent"], 0)

        # Poll 4 (+22m): if A0 itself IS cancelled alongside 1,005 cancels, A0 does
        # NOT hold a protected slot and properly records expired_unsent=1 ("cancelled").
        Clock.current = t0 + timedelta(minutes=22)
        c_a0 = d.normalize(
            _make_feat(
                Clock.current,
                "adv48c01-ca0",
                0,
                refs=[a0_feat],
                kind="Cancel",
            )
        )
        ce4 = collector.CollectedEvents([c_a0, *cancels], 0, [], False)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce4),
        ):
            h4 = await coord._async_update_data()
        self.assertEqual(h4["pending_count"], 0)
        self.assertEqual(h4["expired_unsent"], 1)
        self.assertEqual(coord.outcomes[-1]["reason"], "cancelled")

    async def test_adv48c_02_truncated_uncertain_targets_identical_replay_stays_overflow(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def collect_malformed(features):
            st = {
                "events": {},
                "conflicting_ids": set(),
                "malformed_by_id": {},
                "id_counts": {},
                "cancel_seen_for_id": set(),
                "unrecoverable_cancel_for_id": set(),
                "quarantined": 0,
                "quarantined_lineages": [],
                "quarantined_cancel_lineages": [],
                "seen_quarantine_ids": set(),
                "seen_cancel_quarantine_ids": set(),
                "cancel_quarantined_ids": set(),
                "id_cap_overflow": False,
                "refs_by_id": {},
                "overflowed_ids": set(),
                "promoted_cancel_ids": set(),
                "quarantined_feature_ids": set(),
                "malformed_cancel_ids": set(),
                "unrecoverable_malformed_cancel_ids": set(),
                "quarantine_ambiguous": False,
                "uncertain_cancellation": False,
                "conflicting_cancellation": False,
                "feature_count": 0,
            }
            collector._parse_and_collect_page(
                json.dumps(
                    {"type": "FeatureCollection", "features": features}
                ).encode(),
                st,
            )
            return collector.CollectedEvents(
                list(st["events"].values()),
                st["quarantined"],
                st["quarantined_lineages"],
                st["quarantine_ambiguous"],
                st["feature_count"],
                all_events=list(st["events"].values()),
                uncertain_cancellation=st["uncertain_cancellation"],
                conflicting_cancellation=st["conflicting_cancellation"],
                quarantined_cancel_lineages=st["quarantined_cancel_lineages"],
                has_conflicting_cancel=bool(
                    st["cancel_seen_for_id"] & st["conflicting_ids"]
                ),
                id_cap_overflow=st["id_cap_overflow"],
                quarantined_feature_ids=st["quarantined_feature_ids"],
                has_malformed_cancel=bool(st["malformed_cancel_ids"]),
                unrecoverable_cancel_ids=(
                    st["unrecoverable_malformed_cancel_ids"]
                    | st["unrecoverable_cancel_for_id"]
                ),
            )

        base_cfg = {
            **config(),
            "live_enabled": False,
            "commissioning_passed": False,
        }
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )

        # (a) Malformed Actual Cancels overflowing to [] + uncertain_targets_digest
        store_a = Store()
        coord_a = mod.SituarenessCoordinator(hass, base_cfg, store_a, None)
        shared_2500 = [
            {"@id": f"https://api.weather.gov/alerts/adv48c02-a-{i}"}
            for i in range(2500)
        ]
        mal_feats = [
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/adv48c02-mal-{k}",
                "properties": {
                    "status": "Actual",
                    "messageType": "Cancel",
                    "headline": "x" * 10001,
                    "references": shared_2500,
                },
            }
            for k in range(3)
        ]
        ev_a = collect_malformed(mal_feats)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev_a),
        ):
            p1 = await coord_a._async_update_data()
            Clock.current = t0 + timedelta(minutes=1)
            p2 = await coord_a._async_update_data()
        self.assertEqual(p1["degraded_reason"], "cancellation_evidence_overflow")
        self.assertEqual(p2["degraded_reason"], "cancellation_evidence_overflow")
        c2_id = "https://api.weather.gov/alerts/adv48c02-mal-2"
        self.assertEqual(coord_a.records[c2_id]["uncertain_targets"], [])
        self.assertEqual(
            coord_a.records[c2_id].get("uncertain_targets_digest"),
            d.targets_digest(
                f"https://api.weather.gov/alerts/adv48c02-a-{i}" for i in range(2500)
            ),
        )
        self.assertTrue(mod._valid_persisted_store(store_a.saved[-1]))

        # Mutating C2's targets must escalate fail-closed to conflicting_cancellation
        mut_feats = list(mal_feats)
        mut_feats[2] = {
            "type": "Feature",
            "id": c2_id,
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "headline": "x" * 10001,
                "references": shared_2500[:-1]
                + [{"@id": "https://api.weather.gov/alerts/adv48c02-a-mutated"}],
            },
        }
        ev_a_mut = collect_malformed(mut_feats)
        Clock.current = t0 + timedelta(minutes=2)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev_a_mut),
        ):
            p3_mut = await coord_a._async_update_data()
        self.assertEqual(p3_mut["degraded_reason"], "conflicting_cancellation")

        # (b) Partial truncation (2000, 2000, 1000) stays overflow on replay and
        #     heals all 2,000 targets cleanly once other records expire after 7d.
        Clock.current = t0
        store_b = Store()
        coord_b = mod.SituarenessCoordinator(hass, base_cfg, store_b, None)
        shared_2000 = [
            {"@id": f"https://api.weather.gov/alerts/adv48c02-b-{i}"}
            for i in range(2000)
        ]
        part_feats = [
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/adv48c02-part-{k}",
                "properties": {
                    "status": "Actual",
                    "messageType": "Cancel",
                    "headline": "x" * 10001,
                    "references": shared_2000,
                },
            }
            for k in range(3)
        ]
        ev_b = collect_malformed(part_feats)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev_b),
        ):
            b1 = await coord_b._async_update_data()
            Clock.current = t0 + timedelta(minutes=1)
            b2 = await coord_b._async_update_data()
        p2_id = "https://api.weather.gov/alerts/adv48c02-part-2"
        self.assertEqual(b1["degraded_reason"], "cancellation_evidence_overflow")
        self.assertEqual(b2["degraded_reason"], "cancellation_evidence_overflow")
        self.assertEqual(len(coord_b.records[p2_id]["uncertain_targets"]), 1000)
        self.assertIn("uncertain_targets_digest", coord_b.records[p2_id])

        # Replay only part-2 at +8d after part-0/part-1 expire: heals 2000 & pops digest.
        Clock.current = t0 + timedelta(days=8)
        part2_only = [
            {
                "type": "Feature",
                "id": p2_id,
                "properties": {
                    "status": "Actual",
                    "messageType": "Cancel",
                    "headline": "x" * 10001,
                    "references": shared_2000,
                },
            }
        ]
        ev_b3 = collect_malformed(part2_only)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev_b3),
        ):
            b3 = await coord_b._async_update_data()
        self.assertIsNone(b3["degraded_reason"])
        self.assertEqual(len(coord_b.records[p2_id]["uncertain_targets"]), 2000)
        self.assertNotIn("uncertain_targets_digest", coord_b.records[p2_id])

        # (c) Future-dated CAP-valid Cancels overflowing 5,000 targets keep overflow on identical replay
        Clock.current = t0
        store_c = Store()
        coord_c = mod.SituarenessCoordinator(hass, base_cfg, store_c, None)
        future_cancels = []
        for idx in range(52):
            refs_100 = [
                {
                    "@id": f"https://api.weather.gov/alerts/adv48c02-fref-{j}",
                    "identifier": f"adv48c02-fref-{j}",
                    "sender": "w-nws.webmaster@noaa.gov",
                    "sent": (t0 - timedelta(minutes=10)).isoformat(),
                }
                for j in range(100)
            ]
            future_cancels.append(
                {
                    "type": "Feature",
                    "id": f"https://api.weather.gov/alerts/adv48c02-fut-{idx}",
                    "properties": {
                        "id": f"adv48c02-fut-{idx}",
                        "sender": "w-nws.webmaster@noaa.gov",
                        "sent": (t0 + timedelta(hours=1)).isoformat(),
                        "effective": t0.isoformat(),
                        "onset": t0.isoformat(),
                        "expires": (t0 + timedelta(hours=2)).isoformat(),
                        "ends": (t0 + timedelta(hours=2)).isoformat(),
                        "status": "Actual",
                        "messageType": "Cancel",
                        "references": refs_100,
                    },
                }
            )
        p_fut = json.dumps(
            {"type": "FeatureCollection", "features": future_cancels}
        ).encode()
        ev_c = await collector.fetch(Session(Response(p_fut)), ["NY"])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev_c),
        ):
            c1_h = await coord_c._async_update_data()
            Clock.current = t0 + timedelta(minutes=1)
            c2_h = await coord_c._async_update_data()
        self.assertEqual(c1_h["degraded_reason"], "cancellation_evidence_overflow")
        self.assertEqual(c2_h["degraded_reason"], "cancellation_evidence_overflow")

        # Mutated future cancel escalates to conflicting_cancellation
        mut_fut = list(future_cancels)
        mut_fut[-1] = {
            **mut_fut[-1],
            "properties": {
                **mut_fut[-1]["properties"],
                "references": mut_fut[-1]["properties"]["references"][:-1]
                + [
                    {
                        "@id": "https://api.weather.gov/alerts/adv48c02-fref-mut",
                        "identifier": "adv48c02-fref-mut",
                        "sender": "w-nws.webmaster@noaa.gov",
                        "sent": (t0 - timedelta(minutes=10)).isoformat(),
                    }
                ],
            },
        }
        p_fut_mut = json.dumps(
            {"type": "FeatureCollection", "features": mut_fut}
        ).encode()
        ev_c_mut = await collector.fetch(Session(Response(p_fut_mut)), ["NY"])
        Clock.current = t0 + timedelta(minutes=2)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev_c_mut),
        ):
            c3_h = await coord_c._async_update_data()
        self.assertEqual(c3_h["degraded_reason"], "conflicting_cancellation")

        # (d) Persisted store schema validation rejects corrupted uncertain_targets_digest
        valid_rec = {
            "state": "cancelled",
            "cancel_message": True,
            "uncertain_targets": [],
            "uncertain_targets_digest": "0" * 64,
            "updated": t0.isoformat(),
        }
        self.assertTrue(
            mod._valid_persisted_store(
                {"records": {"https://api.weather.gov/alerts/x": valid_rec}}
            )
        )
        for bad_rec in (
            {**valid_rec, "uncertain_targets_digest": "short"},
            {**valid_rec, "uncertain_targets_digest": "Z" * 64},
            {
                "state": "cancelled",
                "cancel_message": True,
                "uncertain_targets_digest": "0" * 64,
                "updated": t0.isoformat(),
            },
        ):
            self.assertFalse(
                mod._valid_persisted_store(
                    {"records": {"https://api.weather.gov/alerts/x": bad_rec}}
                )
            )

    async def test_std49_01_partial_truncation_mutation_escalates_and_blocks_suppressed_target(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def collect_malformed(features):
            st = {
                "events": {},
                "conflicting_ids": set(),
                "malformed_by_id": {},
                "id_counts": {},
                "cancel_seen_for_id": set(),
                "unrecoverable_cancel_for_id": set(),
                "quarantined": 0,
                "quarantined_lineages": [],
                "quarantined_cancel_lineages": [],
                "seen_quarantine_ids": set(),
                "seen_cancel_quarantine_ids": set(),
                "cancel_quarantined_ids": set(),
                "id_cap_overflow": False,
                "refs_by_id": {},
                "overflowed_ids": set(),
                "promoted_cancel_ids": set(),
                "quarantined_feature_ids": set(),
                "malformed_cancel_ids": set(),
                "unrecoverable_malformed_cancel_ids": set(),
                "quarantine_ambiguous": False,
                "uncertain_cancellation": False,
                "conflicting_cancellation": False,
                "feature_count": 0,
            }
            collector._parse_and_collect_page(
                json.dumps(
                    {"type": "FeatureCollection", "features": features}
                ).encode(),
                st,
            )
            return collector.CollectedEvents(
                list(st["events"].values()),
                st["quarantined"],
                st["quarantined_lineages"],
                st["quarantine_ambiguous"],
                st["feature_count"],
                all_events=list(st["events"].values()),
                uncertain_cancellation=st["uncertain_cancellation"],
                conflicting_cancellation=st["conflicting_cancellation"],
                quarantined_cancel_lineages=st["quarantined_cancel_lineages"],
                has_conflicting_cancel=bool(
                    st["cancel_seen_for_id"] & st["conflicting_ids"]
                ),
                id_cap_overflow=st["id_cap_overflow"],
                quarantined_feature_ids=st["quarantined_feature_ids"],
                has_malformed_cancel=bool(st["malformed_cancel_ids"]),
                unrecoverable_cancel_ids=(
                    st["unrecoverable_malformed_cancel_ids"]
                    | st["unrecoverable_cancel_for_id"]
                ),
            )

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        shared_2000 = [
            {"@id": f"https://api.weather.gov/alerts/std4901-b-{i}"}
            for i in range(2000)
        ]
        part_feats = [
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/std4901-part-{k}",
                "properties": {
                    "status": "Actual",
                    "messageType": "Cancel",
                    "headline": "x" * 10001,
                    "references": shared_2000,
                },
            }
            for k in range(3)
        ]

        # Poll 1: overflow partially truncates part-2 to 1,000 + uncertain_targets_digest.
        # Poll 2 (+1m): mutating part-2 must escalate to conflicting_cancellation.
        srv1 = Services()
        hass1 = types.SimpleNamespace(
            data={},
            services=srv1,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord1 = mod.SituarenessCoordinator(hass1, live_cfg, Store(), None)
        ev1 = collect_malformed(part_feats)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev1),
        ):
            h1 = await coord1._async_update_data()
        self.assertEqual(h1["degraded_reason"], "cancellation_evidence_overflow")
        p2_id = "https://api.weather.gov/alerts/std4901-part-2"
        self.assertEqual(len(coord1.records[p2_id]["uncertain_targets"]), 1000)
        self.assertIn("uncertain_targets_digest", coord1.records[p2_id])

        mut_feats = list(part_feats)
        mut_feats[2] = {
            "type": "Feature",
            "id": p2_id,
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "headline": "x" * 10001,
                "references": shared_2000[:-1]
                + [{"@id": "https://api.weather.gov/alerts/std4901-b-mut"}],
            },
        }
        Clock.current = t0 + timedelta(minutes=1)
        ev_mut = collect_malformed(mut_feats)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev_mut),
        ):
            h2 = await coord1._async_update_data()
        self.assertEqual(h2["degraded_reason"], "conflicting_cancellation")

        # Separate coordinator at +8d (after part-0/1 expire and 7d window passes):
        # mutating part-2 to omit truncated target b-999 while b-999 appears as Alert
        # must still latch conflicting_cancellation and block live delivery.
        Clock.current = t0
        srv2 = Services()
        hass2 = types.SimpleNamespace(
            data={},
            services=srv2,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord2 = mod.SituarenessCoordinator(hass2, live_cfg, Store(), None)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev1),
        ):
            await coord2._async_update_data()
        dropped_idx = next(
            idx
            for idx in range(2000)
            if f"https://api.weather.gov/alerts/std4901-b-{idx}"
            not in set(coord2.records[p2_id]["uncertain_targets"])
        )
        Clock.current = t0 + timedelta(days=8)
        b_alert = _make_feat(
            Clock.current, f"std4901-b-{dropped_idx}", -60, kind="Alert"
        )
        part2_omit = [
            {
                "type": "Feature",
                "id": p2_id,
                "properties": {
                    "status": "Actual",
                    "messageType": "Cancel",
                    "headline": "x" * 10001,
                    "references": [
                        r for i, r in enumerate(shared_2000) if i != dropped_idx
                    ],
                },
            },
            b_alert,
        ]
        ev_8d = collect_malformed(part2_omit)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ev_8d),
        ):
            h_8d = await coord2._async_update_data()
        self.assertEqual(h_8d["degraded_reason"], "conflicting_cancellation")
        self.assertTrue(h_8d["output_blocked"])
        self.assertEqual(srv2.calls, [])

    async def test_std49_02_equivalent_superseding_update_preserves_outbox_across_1005_cancel_overflow(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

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
        a0_feat = _make_feat(t0, "std4902-a0", -120, kind="Alert")
        a0_feat["properties"]["expires"] = (t0 + timedelta(hours=2)).isoformat()
        a0_feat["properties"]["ends"] = (t0 + timedelta(hours=2)).isoformat()

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                self.calls.append(args)
                raise RuntimeError("transient push error")

        srv = FailingServices()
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
        p1 = json.dumps({"type": "FeatureCollection", "features": [a0_feat]}).encode()
        c1 = await collector.fetch(Session(Response(p1)), ["NY"])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c1),
        ):
            h1 = await coord._async_update_data()
        self.assertEqual(h1["pending_count"], 1)

        Clock.current = t0 + timedelta(minutes=1)
        t2 = Clock.current
        u1_feat = _make_feat(t2, "std4902-u1", 0, refs=[a0_feat], kind="Update")
        u1_feat["properties"]["expires"] = (t2 + timedelta(hours=3)).isoformat()
        u1_feat["properties"]["ends"] = (t2 + timedelta(hours=3)).isoformat()
        cancels = [
            d.normalize(
                _make_feat(
                    t2,
                    f"std4902-c-{idx}",
                    0,
                    refs=[_make_feat(t2, f"std4902-t-{idx}", -600, kind="Alert")],
                    kind="Cancel",
                )
            )
            for idx in range(1005)
        ]
        ce2 = collector.CollectedEvents([d.normalize(u1_feat), *cancels], 0, [], False)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce2),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(h2["degraded_reason"], "cancellation_evidence_overflow")
        self.assertIn(u1_feat["id"], coord.records)
        self.assertEqual(coord.records[u1_feat["id"]]["state"], "active")
        self.assertEqual(h2["pending_count"], 1)
        self.assertEqual(h2["suspended_count"], 1)
        self.assertEqual(h2["expired_unsent"], 0)
        self.assertEqual(coord.outbox[0]["incident_id"], u1_feat["id"])

    async def test_spec49_03_conflicted_truncated_cancel_does_not_revert_on_original_replay(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        base_cfg = {
            **config(),
            "live_enabled": False,
            "commissioning_passed": False,
        }
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord = mod.SituarenessCoordinator(hass, base_cfg, Store(), None)
        orig_refs = [
            {
                "@id": f"https://api.weather.gov/alerts/spec4903-r-{j}",
                "identifier": f"spec4903-r-{j}",
                "sender": "w-nws.webmaster@noaa.gov",
                "sent": (t0 - timedelta(minutes=10)).isoformat(),
            }
            for j in range(100)
        ]
        future_feats = [
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/spec4903-fut-{idx}",
                "properties": {
                    "id": f"spec4903-fut-{idx}",
                    "sender": "w-nws.webmaster@noaa.gov",
                    "sent": (t0 + timedelta(hours=1)).isoformat(),
                    "effective": t0.isoformat(),
                    "onset": t0.isoformat(),
                    "expires": (t0 + timedelta(hours=2)).isoformat(),
                    "ends": (t0 + timedelta(hours=2)).isoformat(),
                    "status": "Actual",
                    "messageType": "Cancel",
                    "references": orig_refs,
                },
            }
            for idx in range(52)
        ]
        f51_id = future_feats[-1]["id"]
        orig_digest = d.targets_digest(r["@id"] for r in orig_refs)

        async def run_poll(feats):
            raw = json.dumps({"type": "FeatureCollection", "features": feats}).encode()
            ev = await collector.fetch(Session(Response(raw)), ["NY"])
            with (
                patch.object(mod, "datetime", Clock),
                patch.object(mod, "fetch", return_value=ev),
            ):
                return await coord._async_update_data()

        h1 = await run_poll(future_feats)
        self.assertEqual(h1["degraded_reason"], "cancellation_evidence_overflow")
        self.assertEqual(coord.records[f51_id]["uncertain_targets"], [])
        self.assertEqual(
            coord.records[f51_id].get("uncertain_targets_digest"), orig_digest
        )

        Clock.current = t0 + timedelta(minutes=1)
        mut_feats = list(future_feats)
        mut_feats[-1] = {
            **mut_feats[-1],
            "properties": {
                **mut_feats[-1]["properties"],
                "references": orig_refs[:-1],
            },
        }
        h2 = await run_poll(mut_feats)
        self.assertEqual(h2["degraded_reason"], "conflicting_cancellation")
        self.assertEqual(
            coord.records[f51_id]["reasons"], ["conflicting cancellation evidence"]
        )
        self.assertEqual(
            coord.records[f51_id].get("uncertain_targets_digest"), orig_digest
        )

        # Replay original targets A in Poll 3: must NOT revert even though digest matches.
        Clock.current = t0 + timedelta(minutes=2)
        h3 = await run_poll(future_feats)
        self.assertEqual(h3["degraded_reason"], "conflicting_cancellation")
        self.assertEqual(
            coord.records[f51_id]["reasons"], ["conflicting cancellation evidence"]
        )

        # Untruncated conflicted Cancel tombstone must also stay conflicting on replay (SPEC-50-02 / STD-50-03).
        Clock.current = t0
        coord_untrunc = mod.SituarenessCoordinator(hass, base_cfg, Store(), None)
        u_refs = orig_refs[:2]
        untrunc_feats = [
            {
                **future_feats[0],
                "properties": {**future_feats[0]["properties"], "references": u_refs},
            }
        ]
        u_id = untrunc_feats[0]["id"]

        async def run_untrunc(feats):
            raw = json.dumps({"type": "FeatureCollection", "features": feats}).encode()
            ev = await collector.fetch(Session(Response(raw)), ["NY"])
            with (
                patch.object(mod, "datetime", Clock),
                patch.object(mod, "fetch", return_value=ev),
            ):
                return await coord_untrunc._async_update_data()

        uh1 = await run_untrunc(untrunc_feats)
        self.assertIsNone(uh1["degraded_reason"])
        self.assertTrue(uh1["cancellation_uncertain"])
        self.assertNotIn("uncertain_targets_digest", coord_untrunc.records[u_id])
        Clock.current = t0 + timedelta(minutes=1)
        uh2 = await run_untrunc(
            [
                {
                    **untrunc_feats[0],
                    "properties": {
                        **untrunc_feats[0]["properties"],
                        "references": u_refs[:1],
                    },
                }
            ]
        )
        self.assertIsNone(uh2["degraded_reason"])
        self.assertTrue(uh2["cancellation_uncertain"])
        self.assertEqual(
            coord_untrunc.records[u_id]["reasons"],
            ["conflicting cancellation evidence"],
        )
        Clock.current = t0 + timedelta(minutes=2)
        uh3 = await run_untrunc(untrunc_feats)
        self.assertIsNone(uh3["degraded_reason"])
        self.assertTrue(uh3["cancellation_uncertain"])
        self.assertEqual(
            coord_untrunc.records[u_id]["reasons"],
            ["conflicting cancellation evidence"],
        )

    async def test_std50_01_multihop_equivalent_update_preserves_outbox_across_overflow(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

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
        a0_feat = _make_feat(t0, "std5001-a0", -120, kind="Alert")
        a0_feat["properties"]["expires"] = (t0 + timedelta(hours=3)).isoformat()
        a0_feat["properties"]["ends"] = (t0 + timedelta(hours=3)).isoformat()

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                self.calls.append(args)
                raise RuntimeError("transient push error")

        srv = FailingServices()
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
        p1 = json.dumps({"type": "FeatureCollection", "features": [a0_feat]}).encode()
        c1 = await collector.fetch(Session(Response(p1)), ["NY"])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c1),
        ):
            h1 = await coord._async_update_data()
        self.assertEqual(h1["pending_count"], 1)

        Clock.current = t0 + timedelta(minutes=1)
        t2 = Clock.current
        u_mid_feat = _make_feat(t2, "std5001-umid", -10, refs=[a0_feat], kind="Update")
        u_mid_feat["properties"]["expires"] = (t2 + timedelta(hours=4)).isoformat()
        u_mid_feat["properties"]["ends"] = (t2 + timedelta(hours=4)).isoformat()
        u_final_feat = _make_feat(
            t2, "std5001-ufinal", 0, refs=[u_mid_feat], kind="Update"
        )
        u_final_feat["properties"]["expires"] = (t2 + timedelta(hours=5)).isoformat()
        u_final_feat["properties"]["ends"] = (t2 + timedelta(hours=5)).isoformat()
        cancels = [
            d.normalize(
                _make_feat(
                    t2,
                    f"std5001-c-{idx}",
                    0,
                    refs=[_make_feat(t2, f"std5001-t-{idx}", -600, kind="Alert")],
                    kind="Cancel",
                )
            )
            for idx in range(1005)
        ]
        ce2 = collector.CollectedEvents(
            [d.normalize(u_mid_feat), d.normalize(u_final_feat), *cancels],
            0,
            [],
            False,
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce2),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(h2["degraded_reason"], "cancellation_evidence_overflow")
        self.assertIn(u_final_feat["id"], coord.records)
        self.assertEqual(coord.records[u_final_feat["id"]]["state"], "active")
        self.assertEqual(h2["pending_count"], 1)
        self.assertEqual(h2["suspended_count"], 1)
        self.assertEqual(h2["expired_unsent"], 0)
        self.assertEqual(coord.outbox[0]["incident_id"], u_final_feat["id"])

    async def test_std50_02_quarantined_and_migration_blocked_outbox_prefers_direct_successor(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        live_cfg = {
            **config(),
            "approved_rules": {
                "Tornado Warning": [
                    "Take shelter now.",
                    "Evacuate immediately to higher ground.",
                ]
            },
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        root_feat = _make_feat(t0, "std5002-root", -300, kind="Alert")
        a0_feat = _make_feat(t0, "std5002-a0", -120, refs=[root_feat], kind="Update")
        a0_feat["properties"]["instruction"] = "Evacuate immediately to higher ground."

        fail_flag = {"fail": False}

        class ToggleServices(Services):
            async def async_call(self, *args, **kwargs):
                self.calls.append(args)
                if fail_flag["fail"]:
                    raise RuntimeError("transient push error")

        srv = ToggleServices()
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
        # Poll 0: deliver root.
        c0 = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [root_feat]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c0),
        ):
            await coord._async_update_data()

        # Poll 1: queue a0 (delivery fails).
        Clock.current = t0 + timedelta(seconds=30)
        fail_flag["fail"] = True
        c1 = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [a0_feat]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c1),
        ):
            h1 = await coord._async_update_data()
        self.assertEqual(h1["pending_count"], 1)

        # Poll 2: quarantine a0 (prior_state="active", state="quarantined").
        Clock.current = t0 + timedelta(seconds=60)
        ce2 = collector.CollectedEvents([], 1, [[a0_feat["id"]]], False, 1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce2),
        ):
            await coord._async_update_data()
        self.assertEqual(coord.records[a0_feat["id"]]["state"], "quarantined")
        self.assertEqual(coord.records[a0_feat["id"]]["prior_state"], "active")

        # Poll 3: aaa-sib (non-direct Update referencing root) + zzz-desc (direct Update referencing a0) + 1005 cancels.
        Clock.current = t0 + timedelta(seconds=90)
        t3 = Clock.current
        aaa_sib = _make_feat(t3, "aaa-std5002-sib", -5, refs=[root_feat], kind="Update")
        aaa_sib["properties"]["instruction"] = "Evacuate immediately to higher ground."
        zzz_desc = _make_feat(t3, "zzz-std5002-desc", 0, refs=[a0_feat], kind="Update")
        zzz_desc["properties"]["instruction"] = "Evacuate immediately to higher ground."
        cancels = [
            d.normalize(
                _make_feat(
                    t3,
                    f"std5002-c-{idx}",
                    0,
                    refs=[_make_feat(t3, f"std5002-t-{idx}", -600, kind="Alert")],
                    kind="Cancel",
                )
            )
            for idx in range(1005)
        ]
        ce3 = collector.CollectedEvents(
            [d.normalize(aaa_sib), d.normalize(zzz_desc), *cancels], 0, [], False
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce3),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(h3["degraded_reason"], "cancellation_evidence_overflow")
        self.assertIn(zzz_desc["id"], coord.records)
        self.assertEqual(h3["pending_count"], 1)
        self.assertEqual(h3["suspended_count"], 1)
        self.assertEqual(h3["expired_unsent"], 0)
        self.assertEqual(coord.outbox[0]["incident_id"], zzz_desc["id"])

    async def test_spec51_01_prior_active_and_quarantined_mid_hop_preserves_outbox_across_overflow(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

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

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                self.calls.append(args)
                raise RuntimeError("transient push error")

        def make_coord():
            srv = FailingServices()
            hass = types.SimpleNamespace(
                data={},
                services=srv,
                async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                config_entries=types.SimpleNamespace(
                    async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
                ),
            )
            return mod.SituarenessCoordinator(
                hass,
                live_cfg,
                Store(),
                {"initialized": True, "was_live": True, "records": {}},
            )

        def make_cancels(prefix, now_dt):
            return [
                d.normalize(
                    _make_feat(
                        now_dt,
                        f"{prefix}-c-{idx}",
                        0,
                        refs=[
                            _make_feat(now_dt, f"{prefix}-t-{idx}", -600, kind="Alert")
                        ],
                        kind="Cancel",
                    )
                )
                for idx in range(1005)
            ]

        # (a) Prior-active u_mid (SPEC-51-01): Poll 1 queues a0, Poll 2 quarantines a0,
        # Poll 3 makes u_mid active while a0 stays quarantined (stamping migration_blocked=True),
        # Poll 4 sends [u_mid, u_final, *1005 cancels].
        Clock.current = t0
        coord_a = make_coord()
        a0_a = _make_feat(t0, "spec5101a-a0", -120, kind="Alert")
        a0_a["properties"]["expires"] = (t0 + timedelta(minutes=30)).isoformat()
        a0_a["properties"]["ends"] = (t0 + timedelta(minutes=30)).isoformat()
        c_a1 = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [a0_a]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c_a1),
        ):
            await coord_a._async_update_data()

        Clock.current = t0 + timedelta(seconds=30)
        ce_a2 = collector.CollectedEvents([], 1, [[a0_a["id"]]], False, 1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce_a2),
        ):
            await coord_a._async_update_data()
        self.assertEqual(coord_a.records[a0_a["id"]]["state"], "quarantined")

        Clock.current = t0 + timedelta(seconds=60)
        u_mid_a = _make_feat(
            Clock.current, "spec5101a-umid", -10, refs=[a0_a], kind="Update"
        )
        u_mid_a["properties"]["expires"] = (t0 + timedelta(minutes=35)).isoformat()
        u_mid_a["properties"]["ends"] = (t0 + timedelta(minutes=35)).isoformat()
        ce_a3 = collector.CollectedEvents(
            [d.normalize(u_mid_a)], 1, [[a0_a["id"]]], False, 2
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce_a3),
        ):
            await coord_a._async_update_data()
        self.assertEqual(coord_a.records[u_mid_a["id"]]["state"], "active")
        self.assertEqual(coord_a.outbox[0]["incident_id"], a0_a["id"])
        self.assertTrue(coord_a.outbox[0].get("migration_blocked"))

        Clock.current = t0 + timedelta(seconds=90)
        u_fin_a = _make_feat(
            Clock.current, "spec5101a-ufin", 0, refs=[u_mid_a], kind="Update"
        )
        u_fin_a["properties"]["expires"] = (t0 + timedelta(minutes=40)).isoformat()
        u_fin_a["properties"]["ends"] = (t0 + timedelta(minutes=40)).isoformat()
        ce_a4 = collector.CollectedEvents(
            [
                d.normalize(u_mid_a),
                d.normalize(u_fin_a),
                *make_cancels("s51a", Clock.current),
            ],
            0,
            [],
            False,
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce_a4),
        ):
            h_a4 = await coord_a._async_update_data()
        self.assertIn(u_fin_a["id"], coord_a.records)
        self.assertEqual(h_a4["pending_count"], 1)
        self.assertEqual(h_a4["suspended_count"], 1)
        self.assertEqual(h_a4["expired_unsent"], 0)
        self.assertEqual(coord_a.outbox[0]["incident_id"], u_fin_a["id"])

        # (b) Prior-quarantined u_mid from quarantine_all=True (STD-51-01).
        Clock.current = t0
        coord_b = make_coord()
        a0_b = _make_feat(t0, "spec5101b-a0", -120, kind="Alert")
        a0_b["properties"]["expires"] = (t0 + timedelta(minutes=30)).isoformat()
        a0_b["properties"]["ends"] = (t0 + timedelta(minutes=30)).isoformat()
        c_b1 = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [a0_b]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c_b1),
        ):
            await coord_b._async_update_data()

        Clock.current = t0 + timedelta(seconds=30)
        u_mid_b = _make_feat(
            Clock.current, "spec5101b-umid", -10, refs=[a0_b], kind="Update"
        )
        u_mid_b["properties"]["expires"] = (t0 + timedelta(minutes=35)).isoformat()
        u_mid_b["properties"]["ends"] = (t0 + timedelta(minutes=35)).isoformat()
        ce_b2 = collector.CollectedEvents([d.normalize(u_mid_b)], 0, [], True, 1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce_b2),
        ):
            await coord_b._async_update_data()
        self.assertEqual(coord_b.records[u_mid_b["id"]]["state"], "quarantined")

        Clock.current = t0 + timedelta(seconds=60)
        u_fin_b = _make_feat(
            Clock.current, "spec5101b-ufin", 0, refs=[u_mid_b], kind="Update"
        )
        u_fin_b["properties"]["expires"] = (t0 + timedelta(minutes=40)).isoformat()
        u_fin_b["properties"]["ends"] = (t0 + timedelta(minutes=40)).isoformat()
        ce_b3 = collector.CollectedEvents(
            [d.normalize(u_fin_b), *make_cancels("s51b", Clock.current)],
            0,
            [],
            False,
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce_b3),
        ):
            h_b3 = await coord_b._async_update_data()
        self.assertIn(u_fin_b["id"], coord_b.records)
        self.assertEqual(h_b3["pending_count"], 1)
        self.assertEqual(h_b3["expired_unsent"], 0)
        self.assertEqual(coord_b.outbox[0]["incident_id"], u_fin_b["id"])

        # (c) Prior-quarantined u_mid with cap_references=None returning valid hidden by u_final (SPEC-51-02).
        Clock.current = t0
        coord_c = make_coord()
        a0_c = _make_feat(t0, "spec5101c-a0", -120, kind="Alert")
        a0_c["properties"]["expires"] = (t0 + timedelta(minutes=30)).isoformat()
        a0_c["properties"]["ends"] = (t0 + timedelta(minutes=30)).isoformat()
        c_c1 = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [a0_c]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c_c1),
        ):
            await coord_c._async_update_data()

        Clock.current = t0 + timedelta(seconds=30)
        u_mid_c = _make_feat(
            t0 + timedelta(minutes=10), "spec5101c-umid", 0, refs=[a0_c], kind="Update"
        )
        u_mid_c["properties"]["expires"] = (t0 + timedelta(minutes=35)).isoformat()
        u_mid_c["properties"]["ends"] = (t0 + timedelta(minutes=35)).isoformat()
        ce_c2 = collector.CollectedEvents(
            [d.normalize(u_mid_c)], 1, [[a0_c["id"]]], False, 2
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce_c2),
        ):
            await coord_c._async_update_data()
        self.assertIsNone(coord_c.records[u_mid_c["id"]]["cap_references"])

        Clock.current = t0 + timedelta(minutes=12)
        u_fin_c = _make_feat(
            Clock.current, "spec5101c-ufin", 0, refs=[u_mid_c], kind="Update"
        )
        u_fin_c["properties"]["expires"] = (t0 + timedelta(minutes=40)).isoformat()
        u_fin_c["properties"]["ends"] = (t0 + timedelta(minutes=40)).isoformat()
        ce_c3 = collector.CollectedEvents(
            [
                d.normalize(u_mid_c),
                d.normalize(u_fin_c),
                *make_cancels("s51c", Clock.current),
            ],
            0,
            [],
            False,
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce_c3),
        ):
            h_c3 = await coord_c._async_update_data()
        self.assertIn(u_fin_c["id"], coord_c.records)
        self.assertEqual(h_c3["pending_count"], 1)
        self.assertEqual(h_c3["expired_unsent"], 0)
        self.assertEqual(coord_c.outbox[0]["incident_id"], u_fin_c["id"])

    def test_std51_02_bridge_ids_strictly_bounded_at_1000(self):
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        recs = {}
        for idx in range(1005):
            cid = f"https://api.weather.gov/alerts/b5102-c-{idx}"
            recs[cid] = {
                "state": "cancelled",
                "cancel_message": True,
                "cap_identity": ["nws@example.test", f"b5102-c-{idx}", t0.isoformat()],
                "cap_references": [],
                "lineage": [cid],
                "actions": {},
                "updated": t0.isoformat(),
            }
        a0_id = "https://api.weather.gov/alerts/b5102-a0"
        recs[a0_id] = {
            "state": "superseded",
            "cancel_message": False,
            "cap_identity": ["nws@example.test", "b5102-a0", t0.isoformat()],
            "cap_references": [],
            "lineage": [a0_id],
            "actions": {"fp-shared": ["new_york_ny"]},
            "updated": t0.isoformat(),
        }
        chain_ids = [f"https://api.weather.gov/alerts/b5102-m-{i}" for i in range(999)]
        extras = [f"https://api.weather.gov/alerts/b5102-x-{i}" for i in range(50)]
        for xid in extras:
            recs[xid] = {
                "state": "superseded",
                "cancel_message": False,
                "cap_identity": [
                    "nws@example.test",
                    xid.rsplit("/", 1)[-1],
                    t0.isoformat(),
                ],
                "cap_references": [],
                "lineage": [xid],
                "actions": {},
                "updated": t0.isoformat(),
            }
        m_caps = {
            mid: ["nws@example.test", f"b5102-m-{idx}", t0.isoformat()]
            for idx, mid in enumerate(chain_ids)
        }
        for idx, mid in enumerate(chain_ids):
            refs = (
                [m_caps[chain_ids[idx + 1]]]
                if idx + 1 < len(chain_ids)
                else [recs[xid]["cap_identity"] for xid in extras]
            )
            recs[mid] = {
                "state": "superseded",
                "cancel_message": False,
                "cap_identity": m_caps[mid],
                "cap_references": refs,
                "lineage": [mid],
                "actions": {},
                "updated": t0.isoformat(),
            }
        s0_id = "https://api.weather.gov/alerts/b5102-s0"
        recs[s0_id] = {
            "state": "active",
            "cancel_message": False,
            "cap_identity": ["nws@example.test", "b5102-s0", t0.isoformat()],
            "cap_references": [recs[chain_ids[0]]["cap_identity"]],
            "lineage": [a0_id, s0_id],
            "actions": {"fp-shared": ["new_york_ny"]},
            "updated": t0.isoformat(),
        }
        groups = {eid: ("g-shared" if eid in (a0_id, s0_id) else eid) for eid in recs}
        evicted_out = {}
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx:
            d._bound_records(
                recs,
                [],
                groups,
                set(recs),
                set(),
                t0,
                previous_ids={a0_id},
                evicted_out=evicted_out,
                outbox_ids={a0_id},
                outbox_fps={a0_id: {"fp-shared"}},
            )
        bridge_evicted = set(ctx.exception.evicted_records) - {a0_id}
        self.assertLessEqual(len(bridge_evicted), 1000)

    async def test_std51_03_outbox_blocked_and_requires_direct_do_not_promote_non_direct_sibling(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        live_cfg = {
            **config(),
            "approved_rules": {
                "Tornado Warning": [
                    "Take shelter immediately.",
                    "Evacuate immediately to higher ground.",
                    "Move to an interior room now.",
                ]
            },
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }

        def make_cancels(prefix, now_dt):
            return [
                d.normalize(
                    _make_feat(
                        now_dt,
                        f"{prefix}-c-{idx}",
                        0,
                        refs=[
                            _make_feat(now_dt, f"{prefix}-t-{idx}", -600, kind="Alert")
                        ],
                        kind="Cancel",
                    )
                )
                for idx in range(1005)
            ]

        # (a) migration_blocked=True with prior_records[a0]["state"]=="active"
        Clock.current = t0
        fail_a = {"fail": False}

        class ToggleServicesA(Services):
            async def async_call(self, *args, **kwargs):
                self.calls.append(args)
                if fail_a["fail"]:
                    raise RuntimeError("transient push error")

        hass_a = types.SimpleNamespace(
            data={},
            services=ToggleServicesA(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord_a = mod.SituarenessCoordinator(
            hass_a,
            live_cfg,
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )
        root_a = _make_feat(t0, "std5103a-root", -300, kind="Alert")
        a0_a = _make_feat(t0, "std5103a-a0", -120, refs=[root_a], kind="Update")
        a0_a["properties"]["instruction"] = "Evacuate immediately to higher ground."
        a0_a["properties"]["expires"] = (t0 + timedelta(hours=3)).isoformat()
        a0_a["properties"]["ends"] = (t0 + timedelta(hours=3)).isoformat()

        c0_a = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [root_a]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c0_a),
        ):
            await coord_a._async_update_data()

        Clock.current = t0 + timedelta(seconds=30)
        fail_a["fail"] = True
        c1_a = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [a0_a]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c1_a),
        ):
            await coord_a._async_update_data()

        Clock.current = t0 + timedelta(seconds=60)
        ce2_quar = collector.CollectedEvents([], 1, [[a0_a["id"]]], False, 1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce2_quar),
        ):
            await coord_a._async_update_data()

        Clock.current = t0 + timedelta(seconds=75)
        sib_plan = _make_feat(
            Clock.current, "std5103a-plan", -10, refs=[root_a], kind="Update"
        )
        sib_plan["properties"]["instruction"] = "Evacuate immediately to higher ground."
        ce2_a = collector.CollectedEvents(
            [d.normalize(sib_plan)], 1, [[a0_a["id"]]], False, 2
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce2_a),
        ):
            await coord_a._async_update_data()
        self.assertTrue(coord_a.outbox[0].get("migration_blocked"))

        # Recover a0 as active while outbox keeps migration_blocked=True.
        Clock.current = t0 + timedelta(seconds=90)
        ce3_a = collector.CollectedEvents([d.normalize(a0_a)], 0, [], False, 1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce3_a),
        ):
            await coord_a._async_update_data()
        self.assertEqual(coord_a.records[a0_a["id"]]["state"], "active")
        self.assertTrue(coord_a.outbox[0].get("migration_blocked"))

        # Poll 4: direct u_diff has different fp (so direct_cands==[]), non-direct aaa-sib matches old fp,
        # plus 1,005 Cancels. outbox_blocked must prevent promoting unmigratable aaa-sib.
        Clock.current = t0 + timedelta(seconds=120)
        u_diff_a = _make_feat(
            Clock.current, "std5103a-udiff", 0, refs=[a0_a], kind="Update"
        )
        u_diff_a["properties"]["instruction"] = "Move to an interior room now."
        aaa_sib_a = _make_feat(
            Clock.current, "aaa-std5103a-sib", -5, refs=[root_a], kind="Update"
        )
        aaa_sib_a["properties"]["instruction"] = (
            "Evacuate immediately to higher ground."
        )
        ce4_a = collector.CollectedEvents(
            [
                d.normalize(u_diff_a),
                d.normalize(aaa_sib_a),
                *make_cancels("s5103a", Clock.current),
            ],
            0,
            [],
            False,
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce4_a),
        ):
            await coord_a._async_update_data()
        self.assertNotIn(aaa_sib_a["id"], coord_a.records)

        # (b) prior_records[a0]["state"]=="quarantined" (without migration_blocked)
        Clock.current = t0
        fail_b = {"fail": False}

        class ToggleServicesB(Services):
            async def async_call(self, *args, **kwargs):
                self.calls.append(args)
                if fail_b["fail"]:
                    raise RuntimeError("transient push error")

        hass_b = types.SimpleNamespace(
            data={},
            services=ToggleServicesB(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord_b = mod.SituarenessCoordinator(
            hass_b,
            live_cfg,
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )
        root_b = _make_feat(t0, "std5103b-root", -300, kind="Alert")
        a0_b = _make_feat(t0, "std5103b-a0", -120, refs=[root_b], kind="Update")
        a0_b["properties"]["instruction"] = "Evacuate immediately to higher ground."
        c0_b = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [root_b]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c0_b),
        ):
            await coord_b._async_update_data()

        Clock.current = t0 + timedelta(seconds=30)
        fail_b["fail"] = True
        c1_b = await collector.fetch(
            Session(
                Response(
                    json.dumps(
                        {"type": "FeatureCollection", "features": [a0_b]}
                    ).encode()
                )
            ),
            ["NY"],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=c1_b),
        ):
            await coord_b._async_update_data()

        Clock.current = t0 + timedelta(seconds=60)
        ce2_b = collector.CollectedEvents([], 1, [[a0_b["id"]]], False, 1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce2_b),
        ):
            await coord_b._async_update_data()
        self.assertFalse(coord_b.outbox[0].get("migration_blocked", False))

        Clock.current = t0 + timedelta(seconds=90)
        u_diff_b = _make_feat(
            Clock.current, "std5103b-udiff", 0, refs=[a0_b], kind="Update"
        )
        u_diff_b["properties"]["instruction"] = "Move to an interior room now."
        aaa_sib_b = _make_feat(
            Clock.current, "aaa-std5103b-sib", -5, refs=[root_b], kind="Update"
        )
        aaa_sib_b["properties"]["instruction"] = (
            "Evacuate immediately to higher ground."
        )
        ce3_b = collector.CollectedEvents(
            [
                d.normalize(u_diff_b),
                d.normalize(aaa_sib_b),
                *make_cancels("s5103b", Clock.current),
            ],
            0,
            [],
            False,
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ce3_b),
        ):
            await coord_b._async_update_data()
        self.assertNotIn(aaa_sib_b["id"], coord_b.records)

    async def test_std52_01_renewal_update_does_not_mark_cancel_message_superseded(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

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
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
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

        a0 = _make_feat(t0, "std5201-a0", -120, kind="Alert")
        a0["properties"]["expires"] = (t0 + timedelta(minutes=30)).isoformat()
        a0["properties"]["ends"] = (t0 + timedelta(minutes=30)).isoformat()
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([d.normalize(a0)], 0, [], False),
            ),
        ):
            await coord._async_update_data()

        Clock.current = t0 + timedelta(seconds=30)
        c1 = _make_feat(Clock.current, "std5201-c1", -10, refs=[a0], kind="Cancel")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([d.normalize(c1)], 0, [], True),
            ),
        ):
            await coord._async_update_data()
        self.assertEqual(coord.records[c1["id"]]["state"], "quarantined")
        self.assertTrue(coord.records[c1["id"]]["cancel_message"])

        Clock.current = t0 + timedelta(seconds=60)
        u2 = _make_feat(Clock.current, "std5201-u2", -10, refs=[a0, c1], kind="Update")
        u2["properties"]["expires"] = (
            Clock.current + timedelta(minutes=30)
        ).isoformat()
        u2["properties"]["ends"] = (Clock.current + timedelta(minutes=30)).isoformat()
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([d.normalize(u2)], 0, [], False),
            ),
        ):
            await coord._async_update_data()
        self.assertNotEqual(coord.records[c1["id"]]["state"], "superseded")
        self.assertEqual(coord.records[c1["id"]]["state"], "ended_or_absent")
        self.assertTrue(coord.records[c1["id"]]["cancel_message"])

        Clock.current = t0 + timedelta(seconds=90)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([d.normalize(u2)], 0, [], False),
            ),
        ):
            await coord._async_update_data()
        self.assertEqual(coord.records[c1["id"]]["state"], "ended_or_absent")
        self.assertTrue(coord.records[c1["id"]]["cancel_message"])
