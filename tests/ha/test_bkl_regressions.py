"""Regression tests for Phase 0 backlog items BKL-001 and BKL-002."""

from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

from test_coordinator import HA_MODULES
from test_domain import PACKAGE, config, d, feature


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
        async_add_executor_job=lambda fn, *a: __import__("asyncio").to_thread(fn, *a),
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


class Bkl001Regressions(unittest.IsolatedAsyncioTestCase):
    async def test_bkl001_migration_blocked_clears_on_recovery_without_cancel_conflict(
        self,
    ):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        a_feat = _make_feat(t0, "bkl001-a", -120, kind="Alert")
        a_ev = d.normalize(a_feat)
        cfg = _live_cfg()
        fp = d.fingerprint(a_ev, d.qualify(a_ev, cfg, t0))

        records = {
            a_ev["id"]: {
                "state": "active",
                "fingerprint": fp,
                "actions": {fp: ["nyc_sample"]},
                "affected": ["nyc_sample"],
                "lineage": [a_ev["id"]],
                "cancel_message": False,
                "updated": t0.isoformat(),
            }
        }
        prior_records = {
            a_ev["id"]: {
                **records[a_ev["id"]],
                "state": "quarantined",
                "prior_state": "active",
                "reasons": ["per-feature quarantine"],
            }
        }
        outbox = [
            {
                "key": "k-a-phone",
                "incident_id": a_ev["id"],
                "fingerprint": fp,
                "kind": "phone",
                "target": "mobile_app_phone1",
                "location": None,
                "event": a_ev["event"],
                "instruction": a_ev["instruction"],
                "affected_names": ["New York City Sample"],
                "source_url": a_ev["id"],
                "created": (t0 - timedelta(seconds=60)).isoformat(),
                "attempts": 1,
                "migration_blocked": True,
            }
        ]
        _, migrated, expired_count, _ = mod._migrate_outbox_with_index(
            outbox, records, [a_ev], t0, cfg, prior_records=prior_records
        )
        self.assertEqual(expired_count, 0)
        self.assertEqual(len(migrated), 1)
        self.assertNotIn("migration_blocked", migrated[0])

    async def test_bkl001_migration_blocked_preserved_when_cancel_conflict_exists(self):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        a_feat = _make_feat(t0, "bkl001-ca", -120, kind="Alert")
        c_feat = _make_feat(t0, "bkl001-cc", -60, refs=[a_feat], kind="Cancel")
        a_ev = d.normalize(a_feat)
        c_ev = d.normalize(c_feat)
        cfg = _live_cfg()
        fp = d.fingerprint(a_ev, d.qualify(a_ev, cfg, t0))

        records = {
            a_ev["id"]: {
                "state": "active",
                "fingerprint": fp,
                "actions": {fp: ["nyc_sample"]},
                "affected": ["nyc_sample"],
                "lineage": [a_ev["id"], c_ev["id"]],
                "cancel_message": False,
                "updated": t0.isoformat(),
            },
            c_ev["id"]: {
                "state": "cancelled",
                "actions": {},
                "affected": [],
                "lineage": [c_ev["id"], a_ev["id"]],
                "cancel_message": True,
                "updated": t0.isoformat(),
            },
        }
        outbox = [
            {
                "key": "k-ca-phone",
                "incident_id": a_ev["id"],
                "fingerprint": fp,
                "kind": "phone",
                "target": "mobile_app_phone1",
                "location": None,
                "event": a_ev["event"],
                "instruction": a_ev["instruction"],
                "affected_names": ["New York City Sample"],
                "source_url": a_ev["id"],
                "created": (t0 - timedelta(seconds=60)).isoformat(),
                "attempts": 1,
                "migration_blocked": True,
            }
        ]
        _, migrated, _, _ = mod._migrate_outbox_with_index(
            outbox, records, [a_ev], t0, cfg
        )
        self.assertEqual(len(migrated), 1)
        self.assertTrue(migrated[0].get("migration_blocked"))

    async def test_bkl001_stranded_quarantine_retry_not_silently_dropped(self):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        a_feat = _make_feat(t0, "bkl001-sa", -180, kind="Alert")
        u_feat = _make_feat(t0, "bkl001-su", -60, refs=[a_feat], kind="Update")
        a_ev = d.normalize(a_feat)
        u_ev = d.normalize(u_feat)
        cfg = _live_cfg()
        fp = d.fingerprint(a_ev, d.qualify(a_ev, cfg, t0))

        records = {
            a_ev["id"]: {
                "state": "superseded",
                "fingerprint": fp,
                "actions": {fp: ["nyc_sample"]},
                "affected": ["nyc_sample"],
                "lineage": [a_ev["id"], u_ev["id"]],
                "cancel_message": False,
                "updated": t0.isoformat(),
            },
            u_ev["id"]: {
                "state": "active",
                "fingerprint": fp,
                "actions": {fp: ["nyc_sample"]},
                "affected": ["nyc_sample"],
                "lineage": [u_ev["id"], a_ev["id"]],
                "cancel_message": False,
                "updated": t0.isoformat(),
            },
        }
        prior_records = {
            a_ev["id"]: {
                **records[a_ev["id"]],
                "state": "quarantined",
                "prior_state": "active",
            }
        }
        outbox = [
            {
                "key": "k-sa-phone",
                "incident_id": a_ev["id"],
                "fingerprint": fp,
                "kind": "phone",
                "target": "mobile_app_phone1",
                "location": None,
                "event": a_ev["event"],
                "instruction": a_ev["instruction"],
                "affected_names": ["New York City Sample"],
                "source_url": a_ev["id"],
                "created": (t0 - timedelta(seconds=60)).isoformat(),
                "attempts": 1,
                "migration_blocked": True,
            }
        ]
        _, migrated, expired_count, outcomes = mod._migrate_outbox_with_index(
            outbox, records, [u_ev], t0, cfg, prior_records=prior_records
        )
        self.assertEqual(migrated, [])
        self.assertEqual(expired_count, 1)
        self.assertEqual(len(outcomes), 1)
        self.assertTrue(outcomes[0]["expired"])
        self.assertEqual(outcomes[0]["reason"], "target_removed")


class Bkl002Regressions(unittest.TestCase):
    def test_bkl002_overflow_truncation_never_collides_with_targetless_sentinel(self):
        t0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        records = {}
        # Fill 5,000 durable uncertain_targets across 50 cancel records (100 each)
        # plus one extra cancel record that will be truncated to [].
        for idx in range(51):
            cid = f"https://api.weather.gov/alerts/bkl002-c{idx:03d}"
            targets = [
                f"https://api.weather.gov/alerts/bkl002-t{idx:03d}-{j:03d}"
                for j in range(100)
            ]
            records[cid] = {
                "state": "cancelled",
                "actions": {},
                "affected": [],
                "lineage": [cid],
                "cancel_message": True,
                "cancellation_expired": False,
                "uncertain_targets": targets,
                "reasons": ["quarantined cancellation evidence"],
                "inactive_since": t0.isoformat(),
                "updated": (t0 - timedelta(seconds=idx)).isoformat(),
            }
        groups, _ = d.lineage_index(records, [])
        with self.assertRaises(d.CancellationEvidenceOverflow) as ctx:
            d._bound_records(records, [], groups, set(), set(), t0)
        bounded = ctx.exception.records
        truncated = [
            rec
            for rec in bounded.values()
            if rec.get(d.UNCERTAIN_TARGETS_TRUNCATED) is True
        ]
        self.assertTrue(truncated)
        for rec in truncated:
            self.assertIsInstance(rec["uncertain_targets"], list)
            self.assertFalse(d._targetless_cancel(rec))

        # Genuinely targetless Actual Cancel still returns True.
        genuine_targetless = {
            "state": "cancelled",
            "cancel_message": True,
            "uncertain_targets": [],
        }
        self.assertTrue(d._targetless_cancel(genuine_targetless))

    def test_bkl002_truncated_cancel_replay_does_not_escalate_to_conflicting(self):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        t_feat = _make_feat(t0, "bkl002-target", -120, kind="Alert")
        c_feat = _make_feat(t0, "bkl002-future-c", 600, refs=[t_feat], kind="Cancel")
        c_ev = d.normalize(c_feat)

        truncated_old = {
            "state": "cancelled",
            "actions": {},
            "affected": [],
            "lineage": [c_ev["id"]],
            "cancel_message": True,
            "cancellation_expired": False,
            "cap_identity": c_ev["cap_identity"],
            "cap_references": c_ev["reference_identities"],
            "uncertain_targets": [],
            d.UNCERTAIN_TARGETS_TRUNCATED: True,
            "reasons": ["quarantined cancellation evidence"],
            "updated": t0.isoformat(),
        }
        self.assertFalse(d.conflicting_prior_cancel(c_ev, truncated_old))
        self.assertFalse(mod._unrecoverable_prior_cancel_conflict(c_ev, truncated_old))

        # Malformed tombstone replay with truncated [] must stay non-conflicting.
        truncated_tombstone = {
            "state": "cancelled",
            "actions": {},
            "affected": [],
            "lineage": [c_ev["id"]],
            "cancel_message": True,
            "cancellation_expired": False,
            "uncertain_targets": [],
            d.UNCERTAIN_TARGETS_TRUNCATED: True,
            "reasons": ["quarantined cancellation evidence"],
            "updated": t0.isoformat(),
        }

        class _FakeEvents(list):
            quarantined_cancel_lineages = [[c_ev["id"], t_feat["id"]]]
            malformed_cancel_ids = {c_ev["id"]}
            quarantined_feature_ids = set()
            quarantined_lineages = []
            unrecoverable_cancel_ids = set()
            conflicting_cancellation = False
            uncertain_cancellation = False
            quarantine_ambiguous = False
            has_conflicting_cancel = False
            id_cap_overflow = False
            has_malformed_cancel = False

        _, conflicting, _, _, _ = mod._resolve_and_scan_candidates(
            {c_ev["id"]: truncated_tombstone}, _FakeEvents(), [], t0
        )
        self.assertFalse(conflicting)

    def test_bkl002_persisted_store_validation_checks_truncation_flag(self):
        mod = _load_coordinator_module()
        t0 = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        base_store = {
            "initialized": True,
            "was_live": False,
            "records": {
                "https://api.weather.gov/alerts/bkl002-store": {
                    "state": "cancelled",
                    "actions": {},
                    "affected": [],
                    "lineage": ["https://api.weather.gov/alerts/bkl002-store"],
                    "cancel_message": True,
                    "uncertain_targets": [],
                    d.UNCERTAIN_TARGETS_TRUNCATED: True,
                    "updated": t0.isoformat(),
                }
            },
            "outbox": [],
        }
        self.assertTrue(mod._valid_persisted_store(base_store))

        # Non-bool flag must be rejected.
        bad_type = {
            **base_store,
            "records": {
                "https://api.weather.gov/alerts/bkl002-store": {
                    **base_store["records"][
                        "https://api.weather.gov/alerts/bkl002-store"
                    ],
                    d.UNCERTAIN_TARGETS_TRUNCATED: "yes",
                }
            },
        }
        self.assertFalse(mod._valid_persisted_store(bad_type))

        # Truncation flag without list uncertain_targets must be rejected.
        missing_list = {
            **base_store,
            "records": {
                "https://api.weather.gov/alerts/bkl002-store": {
                    "state": "cancelled",
                    "actions": {},
                    "affected": [],
                    "lineage": ["https://api.weather.gov/alerts/bkl002-store"],
                    "cancel_message": True,
                    d.UNCERTAIN_TARGETS_TRUNCATED: True,
                    "updated": t0.isoformat(),
                }
            },
        }
        self.assertFalse(mod._valid_persisted_store(missing_list))
