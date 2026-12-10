"""Extended mocked HA boundary tests split from test_coordinator.py."""

import asyncio
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

from test_coordinator import (
    ConfigEntryNotReady,
    HA_MODULES,
    Services,
    Store,
    UpdateFailed,
    module,
)
from test_domain import PACKAGE, cohere, collector, config, d, feature


class CoordinatorBoundaryExtended(unittest.IsolatedAsyncioTestCase):
    async def test_abandoned_setup_retry_listener_dismisses_degraded_notification(self):
        import tempfile

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        dismiss_calls = []
        fake_pn = types.SimpleNamespace(
            async_create=lambda *args, **kwargs: None,
            async_dismiss=lambda hass, nid: dismiss_calls.append(nid),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        async def run_exec(fn, *args):
            return fn(*args)

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "situareness.json").write_text("{}", encoding="utf-8")
            listeners = []

            class FakeEntry:
                entry_id = "retry-abandon"
                data = {}
                state = "setup_retry"

                def async_on_state_change(self, cb):
                    listeners.append(cb)
                    return lambda: listeners.remove(cb)

            entry = FakeEntry()
            hass = types.SimpleNamespace(
                data={},
                services=Services(),
                config=types.SimpleNamespace(
                    path=lambda *p: str(Path(tmp).joinpath(*p))
                ),
                async_add_executor_job=run_exec,
            )

            class EmptyStore(Store):
                async def async_load(self):
                    return None

            class FailingCoordinator(mod.SituarenessCoordinator):
                async def async_config_entry_first_refresh(self):
                    raise ConfigEntryNotReady("NWS down")

            with (
                patch.object(mod, "Store", EmptyStore),
                patch.object(mod, "SituarenessCoordinator", FailingCoordinator),
            ):
                with self.assertRaises(ConfigEntryNotReady):
                    await mod.async_setup_entry(hass, entry)
            peer_calls = []
            listeners.append(lambda: peer_calls.append("peer"))
            self.assertEqual(len(listeners), 2)
            dismiss_calls.clear()
            entry.state = "not_loaded"
            for cb in listeners:
                cb()
            await asyncio.sleep(0)
            self.assertEqual(dismiss_calls, ["situareness_degraded"])
            self.assertEqual(peer_calls, ["peer"])
            self.assertEqual(len(listeners), 1)

    async def test_failed_platform_unload_resumes_coordinator_and_next_poll_succeeds(
        self,
    ):
        from datetime import datetime, timezone

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        notifications = {}
        fake_pn = types.SimpleNamespace(
            async_create=lambda hass, msg, title=None, notification_id=None: (
                notifications.__setitem__(
                    notification_id, {"message": msg, "title": title}
                )
            ),
            async_dismiss=lambda hass, nid: notifications.pop(nid, None),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        unload_result = False

        async def fake_unload(ent, platforms):
            if isinstance(unload_result, Exception):
                raise unload_result
            return unload_result

        entry = types.SimpleNamespace(entry_id="resume-unload", data={})
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            config_entries=types.SimpleNamespace(
                async_unload_platforms=fake_unload,
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data),
            ),
        )

        class FixedClock:
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc)

        with patch.object(mod, "datetime", FixedClock):
            coord = mod.SituarenessCoordinator(
                hass,
                config(),
                Store(),
                {
                    "records": {},
                    "outbox": [],
                    "initialized": True,
                    "was_live": True,
                    "degraded": True,
                    "degraded_reason": "journal_lost",
                    "degraded_at": "2026-11-17T10:00:00+00:00",
                    "degraded_until": "2026-11-24T10:00:00+00:00",
                },
                entry=entry,
            )
            hass.data[mod.DOMAIN] = {entry.entry_id: coord}
            self.assertIn("situareness_degraded", notifications)

            # Returning False from async_unload_platforms resumes coordinator and resyncs notification.
            self.assertFalse(await mod.async_unload_entry(hass, entry))
            self.assertFalse(coord._stopping)
            self.assertIn("situareness_degraded", notifications)
            self.assertIn(entry.entry_id, hass.data[mod.DOMAIN])

            with patch.object(mod, "fetch", return_value=[]):
                health = await coord._async_update_data()
            self.assertEqual(health["degraded_reason"], "journal_lost")

            # Raising from async_unload_platforms also resumes coordinator before re-raising.
            unload_result = RuntimeError("platform unload error")
            with self.assertRaises(RuntimeError):
                await mod.async_unload_entry(hass, entry)
            self.assertFalse(coord._stopping)
            self.assertIn("situareness_degraded", notifications)

    async def test_repeated_failed_setup_entry_deduplicates_retry_listener(self):
        import tempfile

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

        async def run_exec(fn, *args):
            return fn(*args)

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "situareness.json").write_text("{}", encoding="utf-8")
            listeners = []

            class FakeEntry:
                entry_id = "dedup-retry"
                data = {}
                state = "setup_retry"

                def async_on_state_change(self, cb):
                    listeners.append(cb)
                    return lambda: listeners.remove(cb)

            entry = FakeEntry()
            hass = types.SimpleNamespace(
                data={},
                services=Services(),
                config=types.SimpleNamespace(
                    path=lambda *p: str(Path(tmp).joinpath(*p))
                ),
                async_add_executor_job=run_exec,
            )

            class EmptyStore(Store):
                async def async_load(self):
                    return None

                async def async_remove(self):
                    pass

            class FailingCoordinator(mod.SituarenessCoordinator):
                async def async_config_entry_first_refresh(self):
                    raise ConfigEntryNotReady("NWS down")

            with (
                patch.object(mod, "Store", EmptyStore),
                patch.object(mod, "SituarenessCoordinator", FailingCoordinator),
            ):
                for _ in range(3):
                    with self.assertRaises(ConfigEntryNotReady):
                        await mod.async_setup_entry(hass, entry)
                    self.assertEqual(len(listeners), 1)
                await mod.async_remove_entry(hass, entry)
            self.assertEqual(listeners, [])

    async def test_failed_save_preserves_expired_unsent_and_last_degraded_poll(self):
        from datetime import datetime, timedelta, timezone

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

        now = datetime(2026, 11, 18, 1, 0, tzinfo=timezone.utc)

        class Clock:
            current = None

            @classmethod
            def now(cls, tz):
                return cls.current

        Clock.current = now
        cfg = config()
        cfg.update(
            live_enabled=True,
            commissioning_passed=True,
            phones=["mobile_app_0"],
            tts_entity=None,
        )
        ev = d.normalize(feature())
        ev["id"] = "https://api.weather.gov/alerts/save-fail-1"
        for key, delta in [
            ("sent", -60),
            ("effective", -60),
            ("onset", 0),
            ("expires", 1800),
            ("ends", 1800),
        ]:
            ev[key] = (now + timedelta(seconds=delta)).isoformat()
        ev = cohere(ev)
        fp = d.fingerprint(ev, d.qualify(ev, cfg, now))

        prev_poll = (now - timedelta(minutes=1)).isoformat()
        persisted = {
            "records": {
                ev["id"]: {
                    "state": "active",
                    "fingerprint": fp,
                    "actions": {fp: ["new_york_ny"]},
                    "lineage": [ev["id"]],
                    "cap_identity": ev["cap_identity"],
                    "cap_references": [],
                    "sent": ev["sent"],
                    "expires": ev["expires"],
                    "ends": ev["ends"],
                    "updated": (now - timedelta(minutes=20)).isoformat(),
                }
            },
            "outbox": [
                {
                    "key": "fail-save-item",
                    "incident_id": ev["id"],
                    "fingerprint": fp,
                    "kind": "phone",
                    "target": "mobile_app_0",
                    "location": None,
                    "affected_names": ["New York"],
                    "event": "Tornado Warning",
                    "instruction": ev["instruction"],
                    "source_url": ev["id"],
                    "attempts": 0,
                    "created": (now - timedelta(minutes=17)).isoformat(),
                }
            ],
            "initialized": True,
            "was_live": True,
            "degraded": True,
            "degraded_reason": "journal_lost",
            "degraded_at": (now - timedelta(hours=1)).isoformat(),
            "degraded_until": (now + timedelta(days=7)).isoformat(),
            "last_degraded_poll": prev_poll,
        }
        store = Store()
        store.fail = True
        coord = mod.SituarenessCoordinator(
            types.SimpleNamespace(data={}, services=Services()), cfg, store, persisted
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[ev]),
        ):
            with self.assertRaises(UpdateFailed):
                await coord._async_update_data()
        # Neither expired_unsent nor last_degraded_poll changed when _save failed.
        self.assertEqual(coord.expired_unsent, 0)
        self.assertEqual(coord.last_degraded_poll, prev_poll)

        # Succeeding retry poll advances last_degraded_poll cleanly and counts item once.
        store.fail = False
        Clock.current = now + timedelta(minutes=1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[ev]),
        ):
            health = await coord._async_update_data()
        self.assertEqual(health["expired_unsent"], 1)
        self.assertEqual(coord.expired_unsent, 1)
        self.assertEqual(coord.last_degraded_poll, Clock.current.isoformat())

    async def test_third_failed_delivery_attempt_latches_exhausted_expired_unsent(self):
        from datetime import datetime, timedelta, timezone

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        notifications = {}
        fake_pn = types.SimpleNamespace(
            async_create=lambda hass, msg, title=None, notification_id=None: (
                notifications.__setitem__(
                    notification_id, {"message": msg, "title": title}
                )
            ),
            async_dismiss=lambda hass, nid: notifications.pop(nid, None),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        now = datetime(2026, 11, 18, 2, 0, tzinfo=timezone.utc)

        class FixedClock:
            @classmethod
            def now(cls, tz):
                return now

        cfg = config()
        cfg.update(
            live_enabled=True,
            commissioning_passed=True,
            phones=["mobile_app_0"],
            tts_entity=None,
        )
        ev = d.normalize(feature())
        ev["id"] = "https://api.weather.gov/alerts/exhaust-3"
        for key, delta in [
            ("sent", -60),
            ("effective", -60),
            ("onset", 0),
            ("expires", 1800),
            ("ends", 1800),
        ]:
            ev[key] = (now + timedelta(seconds=delta)).isoformat()
        ev = cohere(ev)
        fp = d.fingerprint(ev, d.qualify(ev, cfg, now))

        class FailingServices:
            async def async_call(self, *args, **kwargs):
                raise OSError("channel down")

        persisted = {
            "records": {
                ev["id"]: {
                    "state": "active",
                    "fingerprint": fp,
                    "actions": {fp: ["new_york_ny"]},
                    "lineage": [ev["id"]],
                    "cap_identity": ev["cap_identity"],
                    "cap_references": [],
                    "sent": ev["sent"],
                    "expires": ev["expires"],
                    "ends": ev["ends"],
                    "updated": now.isoformat(),
                }
            },
            "outbox": [
                {
                    "key": "exhaust-item-1",
                    "incident_id": ev["id"],
                    "fingerprint": fp,
                    "kind": "phone",
                    "target": "mobile_app_0",
                    "location": None,
                    "affected_names": ["New York"],
                    "event": "Tornado Warning",
                    "instruction": ev["instruction"],
                    "source_url": ev["id"],
                    "attempts": 2,
                    "created": (now - timedelta(minutes=2)).isoformat(),
                }
            ],
            "initialized": True,
            "was_live": True,
        }
        store = Store()
        coord = mod.SituarenessCoordinator(
            types.SimpleNamespace(data={}, services=FailingServices()),
            cfg,
            store,
            persisted,
        )
        with (
            patch.object(mod, "datetime", FixedClock),
            patch.object(mod, "fetch", return_value=[ev]),
        ):
            health = await coord._async_update_data()

        self.assertEqual(coord.outbox, [])
        self.assertEqual(health["delivery_attempts"], 1)
        self.assertEqual(health["delivery_failures"], 1)
        self.assertEqual(health["expired_unsent"], 1)
        self.assertTrue(health["partial"])
        self.assertEqual(store.saved[-1]["expired_unsent_reasons"], ["exhausted"])
        expired_outs = [o for o in store.saved[-1]["outcomes"] if o.get("expired")]
        self.assertEqual(len(expired_outs), 1)
        self.assertEqual(expired_outs[0]["reason"], "exhausted")
        self.assertEqual(expired_outs[0]["attempt"], 3)
        self.assertIn(
            "exhausted all 3 delivery attempts (MAX_ATTEMPTS = 3)",
            notifications["situareness_degraded"]["message"],
        )

    async def test_merge_consumed_acks_sorts_chronologically(self):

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

        t0 = "2026-11-17T08:00:00+00:00"
        t1 = "2026-11-17T09:00:00+00:00"
        t2 = "2026-11-17T10:00:00+00:00"
        self.assertEqual(mod._merge_consumed_acks([t2, t1], [t0]), [t0, t1, t2])

        entry = types.SimpleNamespace(
            entry_id="ack-order",
            data={"acknowledged_degraded_at": t0, "consumed_acknowledgements": [t0]},
        )
        coord = mod.SituarenessCoordinator(
            types.SimpleNamespace(
                data={},
                services=Services(),
                config_entries=types.SimpleNamespace(
                    async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
                ),
            ),
            config(),
            Store(),
            {"records": {}, "acknowledged_degraded_at": t2},
            entry=entry,
        )
        self.assertEqual(coord.acknowledged_degraded_at, t2)
        self.assertEqual(coord.consumed_acknowledgements, [t0, t2])

    async def test_save_skips_disk_verify_when_hass_stopping(self):
        import tempfile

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

        stopping_state = types.SimpleNamespace(name="stopping", value="STOPPING")

        with tempfile.TemporaryDirectory() as tmp:
            store_file = Path(tmp) / "situareness.deferred"

            class DeferredStore:
                path = store_file

                async def async_save(self, data):
                    # Emulates HA Store.async_save deferring writes to final_write during shutdown.
                    return None

            async def run_exec(fn, *args):
                return await asyncio.to_thread(fn, *args)

            hass = types.SimpleNamespace(
                state=stopping_state,
                data={},
                services=Services(),
                async_add_executor_job=run_exec,
            )
            coord = mod.SituarenessCoordinator(
                hass,
                config(),
                DeferredStore(),
                {},
            )
            await coord._save({"id-1": {"state": "ineligible"}}, [], [])
            self.assertIn("id-1", coord.records)

            hass.state = types.SimpleNamespace(name="running", value="RUNNING")
            with self.assertRaises(OSError):
                await coord._save({"id-2": {"state": "ineligible"}}, [], [])

    async def test_setup_entry_cleans_data_and_notification_when_forward_fails(self):
        import tempfile

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        notifications = {}
        dismiss_calls = []
        fake_pn = types.SimpleNamespace(
            async_create=lambda hass, msg, title=None, notification_id=None: (
                notifications.__setitem__(
                    notification_id, {"message": msg, "title": title}
                )
            ),
            async_dismiss=lambda hass, nid: (
                dismiss_calls.append(nid),
                notifications.pop(nid, None),
            ),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        async def run_exec(fn, *args):
            return await asyncio.to_thread(fn, *args)

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "situareness.json").write_text("{}", encoding="utf-8")

            class ForwardFailEntries:
                def async_update_entry(self, ent, data=None):
                    ent.data = data

                async def async_forward_entry_setups(self, ent, platforms):
                    raise RuntimeError("platform setup boom")

            class DegradedFirstRefreshCoordinator(mod.SituarenessCoordinator):
                async def async_config_entry_first_refresh(self):
                    self.data = await self._update_once()

            listeners = []
            entry = types.SimpleNamespace(
                entry_id="fwd-fail",
                data={"journal_initialized": True},
                state="setup_error",
                async_on_state_change=lambda cb: (
                    listeners.append(cb),
                    lambda: listeners.remove(cb),
                )[-1],
            )
            hass = types.SimpleNamespace(
                data={},
                services=Services(),
                config=types.SimpleNamespace(
                    path=lambda *p: str(Path(tmp).joinpath(*p))
                ),
                config_entries=ForwardFailEntries(),
                async_add_executor_job=run_exec,
            )

            class EmptyStore(Store):
                async def async_load(self):
                    return None

            with (
                patch.object(mod, "Store", EmptyStore),
                patch.object(
                    mod, "SituarenessCoordinator", DegradedFirstRefreshCoordinator
                ),
                patch.object(
                    mod,
                    "fetch",
                    return_value=collector.CollectedEvents([], 0, set(), False),
                ),
                self.assertRaisesRegex(RuntimeError, "platform setup boom"),
            ):
                await mod.async_setup_entry(hass, entry)

            self.assertNotIn(entry.entry_id, hass.data.get(mod.DOMAIN, {}))
            self.assertNotIn("situareness_degraded", notifications)
            self.assertGreaterEqual(len(dismiss_calls), 1)
            for cb in list(listeners):
                cb()
            await asyncio.sleep(0)
            self.assertEqual(listeners, [])

    async def test_compute_expired_unsent_resets_elapsed_prior_window(self):
        from datetime import datetime, timezone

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

        old_at = datetime(2026, 11, 1, 0, 0, tzinfo=timezone.utc)
        now = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)
        persisted = {
            "records": {},
            "outbox": [],
            "expired_unsent": 4,
            "expired_unsent_at": old_at.isoformat(),
            "expired_unsent_until": (old_at + mod.MAX_ACCEPTANCE_AGE).isoformat(),
            "expired_unsent_reasons": ["target_removed"],
        }
        coord = mod.SituarenessCoordinator(
            types.SimpleNamespace(data={}, services=Services()),
            config(),
            Store(),
            persisted,
        )
        # Preserve the elapsed window directly to test poll_expired > 0 right after outage recovery.
        coord.expired_unsent = 4
        coord.expired_unsent_at = old_at.isoformat()
        coord.expired_unsent_until = (old_at + mod.MAX_ACCEPTANCE_AGE).isoformat()
        coord.expired_unsent_reasons = ["target_removed"]

        count, new_at, new_until, reasons, ack_rej = coord._compute_expired_unsent(
            1, now, outcomes=[{"expired": True, "reason": "age"}]
        )
        self.assertEqual(count, 1)
        self.assertEqual(new_at, now.isoformat())
        self.assertEqual(new_until, (now + mod.MAX_ACCEPTANCE_AGE).isoformat())
        self.assertEqual(reasons, ["age"])
        self.assertFalse(ack_rej)

    async def test_failed_platform_unload_restores_quarantine_ambiguous_notice(self):

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        notifications = {}
        fake_pn = types.SimpleNamespace(
            async_create=lambda hass, msg, title=None, notification_id=None: (
                notifications.__setitem__(
                    notification_id, {"message": msg, "title": title}
                )
            ),
            async_dismiss=lambda hass, nid: notifications.pop(nid, None),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        async def run_exec(fn, *args):
            return await asyncio.to_thread(fn, *args)

        async def fail_unload(entry, platforms):
            return False

        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            config_entries=types.SimpleNamespace(async_unload_platforms=fail_unload),
            async_add_executor_job=run_exec,
        )
        coord = mod.SituarenessCoordinator(hass, config(), Store(), {})
        entry = types.SimpleNamespace(entry_id="resume-qa")
        hass.data.setdefault(mod.DOMAIN, {})[entry.entry_id] = coord

        ambiguous_batch = collector.CollectedEvents([], 1, set(), True, source_count=1)
        with patch.object(mod, "fetch", return_value=ambiguous_batch):
            health = await coord._async_update_data()

        self.assertTrue(health["quarantine_ambiguous"])
        self.assertEqual(
            notifications["situareness_degraded"]["title"],
            "Situareness alert scope ambiguous",
        )
        self.assertFalse(await mod.async_unload_entry(hass, entry))
        self.assertIn(entry.entry_id, hass.data[mod.DOMAIN])
        self.assertEqual(
            notifications["situareness_degraded"]["title"],
            "Situareness alert scope ambiguous",
        )

    async def test_shadow_notification_qualification_and_overflow_record_isolation(
        self,
    ):
        from datetime import datetime, timezone

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        notifications = {}
        fake_pn = types.SimpleNamespace(
            async_create=lambda hass, msg, title=None, notification_id=None: (
                notifications.__setitem__(
                    notification_id, {"message": msg, "title": title}
                )
            ),
            async_dismiss=lambda hass, nid: notifications.pop(nid, None),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        shadow_cfg = config()
        live_cfg = {**shadow_cfg, "live_enabled": True, "commissioning_passed": True}
        hass = types.SimpleNamespace(data={}, services=Services())

        now_iso = datetime.now(timezone.utc).isoformat()
        for cfg_variant, expect_shadow in ((shadow_cfg, True), (live_cfg, False)):
            notifications.clear()
            coord_qa = mod.SituarenessCoordinator(hass, cfg_variant, Store(), {})
            coord_qa._sync_degraded_notification(quarantine_ambiguous=True)
            qa_msg = notifications["situareness_degraded"]["message"]
            self.assertEqual(
                "Shadow mode: live output is disabled." in qa_msg, expect_shadow
            )

            notifications.clear()
            mod.SituarenessCoordinator(
                hass,
                cfg_variant,
                Store(),
                {"records": {}, "expired_unsent": 1, "expired_unsent_at": now_iso},
            )
            exp_msg = notifications["situareness_degraded"]["message"]
            self.assertEqual(
                "Shadow mode: live output is disabled." in exp_msg, expect_shadow
            )

            notifications.clear()
            mod.SituarenessCoordinator(
                hass,
                {**cfg_variant, "acknowledge_degraded_at": "invalid"},
                Store(),
                {"records": {}},
            )
            rej_msg = notifications["situareness_degraded"]["message"]
            self.assertEqual(
                "Shadow mode: live output is disabled." in rej_msg, expect_shadow
            )

        # Fallback records=None on CancellationEvidenceOverflow must not mutate self.records in place.
        class FailingStore(Store):
            async def async_save(self, value):
                raise OSError("disk full")

        async def run_exec(fn, *args):
            return await asyncio.to_thread(fn, *args)

        hass_fail = types.SimpleNamespace(
            data={}, services=Services(), async_add_executor_job=run_exec
        )
        initial_rec = {
            "https://api.weather.gov/alerts/a1": {
                "state": "active",
                "actions": {"fp1": ["new_york_ny"]},
                "updated": now_iso,
            }
        }
        coord_iso = mod.SituarenessCoordinator(
            hass_fail, live_cfg, FailingStore(), {"records": initial_rec}
        )
        original_actions = dict(
            coord_iso.records["https://api.weather.gov/alerts/a1"]["actions"]
        )
        overflow_plans = [
            {
                "id": "https://api.weather.gov/alerts/a1",
                "fingerprint": "fp1",
                "event": "Tornado Warning",
                "instruction": "Take shelter immediately",
                "affected_names": ["New York"],
                "new_items": [],
            }
        ]
        overflow_err = d.CancellationEvidenceOverflow(
            "overflow", records=None, plans=overflow_plans
        )
        with (
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([], 0, set(), False),
            ),
            patch.object(mod, "reconcile", side_effect=overflow_err),
            self.assertRaises(UpdateFailed),
        ):
            await coord_iso._async_update_data()
        self.assertEqual(
            coord_iso.records["https://api.weather.gov/alerts/a1"]["actions"],
            original_actions,
        )
        self.assertFalse(coord_iso.degraded)
        self.assertIsNone(coord_iso.degraded_reason)
        self.assertIsNone(coord_iso.degraded_at)
        self.assertIsNone(coord_iso.degraded_until)

    async def test_store_verification_stopped_overflow_and_tz_outbox_merge(self):
        import json
        import tempfile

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

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "situareness.test"
            p.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "data": {"save_id": "abc123", "padding": "x" * 6000},
                        "trailing": "y" * 6000,
                    }
                ),
                encoding="utf-8",
            )
            mod._verify_store_save(p, "abc123")
            with self.assertRaises(OSError):
                mod._verify_store_save(p, "wrong")
            p.write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(OSError):
                mod._verify_store_save(p, "abc123")

        # F1: quarantine_ambiguous on first live poll must preserve was_live=False so shadow alerts activate when clean.
        # SIT-01 & SIT-02: ack_rejected triggers when cleared reason recurs under higher-precedence reason,
        # and journal_lost + concurrent overflow reports concurrent-overflow guidance.
        from datetime import datetime, timedelta, timezone

        now_real = datetime.now(timezone.utc)
        live_cfg = {**config(), "live_enabled": True, "commissioning_passed": True}
        ev_raw = feature()
        ev_raw["properties"]["sent"] = (now_real - timedelta(minutes=2)).isoformat()
        ev_raw["properties"]["effective"] = (
            now_real - timedelta(minutes=2)
        ).isoformat()
        ev_raw["properties"]["expires"] = (now_real + timedelta(hours=1)).isoformat()
        ev_raw["properties"]["ends"] = (now_real + timedelta(hours=1)).isoformat()
        ev = d.normalize(ev_raw)
        self.assertTrue(d.qualify(ev, live_cfg, now_real)["qualifies"])
        fp = d.fingerprint(ev, d.qualify(ev, live_cfg, now_real))
        shadow_rec = {
            ev["id"]: {
                "state": "active",
                "fingerprint": fp,
                "lineage": [ev["id"]],
                "actions": {fp: ["new_york_ny"]},
                "updated": (now_real - timedelta(minutes=1)).isoformat(),
            }
        }
        hass_live = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        coord_amb = mod.SituarenessCoordinator(
            hass_live,
            live_cfg,
            Store(),
            {"records": shadow_rec, "initialized": True, "was_live": False},
        )
        with patch.object(
            mod,
            "fetch",
            return_value=collector.CollectedEvents([ev], 1, set(), True),
        ):
            await coord_amb._async_update_data()
        self.assertFalse(coord_amb.was_live)
        with patch.object(
            mod,
            "fetch",
            return_value=collector.CollectedEvents([ev], 1, set(), False),
        ):
            h_clean = await coord_amb._async_update_data()
        self.assertTrue(coord_amb.was_live)
        self.assertEqual(h_clean["planned_count"], 1)

        notes_r30 = {}
        fake_pn_r30 = types.SimpleNamespace(
            async_create=lambda h, msg, title=None, notification_id=None: (
                notes_r30.__setitem__(notification_id, msg)
            ),
            async_dismiss=lambda h, nid: notes_r30.pop(nid, None),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn_r30
                ),
                "homeassistant.components.persistent_notification": fake_pn_r30,
            },
        ):
            spec.loader.exec_module(mod)
        hass_r30 = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        ack_time = (now_real - timedelta(seconds=10)).isoformat()
        deg_at = (now_real - timedelta(minutes=10)).isoformat()
        deg_until = (now_real + timedelta(days=7)).isoformat()
        coord_sit01 = mod.SituarenessCoordinator(
            hass_r30,
            {**live_cfg, "acknowledge_degraded_at": ack_time},
            Store(),
            {
                "degraded": True,
                "degraded_reason": "cancellation_evidence_overflow",
                "degraded_at": deg_at,
                "degraded_until": deg_until,
                "records": shadow_rec,
                "initialized": True,
            },
        )
        with (
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([], 0, set(), False),
            ),
            patch.object(
                mod,
                "_resolve_and_scan_candidates",
                return_value=([], False, False, True, False),
            ),
            patch.object(
                mod,
                "reconcile",
                side_effect=d.CancellationEvidenceOverflow(
                    "overflow", records=shadow_rec
                ),
            ),
        ):
            await coord_sit01._async_update_data()
        self.assertTrue(coord_sit01.acknowledge_rejected)
        self.assertEqual(coord_sit01.degraded_reason, "malformed_cancellation")

        notes_r30.clear()
        coord_sit02 = mod.SituarenessCoordinator(
            hass_r30,
            live_cfg,
            Store(),
            {
                "degraded": True,
                "degraded_reason": "journal_lost",
                "degraded_at": deg_at,
                "degraded_until": deg_until,
                "records": {},
                "initialized": True,
            },
        )
        with (
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([], 0, set(), False),
            ),
            patch.object(
                mod,
                "reconcile",
                side_effect=d.CancellationEvidenceOverflow(
                    "overflow", records=shadow_rec
                ),
            ),
        ):
            await coord_sit02._async_update_data()
        self.assertIn(
            "protected history fits within 1,000 records",
            notes_r30["situareness_degraded"],
        )

        now_dt = d.timestamp("2026-06-01T16:00:00+00:00")
        cfg = config()
        hass = types.SimpleNamespace(data={}, services=Services())
        coord = mod.SituarenessCoordinator(
            hass,
            cfg,
            Store(),
            {
                "degraded": True,
                "degraded_reason": "outbox_overflow",
                "degraded_at": "2026-06-01T15:00:00+00:00",
                "degraded_until": "2026-06-01T15:15:00+00:00",
                "outbox": [
                    {
                        "key": "k1",
                        "incident_id": "https://api.weather.gov/alerts/a1",
                        "event": "Tornado Warning",
                        "fingerprint": "fp1",
                        "target": "phone:p1",
                        "kind": "phone",
                        "location": None,
                        "source_url": "https://api.weather.gov/alerts/a1",
                        "created": "2026-06-01T15:00:00+00:00",
                        "attempts": 0,
                        "instruction": "Take shelter immediately",
                        "affected_names": ["New York"],
                    }
                ],
                "records": {
                    "https://api.weather.gov/alerts/a1": {
                        "state": "active",
                        "actions": {"fp1": ["new_york_ny"]},
                        "updated": "2026-06-01T15:00:00+00:00",
                    }
                },
            },
        )
        with patch.object(
            mod, "_count_deliverable", side_effect=AssertionError("must not scan")
        ):
            stopped = coord._stopped_health()
        self.assertEqual(stopped["deliverable_count"], 0)
        self.assertEqual(stopped["degraded_reason"], "outbox_overflow")

        records = {
            "https://api.weather.gov/alerts/a1": {
                "state": "active",
                "fingerprint": "fp1",
                "lineage": ["https://api.weather.gov/alerts/a1"],
                "actions": {"fp1": ["new_york_ny"]},
                "updated": "2026-06-01T15:00:00+00:00",
            }
        }
        item_edt = {
            "key": "k-edt",
            "incident_id": "https://api.weather.gov/alerts/a1",
            "event": "Tornado Warning",
            "fingerprint": "fp1",
            "target": cfg["phones"][0],
            "kind": "phone",
            "location": None,
            "source_url": "https://api.weather.gov/alerts/a1",
            "created": "2026-06-01T11:56:00-04:00",
            "attempts": 1,
            "instruction": "Take shelter immediately",
            "affected_names": ["New York"],
        }
        item_utc = {
            **item_edt,
            "key": "k-utc",
            "created": "2026-06-01T15:55:00+00:00",
            "attempts": 2,
        }
        candidate_events = [
            {
                "id": "https://api.weather.gov/alerts/a1",
                "lineage": ["https://api.weather.gov/alerts/a1"],
                "event": "Tornado Warning",
                "instruction": "Take shelter immediately",
                "fingerprint": "fp1",
                "affected": ["new_york_ny"],
                "affected_names": ["New York"],
                "url": "https://api.weather.gov/alerts/a1",
            }
        ]
        live_cfg = {**cfg, "live_enabled": True, "commissioning_passed": True}
        _, merged, _, _ = mod._migrate_outbox_with_index(
            [item_edt, item_utc], records, candidate_events, now_dt, live_cfg
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["created"], "2026-06-01T15:55:00+00:00")
        self.assertEqual(merged[0]["attempts"], 2)

        # SIT-M1: cancelled incident outbox item emits {"expired": True, "reason": "cancelled"} outcome & count.
        can_records = {
            "https://api.weather.gov/alerts/a1": {
                "state": "cancelled",
                "fingerprint": "fp1",
                "lineage": ["https://api.weather.gov/alerts/a1"],
                "actions": {"fp1": ["new_york_ny"]},
                "updated": "2026-06-01T15:56:00+00:00",
            }
        }
        _, kept_can, exp_can_count, exp_can_outcomes = mod._migrate_outbox_with_index(
            [item_utc], can_records, [], now_dt, live_cfg
        )
        self.assertEqual(kept_can, [])
        self.assertEqual(exp_can_count, 1)
        self.assertEqual(len(exp_can_outcomes), 1)
        self.assertTrue(exp_can_outcomes[0]["expired"])
        self.assertEqual(exp_can_outcomes[0]["reason"], "cancelled")

        # SIT-R03: non-degraded _stopped_health reports persisted cancellation_uncertain & quarantined_count.
        coord_unc = mod.SituarenessCoordinator(
            hass_r30,
            live_cfg,
            Store(),
            {
                "initialized": True,
                "records": {
                    "https://api.weather.gov/alerts/u1": {
                        "state": "quarantined",
                        "reasons": ["cancellation scope uncertain"],
                        "updated": deg_at,
                    }
                },
            },
        )
        stopped_unc = coord_unc._stopped_health()
        self.assertTrue(stopped_unc["cancellation_uncertain"])
        self.assertEqual(stopped_unc["quarantined_count"], 1)
        self.assertTrue(stopped_unc["partial"])

        # SIT-R02: _queue_outbox_plans continues first-fit for smaller later plans after a larger plan overflows.
        existing_outbox = [
            {
                "key": f"existing-{i}",
                "incident_id": "https://api.weather.gov/alerts/e0",
                "fingerprint": f"fp-e-{i}",
                "kind": "phone",
                "target": cfg["phones"][0],
                "location": None,
                "source_url": "https://api.weather.gov/alerts/e0",
                "created": now_real.isoformat(),
                "attempts": 0,
                "instruction": "Take shelter",
                "affected_names": ["New York"],
            }
            for i in range(4998)
        ]
        p_big = {
            "id": "https://api.weather.gov/alerts/big",
            "fingerprint": "fp-big",
            "event": "Tornado Warning",
            "instruction": "Take shelter",
            "affected": ["new_york_ny"],
            "phones": ["p1", "p2", "p3"],
        }
        p_small = {
            "id": "https://api.weather.gov/alerts/small",
            "fingerprint": "fp-small",
            "event": "Tornado Warning",
            "instruction": "Take shelter",
            "affected": ["new_york_ny"],
            "phones": ["p1", "p2"],
        }
        planned_items = [
            (
                p_big,
                [
                    (
                        {
                            "key": f"big-{j}",
                            "incident_id": p_big["id"],
                            "fingerprint": "fp-big",
                            "kind": "phone",
                            "target": f"p{j}",
                            "location": None,
                            "source_url": p_big["id"],
                            "created": now_real.isoformat(),
                            "attempts": 0,
                            "instruction": "Take shelter",
                            "affected_names": ["New York"],
                        },
                        ("g1", "fp-big", "phone", f"p{j}", None),
                    )
                    for j in range(3)
                ],
            ),
            (
                p_small,
                [
                    (
                        {
                            "key": f"small-{j}",
                            "incident_id": p_small["id"],
                            "fingerprint": "fp-small",
                            "kind": "phone",
                            "target": f"p{j}",
                            "location": None,
                            "source_url": p_small["id"],
                            "created": now_real.isoformat(),
                            "attempts": 0,
                            "instruction": "Take shelter",
                            "affected_names": ["New York"],
                        },
                        ("g2", "fp-small", "phone", f"p{j}", None),
                    )
                    for j in range(2)
                ],
            ),
        ]
        with patch.object(
            mod,
            "_build_planned_items",
            return_value=(set(), planned_items, 5003, {}),
        ):
            out_q, ov_q, drop_q, _, _, _, _ = await coord_unc._queue_outbox_plans(
                dict(coord_unc.records),
                [p_big, p_small],
                existing_outbox,
                [],
                {},
                now_real,
            )
        self.assertTrue(ov_q)
        self.assertEqual(len(out_q), 5000)
        self.assertEqual(drop_q, [p_big])

        # HA-01 & SPEC-L1: post-stop _async_update_data returns stopped health without raising UpdateFailed,
        # and snapshots expose expired_unsent_at / expired_unsent_until.
        coord_unc.data = None
        await coord_unc.async_stop()
        post_stop = await coord_unc._async_update_data()
        self.assertIn("expired_unsent_at", post_stop)
        self.assertIn("expired_unsent_until", post_stop)
        self.assertTrue(post_stop["cancellation_uncertain"])

        notes_r30.clear()
        mod.SituarenessCoordinator(
            hass_r30,
            live_cfg,
            Store(),
            "not-a-dict",
        )
        self.assertIn("journal_lost", notes_r30["situareness_degraded"])
        self.assertIn("tombstones", notes_r30["situareness_degraded"])

    async def test_outbox_overflow_reload_does_not_freeze_age_and_exposes_reasons(self):
        from datetime import datetime, timedelta, timezone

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

        now_real = datetime.now(timezone.utc)
        live_cfg = {**config(), "live_enabled": True, "commissioning_passed": True}
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        ev_raw = feature()
        ev_raw["properties"]["sent"] = (now_real - timedelta(minutes=25)).isoformat()
        ev_raw["properties"]["effective"] = (
            now_real - timedelta(minutes=25)
        ).isoformat()
        ev_raw["properties"]["expires"] = (now_real + timedelta(hours=1)).isoformat()
        ev_raw["properties"]["ends"] = (now_real + timedelta(hours=1)).isoformat()
        ev = d.normalize(ev_raw)
        fp = d.fingerprint(ev, d.qualify(ev, live_cfg, now_real))
        coord = mod.SituarenessCoordinator(
            hass,
            live_cfg,
            Store(),
            {
                "initialized": True,
                "was_live": True,
                "degraded": True,
                "degraded_reason": "outbox_overflow",
                "degraded_at": (now_real - timedelta(minutes=20)).isoformat(),
                "degraded_until": (now_real - timedelta(minutes=5)).isoformat(),
                "last_degraded_poll": None,
                "records": {
                    ev["id"]: {
                        "state": "active",
                        "fingerprint": fp,
                        "lineage": [ev["id"]],
                        "actions": {fp: ["new_york_ny"]},
                        "updated": (now_real - timedelta(minutes=20)).isoformat(),
                    }
                },
                "outbox": [
                    {
                        "key": "k-old",
                        "incident_id": ev["id"],
                        "event": "Tornado Warning",
                        "fingerprint": fp,
                        "target": live_cfg["phones"][0],
                        "kind": "phone",
                        "location": None,
                        "source_url": ev["id"],
                        "created": (now_real - timedelta(minutes=21)).isoformat(),
                        "attempts": 0,
                        "instruction": "Take shelter immediately",
                        "affected_names": ["New York"],
                    }
                ],
            },
        )
        self.assertIsNone(coord.last_degraded_poll)
        self.assertIn("expired_unsent_reasons", coord._stopped_health())
        with patch.object(
            mod,
            "fetch",
            return_value=collector.CollectedEvents([ev], 1, set(), False),
        ):
            health = await coord._async_update_data()
        self.assertEqual(health["expired_unsent"], 1)
        self.assertEqual(health["expired_unsent_reasons"], ["age"])
        self.assertEqual(health["delivery_attempts"], 0)

    async def test_pre_drain_save_clears_expired_degraded_state_and_freeze_anchor(self):
        from datetime import datetime, timedelta, timezone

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

        now_real = datetime.now(timezone.utc)
        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": [f"mobile_app_{i}" for i in range(125)],
            "tts_entity": None,
        }

        class CaptureStore(Store):
            def __init__(self):
                super().__init__()
                self.saved_payloads = []

            async def async_save(self, data):
                self.saved_payloads.append(dict(data))
                await super().async_save(data)

        cap_store = CaptureStore()
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        q_evs = []
        q_fps = []
        records = {}
        for j in range(40):
            q_raw = feature()
            q_raw["id"] = f"https://api.weather.gov/alerts/pre-q-{j}"
            q_raw["properties"]["id"] = f"pre-q-{j}"
            q_raw["properties"]["instruction"] = f"Take shelter for zone {j}."
            q_raw["properties"]["sent"] = (now_real - timedelta(minutes=2)).isoformat()
            q_raw["properties"]["effective"] = q_raw["properties"]["sent"]
            q_raw["properties"]["expires"] = (now_real + timedelta(hours=1)).isoformat()
            q_raw["properties"]["ends"] = (now_real + timedelta(hours=1)).isoformat()
            q_ev = d.normalize(q_raw)
            q_fp = d.fingerprint(q_ev, d.qualify(q_ev, live_cfg, now_real))
            q_evs.append(q_ev)
            q_fps.append(q_fp)
            records[q_ev["id"]] = {
                "state": "active",
                "fingerprint": q_fp,
                "lineage": [q_ev["id"]],
                "actions": {q_fp: ["new_york_ny"]},
                "updated": (now_real - timedelta(minutes=5)).isoformat(),
            }

        ev_raw = feature()
        ev_raw["id"] = "https://api.weather.gov/alerts/pre-new"
        ev_raw["properties"]["id"] = "pre-new"
        ev_raw["properties"]["instruction"] = "Take shelter in interior room now."
        ev_raw["properties"]["sent"] = (now_real - timedelta(minutes=1)).isoformat()
        ev_raw["properties"]["effective"] = ev_raw["properties"]["sent"]
        ev_raw["properties"]["expires"] = (now_real + timedelta(hours=1)).isoformat()
        ev_raw["properties"]["ends"] = (now_real + timedelta(hours=1)).isoformat()
        ev = d.normalize(ev_raw)
        coord = mod.SituarenessCoordinator(
            hass,
            live_cfg,
            cap_store,
            {
                "initialized": True,
                "was_live": True,
                "degraded": True,
                "degraded_reason": "journal_lost",
                "degraded_at": (now_real - timedelta(days=8)).isoformat(),
                "degraded_until": (now_real - timedelta(minutes=1)).isoformat(),
                "last_degraded_poll": (now_real - timedelta(minutes=5)).isoformat(),
                "records": records,
                "outbox": [
                    {
                        "key": f"q-{i}",
                        "incident_id": q_evs[i // 125]["id"],
                        "event": "Tornado Warning",
                        "fingerprint": q_fps[i // 125],
                        "target": f"mobile_app_{i % 125}",
                        "kind": "phone",
                        "location": None,
                        "source_url": q_evs[i // 125]["id"],
                        "created": (now_real - timedelta(minutes=10)).isoformat(),
                        "attempts": 0,
                        "instruction": q_evs[i // 125]["instruction"],
                        "affected_names": ["New York"],
                    }
                    for i in range(5000)
                ],
            },
        )
        coord.acknowledge_rejected = True
        with patch.object(
            mod,
            "fetch",
            return_value=collector.CollectedEvents([*q_evs, ev], 41, set(), False),
        ):
            health = await coord._async_update_data()
        pre_drain_payload = cap_store.saved_payloads[0]
        self.assertFalse(pre_drain_payload["degraded"])
        self.assertIsNone(pre_drain_payload["last_degraded_poll"])
        self.assertFalse(health["acknowledge_rejected"])
        self.assertEqual(health["degraded_reason"], "outbox_overflow")

    async def test_activate_outbox_overflow_strips_shadow_inactive_predecessor_actions(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        now_real = datetime.now(timezone.utc)
        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": [f"mobile_app_{i}" for i in range(125)],
            "tts_entity": None,
        }
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        q_evs = []
        q_fps = []
        records = {}
        for j in range(40):
            q_raw = feature()
            q_raw["id"] = f"https://api.weather.gov/alerts/act-q-{j}"
            q_raw["properties"]["id"] = f"act-q-{j}"
            q_raw["properties"]["instruction"] = f"Take shelter for other area {j}."
            q_raw["properties"]["sent"] = (now_real - timedelta(minutes=3)).isoformat()
            q_raw["properties"]["effective"] = q_raw["properties"]["sent"]
            q_raw["properties"]["expires"] = (now_real + timedelta(hours=1)).isoformat()
            q_raw["properties"]["ends"] = (now_real + timedelta(hours=1)).isoformat()
            q_ev = d.normalize(q_raw)
            q_fp = d.fingerprint(q_ev, d.qualify(q_ev, live_cfg, now_real))
            q_evs.append(q_ev)
            q_fps.append(q_fp)
            records[q_ev["id"]] = {
                "state": "active",
                "fingerprint": q_fp,
                "lineage": [q_ev["id"]],
                "actions": {q_fp: ["new_york_ny"]},
                "updated": (now_real - timedelta(minutes=1)).isoformat(),
            }

        f1 = feature()
        f1["id"] = "https://api.weather.gov/alerts/act-ov-1"
        f1["properties"]["id"] = "act-ov-1"
        f1["properties"]["messageType"] = "Alert"
        f1["properties"]["sent"] = (now_real - timedelta(minutes=12)).isoformat()
        f1["properties"]["effective"] = f1["properties"]["sent"]
        f1["properties"]["expires"] = (now_real + timedelta(hours=1)).isoformat()
        f1["properties"]["ends"] = (now_real + timedelta(hours=1)).isoformat()
        a1 = d.normalize(f1)
        fp1 = d.fingerprint(a1, d.qualify(a1, live_cfg, now_real))
        f2 = feature()
        f2["id"] = "https://api.weather.gov/alerts/act-ov-2"
        f2["properties"]["id"] = "act-ov-2"
        f2["properties"]["messageType"] = "Update"
        f2["properties"]["sent"] = (now_real - timedelta(minutes=2)).isoformat()
        f2["properties"]["effective"] = f2["properties"]["sent"]
        f2["properties"]["expires"] = (now_real + timedelta(hours=1)).isoformat()
        f2["properties"]["ends"] = (now_real + timedelta(hours=1)).isoformat()
        a2 = d.normalize(f2)
        cohere(a2, a1)

        records[a1["id"]] = {
            "state": "ended_or_absent",
            "fingerprint": fp1,
            "lineage": [a1["id"]],
            "actions": {fp1: ["new_york_ny"]},
            "inactive_since": (now_real - timedelta(minutes=5)).isoformat(),
            "updated": (now_real - timedelta(minutes=5)).isoformat(),
        }
        coord = mod.SituarenessCoordinator(
            hass,
            live_cfg,
            Store(),
            {
                "initialized": True,
                "was_live": False,
                "records": records,
                "outbox": [
                    {
                        "key": f"fill-{i}",
                        "incident_id": q_evs[i // 125]["id"],
                        "event": "Tornado Warning",
                        "fingerprint": q_fps[i // 125],
                        "target": f"mobile_app_{i % 125}",
                        "kind": "phone",
                        "location": None,
                        "source_url": q_evs[i // 125]["id"],
                        "created": (now_real - timedelta(minutes=1)).isoformat(),
                        "attempts": 0,
                        "instruction": q_evs[i // 125]["instruction"],
                        "affected_names": ["New York"],
                    }
                    for i in range(5000)
                ],
            },
        )
        with patch.object(
            mod,
            "fetch",
            return_value=collector.CollectedEvents([*q_evs, a2], 41, set(), False),
        ):
            h_ov = await coord._async_update_data()
        self.assertEqual(h_ov["degraded_reason"], "outbox_overflow")
        self.assertEqual(coord.records[a1["id"]]["actions"], {})
        coord.outbox = []
        with patch.object(
            mod,
            "fetch",
            return_value=collector.CollectedEvents([*q_evs, a2], 41, set(), False),
        ):
            h_clean = await coord._async_update_data()
        self.assertEqual(h_clean["planned_count"], 1)

    async def test_corrupt_backup_cleanup_rearms_across_restart_after_unlink_failure(
        self,
    ):
        import tempfile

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

        async def run_exec(fn, *args):
            return await asyncio.to_thread(fn, *args)

        with tempfile.TemporaryDirectory() as tmp:
            storage_dir = Path(tmp) / ".storage"
            storage_dir.mkdir(parents=True, exist_ok=True)
            prefix = f"{mod.DOMAIN}.rearm-corrupt"
            corrupt_path = storage_dir / f"{prefix}.corrupt.20261119T000000"
            corrupt_path.write_text("{corrupt", encoding="utf-8")
            (storage_dir / prefix).write_text("{}", encoding="utf-8")
            (Path(tmp) / "situareness.json").write_text("{}", encoding="utf-8")

            valid_persisted = {
                "initialized": True,
                "was_live": False,
                "records": {},
                "outbox": [],
                "outcomes": [],
            }

            class ValidNonEmptyStore(Store):
                async def async_load(self):
                    return dict(valid_persisted)

            class RefreshCoordinator(mod.SituarenessCoordinator):
                async def async_config_entry_first_refresh(self):
                    self.data = await self._update_once()

            class Entries:
                def async_update_entry(self, ent, data=None):
                    ent.data = data

                async def async_forward_entry_setups(self, ent, platforms):
                    return True

            entry = types.SimpleNamespace(
                entry_id="rearm-corrupt",
                data={"journal_initialized": True},
                state="loaded",
            )
            hass = types.SimpleNamespace(
                data={},
                services=Services(),
                config=types.SimpleNamespace(
                    path=lambda *p: str(Path(tmp).joinpath(*p))
                ),
                config_entries=Entries(),
                async_add_executor_job=run_exec,
            )

            with (
                patch.object(mod, "Store", ValidNonEmptyStore),
                patch.object(mod, "SituarenessCoordinator", RefreshCoordinator),
                patch.object(
                    mod,
                    "fetch",
                    return_value=collector.CollectedEvents([], 0, set(), False),
                ),
                patch.object(mod, "_clear_corrupt_store_backups", return_value=False),
            ):
                ok = await mod.async_setup_entry(hass, entry)
            self.assertTrue(ok)
            coord = hass.data[mod.DOMAIN][entry.entry_id]
            self.assertFalse(coord.degraded)
            self.assertIsNone(coord.degraded_reason)
            self.assertTrue(coord._needs_corrupt_cleanup)
            self.assertTrue(corrupt_path.exists())

            await coord._save({}, [], [])
            self.assertFalse(coord._needs_corrupt_cleanup)
            self.assertFalse(corrupt_path.exists())

    async def test_setup_first_refresh_cancelled_dismisses_degraded_notification(self):
        import tempfile

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        notifications = {}
        dismiss_calls = []
        fake_pn = types.SimpleNamespace(
            async_create=lambda hass, msg, title=None, notification_id=None: (
                notifications.__setitem__(
                    notification_id, {"message": msg, "title": title}
                )
            ),
            async_dismiss=lambda hass, nid: (
                dismiss_calls.append(nid),
                notifications.pop(nid, None),
            ),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        async def run_exec(fn, *args):
            return await asyncio.to_thread(fn, *args)

        created = {}
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "situareness.json").write_text("{}", encoding="utf-8")

            class Entries:
                def async_update_entry(self, ent, data=None):
                    ent.data = data

            class CancelledRefreshCoordinator(mod.SituarenessCoordinator):
                async def async_config_entry_first_refresh(self):
                    created["coord"] = self
                    self._fetch_task = asyncio.create_task(asyncio.sleep(10))
                    raise asyncio.CancelledError()

            class EmptyStore(Store):
                async def async_load(self):
                    return None

            entry = types.SimpleNamespace(
                entry_id="cancel-refresh",
                data={"journal_initialized": True},
                state="not_loaded",
            )
            hass = types.SimpleNamespace(
                data={},
                services=Services(),
                config=types.SimpleNamespace(
                    path=lambda *p: str(Path(tmp).joinpath(*p))
                ),
                config_entries=Entries(),
                async_add_executor_job=run_exec,
            )

            with (
                patch.object(mod, "Store", EmptyStore),
                patch.object(
                    mod, "SituarenessCoordinator", CancelledRefreshCoordinator
                ),
                self.assertRaises(asyncio.CancelledError),
            ):
                await mod.async_setup_entry(hass, entry)

            coord = created["coord"]
            await asyncio.sleep(0)
            self.assertTrue(coord._stopping)
            self.assertTrue(coord._fetch_task.cancelled())
            self.assertNotIn("situareness_degraded", notifications)
            self.assertGreaterEqual(len(dismiss_calls), 1)

    async def test_deliver_outbox_batch_uses_post_delivery_clock_for_expired_unsent_at(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(seconds=10)

        class Clock:
            current = t0

            @classmethod
            def now(cls, tz):
                return cls.current

        class FailAdvancingServices(Services):
            async def async_call(self, *args, **kwargs):
                Clock.current = t1
                raise RuntimeError("delivery failure")

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        hass = types.SimpleNamespace(
            data={},
            services=FailAdvancingServices(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        raw = feature()
        raw["properties"]["sent"] = (t0 - timedelta(minutes=2)).isoformat()
        raw["properties"]["effective"] = raw["properties"]["sent"]
        raw["properties"]["expires"] = (t0 + timedelta(hours=1)).isoformat()
        raw["properties"]["ends"] = (t0 + timedelta(hours=1)).isoformat()
        ev = d.normalize(raw)
        fp = d.fingerprint(ev, d.qualify(ev, live_cfg, t0))
        coord = mod.SituarenessCoordinator(
            hass,
            live_cfg,
            Store(),
            {
                "initialized": True,
                "was_live": True,
                "records": {
                    ev["id"]: {
                        "state": "active",
                        "fingerprint": fp,
                        "lineage": [ev["id"]],
                        "actions": {fp: ["new_york_ny"]},
                        "updated": (t0 - timedelta(minutes=2)).isoformat(),
                    }
                },
                "outbox": [
                    {
                        "key": "exp-post-clock-0",
                        "incident_id": ev["id"],
                        "event": "Tornado Warning",
                        "fingerprint": fp,
                        "target": "mobile_app_one",
                        "kind": "phone",
                        "location": None,
                        "source_url": ev["id"],
                        "created": (t0 - timedelta(minutes=2)).isoformat(),
                        "attempts": 2,
                        "instruction": ev["instruction"],
                        "affected_names": ["New York"],
                    }
                ],
            },
        )
        with patch.object(mod, "datetime", Clock):
            attempts, failures = await coord._deliver_outbox_batch([ev], t0)
        self.assertEqual((attempts, failures), (1, 1))
        self.assertEqual(coord.expired_unsent, 1)
        self.assertEqual(coord.expired_unsent_reasons, ["exhausted"])
        self.assertEqual(coord.expired_unsent_at, t1.isoformat())
        self.assertEqual(coord.outcomes[-1]["at"], t1.isoformat())

    async def test_malformed_cancel_and_quarantine_ambiguous_freeze_retry_age_past_15m(
        self,
    ):
        from datetime import datetime, timedelta, timezone
        from test_domain import collector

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

        t0 = datetime(2026, 11, 18, 12, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                raise RuntimeError("transient delivery failure")

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        raw = feature()
        raw["id"] = "https://api.weather.gov/alerts/std01-a"
        raw["properties"]["id"] = "std01-a"
        raw["properties"]["sent"] = (t0 - timedelta(minutes=2)).isoformat()
        raw["properties"]["effective"] = raw["properties"]["sent"]
        raw["properties"]["expires"] = (t0 + timedelta(hours=2)).isoformat()
        raw["properties"]["ends"] = (t0 + timedelta(hours=2)).isoformat()
        ev = d.normalize(raw)

        store = Store()
        fail_hass = types.SimpleNamespace(
            data={},
            services=FailingServices(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        coord = mod.SituarenessCoordinator(
            fail_hass,
            live_cfg,
            store,
            {"initialized": True, "was_live": True, "records": {}},
        )

        # Poll 1 (t0): alert is active, initial delivery fails and queues retry.
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([ev], 1, set(), False),
            ),
        ):
            h1 = await coord._async_update_data()
        self.assertEqual(h1["delivery_attempts"], 1)
        self.assertEqual(h1["delivery_failures"], 1)
        self.assertEqual(len(coord.outbox), 1)
        self.assertEqual(h1["expired_unsent"], 0)

        # Poll 2 (t0 + 1m): malformed_cancellation + quarantine_ambiguous suspends alert from active.
        Clock.current = t0 + timedelta(minutes=1)
        ambig_malformed = collector.CollectedEvents(
            [ev], 2, set(), True, uncertain_cancellation=True
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ambig_malformed),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(h2["degraded_reason"], "malformed_cancellation")
        self.assertTrue(h2["quarantine_ambiguous"])
        self.assertEqual(coord.records[ev["id"]]["state"], "quarantined")
        self.assertEqual(coord.records[ev["id"]]["prior_state"], "active")
        self.assertEqual(len(coord.outbox), 1)
        self.assertEqual(h2["expired_unsent"], 0)

        # Poll 3 (t0 + 20m, >15m MAX_AGE later): still in degraded + quarantine_ambiguous hold.
        # degraded_delta must freeze retry age for suspended-from-active record.
        Clock.current = t0 + timedelta(minutes=20)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ambig_malformed),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(h3["degraded_reason"], "malformed_cancellation")
        self.assertEqual(len(coord.outbox), 1)
        self.assertEqual(h3["expired_unsent"], 0)

        # Poll 4 (t0 + 25m): recover via reload acknowledgement on clean feed; retry delivers.
        Clock.current = t0 + timedelta(minutes=25)
        ok_services = Services()
        ok_hass = types.SimpleNamespace(
            data={},
            services=ok_services,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        ack_cfg = {**live_cfg, "acknowledge_degraded_at": h3["degraded_at"]}
        with patch.object(mod, "datetime", Clock):
            recovered = mod.SituarenessCoordinator(
                ok_hass, ack_cfg, store, store.saved[-1]
            )
            with patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents([ev], 1, set(), False),
            ):
                h4 = await recovered._async_update_data()
        self.assertIsNone(h4["degraded_reason"])
        self.assertEqual(h4["expired_unsent"], 0)
        self.assertEqual(h4["delivery_attempts"], 1)
        self.assertEqual(h4["delivery_failures"], 0)
        self.assertEqual(recovered.outbox, [])
        self.assertEqual(
            [call[2]["data"]["url"] for call in ok_services.calls], [ev["id"]]
        )

    async def test_cancelled_and_quarantined_sibling_migrate_retry_to_active_sibling(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        now = datetime.now(timezone.utc)

        def make(name, seconds, refs=(), kind="Update"):
            event = d.normalize(feature())
            event.update(id="https://api.weather.gov/alerts/" + name, message_type=kind)
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", 1800),
                ("ends", 1800),
            ]:
                event[field] = (now + timedelta(seconds=delta)).isoformat()
            event["cap_identity"] = ["nws@example.test", name, event["sent"]]
            event["references"] = [ref["id"] for ref in refs]
            event["reference_identities"] = [ref["cap_identity"] for ref in refs]
            event["cap_references_valid"] = True
            return event

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                raise RuntimeError("delivery failure")

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }

        # Case 1: Cancelled sibling A migrates undelivered retry onto independent active sibling S.
        root1 = make("adv03-c-root", -100, kind="Alert")
        sib_a1 = make("adv03-c-a", -80, [root1])
        sib_s1 = make("adv03-c-s", -70, [root1])
        cancel_a1 = make("adv03-c-cancel-a", -60, [sib_a1], "Cancel")

        store1 = Store()
        fail_hass1 = types.SimpleNamespace(
            data={},
            services=FailingServices(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        coord1 = mod.SituarenessCoordinator(
            fail_hass1,
            live_cfg,
            store1,
            {"initialized": True, "was_live": True, "records": {}},
        )
        with patch.object(mod, "fetch", return_value=[root1, sib_a1]):
            await coord1._async_update_data()
        with patch.object(mod, "fetch", return_value=[sib_a1, sib_s1]):
            await coord1._async_update_data()
        self.assertEqual(len(coord1.outbox), 1)
        self.assertEqual(coord1.outbox[0]["incident_id"], sib_a1["id"])
        self.assertEqual(coord1.records[sib_s1["id"]]["state"], "active")

        ok_services1 = Services()
        coord1.hass = types.SimpleNamespace(
            data={},
            services=ok_services1,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        with patch.object(mod, "fetch", return_value=[cancel_a1, sib_s1]):
            h_cancel = await coord1._async_update_data()
        self.assertEqual(coord1.records[sib_a1["id"]]["state"], "cancelled")
        self.assertEqual(coord1.records[sib_s1["id"]]["state"], "active")
        self.assertEqual(h_cancel["expired_unsent"], 0)
        self.assertEqual(h_cancel["delivery_attempts"], 1)
        self.assertEqual(h_cancel["delivery_failures"], 0)
        self.assertEqual(coord1.outbox, [])
        self.assertEqual(
            [call[2]["data"]["url"] for call in ok_services1.calls], [sib_s1["id"]]
        )

        # Case 2: Quarantined sibling A migrates undelivered retry onto already-active sibling S.
        root2 = make("adv03-q-root", -100, kind="Alert")
        branch2 = make("adv03-q-branch", -90, [root2])
        sib_a2 = make("adv03-q-a", -80, [branch2])
        sib_s2 = make("adv03-q-s", -70, [root2])
        cancel_branch2 = make("adv03-q-cancel-b", -60, [branch2], "Cancel")

        store2 = Store()
        fail_hass2 = types.SimpleNamespace(
            data={},
            services=FailingServices(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        coord2 = mod.SituarenessCoordinator(
            fail_hass2,
            live_cfg,
            store2,
            {"initialized": True, "was_live": True, "records": {}},
        )
        with patch.object(mod, "fetch", return_value=[root2, branch2, sib_a2]):
            await coord2._async_update_data()
        with patch.object(mod, "fetch", return_value=[sib_a2, sib_s2]):
            await coord2._async_update_data()
        self.assertEqual(len(coord2.outbox), 1)
        self.assertEqual(coord2.outbox[0]["incident_id"], sib_a2["id"])
        self.assertEqual(coord2.records[sib_s2["id"]]["state"], "active")

        ok_services2 = Services()
        coord2.hass = types.SimpleNamespace(
            data={},
            services=ok_services2,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        with patch.object(mod, "fetch", return_value=[cancel_branch2, sib_s2]):
            h_quar = await coord2._async_update_data()
        self.assertEqual(coord2.records[sib_a2["id"]]["state"], "quarantined")
        self.assertEqual(coord2.records[sib_s2["id"]]["state"], "active")
        self.assertEqual(h_quar["expired_unsent"], 0)
        self.assertEqual(h_quar["delivery_attempts"], 1)
        self.assertEqual(h_quar["delivery_failures"], 0)
        self.assertEqual(coord2.outbox, [])
        self.assertEqual(
            [call[2]["data"]["url"] for call in ok_services2.calls], [sib_s2["id"]]
        )

    async def test_setup_retry_listener_survives_early_not_ready_and_clears_on_early_cancel(
        self,
    ):
        import tempfile

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        dismiss_calls = []
        fake_pn = types.SimpleNamespace(
            async_create=lambda *args, **kwargs: None,
            async_dismiss=lambda hass, nid: dismiss_calls.append(nid),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        async def run_exec(fn, *args):
            return fn(*args)

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "situareness.json").write_text("{}", encoding="utf-8")
            listeners = []

            class FakeEntry:
                entry_id = "std02-retry"
                data = {}
                state = "setup_retry"

                def async_on_state_change(self, cb):
                    listeners.append(cb)
                    return lambda: listeners.remove(cb)

            entry = FakeEntry()
            hass = types.SimpleNamespace(
                data={},
                services=Services(),
                config=types.SimpleNamespace(
                    path=lambda *p: str(Path(tmp).joinpath(*p))
                ),
                config_entries=types.SimpleNamespace(
                    async_forward_entry_setups=lambda *a: asyncio.sleep(0, result=True)
                ),
                async_add_executor_job=run_exec,
            )

            class EmptyStore(Store):
                async def async_load(self):
                    return None

            class FailingStore(Store):
                async def async_load(self):
                    raise OSError("storage IO error")

            class FailingCoordinator(mod.SituarenessCoordinator):
                async def async_config_entry_first_refresh(self):
                    raise ConfigEntryNotReady("NWS down")

            # Attempt 1 fails in first_refresh -> registers retry listener.
            with (
                patch.object(mod, "Store", EmptyStore),
                patch.object(mod, "SituarenessCoordinator", FailingCoordinator),
            ):
                with self.assertRaises(ConfigEntryNotReady):
                    await mod.async_setup_entry(hass, entry)
            self.assertEqual(len(listeners), 1)
            dismiss_calls.clear()

            # Attempt 2 fails in _read_config OSError -> prior retry listener remains intact.
            with patch.object(mod, "_read_config", side_effect=OSError("config IO")):
                with self.assertRaises(ConfigEntryNotReady):
                    await mod.async_setup_entry(hass, entry)
            self.assertEqual(len(listeners), 1)
            self.assertEqual(dismiss_calls, [])

            # Attempt 3 fails in store.async_load OSError -> prior retry listener remains intact.
            with patch.object(mod, "Store", FailingStore):
                with self.assertRaises(ConfigEntryNotReady):
                    await mod.async_setup_entry(hass, entry)
            self.assertEqual(len(listeners), 1)
            self.assertEqual(dismiss_calls, [])

            # Transitioning entry to not_loaded still dismisses situareness_degraded.
            entry.state = "not_loaded"
            for cb in list(listeners):
                cb()
            await asyncio.sleep(0)
            self.assertEqual(dismiss_calls, ["situareness_degraded"])
            self.assertEqual(listeners, [])

            # Early CancelledError clears prior retry listener and dismisses notification.
            entry.state = "setup_retry"
            dismiss_calls.clear()
            with (
                patch.object(mod, "Store", EmptyStore),
                patch.object(mod, "SituarenessCoordinator", FailingCoordinator),
            ):
                with self.assertRaises(ConfigEntryNotReady):
                    await mod.async_setup_entry(hass, entry)
            self.assertEqual(len(listeners), 1)
            dismiss_calls.clear()

            async def cancel_exec(fn, *args):
                raise asyncio.CancelledError()

            hass.async_add_executor_job = cancel_exec
            with self.assertRaises(asyncio.CancelledError):
                await mod.async_setup_entry(hass, entry)
            self.assertEqual(listeners, [])
            self.assertEqual(dismiss_calls, ["situareness_degraded"])

            # Successful setup also clears any prior retry listener.
            hass.async_add_executor_job = run_exec
            with (
                patch.object(mod, "Store", EmptyStore),
                patch.object(mod, "SituarenessCoordinator", FailingCoordinator),
            ):
                with self.assertRaises(ConfigEntryNotReady):
                    await mod.async_setup_entry(hass, entry)
            self.assertEqual(len(listeners), 1)

            class OkCoordinator(mod.SituarenessCoordinator):
                async def async_config_entry_first_refresh(self):
                    return None

            with (
                patch.object(mod, "Store", EmptyStore),
                patch.object(mod, "SituarenessCoordinator", OkCoordinator),
            ):
                self.assertTrue(await mod.async_setup_entry(hass, entry))
            self.assertEqual(listeners, [])

    async def test_outbox_overflow_preserved_across_quarantine_ambiguous_poll(self):
        from datetime import datetime, timedelta, timezone
        from test_domain import collector

        path = (
            Path(__file__).resolve().parents[2]
            / "custom_components/situareness/__init__.py"
        )
        spec = importlib.util.spec_from_file_location(
            PACKAGE, path, submodule_search_locations=[str(path.parent)]
        )
        mod = importlib.util.module_from_spec(spec)
        notifications = {}
        notify_history = []
        fake_pn = types.SimpleNamespace(
            async_create=lambda hass, msg, title=None, notification_id=None: (
                notifications.__setitem__(
                    notification_id, {"message": msg, "title": title}
                ),
                notify_history.append((notification_id, title, msg)),
            ),
            async_dismiss=lambda hass, nid: notifications.pop(nid, None),
        )
        with patch.dict(
            sys.modules,
            {
                **HA_MODULES,
                "homeassistant.components": module(
                    "homeassistant.components", persistent_notification=fake_pn
                ),
                "homeassistant.components.persistent_notification": fake_pn,
            },
        ):
            spec.loader.exec_module(mod)

        t0 = datetime(2026, 11, 18, 14, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                raise RuntimeError("transient delivery failure")

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": [f"mobile_app_{i}" for i in range(125)],
            "tts_entity": None,
        }
        hass = types.SimpleNamespace(
            data={},
            services=FailingServices(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )

        q_evs = []
        q_fps = []
        records = {}
        for j in range(40):
            q_raw = feature()
            q_raw["id"] = f"https://api.weather.gov/alerts/std03-q-{j}"
            q_raw["properties"]["id"] = f"std03-q-{j}"
            q_raw["properties"]["instruction"] = f"Take shelter area {j}."
            q_raw["properties"]["sent"] = (t0 - timedelta(minutes=2)).isoformat()
            q_raw["properties"]["effective"] = q_raw["properties"]["sent"]
            q_raw["properties"]["expires"] = (t0 + timedelta(hours=2)).isoformat()
            q_raw["properties"]["ends"] = (t0 + timedelta(hours=2)).isoformat()
            q_ev = d.normalize(q_raw)
            q_fp = d.fingerprint(q_ev, d.qualify(q_ev, live_cfg, t0))
            q_evs.append(q_ev)
            q_fps.append(q_fp)
            records[q_ev["id"]] = {
                "state": "active",
                "fingerprint": q_fp,
                "lineage": [q_ev["id"]],
                "actions": {q_fp: ["new_york_ny"]},
                "updated": (t0 - timedelta(minutes=1)).isoformat(),
            }

        extra_raw = feature()
        extra_raw["id"] = "https://api.weather.gov/alerts/std03-extra"
        extra_raw["properties"]["id"] = "std03-extra"
        extra_raw["properties"]["instruction"] = "Take shelter extra overflow area."
        extra_raw["properties"]["sent"] = (t0 - timedelta(minutes=1)).isoformat()
        extra_raw["properties"]["effective"] = extra_raw["properties"]["sent"]
        extra_raw["properties"]["expires"] = (t0 + timedelta(hours=2)).isoformat()
        extra_raw["properties"]["ends"] = (t0 + timedelta(hours=2)).isoformat()
        extra_ev = d.normalize(extra_raw)

        coord = mod.SituarenessCoordinator(
            hass,
            live_cfg,
            Store(),
            {
                "initialized": True,
                "was_live": True,
                "records": records,
                "outbox": [
                    {
                        "key": f"std03-fill-{i}",
                        "incident_id": q_evs[i // 125]["id"],
                        "event": "Tornado Warning",
                        "fingerprint": q_fps[i // 125],
                        "target": f"mobile_app_{i % 125}",
                        "kind": "phone",
                        "location": None,
                        "source_url": q_evs[i // 125]["id"],
                        "created": (t0 - timedelta(minutes=1)).isoformat(),
                        "attempts": 0,
                        "instruction": q_evs[i // 125]["instruction"],
                        "affected_names": ["New York"],
                    }
                    for i in range(5000)
                ],
            },
        )

        # Poll 1: latches outbox_overflow with output_blocked=False.
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents(
                    [*q_evs, extra_ev], 41, set(), False
                ),
            ),
        ):
            h1 = await coord._async_update_data()
        self.assertEqual(h1["degraded_reason"], "outbox_overflow")
        self.assertFalse(h1["output_blocked"])
        self.assertFalse(h1["quarantine_ambiguous"])
        orig_degraded_at = h1["degraded_at"]
        self.assertEqual(
            notifications["situareness_degraded"]["title"],
            "Situareness delivery outbox full",
        )
        self.assertNotIn(
            "Output is currently blocked",
            notifications["situareness_degraded"]["message"],
        )

        # Poll 2: quarantine_ambiguous must preserve outbox_overflow, set output_blocked=True,
        # keep degraded_at stable, and update notification with output-blocked note.
        Clock.current = t0 + timedelta(minutes=2)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents(
                    [*q_evs, extra_ev], 42, set(), True
                ),
            ),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(h2["degraded_reason"], "outbox_overflow")
        self.assertTrue(h2["output_blocked"])
        self.assertTrue(h2["quarantine_ambiguous"])
        self.assertEqual(h2["degraded_at"], orig_degraded_at)
        self.assertEqual(h2["planned_count"], 0)
        self.assertEqual(h2["withheld_count"], 0)
        self.assertIn(
            "Output is currently blocked",
            notifications["situareness_degraded"]["message"],
        )

        # Poll 3: clean overflowing poll keeps original degraded_at and updates notification back.
        Clock.current = t0 + timedelta(minutes=4)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(
                mod,
                "fetch",
                return_value=collector.CollectedEvents(
                    [*q_evs, extra_ev], 41, set(), False
                ),
            ),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(h3["degraded_reason"], "outbox_overflow")
        self.assertFalse(h3["output_blocked"])
        self.assertFalse(h3["quarantine_ambiguous"])
        self.assertEqual(h3["degraded_at"], orig_degraded_at)
        self.assertNotIn(
            "Output is currently blocked",
            notifications["situareness_degraded"]["message"],
        )

    async def test_invalid_cancel_with_absent_target_reports_cancellation_uncertain_and_clears(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        absent_target_id = "https://api.weather.gov/alerts/spec01-absent-target"
        bad_cancel = d.normalize(feature())
        bad_cancel.update(
            id="https://api.weather.gov/alerts/spec01-future-cancel",
            message_type="Cancel",
            sent=(t0 + timedelta(minutes=10)).isoformat(),
            effective=(t0 - timedelta(minutes=2)).isoformat(),
            onset=(t0 - timedelta(minutes=1)).isoformat(),
            expires=(t0 + timedelta(hours=1)).isoformat(),
            ends=(t0 + timedelta(hours=1)).isoformat(),
            references=[absent_target_id],
            reference_identities=[
                [
                    "nws@example.test",
                    "spec01-absent-target",
                    (t0 - timedelta(minutes=5)).isoformat(),
                ]
            ],
            cap_references_valid=True,
            references_complete=True,
        )
        bad_cancel["cap_identity"] = [
            "nws@example.test",
            "spec01-future-cancel",
            bad_cancel["sent"],
        ]

        independent = d.normalize(feature())
        independent.update(
            id="https://api.weather.gov/alerts/spec01-independent",
            sent=(t0 - timedelta(minutes=2)).isoformat(),
            effective=(t0 - timedelta(minutes=2)).isoformat(),
            onset=(t0 - timedelta(minutes=1)).isoformat(),
            expires=(t0 + timedelta(hours=1)).isoformat(),
            ends=(t0 + timedelta(hours=1)).isoformat(),
            references=[],
            reference_identities=[],
            cap_references_valid=True,
            references_complete=True,
        )
        cohere(independent)

        services = Services()
        hass = types.SimpleNamespace(
            data={},
            services=services,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        with patch.object(mod, "datetime", Clock):
            coord = mod.SituarenessCoordinator(hass, cfg, Store(), {})

        # Healthy poll carrying an invalid/future Actual Cancel for an absent target
        # must report cancellation_uncertain=True and partial=True while delivering
        # unrelated valid alerts normally.
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[bad_cancel, independent]),
        ):
            h_present = await coord._async_update_data()
        self.assertFalse(h_present["evidence_degraded"])
        self.assertFalse(h_present["output_blocked"])
        self.assertTrue(h_present["cancellation_uncertain"])
        self.assertTrue(h_present["partial"])
        self.assertEqual(
            coord.records[bad_cancel["id"]]["uncertain_targets"],
            [absent_target_id],
        )
        self.assertEqual(len(services.calls), 1)
        self.assertEqual(services.calls[0][2]["data"]["url"], independent["id"])

        # Degraded poll (_degraded_health) carrying bad_cancel with an absent target
        # must also surface cancellation_uncertain=True and partial=True.
        lost_entry = types.SimpleNamespace(
            entry_id="spec01-lost", data={"journal_initialized": True}
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[bad_cancel]),
        ):
            deg_coord = mod.SituarenessCoordinator(
                hass, cfg, Store(), {}, entry=lost_entry
            )
            h_deg = await deg_coord._async_update_data()
        self.assertTrue(h_deg["evidence_degraded"])
        self.assertEqual(h_deg["degraded_reason"], "journal_lost")
        self.assertTrue(h_deg["cancellation_uncertain"])
        self.assertTrue(h_deg["partial"])

        # Once bad_cancel leaves the feed and target remains absent, uncertainty clears
        # while the tombstone stays persisted in records for future arrival of target.
        Clock.current = t0 + timedelta(minutes=2)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[independent]),
        ):
            h_cleared = await coord._async_update_data()
        self.assertFalse(h_cleared["cancellation_uncertain"])
        self.assertFalse(h_cleared["partial"])
        self.assertEqual(
            coord.records[bad_cancel["id"]]["uncertain_targets"],
            [absent_target_id],
        )

        # If the previously absent target later arrives within 7 days, it is quarantined.
        delayed_target = d.normalize(feature())
        delayed_target.update(
            id=absent_target_id,
            sent=(t0 - timedelta(minutes=5)).isoformat(),
            effective=(t0 - timedelta(minutes=5)).isoformat(),
            onset=(t0 - timedelta(minutes=1)).isoformat(),
            expires=(t0 + timedelta(hours=1)).isoformat(),
            ends=(t0 + timedelta(hours=1)).isoformat(),
            references=[],
            reference_identities=[],
            cap_references_valid=True,
            references_complete=True,
        )
        delayed_target["cap_identity"] = [
            "nws@example.test",
            "spec01-absent-target",
            delayed_target["sent"],
        ]
        services.calls.clear()
        Clock.current = t0 + timedelta(minutes=4)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[delayed_target]),
        ):
            h_delayed = await coord._async_update_data()
        self.assertTrue(h_delayed["cancellation_uncertain"])
        self.assertTrue(h_delayed["partial"])
        self.assertEqual(coord.records[absent_target_id]["state"], "quarantined")
        self.assertEqual(services.calls, [])

    async def test_adv01_self_reference_cancel_scan_guard(self):
        from datetime import datetime, timezone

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

        t0 = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)
        self_id = "https://api.weather.gov/alerts/adv01-self"
        self_cancel = {
            **d.normalize(feature()),
            "id": self_id,
            "status": "Actual",
            "message_type": "Cancel",
            "references": [self_id],
            "references_complete": True,
        }
        _, _, _, malformed_cancel, _ = mod._resolve_and_scan_candidates(
            {}, [], [self_cancel], t0
        )
        self.assertTrue(malformed_cancel)

        old_record = {
            "state": "active",
            "fingerprint": "fp-old",
            "lineage": [self_id, "https://api.weather.gov/alerts/adv01-prior"],
            "cap_references": [["nws@example.test", "prior", t0.isoformat()]],
            "cancel_message": False,
        }
        self.assertTrue(
            mod._unrecoverable_prior_cancel_conflict(self_cancel, old_record)
        )
        _, conflicting_cancel, recoverable_prior, _, _ = (
            mod._resolve_and_scan_candidates(
                {self_id: old_record}, [], [self_cancel], t0
            )
        )
        self.assertTrue(conflicting_cancel)
        self.assertFalse(recoverable_prior)

    async def test_adv05_migrated_key_recomputation_and_slot_scoped_removal(self):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)
        cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        id_a1 = "https://api.weather.gov/alerts/adv05-a1"
        id_a2 = "https://api.weather.gov/alerts/adv05-a2"
        old_key = mod.outbox_item_key(id_a1, "fp1", "phone", "mobile_app_one", None)
        expected_new_key = mod.outbox_item_key(
            id_a2, "fp1", "phone", "mobile_app_one", None
        )
        self.assertNotEqual(old_key, expected_new_key)

        item_a1 = {
            "key": old_key,
            "incident_id": id_a1,
            "fingerprint": "fp1",
            "kind": "phone",
            "target": "mobile_app_one",
            "location": None,
            "event": "Tornado Warning",
            "instruction": "Take shelter",
            "affected_names": ["New York"],
            "source_url": id_a1,
            "created": (t0 - timedelta(minutes=2)).isoformat(),
            "attempts": 0,
        }
        mig_records = {
            id_a1: {
                "state": "ended_or_absent",
                "fingerprint": "fp1",
                "lineage": [id_a1, id_a2],
                "actions": {"fp1": ["new_york_ny"]},
                "updated": (t0 - timedelta(minutes=2)).isoformat(),
            },
            id_a2: {
                "state": "active",
                "fingerprint": "fp1",
                "lineage": [id_a1, id_a2],
                "actions": {"fp1": ["new_york_ny"]},
                "updated": t0.isoformat(),
            },
        }
        ev_a2 = {
            "id": id_a2,
            "lineage": [id_a1, id_a2],
            "event": "Tornado Warning",
            "instruction": "Take shelter",
            "fingerprint": "fp1",
            "affected": ["new_york_ny"],
            "url": id_a2,
        }
        _, migrated, exp_count, _ = mod._migrate_outbox_with_index(
            [item_a1], mig_records, [ev_a2], t0, cfg
        )
        self.assertEqual(exp_count, 0)
        self.assertEqual(len(migrated), 1)
        self.assertEqual(migrated[0]["incident_id"], id_a2)
        self.assertEqual(migrated[0]["source_url"], id_a2)
        self.assertEqual(migrated[0]["key"], expected_new_key)

        # Slot-scoped removal in _deliver_outbox_batch must not drop a colliding key
        # belonging to another incident_id (both processed-group and expired-only paths).
        now_real = datetime.now(timezone.utc)
        ev1 = d.normalize(feature())
        ev1.update(
            id=id_a1,
            sent=(now_real - timedelta(minutes=1)).isoformat(),
            effective=(now_real - timedelta(minutes=1)).isoformat(),
            onset=(now_real - timedelta(minutes=1)).isoformat(),
            expires=(now_real + timedelta(hours=1)).isoformat(),
            ends=(now_real + timedelta(hours=1)).isoformat(),
        )
        cohere(ev1)
        fp1 = d.fingerprint(ev1, d.qualify(ev1, cfg, now_real))
        shared_key = "shared-collision-key"
        slot_a1 = {
            **item_a1,
            "key": shared_key,
            "incident_id": id_a1,
            "fingerprint": fp1,
            "source_url": id_a1,
            "created": (now_real - timedelta(minutes=1)).isoformat(),
        }
        slot_a2 = {
            **item_a1,
            "key": shared_key,
            "incident_id": id_a2,
            "fingerprint": "fp-other",
            "source_url": id_a2,
            "created": (now_real - timedelta(minutes=1)).isoformat(),
        }
        services = Services()
        hass = types.SimpleNamespace(
            data={},
            services=services,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
        )
        persisted = {
            "initialized": True,
            "records": {
                id_a1: {
                    "state": "active",
                    "fingerprint": fp1,
                    "affected": ["new_york_ny"],
                    "lineage": [id_a1],
                    "actions": {fp1: ["new_york_ny"]},
                    "updated": now_real.isoformat(),
                },
                id_a2: {
                    "state": "active",
                    "fingerprint": "fp-other",
                    "affected": ["new_york_ny"],
                    "lineage": [id_a2],
                    "actions": {"fp-other": ["new_york_ny"]},
                    "updated": now_real.isoformat(),
                },
            },
            "outbox": [slot_a1, slot_a2],
        }
        coord = mod.SituarenessCoordinator(hass, cfg, Store(), persisted)
        attempted = set()
        attempts, failures = await coord._deliver_outbox_batch(
            [ev1], now_real, max_attempts=1, attempted_keys=attempted
        )
        self.assertEqual((attempts, failures), (1, 0))
        self.assertEqual(attempted, {shared_key})
        self.assertEqual(
            [(x["key"], x["incident_id"]) for x in coord.outbox],
            [(shared_key, id_a2)],
        )

        # Also test expired-only (not group) path keeps other incident's colliding key.
        expired_a1 = {
            **slot_a1,
            "created": (now_real - timedelta(minutes=20)).isoformat(),
        }
        persisted_exp = {
            "initialized": True,
            "records": persisted["records"],
            "outbox": [expired_a1, slot_a2],
        }
        coord_exp = mod.SituarenessCoordinator(hass, cfg, Store(), persisted_exp)
        with patch.object(
            mod,
            "_select_deliverable_batch",
            return_value=([expired_a1], {id_a1: ev1}),
        ):
            exp_attempts, exp_failures = await coord_exp._deliver_outbox_batch(
                [ev1], now_real
            )
        self.assertEqual((exp_attempts, exp_failures), (0, 0))
        self.assertEqual(
            [(x["key"], x["incident_id"]) for x in coord_exp.outbox],
            [(shared_key, id_a2)],
        )

    async def test_adv08_cancelled_item_expiry_reasons_and_drops(self):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)
        cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        inc = "https://api.weather.gov/alerts/adv08-c1"
        base_item = {
            "key": mod.outbox_item_key(inc, "fp1", "phone", "mobile_app_one", None),
            "incident_id": inc,
            "fingerprint": "fp1",
            "kind": "phone",
            "target": "mobile_app_one",
            "location": None,
            "event": "Tornado Warning",
            "instruction": "Take shelter",
            "affected_names": ["New York"],
            "source_url": inc,
            "created": (t0 - timedelta(minutes=2)).isoformat(),
            "attempts": 0,
        }
        can_records = {
            inc: {
                "state": "cancelled",
                "fingerprint": "fp1",
                "lineage": [inc],
                "actions": {"fp1": ["new_york_ny"]},
                "updated": t0.isoformat(),
            }
        }
        prior_active = {
            inc: {
                "state": "active",
                "fingerprint": "fp1",
                "affected": ["new_york_ny"],
                "lineage": [inc],
                "actions": {"fp1": ["new_york_ny"]},
                "updated": (t0 - timedelta(minutes=2)).isoformat(),
            }
        }

        # 1) Already expired by age -> reason "age" (not "cancelled").
        aged_item = {
            **base_item,
            "created": (t0 - timedelta(minutes=20)).isoformat(),
        }
        _, kept, cnt, outcomes = mod._migrate_outbox_with_index(
            [aged_item], can_records, [], t0, cfg, prior_records=prior_active
        )
        self.assertEqual(kept, [])
        self.assertEqual(cnt, 1)
        self.assertEqual(outcomes[0]["reason"], "age")

        # 2) Clock rollback -> reason "clock_rollback".
        future_item = {
            **base_item,
            "created": (t0 + timedelta(minutes=5)).isoformat(),
        }
        _, kept, cnt, outcomes = mod._migrate_outbox_with_index(
            [future_item], can_records, [], t0, cfg, prior_records=prior_active
        )
        self.assertEqual(kept, [])
        self.assertEqual(cnt, 1)
        self.assertEqual(outcomes[0]["reason"], "clock_rollback")

        # 3) Target removed from config -> reason "target_removed".
        removed_cfg = {**cfg, "phones": ["mobile_app_other"]}
        _, kept, cnt, outcomes = mod._migrate_outbox_with_index(
            [base_item], can_records, [], t0, removed_cfg, prior_records=prior_active
        )
        self.assertEqual(kept, [])
        self.assertEqual(cnt, 1)
        self.assertEqual(outcomes[0]["reason"], "target_removed")

        # 4) Out-of-range attempts (< 0 or >= MAX_ATTEMPTS) -> dropped silently.
        for bad_attempts in (-1, mod.MAX_ATTEMPTS):
            bad_item = {**base_item, "attempts": bad_attempts}
            _, kept, cnt, outcomes = mod._migrate_outbox_with_index(
                [bad_item], can_records, [], t0, cfg, prior_records=prior_active
            )
            self.assertEqual(kept, [])
            self.assertEqual(cnt, 0)
            self.assertEqual(outcomes, [])

        # 5) Pre-cancelled ended_or_absent prior record -> dropped silently.
        prior_ended = {
            inc: {
                "state": "ended_or_absent",
                "fingerprint": "fp1",
                "lineage": [inc],
                "actions": {"fp1": ["new_york_ny"]},
                "updated": (t0 - timedelta(minutes=2)).isoformat(),
            }
        }
        _, kept, cnt, outcomes = mod._migrate_outbox_with_index(
            [base_item], can_records, [], t0, cfg, prior_records=prior_ended
        )
        self.assertEqual(kept, [])
        self.assertEqual(cnt, 0)
        self.assertEqual(outcomes, [])

        # 6) Degraded downtime advances created before active_view check -> "cancelled".
        degraded_delta = timedelta(minutes=20)
        deg_item = {
            **base_item,
            "created": (t0 - timedelta(minutes=22)).isoformat(),
        }
        _, kept, cnt, outcomes = mod._migrate_outbox_with_index(
            [deg_item],
            can_records,
            [],
            t0,
            cfg,
            degraded_delta=degraded_delta,
            prior_records=prior_active,
        )
        self.assertEqual(kept, [])
        self.assertEqual(cnt, 1)
        self.assertEqual(outcomes[0]["reason"], "cancelled")

    async def test_adv09_acknowledge_rejected_preserved_when_overflow_clears(self):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 15, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        stale_ack = (t0 - timedelta(minutes=10)).isoformat()
        exp_at = (t0 - timedelta(minutes=5)).isoformat()
        exp_until = (t0 + timedelta(days=7)).isoformat()
        deg_at = (t0 - timedelta(minutes=6)).isoformat()
        deg_until = (t0 + timedelta(minutes=10)).isoformat()

        cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
            "acknowledge_degraded_at": stale_ack,
        }
        hass = types.SimpleNamespace(
            data={},
            services=Services(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        persisted = {
            "initialized": True,
            "was_live": True,
            "degraded": True,
            "degraded_reason": "outbox_overflow",
            "degraded_at": deg_at,
            "degraded_until": deg_until,
            "expired_unsent": 1,
            "expired_unsent_at": exp_at,
            "expired_unsent_until": exp_until,
            "expired_unsent_reasons": ["age"],
            "records": {},
            "outbox": [],
        }
        with patch.object(mod, "datetime", Clock):
            coord = mod.SituarenessCoordinator(hass, cfg, Store(), persisted)
        self.assertTrue(coord.acknowledge_rejected)
        self.assertFalse(coord._config_ack_rejected)

        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[]),
        ):
            health = await coord._async_update_data()

        self.assertFalse(coord.degraded)
        self.assertEqual(coord.expired_unsent, 1)
        self.assertTrue(coord.acknowledge_rejected)
        self.assertTrue(health["acknowledge_rejected"])

    async def test_r41_adv_end_to_end_collector_to_coordinator_invariants(self):
        from datetime import datetime, timedelta, timezone
        import json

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

        t0 = datetime(2026, 11, 18, 16, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        hass_factory = lambda srv: types.SimpleNamespace(  # noqa: E731
            data={},
            services=srv,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )

        def raw_feat(name, delta_s=-120, msg_type="Alert", status="Actual", refs=()):
            raw = feature()
            raw["id"] = f"https://api.weather.gov/alerts/{name}"
            raw["properties"].update(
                {
                    "id": name,
                    "status": status,
                    "messageType": msg_type,
                    "sent": (t0 + timedelta(seconds=delta_s)).isoformat(),
                    "effective": (t0 - timedelta(minutes=2)).isoformat(),
                    "onset": (t0 - timedelta(minutes=1)).isoformat(),
                    "expires": (t0 + timedelta(hours=1)).isoformat(),
                    "ends": (t0 + timedelta(hours=1)).isoformat(),
                    "references": list(refs),
                }
            )
            return raw

        def make_collected(raw_features):
            state = {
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
                "refs_by_id": {},
                "overflowed_ids": set(),
                "promoted_cancel_ids": set(),
                "quarantine_ambiguous": False,
                "uncertain_cancellation": False,
                "conflicting_cancellation": False,
                "feature_count": 0,
            }
            payload = json.dumps(
                {"type": "FeatureCollection", "features": raw_features}
            ).encode()
            collector._parse_and_collect_page(payload, state)
            ev_list = list(state["events"].values())
            return collector.CollectedEvents(
                ev_list,
                state["quarantined"],
                state["quarantined_lineages"],
                state["quarantine_ambiguous"],
                uncertain_cancellation=state["uncertain_cancellation"],
                conflicting_cancellation=state["conflicting_cancellation"],
                quarantined_cancel_lineages=state["quarantined_cancel_lineages"],
            )

        # 1) ADV-01: Malformed self-referencing Actual Cancel blocks output via malformed_cancellation.
        srv1 = Services()
        c1 = mod.SituarenessCoordinator(hass_factory(srv1), live_cfg, Store(), {})
        a1 = raw_feat("r41-e2e-a1")
        c_self = raw_feat(
            "r41-e2e-cself",
            delta_s=-30,
            msg_type="Cancel",
            refs=[{"@id": "https://api.weather.gov/alerts/r41-e2e-cself"}],
        )
        c_self["properties"]["event"] = 123
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=make_collected([a1, c_self])),
        ):
            h1 = await c1._async_update_data()
        self.assertTrue(h1["evidence_degraded"])
        self.assertTrue(h1["output_blocked"])
        self.assertEqual(h1["degraded_reason"], "malformed_cancellation")
        self.assertEqual(srv1.calls, [])

        # 2) ADV-04: Normalizable Update with incomplete ref + valid Actual Cancel -> conflicting_cancellation.
        srv2 = Services()
        c2 = mod.SituarenessCoordinator(hass_factory(srv2), live_cfg, Store(), {})
        u_inc = raw_feat(
            "r41-e2e-x9",
            delta_s=-60,
            msg_type="Update",
            refs=[{"@id": "not-a-valid-url"}],
        )
        c_val = raw_feat(
            "r41-e2e-x9",
            delta_s=-30,
            msg_type="Cancel",
            refs=[
                {
                    "@id": "https://api.weather.gov/alerts/r41-e2e-r2",
                    "identifier": "r41-e2e-r2",
                    "sender": "nws@example.test",
                    "sent": (t0 - timedelta(minutes=5)).isoformat(),
                }
            ],
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=make_collected([a1, u_inc, c_val])),
        ):
            h2 = await c2._async_update_data()
        self.assertTrue(h2["evidence_degraded"])
        self.assertTrue(h2["output_blocked"])
        self.assertEqual(h2["degraded_reason"], "conflicting_cancellation")
        self.assertEqual(srv2.calls, [])

        # 3) ADV-03: Conflicting CAP identities on absent predecessor M3 -> quarantine & block delivery.
        srv3 = Services()
        c3 = mod.SituarenessCoordinator(hass_factory(srv3), live_cfg, Store(), {})
        ref_m3_a = {
            "@id": "https://api.weather.gov/alerts/r41-e2e-m3",
            "identifier": "r41-e2e-m3",
            "sender": "nws@example.test",
            "sent": (t0 - timedelta(minutes=10)).isoformat(),
        }
        ref_m3_b = {
            "@id": "https://api.weather.gov/alerts/r41-e2e-m3",
            "identifier": "r41-e2e-m3",
            "sender": "nws@example.test",
            "sent": (t0 - timedelta(minutes=11)).isoformat(),
        }
        c_m3 = raw_feat("r41-e2e-cm3", delta_s=-40, msg_type="Cancel", refs=[ref_m3_a])
        u_m3 = raw_feat("r41-e2e-um3", delta_s=-20, msg_type="Update", refs=[ref_m3_b])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=make_collected([c_m3, u_m3])),
        ):
            h3 = await c3._async_update_data()
        self.assertTrue(h3["cancellation_uncertain"])
        self.assertTrue(h3["partial"])
        self.assertEqual(
            c3.records["https://api.weather.gov/alerts/r41-e2e-um3"]["state"],
            "quarantined",
        )
        self.assertEqual(srv3.calls, [])

        # 4) ADV-06 + ADV-07: Per-lineage quarantine on first live poll after shadow does not
        #    permanently suppress recovery delivery, and Test Update does not poison cancellation.
        shadow_cfg = {**config(), "phones": ["mobile_app_one"], "tts_entity": None}
        srv4 = Services()
        store4 = Store()
        c4_shadow = mod.SituarenessCoordinator(
            hass_factory(srv4),
            shadow_cfg,
            store4,
            {"initialized": True, "was_live": False, "records": {}},
        )
        a5 = raw_feat("r41-e2e-a5", delta_s=-120)
        x7 = raw_feat("r41-e2e-x7", delta_s=-120)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=make_collected([a5, x7])),
        ):
            await c4_shadow._async_update_data()
        self.assertEqual(srv4.calls, [])
        self.assertFalse(store4.saved[-1]["was_live"])

        # Enable live gates; Poll 2 has malformed duplicate of A5 -> per-lineage quarantine.
        c4_live = mod.SituarenessCoordinator(
            hass_factory(srv4), live_cfg, Store(), store4.saved[-1]
        )
        bad_a5 = raw_feat("r41-e2e-a5", delta_s=-90)
        bad_a5["properties"]["event"] = 999
        Clock.current = t0 + timedelta(minutes=1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=make_collected([a5, bad_a5])),
        ):
            h4_quar = await c4_live._async_update_data()
        self.assertFalse(h4_quar["evidence_degraded"])
        self.assertEqual(srv4.calls, [])
        self.assertTrue(c4_live.was_live)

        # Poll 3: malformed duplicate clears -> A5 delivers live, while Test Update referencing
        # unrelated cancelled Alert does not set cancellation_uncertain.
        t7 = raw_feat(
            "r41-e2e-t7",
            delta_s=-90,
            msg_type="Update",
            status="Test",
            refs=[
                {
                    "@id": x7["id"],
                    "identifier": "r41-e2e-x7",
                    "sender": "nws@example.test",
                    "sent": x7["properties"]["sent"],
                }
            ],
        )
        c7 = raw_feat(
            "r41-e2e-c7",
            delta_s=-30,
            msg_type="Cancel",
            refs=[
                {
                    "@id": x7["id"],
                    "identifier": "r41-e2e-x7",
                    "sender": "nws@example.test",
                    "sent": x7["properties"]["sent"],
                }
            ],
        )
        Clock.current = t0 + timedelta(minutes=2)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=make_collected([a5, t7, c7])),
        ):
            h4_live = await c4_live._async_update_data()
        self.assertFalse(h4_live["cancellation_uncertain"])
        self.assertFalse(h4_live["partial"])
        self.assertEqual(len(srv4.calls), 1)
        self.assertEqual(srv4.calls[0][2]["data"]["url"], a5["id"])

    async def test_std05_was_live_clears_on_blocked_shadow_reload_and_preserves_false(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 17, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                await super().async_call(*args, **kwargs)
                raise RuntimeError("transient delivery outage")

        def make_hass(srv):
            return types.SimpleNamespace(
                data={},
                services=srv,
                async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                config_entries=types.SimpleNamespace(
                    async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
                ),
            )

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        shadow_cfg = {
            **config(),
            "live_enabled": False,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }

        def make_alert(aid):
            ev = d.normalize(feature())
            ev["id"] = f"https://api.weather.gov/alerts/{aid}"
            ev["sent"] = (t0 - timedelta(minutes=2)).isoformat()
            ev["effective"] = (t0 - timedelta(minutes=2)).isoformat()
            ev["onset"] = (t0 - timedelta(minutes=1)).isoformat()
            ev["expires"] = (t0 + timedelta(hours=2)).isoformat()
            ev["ends"] = (t0 + timedelta(hours=2)).isoformat()
            cohere(ev)
            return ev

        # Case A: evidence-degraded blocked poll with live_enabled=False clears was_live
        # and discards outbox, allowing clean live reload to re-evaluate and deliver.
        Clock.current = t0
        alert_a = make_alert("std05-a")
        store_a1 = Store()
        coord_a1 = mod.SituarenessCoordinator(
            make_hass(FailingServices()), live_cfg, store_a1, {}
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[alert_a]),
        ):
            await coord_a1._async_update_data()
        self.assertTrue(store_a1.saved[-1]["was_live"])
        self.assertEqual(len(store_a1.saved[-1]["outbox"]), 1)

        Clock.current = t0 + timedelta(minutes=1)
        bad_cancel = {
            **d.normalize(feature()),
            "id": "https://api.weather.gov/alerts/std05-bad-cancel",
            "status": "Actual",
            "message_type": "Cancel",
            "sent": (t0 + timedelta(seconds=30)).isoformat(),
            "references": [],
            "references_complete": True,
        }
        store_a2 = Store()
        coord_a2 = mod.SituarenessCoordinator(
            make_hass(Services()), shadow_cfg, store_a2, store_a1.saved[-1]
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[alert_a, bad_cancel]),
        ):
            h_a2 = await coord_a2._async_update_data()
        self.assertTrue(h_a2["evidence_degraded"])
        self.assertEqual(store_a2.saved[-1]["outbox"], [])
        self.assertFalse(store_a2.saved[-1]["was_live"])
        self.assertFalse(coord_a2.was_live)

        Clock.current = t0 + timedelta(minutes=2)
        ack_cfg = {
            **live_cfg,
            "acknowledge_degraded_at": store_a2.saved[-1]["degraded_at"],
        }
        srv_a3 = Services()
        store_a3 = Store()
        coord_a3 = mod.SituarenessCoordinator(
            make_hass(srv_a3), ack_cfg, store_a3, store_a2.saved[-1]
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[alert_a]),
        ):
            h_a3 = await coord_a3._async_update_data()
        self.assertFalse(h_a3["evidence_degraded"])
        self.assertEqual(len(srv_a3.calls), 1)
        self.assertEqual(srv_a3.calls[0][2]["data"]["url"], alert_a["id"])
        self.assertTrue(coord_a3.was_live)

        # Case B: quarantine_ambiguous blocked poll with live_enabled=False clears was_live
        # and discards outbox, allowing clean live reload to re-evaluate and deliver.
        Clock.current = t0
        alert_b = make_alert("std05-b")
        store_b1 = Store()
        coord_b1 = mod.SituarenessCoordinator(
            make_hass(FailingServices()), live_cfg, store_b1, {}
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[alert_b]),
        ):
            await coord_b1._async_update_data()
        self.assertTrue(store_b1.saved[-1]["was_live"])
        self.assertEqual(len(store_b1.saved[-1]["outbox"]), 1)

        Clock.current = t0 + timedelta(minutes=1)
        store_b2 = Store()
        coord_b2 = mod.SituarenessCoordinator(
            make_hass(Services()), shadow_cfg, store_b2, store_b1.saved[-1]
        )
        ambig_collected = collector.CollectedEvents([alert_b], 5001, [], True)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=ambig_collected),
        ):
            h_b2 = await coord_b2._async_update_data()
        self.assertTrue(h_b2["quarantine_ambiguous"])
        self.assertTrue(h_b2["output_blocked"])
        self.assertEqual(store_b2.saved[-1]["outbox"], [])
        self.assertFalse(store_b2.saved[-1]["was_live"])
        self.assertFalse(coord_b2.was_live)

        Clock.current = t0 + timedelta(minutes=2)
        srv_b3 = Services()
        store_b3 = Store()
        coord_b3 = mod.SituarenessCoordinator(
            make_hass(srv_b3), live_cfg, store_b3, store_b2.saved[-1]
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[alert_b]),
        ):
            h_b3 = await coord_b3._async_update_data()
        self.assertFalse(h_b3["quarantine_ambiguous"])
        self.assertEqual(len(srv_b3.calls), 1)
        self.assertEqual(srv_b3.calls[0][2]["data"]["url"], alert_b["id"])
        self.assertTrue(coord_b3.was_live)

        # Case C: was_live=False with live_enabled=True on blocked polls preserves was_live=False.
        for label, blocked_fetch, persisted_seed in (
            (
                "evidence_degraded",
                [alert_a, bad_cancel],
                {"initialized": True, "was_live": False, "records": {}},
            ),
            (
                "quarantine_ambiguous",
                collector.CollectedEvents([alert_a], 5001, [], True),
                {"initialized": True, "was_live": False, "records": {}},
            ),
            (
                "journal_lost",
                [alert_a],
                None,
            ),
        ):
            with self.subTest(case=label):
                Clock.current = t0
                srv_c = Services()
                store_c = Store()
                if label == "journal_lost":
                    entry_c = types.SimpleNamespace(
                        entry_id="std05-jl",
                        data={"journal_initialized": True},
                    )
                    coord_c = mod.SituarenessCoordinator(
                        make_hass(srv_c),
                        shadow_cfg,
                        store_c,
                        None,
                        entry=entry_c,
                    )
                    coord_c.config = live_cfg
                else:
                    coord_c = mod.SituarenessCoordinator(
                        make_hass(srv_c), live_cfg, store_c, persisted_seed
                    )
                self.assertFalse(coord_c.was_live)
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=blocked_fetch),
                ):
                    await coord_c._async_update_data()
                self.assertEqual(srv_c.calls, [])
                self.assertFalse(coord_c.was_live)
                self.assertGreaterEqual(len(store_c.saved), 1)
                self.assertTrue(all(not s["was_live"] for s in store_c.saved))

    async def test_std03_cap_invalid_cancel_overflow_latches_malformed_and_ambiguous(
        self,
    ):
        from datetime import datetime, timedelta, timezone
        import json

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

        t0 = datetime(2026, 11, 18, 18, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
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
        coord = mod.SituarenessCoordinator(hass, live_cfg, Store(), {})

        qual_feat = feature()
        qual_feat["id"] = "https://api.weather.gov/alerts/std03-qual"
        qual_feat["properties"].update(
            {
                "id": "std03-qual",
                "sent": (t0 - timedelta(minutes=2)).isoformat(),
                "effective": (t0 - timedelta(minutes=2)).isoformat(),
                "onset": (t0 - timedelta(minutes=1)).isoformat(),
                "expires": (t0 + timedelta(hours=1)).isoformat(),
                "ends": (t0 + timedelta(hours=1)).isoformat(),
            }
        )

        cancel_feats = []
        future_sent = (t0 + timedelta(minutes=10)).isoformat()
        for idx in range(51):
            cname = f"std03-cancel-{idx}"
            refs = [
                {
                    "@id": f"https://api.weather.gov/alerts/std03-t-{idx}-{j}",
                    "identifier": f"std03-t-{idx}-{j}",
                    "sender": "nws@example.test",
                    "sent": (t0 - timedelta(minutes=10)).isoformat(),
                }
                for j in range(100)
            ]
            cfeat = feature()
            cfeat["id"] = f"https://api.weather.gov/alerts/{cname}"
            cfeat["properties"].update(
                {
                    "id": cname,
                    "status": "Actual",
                    "messageType": "Cancel",
                    "sent": future_sent,
                    "effective": future_sent,
                    "onset": future_sent,
                    "expires": (t0 + timedelta(hours=2)).isoformat(),
                    "ends": (t0 + timedelta(hours=2)).isoformat(),
                    "references": refs,
                }
            )
            cancel_feats.append(cfeat)

        state = {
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
            "refs_by_id": {},
            "overflowed_ids": set(),
            "promoted_cancel_ids": set(),
            "quarantine_ambiguous": False,
            "uncertain_cancellation": False,
            "conflicting_cancellation": False,
            "feature_count": 0,
        }
        payload = json.dumps(
            {"type": "FeatureCollection", "features": [qual_feat, *cancel_feats]}
        ).encode()
        collector._parse_and_collect_page(payload, state)
        collected = collector.CollectedEvents(
            list(state["events"].values()),
            state["quarantined"],
            state["quarantined_lineages"],
            state["quarantine_ambiguous"],
            uncertain_cancellation=state["uncertain_cancellation"],
            conflicting_cancellation=state["conflicting_cancellation"],
            quarantined_cancel_lineages=state["quarantined_cancel_lineages"],
        )
        self.assertFalse(collected.quarantine_ambiguous)
        self.assertFalse(collected.uncertain_cancellation)

        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=collected),
        ):
            health = await coord._async_update_data()

        self.assertEqual(coord.degraded_reason, "malformed_cancellation")
        self.assertEqual(health["degraded_reason"], "malformed_cancellation")
        self.assertTrue(health["quarantine_ambiguous"])
        self.assertTrue(health["output_blocked"])
        self.assertTrue(health["evidence_degraded"])
        self.assertEqual(srv.calls, [])

    async def test_spec003_future_actual_alerts_overflow_quarantines_without_evidence_degraded(
        self,
    ):
        from datetime import datetime, timedelta, timezone
        import json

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

        t0 = datetime(2026, 11, 18, 19, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        created_notes = []
        dismissed_notes = []
        pn_mod = module(
            "homeassistant.components.persistent_notification",
            async_create=lambda _hass, message, title=None, notification_id=None: (
                created_notes.append((notification_id, title, message))
            ),
            async_dismiss=lambda _hass, notification_id: dismissed_notes.append(
                notification_id
            ),
        )
        ha_mods = {
            **HA_MODULES,
            "homeassistant.components": module(
                "homeassistant.components", persistent_notification=pn_mod
            ),
            "homeassistant.components.persistent_notification": pn_mod,
        }
        mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, ha_mods):
            spec.loader.exec_module(mod)

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        srv = Services()
        store = Store()
        hass = types.SimpleNamespace(
            data={},
            services=srv,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord = mod.SituarenessCoordinator(hass, live_cfg, store, {})

        future_sent = (t0 + timedelta(minutes=10)).isoformat()
        future_feats = []
        for idx in range(5001):
            fname = f"spec003-f-{idx}"
            feat = feature()
            feat["id"] = f"https://api.weather.gov/alerts/{fname}"
            feat["properties"].update(
                {
                    "id": fname,
                    "sent": future_sent,
                    "effective": future_sent,
                    "onset": future_sent,
                    "expires": (t0 + timedelta(hours=2)).isoformat(),
                    "ends": (t0 + timedelta(hours=2)).isoformat(),
                }
            )
            future_feats.append(feat)

        state = {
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
            "refs_by_id": {},
            "overflowed_ids": set(),
            "promoted_cancel_ids": set(),
            "quarantine_ambiguous": False,
            "uncertain_cancellation": False,
            "conflicting_cancellation": False,
            "feature_count": 0,
        }
        payload = json.dumps(
            {"type": "FeatureCollection", "features": future_feats}
        ).encode()
        collector._parse_and_collect_page(payload, state)
        collected = collector.CollectedEvents(
            list(state["events"].values()),
            state["quarantined"],
            state["quarantined_lineages"],
            state["quarantine_ambiguous"],
            uncertain_cancellation=state["uncertain_cancellation"],
            conflicting_cancellation=state["conflicting_cancellation"],
            quarantined_cancel_lineages=state["quarantined_cancel_lineages"],
        )
        self.assertFalse(collected.quarantine_ambiguous)

        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=collected),
        ):
            health1 = await coord._async_update_data()

        self.assertTrue(health1["quarantine_ambiguous"])
        self.assertTrue(health1["output_blocked"])
        self.assertFalse(health1["evidence_degraded"])
        self.assertIsNone(health1["degraded_reason"])
        self.assertFalse(coord.degraded)
        self.assertLessEqual(len(store.saved[-1]["records"]), 1000)
        self.assertEqual(health1["quarantined_count"], 5001)
        self.assertTrue(all(ev["state"] == "quarantined" for ev in health1["events"]))
        self.assertEqual(srv.calls, [])
        self.assertTrue(
            any(
                nid == "situareness_degraded" and "scope ambiguous" in title.lower()
                for nid, title, _ in created_notes
            )
        )

        # Next clean poll recovers and delivers qualifying alert.
        Clock.current = t0 + timedelta(minutes=1)
        clean_ev = d.normalize(feature())
        clean_ev["id"] = "https://api.weather.gov/alerts/spec003-clean"
        clean_ev["sent"] = t0.isoformat()
        clean_ev["effective"] = t0.isoformat()
        clean_ev["onset"] = t0.isoformat()
        clean_ev["expires"] = (t0 + timedelta(hours=1)).isoformat()
        clean_ev["ends"] = (t0 + timedelta(hours=1)).isoformat()
        cohere(clean_ev)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[clean_ev]),
        ):
            health2 = await coord._async_update_data()

        self.assertFalse(health2["quarantine_ambiguous"])
        self.assertFalse(health2["output_blocked"])
        self.assertFalse(health2["evidence_degraded"])
        self.assertEqual(len(srv.calls), 1)
        self.assertEqual(srv.calls[0][2]["data"]["url"], clean_ev["id"])
        self.assertIn("situareness_degraded", dismissed_notes)

    async def test_std04_durable_uncertain_targets_budget_and_validation(self):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 20, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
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
        store = Store()
        coord = mod.SituarenessCoordinator(hass, live_cfg, store, {})

        cid = "https://api.weather.gov/alerts/std04-cancel"
        for poll_idx in range(3):
            Clock.current = t0 + timedelta(minutes=poll_idx)
            batch_targets = [
                f"https://api.weather.gov/alerts/std04-t-{poll_idx}-{j}"
                for j in range(3000)
            ]
            collected = collector.CollectedEvents(
                [],
                1,
                [],
                False,
                quarantined_cancel_lineages=[[cid, *batch_targets]],
            )
            with (
                patch.object(mod, "datetime", Clock),
                patch.object(mod, "fetch", return_value=collected),
            ):
                health = await coord._async_update_data()
            if poll_idx == 1:
                self.assertEqual(
                    coord.degraded_reason, "cancellation_evidence_overflow"
                )
                self.assertEqual(
                    sum(
                        len(rec.get("uncertain_targets") or ())
                        for rec in store.saved[-1]["records"].values()
                    ),
                    5000,
                )

        self.assertEqual(coord.degraded_reason, "conflicting_cancellation")
        self.assertEqual(health["degraded_reason"], "conflicting_cancellation")
        saved_payload = store.saved[-1]
        total_targets = sum(
            len(rec.get("uncertain_targets") or ())
            for rec in saved_payload["records"].values()
        )
        self.assertLessEqual(total_targets, 5000)
        self.assertEqual(total_targets, 5000)
        self.assertTrue(mod._valid_persisted_store(saved_payload))

        reloaded = mod.SituarenessCoordinator(
            hass,
            live_cfg,
            Store(),
            saved_payload,
            persisted_valid=mod._valid_persisted_store(saved_payload),
        )
        self.assertEqual(reloaded.degraded_reason, "conflicting_cancellation")
        self.assertNotEqual(reloaded.degraded_reason, "malformed_store")

        over_budget = {
            "initialized": True,
            "records": {
                "https://api.weather.gov/alerts/r1": {
                    "state": "cancelled",
                    "uncertain_targets": [
                        f"https://api.weather.gov/alerts/u-{i}" for i in range(2500)
                    ],
                },
                "https://api.weather.gov/alerts/r2": {
                    "state": "cancelled",
                    "uncertain_targets": [
                        f"https://api.weather.gov/alerts/v-{i}" for i in range(2501)
                    ],
                },
            },
        }
        self.assertFalse(mod._valid_persisted_store(over_budget))

    async def test_std42_01_conflicting_cancel_overflow_reload_quarantines_update(self):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 20, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        def make_ev(name, minutes, refs=(), message_type="Update"):
            ev = d.normalize(feature())
            url = f"https://api.weather.gov/alerts/{name}"
            sent = (t0 + timedelta(minutes=minutes)).isoformat()
            ev.update(
                id=url,
                sent=sent,
                effective=sent,
                onset=sent,
                expires=(t0 + timedelta(hours=2)).isoformat(),
                ends=(t0 + timedelta(hours=2)).isoformat(),
                message_type=message_type,
                cap_identity=["nws@example.test", name, sent],
                references=[ref["id"] for ref in refs],
                reference_identities=[ref["cap_identity"] for ref in refs],
                cap_references_valid=True,
            )
            return ev

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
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
        store = Store()
        coord = mod.SituarenessCoordinator(hass, live_cfg, store, {})

        # Poll 1: valid Actual Alert a1 + valid Actual Cancel c3.
        a1 = make_ev("std42a-a1", -20, message_type="Alert")
        c3 = make_ev("std42a-c3", -15, [a1], message_type="Cancel")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[a1, c3]),
        ):
            await coord._async_update_data()
        self.assertTrue(coord.records[c3["id"]]["cancel_message"])
        self.assertEqual(coord.records[a1["id"]]["state"], "cancelled")
        self.assertEqual(srv.calls, [])

        # Poll 2: conflicting Actual Cancel c3.
        Clock.current = t0 + timedelta(minutes=1)
        c3_conflict = make_ev("std42a-c3", -10, [a1], message_type="Cancel")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[c3_conflict]),
        ):
            await coord._async_update_data()
        self.assertEqual(coord.records[c3["id"]]["uncertain_targets"], [a1["id"]])

        # Poll 3: 51 seen CAP-invalid Cancels overflow MAX_DURABLE_UNCERTAIN_TARGETS while c3 is absent.
        Clock.current = t0 + timedelta(minutes=2)
        invalid_cancels = []
        for i in range(51):
            c_inv = make_ev(f"std42a-inv-{i}", -5, message_type="Cancel")
            c_inv["cap_identity"] = None
            targets = [
                f"https://api.weather.gov/alerts/std42a-t-{i}-{j}" for j in range(100)
            ]
            c_inv["references"] = targets
            c_inv["reference_identities"] = [None] * len(targets)
            c_inv["cap_references_valid"] = False
            invalid_cancels.append(c_inv)

        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=invalid_cancels),
        ):
            h_ov = await coord._async_update_data()
        self.assertTrue(h_ov["evidence_degraded"])
        self.assertEqual(h_ov["degraded_reason"], "malformed_cancellation")
        saved_payload = store.saved[-1]
        self.assertEqual(saved_payload["records"][c3["id"]]["uncertain_targets"], [])
        self.assertTrue(mod._valid_persisted_store(saved_payload))

        # Reload with acknowledge_degraded_at.
        Clock.current = t0 + timedelta(minutes=3)
        ack_cfg = {**live_cfg, "acknowledge_degraded_at": Clock.current.isoformat()}
        with patch.object(mod, "datetime", Clock):
            reloaded = mod.SituarenessCoordinator(
                hass,
                ack_cfg,
                Store(),
                saved_payload,
                persisted_valid=mod._valid_persisted_store(saved_payload),
            )
        self.assertFalse(reloaded.degraded)

        # Poll 4: qualifying Actual Update u1 referencing [c3, a1] stays quarantined.
        Clock.current = t0 + timedelta(minutes=4)
        u1 = make_ev("std42a-u1", -1, [c3, a1], message_type="Update")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[u1]),
        ):
            h_after = await reloaded._async_update_data()

        self.assertEqual(reloaded.records[u1["id"]]["state"], "quarantined")
        self.assertEqual(
            reloaded.records[u1["id"]]["reasons"], ["cancellation scope uncertain"]
        )
        self.assertEqual(h_after["planned_count"], 0)
        self.assertEqual(srv.calls, [])
        self.assertEqual(reloaded.records[c3["id"]]["uncertain_targets"], [])

    async def test_adv42b_01_order_invariant_malformed_cancel_re_latches_ack_rejected(
        self,
    ):
        import copy
        from datetime import datetime, timedelta, timezone
        import json
        import tempfile

        from test_domain import Response, Session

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

        t0 = datetime(2026, 11, 18, 21, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        base_alert = feature()
        base_alert["id"] = "https://api.weather.gov/alerts/adv42b-coord-x"
        base_alert["properties"].update(
            {
                "id": "adv42b-coord-x",
                "sent": (t0 - timedelta(minutes=10)).isoformat(),
                "effective": (t0 - timedelta(minutes=10)).isoformat(),
                "onset": (t0 - timedelta(minutes=10)).isoformat(),
                "expires": (t0 + timedelta(hours=1)).isoformat(),
                "ends": (t0 + timedelta(hours=1)).isoformat(),
                "references": [],
            }
        )
        cancel_norefs = copy.deepcopy(base_alert)
        cancel_norefs["properties"]["messageType"] = "Cancel"
        malformed_alert = copy.deepcopy(base_alert)
        malformed_alert["properties"]["headline"] = 123

        for label, feats in (
            ("cancel_then_alert", [cancel_norefs, base_alert]),
            ("alert_then_cancel", [base_alert, cancel_norefs]),
            ("cancel_then_malformed", [cancel_norefs, malformed_alert]),
            ("malformed_then_cancel", [malformed_alert, cancel_norefs]),
        ):
            with self.subTest(case=label):
                payload = json.dumps(
                    {"type": "FeatureCollection", "features": feats}
                ).encode()
                collected = await collector.fetch(
                    Session(Response(payload)),
                    ["NY"],
                )
                with tempfile.TemporaryDirectory() as tmp:
                    hass = types.SimpleNamespace(
                        data={},
                        services=Services(),
                        state="running",
                        config=types.SimpleNamespace(
                            path=lambda *parts, base=tmp: str(
                                Path(base).joinpath(*parts)
                            )
                        ),
                        config_entries=types.SimpleNamespace(
                            async_update_entry=lambda ent, data=None: setattr(
                                ent, "data", dict(data)
                            )
                        ),
                        async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                    )
                    cfg = {
                        **config(),
                        "acknowledge_degraded_at": (
                            t0 - timedelta(minutes=5)
                        ).isoformat(),
                    }
                    persisted = {
                        "initialized": True,
                        "was_live": False,
                        "records": {},
                        "degraded": True,
                        "degraded_reason": "malformed_cancellation",
                        "degraded_at": (t0 - timedelta(minutes=10)).isoformat(),
                        "degraded_until": (t0 + timedelta(days=7)).isoformat(),
                    }
                    entry = types.SimpleNamespace(
                        entry_id="adv42b-e1", data={"journal_initialized": True}
                    )
                    store = Store()
                    with (
                        patch.object(mod, "datetime", Clock),
                        patch.object(mod, "fetch", return_value=collected),
                    ):
                        coord = mod.SituarenessCoordinator(
                            hass, cfg, store, persisted, entry=entry
                        )
                        health = await coord._async_update_data()
                    self.assertTrue(collected.uncertain_cancellation)
                    self.assertTrue(collected.conflicting_cancellation)
                    self.assertEqual(
                        health["degraded_reason"], "conflicting_cancellation"
                    )
                    self.assertTrue(health["acknowledge_rejected"])

    async def test_adv42d_06_persisted_and_entry_ack_offset_canonicalization(self):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 20, 0, tzinfo=timezone.utc)
        ack_utc = "2026-11-18T19:55:00+00:00"
        ack_z = "2026-11-18T19:55:00Z"
        ack_minus5 = "2026-11-18T14:55:00-05:00"

        many_acks = [
            (t0 - timedelta(minutes=200 - idx)).isoformat().replace("+00:00", "Z")
            for idx in range(105)
        ]
        merged_many = mod._merge_consumed_acks(many_acks, [ack_z, ack_minus5])
        self.assertEqual(len(merged_many), 100)
        self.assertEqual(merged_many[-1], ack_utc)
        self.assertEqual(merged_many.count(ack_utc), 1)
        self.assertTrue(all(x.endswith("+00:00") for x in merged_many))

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        def make_hass():
            return types.SimpleNamespace(
                data={},
                services=Services(),
                async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                config_entries=types.SimpleNamespace(
                    async_update_entry=lambda ent, data=None: setattr(
                        ent, "data", dict(data)
                    )
                ),
            )

        # 1. Persisted store with Z and -05:00 offsets in acknowledged_degraded_at
        # and consumed_acknowledgements.
        for cfg_raw_ack in (ack_utc, ack_z, ack_minus5):
            with self.subTest(store_offsets_with_cfg=cfg_raw_ack):
                cfg = mod.validate({**config(), "acknowledge_degraded_at": cfg_raw_ack})
                self.assertEqual(cfg["acknowledge_degraded_at"], ack_utc)
                persisted = {
                    "initialized": True,
                    "was_live": False,
                    "records": {},
                    "degraded": True,
                    "degraded_reason": "journal_lost",
                    "degraded_at": (t0 - timedelta(minutes=10)).isoformat(),
                    "degraded_until": (t0 + timedelta(days=7)).isoformat(),
                    "acknowledged_degraded_at": ack_z,
                    "consumed_acknowledgements": [ack_z, ack_minus5],
                }
                self.assertTrue(mod._valid_persisted_store(persisted))
                entry = types.SimpleNamespace(
                    entry_id="adv42d06-store",
                    data={"journal_initialized": True},
                )
                with patch.object(mod, "datetime", Clock):
                    coord = mod.SituarenessCoordinator(
                        make_hass(),
                        cfg,
                        Store(),
                        persisted,
                        entry=entry,
                    )
                self.assertTrue(coord.degraded)
                self.assertEqual(coord.degraded_reason, "journal_lost")
                self.assertTrue(coord.acknowledge_rejected)
                self.assertEqual(coord.consumed_acknowledgements, [ack_utc])
                self.assertEqual(coord.acknowledged_degraded_at, ack_utc)
                self.assertEqual(entry.data["acknowledged_degraded_at"], ack_utc)
                self.assertEqual(entry.data["consumed_acknowledgements"], [ack_utc])

        # 2. Z / -05:00 in entry.data["acknowledged_degraded_at"] (both persisted
        # journal_lost store and missing/empty store journal_lost).
        for label, entry_ack_val in (("Z", ack_z), ("minus5", ack_minus5)):
            for empty_store in (False, True):
                with self.subTest(entry_offset=label, empty_store=empty_store):
                    cfg = mod.validate({**config(), "acknowledge_degraded_at": ack_utc})
                    persisted = (
                        {}
                        if empty_store
                        else {
                            "initialized": True,
                            "was_live": False,
                            "records": {},
                            "degraded": True,
                            "degraded_reason": "journal_lost",
                            "degraded_at": (t0 - timedelta(minutes=10)).isoformat(),
                            "degraded_until": (t0 + timedelta(days=7)).isoformat(),
                        }
                    )
                    entry = types.SimpleNamespace(
                        entry_id=f"adv42d06-entry-{label}-{empty_store}",
                        data={
                            "journal_initialized": True,
                            "journal_lost_at": (t0 - timedelta(minutes=10)).isoformat(),
                            "acknowledged_degraded_at": entry_ack_val,
                        },
                    )
                    with patch.object(mod, "datetime", Clock):
                        coord = mod.SituarenessCoordinator(
                            make_hass(),
                            cfg,
                            Store(),
                            persisted,
                            entry=entry,
                        )
                    self.assertTrue(coord.degraded)
                    self.assertEqual(coord.degraded_reason, "journal_lost")
                    self.assertTrue(coord.acknowledge_rejected)
                    self.assertEqual(coord.consumed_acknowledgements, [ack_utc])
                    self.assertEqual(coord.acknowledged_degraded_at, ack_utc)
                    self.assertEqual(entry.data["acknowledged_degraded_at"], ack_utc)
                    self.assertEqual(entry.data["consumed_acknowledgements"], [ack_utc])

    async def test_adv42d_06_expired_unsent_ack_offset_canonicalization(self):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 20, 0, tzinfo=timezone.utc)
        ack_utc = "2026-11-18T19:55:00+00:00"
        ack_z = "2026-11-18T19:55:00Z"
        ack_minus5 = "2026-11-18T14:55:00-05:00"

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        def make_hass():
            return types.SimpleNamespace(
                data={},
                services=Services(),
                async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                config_entries=types.SimpleNamespace(
                    async_update_entry=lambda ent, data=None: setattr(
                        ent, "data", dict(data)
                    )
                ),
            )

        base_expired_store = {
            "initialized": True,
            "was_live": False,
            "records": {},
            "degraded": False,
            "expired_unsent": 2,
            "expired_unsent_at": (t0 - timedelta(minutes=10)).isoformat(),
            "expired_unsent_until": (t0 + timedelta(days=7)).isoformat(),
            "expired_unsent_reasons": ["age"],
        }

        # 1. Store holds Z and -05:00 offsets on expired_unsent > 0 (not degraded).
        cfg = mod.validate({**config(), "acknowledge_degraded_at": ack_z})
        persisted = {
            **base_expired_store,
            "acknowledged_degraded_at": ack_minus5,
            "consumed_acknowledgements": [ack_z, ack_minus5],
        }
        self.assertTrue(mod._valid_persisted_store(persisted))
        entry = types.SimpleNamespace(
            entry_id="adv42d06-exp-store",
            data={"journal_initialized": True},
        )
        with patch.object(mod, "datetime", Clock):
            coord = mod.SituarenessCoordinator(
                make_hass(),
                cfg,
                Store(),
                persisted,
                entry=entry,
            )
        self.assertFalse(coord.degraded)
        self.assertEqual(coord.expired_unsent, 2)
        self.assertTrue(coord.acknowledge_rejected)
        self.assertEqual(coord.consumed_acknowledgements, [ack_utc])
        self.assertEqual(coord.acknowledged_degraded_at, ack_utc)

        # 2. entry.data["acknowledged_degraded_at"] holds Z / -05:00 on expired_unsent > 0.
        for label, entry_ack_val in (("Z", ack_z), ("minus5", ack_minus5)):
            with self.subTest(entry_offset=label):
                entry = types.SimpleNamespace(
                    entry_id=f"adv42d06-exp-entry-{label}",
                    data={
                        "journal_initialized": True,
                        "acknowledged_degraded_at": entry_ack_val,
                    },
                )
                with patch.object(mod, "datetime", Clock):
                    coord = mod.SituarenessCoordinator(
                        make_hass(),
                        cfg,
                        Store(),
                        dict(base_expired_store),
                        entry=entry,
                    )
                self.assertFalse(coord.degraded)
                self.assertEqual(coord.expired_unsent, 2)
                self.assertTrue(coord.acknowledge_rejected)
                self.assertEqual(coord.consumed_acknowledgements, [ack_utc])
                self.assertEqual(coord.acknowledged_degraded_at, ack_utc)
                self.assertEqual(entry.data["acknowledged_degraded_at"], ack_utc)
                self.assertEqual(entry.data["consumed_acknowledgements"], [ack_utc])

        # 3. Direct _record_consumed_ack and unvalidated raw offset config canonicalize cleanly.
        raw_cfg = {**config(), "acknowledge_degraded_at": ack_minus5}
        entry_raw = types.SimpleNamespace(
            entry_id="adv42d06-raw",
            data={"journal_initialized": True},
        )
        with patch.object(mod, "datetime", Clock):
            coord_raw = mod.SituarenessCoordinator(
                make_hass(),
                raw_cfg,
                Store(),
                dict(base_expired_store),
                entry=entry_raw,
            )
        self.assertEqual(coord_raw.expired_unsent, 0)
        self.assertFalse(coord_raw.acknowledge_rejected)
        self.assertEqual(coord_raw.consumed_acknowledgements, [ack_utc])
        self.assertEqual(coord_raw.acknowledged_degraded_at, ack_utc)
        coord_raw._record_consumed_ack(ack_z)
        self.assertEqual(coord_raw.consumed_acknowledgements, [ack_utc])
        self.assertEqual(entry_raw.data["acknowledged_degraded_at"], ack_utc)
        self.assertEqual(entry_raw.data["consumed_acknowledgements"], [ack_utc])

    async def test_adv42d_01_conflicting_cancel_does_not_taint_sibling_or_duplicate_deliver(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 20, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        def make_ev(
            name,
            minutes,
            refs=(),
            message_type="Update",
            instruction="Take shelter now.",
        ):
            ev = d.normalize(feature())
            url = f"https://api.weather.gov/alerts/{name}"
            sent = (t0 + timedelta(minutes=minutes)).isoformat()
            ev.update(
                id=url,
                sent=sent,
                effective=sent,
                onset=sent,
                expires=(t0 + timedelta(hours=2)).isoformat(),
                ends=(t0 + timedelta(hours=2)).isoformat(),
                message_type=message_type,
                instruction=instruction,
                cap_identity=["nws@example.test", name, sent],
                references=[ref["id"] for ref in refs],
                reference_identities=[ref["cap_identity"] for ref in refs],
                cap_references_valid=True,
            )
            return ev

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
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
        store = Store()
        coord = mod.SituarenessCoordinator(hass, live_cfg, store, {})

        r = make_ev("adv42d01-r", -20, message_type="Alert")
        x = make_ev("adv42d01-x", -15, [r], message_type="Update")
        u_x = make_ev(
            "adv42d01-ux",
            -10,
            [x],
            message_type="Update",
            instruction="Take shelter immediately in basement.",
        )
        sib = make_ev(
            "adv42d01-sib",
            -8,
            [r],
            message_type="Update",
            instruction="Take shelter in an interior room now.",
        )

        # Poll 1: [r, x, u_x, sib] -> u_x and sib qualify and deliver once each.
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[r, x, u_x, sib]),
        ):
            h1 = await coord._async_update_data()
        self.assertFalse(h1["shadow"])
        self.assertEqual(coord.records[u_x["id"]]["state"], "active")
        self.assertEqual(coord.records[sib["id"]]["state"], "active")
        self.assertEqual(len(srv.calls), 2)

        # Poll 2: [u_x, sib, c_bad] where c_bad references x with conflicting CAP tuple.
        Clock.current = t0 + timedelta(minutes=1)
        c_bad = make_ev("adv42d01-cbad", -5, [x], message_type="Cancel")
        c_bad["reference_identities"] = [
            ["other@example.test", "adv42d01-x", x["sent"]]
        ]
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[u_x, sib, c_bad]),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(coord.records[u_x["id"]]["state"], "quarantined")
        self.assertEqual(coord.records[sib["id"]]["state"], "active")
        self.assertEqual(h2["planned_count"], 0)
        self.assertEqual(len(srv.calls), 2)

        # Poll 3: [u_x, sib, c_bad] -> sib stays active with zero duplicate service calls.
        Clock.current = t0 + timedelta(minutes=2)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[u_x, sib, c_bad]),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(coord.records[u_x["id"]]["state"], "quarantined")
        self.assertEqual(coord.records[sib["id"]]["state"], "active")
        self.assertEqual(h3["planned_count"], 0)
        self.assertEqual(len(srv.calls), 2)

    async def test_adv42d_02_mutated_update_references_stay_quarantined_without_sibling_taint(
        self,
    ):
        import copy
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 20, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        def make_ev(
            name,
            minutes,
            refs=(),
            message_type="Update",
            instruction="Take shelter now.",
        ):
            ev = d.normalize(feature())
            url = f"https://api.weather.gov/alerts/{name}"
            sent = (t0 + timedelta(minutes=minutes)).isoformat()
            ev.update(
                id=url,
                sent=sent,
                effective=sent,
                onset=sent,
                expires=(t0 + timedelta(hours=2)).isoformat(),
                ends=(t0 + timedelta(hours=2)).isoformat(),
                message_type=message_type,
                instruction=instruction,
                cap_identity=["nws@example.test", name, sent],
                references=[ref["id"] for ref in refs],
                reference_identities=[ref["cap_identity"] for ref in refs],
                cap_references_valid=True,
            )
            return ev

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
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
        store = Store()
        coord = mod.SituarenessCoordinator(hass, live_cfg, store, {})

        r = make_ev("adv42d02-r", -20, message_type="Alert")
        x = make_ev("adv42d02-x", -15, [r], message_type="Update")
        u_x = make_ev(
            "adv42d02-ux",
            -10,
            [x],
            message_type="Update",
            instruction="Take shelter immediately in basement.",
        )
        sib = make_ev(
            "adv42d02-sib",
            -8,
            [r],
            message_type="Update",
            instruction="Take shelter in an interior room now.",
        )
        orig_cap_refs = copy.deepcopy(u_x["reference_identities"])

        # Poll 1: [r, x, u_x, sib] -> u_x and sib qualify and deliver once each.
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[r, x, u_x, sib]),
        ):
            h1 = await coord._async_update_data()
        self.assertFalse(h1["shadow"])
        self.assertEqual(coord.records[u_x["id"]]["state"], "active")
        self.assertEqual(coord.records[u_x["id"]]["cap_references"], orig_cap_refs)
        self.assertEqual(coord.records[sib["id"]]["state"], "active")
        self.assertEqual(len(srv.calls), 2)

        # Poll 2: [u_x_mut, sib] with identical cap_identity on u_x_mut but mutated references.
        Clock.current = t0 + timedelta(minutes=1)
        u_x_mut = copy.deepcopy(u_x)
        u_x_mut["references"] = [r["id"], x["id"]]
        u_x_mut["reference_identities"] = [r["cap_identity"], x["cap_identity"]]
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[u_x_mut, sib]),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(coord.records[u_x["id"]]["state"], "quarantined")
        self.assertEqual(coord.records[u_x["id"]]["cap_references"], orig_cap_refs)
        self.assertEqual(coord.records[sib["id"]]["state"], "active")
        self.assertEqual(h2["planned_count"], 0)
        self.assertEqual(len(srv.calls), 2)

        # Poll 3: [u_x_mut, sib] -> u_x stays quarantined preserving orig_cap_refs,
        # sib stays active, and zero duplicate live service calls fire.
        Clock.current = t0 + timedelta(minutes=2)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[u_x_mut, sib]),
        ):
            h3 = await coord._async_update_data()
        self.assertEqual(coord.records[u_x["id"]]["state"], "quarantined")
        self.assertEqual(coord.records[u_x["id"]]["cap_references"], orig_cap_refs)
        self.assertEqual(coord.records[sib["id"]]["state"], "active")
        self.assertEqual(h3["planned_count"], 0)
        self.assertEqual(len(srv.calls), 2)

    async def test_adv42d_03_cancel_overflow_order_invariant_across_poll_limits(self):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 20, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                return cls.current

        def build_feeds():
            sent = (t0 - timedelta(minutes=5)).isoformat()
            expires = (t0 + timedelta(hours=2)).isoformat()
            template = d.normalize(feature())
            template.update(
                sent=sent,
                effective=sent,
                onset=sent,
                expires=expires,
                ends=expires,
                cap_identity=None,
                reference_identities=[],
                cap_references_valid=False,
                references=[],
                references_complete=True,
            )
            bad_cancel = {
                **template,
                "id": "https://api.weather.gov/alerts/adv42d03-cancel",
                "message_type": "Cancel",
                "references": ["https://api.weather.gov/alerts/adv42d03-target"],
                "reference_identities": [None],
            }
            bad_updates = [
                {
                    **template,
                    "id": f"https://api.weather.gov/alerts/adv42d03-u-{idx}",
                    "message_type": "Update",
                }
                for idx in range(5000)
            ]
            return (
                ("cancel_first", [bad_cancel, *bad_updates]),
                ("cancel_last", [*bad_updates, bad_cancel]),
            )

        feeds = await asyncio.to_thread(build_feeds)

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }

        for label, feed in feeds:
            with self.subTest(order=label):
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
                coord = mod.SituarenessCoordinator(hass, live_cfg, Store(), {})

                async def fake_fetch(*_args, current_feed=feed):
                    return current_feed

                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", fake_fetch),
                ):
                    health = await coord._async_update_data()
                self.assertTrue(health["evidence_degraded"])
                self.assertEqual(health["degraded_reason"], "malformed_cancellation")
                self.assertTrue(health["quarantine_ambiguous"])
                self.assertTrue(health["output_blocked"])
                self.assertTrue(coord.degraded)
                self.assertEqual(srv.calls, [])

    async def test_adv43c_01_overflow_preserves_cancelled_actions_for_continuing_segment(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 21, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def make(name, seconds, refs=(), kind="Update", valid=True):
            ev = d.normalize(feature())
            ev.update(id="https://api.weather.gov/alerts/" + name, message_type=kind)
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", 1800),
                ("ends", 1800),
            ]:
                ev[field] = (Clock.current + timedelta(seconds=delta)).isoformat()
            if valid:
                ev["cap_identity"] = ["nws@example.test", name, ev["sent"]]
                ev["references"] = [ref["id"] for ref in refs]
                ev["reference_identities"] = [ref["cap_identity"] for ref in refs]
                ev["cap_references_valid"] = True
            else:
                ev["cap_identity"] = None
                ev["references"] = []
                ev["reference_identities"] = []
                ev["cap_references_valid"] = False
            return ev

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        srv = Services()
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

        f1_a = make("adv43c01-a", -100, kind="Alert")
        fp1 = d.fingerprint(f1_a, d.qualify(f1_a, live_cfg, Clock.current))

        # Poll 1: F1-A active with fp1 delivered.
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f1_a]),
        ):
            await coord._async_update_data()
        self.assertEqual(len(srv.calls), 1)
        self.assertIn(fp1, coord.records[f1_a["id"]]["actions"])

        # Poll 2: F1-C cancels F1-A.
        Clock.current = t0 + timedelta(minutes=1)
        f1_c = make("adv43c01-c", -60, [f1_a], kind="Cancel")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f1_c]),
        ):
            await coord._async_update_data()
        self.assertEqual(coord.records[f1_a["id"]]["state"], "cancelled")
        self.assertIn(fp1, coord.records[f1_a["id"]]["actions"])

        bad_cancels = []
        for idx in range(51):
            bad_c = make(f"adv43c01-bad-{idx}", -20, kind="Cancel", valid=False)
            bad_c["references"] = [
                f"https://api.weather.gov/alerts/adv43c01-t-{idx}-{j}"
                for j in range(100)
            ]
            bad_c["reference_identities"] = [None] * 100
            bad_cancels.append(bad_c)

        # Poll 2b: persist 3,000 uncertain_targets cleanly (<= 5,000 poll quarantine cap).
        Clock.current = t0 + timedelta(seconds=90)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=bad_cancels[:30]),
        ):
            h2b = await coord._async_update_data()
        self.assertFalse(h2b["evidence_degraded"])
        self.assertFalse(h2b["quarantine_ambiguous"])

        # Poll 3: +2,100 uncertain_targets => cumulative 5,100 > 5,000 (CancellationEvidenceOverflow
        # with 0 evicted records and effective_quarantine_all=False) alongside [F1-A, F1-U(F1-C)] repeating fp1.
        Clock.current = t0 + timedelta(minutes=2)
        f1_u = make("adv43c01-u", -30, [f1_c], kind="Update")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f1_a, f1_u, *bad_cancels[30:51]]),
        ):
            h3 = await coord._async_update_data()
        self.assertTrue(h3["evidence_degraded"])
        self.assertEqual(h3["degraded_reason"], "cancellation_evidence_overflow")
        self.assertFalse(h3["quarantine_ambiguous"])
        self.assertEqual(h3["withheld_count"], 1)
        self.assertIn(fp1, coord.records[f1_a["id"]]["actions"])

        # Reload with valid acknowledge_degraded_at.
        Clock.current = t0 + timedelta(minutes=4)
        ack_cfg = {**live_cfg, "acknowledge_degraded_at": h3["degraded_at"]}
        srv_reload = Services()
        hass_reload = types.SimpleNamespace(
            data={},
            services=srv_reload,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        with patch.object(mod, "datetime", Clock):
            coord2 = mod.SituarenessCoordinator(
                hass_reload,
                ack_cfg,
                Store(),
                store.saved[-1],
            )
        self.assertFalse(coord2.degraded)
        self.assertIn(fp1, coord2.records[f1_a["id"]]["actions"])

        # Poll 4: continuing segment F1-B(F1-A) repeating fp1 must be quarantined with 0 live calls.
        f1_b = make("adv43c01-b", -10, [f1_a], kind="Update")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f1_b]),
        ):
            h4 = await coord2._async_update_data()
        self.assertEqual(coord2.records[f1_b["id"]]["state"], "quarantined")
        self.assertIn(fp1, coord2.records[f1_a["id"]]["actions"])
        self.assertEqual(h4["delivery_attempts"], 0)
        self.assertEqual(len(srv_reload.calls), 0)

    async def test_adv43c_02_degraded_strip_preserves_quarantined_pre_cancel_actions_and_retry(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 22, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def make(name, seconds, refs=(), kind="Update", eligible=True, valid=True):
            raw = feature()
            if not eligible:
                raw["properties"]["geocode"] = {"SAME": ["999999"], "UGC": ["ZZZ999"]}
                raw["geometry"] = {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [0.0, 0.0],
                            [0.0, 1.0],
                            [1.0, 1.0],
                            [1.0, 0.0],
                            [0.0, 0.0],
                        ]
                    ],
                }
            ev = d.normalize(raw)
            ev.update(id="https://api.weather.gov/alerts/" + name, message_type=kind)
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", 1800),
                ("ends", 1800),
            ]:
                ev[field] = (Clock.current + timedelta(seconds=delta)).isoformat()
            if valid:
                ev["cap_identity"] = ["nws@example.test", name, ev["sent"]]
                ev["references"] = [ref["id"] for ref in refs]
                ev["reference_identities"] = [ref["cap_identity"] for ref in refs]
                ev["cap_references_valid"] = True
            else:
                ev["cap_identity"] = None
                ev["references"] = [ref["id"] for ref in refs]
                ev["reference_identities"] = [None for _ in refs]
                ev["cap_references_valid"] = False
            return ev

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                raise RuntimeError("transient error")

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        store = Store()
        fail_hass = types.SimpleNamespace(
            data={},
            services=FailingServices(),
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord = mod.SituarenessCoordinator(
            fail_hass,
            live_cfg,
            store,
            {"initialized": True, "was_live": True, "records": {}},
        )

        # Poll 1: F2-R (ineligible outside polygon) -> F2-ADESC(F2-R) qualifies, fails delivery.
        f2_r = make("adv43c02-r", -120, kind="Alert", eligible=False)
        f2_adesc = make("adv43c02-adesc", -90, [f2_r], kind="Update", eligible=True)
        fp1 = d.fingerprint(f2_adesc, d.qualify(f2_adesc, live_cfg, Clock.current))

        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f2_r, f2_adesc]),
        ):
            await coord._async_update_data()
        self.assertEqual(len(coord.outbox), 1)
        self.assertIn(fp1, coord.records[f2_adesc["id"]]["actions"])

        # Poll 2: F2-CR(F2-R) + F2-UR(F2-CR) + unrelated malformed cancel (malformed_cancellation).
        Clock.current = t0 + timedelta(minutes=1)
        f2_cr = make("adv43c02-cr", -60, [f2_r], kind="Cancel", eligible=False)
        f2_ur = make("adv43c02-ur", -30, [f2_cr], kind="Update", eligible=True)
        bad_cancel = make(
            "adv43c02-bad-c",
            -20,
            kind="Cancel",
            valid=False,
        )
        bad_cancel["references_complete"] = False
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f2_cr, f2_ur, bad_cancel]),
        ):
            h2 = await coord._async_update_data()
        self.assertEqual(h2["degraded_reason"], "malformed_cancellation")
        self.assertEqual(coord.records[f2_adesc["id"]]["state"], "quarantined")
        self.assertIn(fp1, coord.records[f2_adesc["id"]]["actions"])
        self.assertEqual(len(coord.outbox), 1)

        # Reload with valid acknowledge_degraded_at.
        Clock.current = t0 + timedelta(minutes=3)
        ack_cfg = {**live_cfg, "acknowledge_degraded_at": h2["degraded_at"]}
        srv_reload = Services()
        hass_reload = types.SimpleNamespace(
            data={},
            services=srv_reload,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        with patch.object(mod, "datetime", Clock):
            coord2 = mod.SituarenessCoordinator(
                hass_reload,
                ack_cfg,
                Store(),
                store.saved[-1],
            )
        self.assertFalse(coord2.degraded)

        # Poll 3: [F2-ADESC, F2-B(F2-R)] repeating fp1 -> suspended outbox retry preserved,
        # F2-B quarantined, and 0 live calls.
        f2_b = make("adv43c02-b", -10, [f2_r], kind="Update", eligible=True)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f2_adesc, f2_b]),
        ):
            h3 = await coord2._async_update_data()
        self.assertEqual(len(coord2.outbox), 1)
        self.assertEqual(h3["expired_unsent"], 0)
        self.assertEqual(coord2.records[f2_b["id"]]["state"], "quarantined")
        self.assertEqual(h3["delivery_attempts"], 0)
        self.assertEqual(len(srv_reload.calls), 0)

        # Companion check: outbox_overflow calling _strip_withheld_actions preserves
        # quarantined and cancellation-scope-uncertain pre-cancellation actions.
        group_key = "grp-1"
        companion_records = {
            f2_adesc["id"]: {
                "state": "quarantined",
                "updated": Clock.current.isoformat(),
                "actions": {fp1: {"sent": Clock.current.isoformat()}},
            },
            "https://api.weather.gov/alerts/adv43c02-uncertain": {
                "state": "active",
                "reasons": ["cancellation scope uncertain"],
                "updated": Clock.current.isoformat(),
                "actions": {fp1: {"sent": Clock.current.isoformat()}},
            },
        }
        companion_plans = [{"id": f2_b["id"], "fingerprint": fp1}]
        companion_groups = {
            f2_adesc["id"]: group_key,
            f2_b["id"]: group_key,
            "https://api.weather.gov/alerts/adv43c02-uncertain": group_key,
        }
        mod._strip_withheld_actions(
            companion_records,
            companion_plans,
            companion_groups,
            Clock.current,
            strip_prior_shadow=True,
        )
        self.assertIn(fp1, companion_records[f2_adesc["id"]]["actions"])
        self.assertIn(
            fp1,
            companion_records["https://api.weather.gov/alerts/adv43c02-uncertain"][
                "actions"
            ],
        )

    async def test_adv43c_03_cancelled_outbox_does_not_steal_post_cancel_renewal_budget(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 23, 0, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def make(name, seconds, refs=(), kind="Update"):
            ev = d.normalize(feature())
            ev.update(id="https://api.weather.gov/alerts/" + name, message_type=kind)
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", 1800),
                ("ends", 1800),
            ]:
                ev[field] = (Clock.current + timedelta(seconds=delta)).isoformat()
            ev["cap_identity"] = ["nws@example.test", name, ev["sent"]]
            ev["references"] = [ref["id"] for ref in refs]
            ev["reference_identities"] = [ref["cap_identity"] for ref in refs]
            ev["cap_references_valid"] = True
            return ev

        class FlakyServices(Services):
            def __init__(self, fail_calls):
                super().__init__()
                self.fail_calls = fail_calls

            async def async_call(self, *args, **kwargs):
                if self.fail_calls > 0:
                    self.fail_calls -= 1
                    raise RuntimeError("transient failure")
                await super().async_call(*args, **kwargs)

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }

        # Sub-case 3a: F3A-A reaches attempts == 2; Poll 3 brings F3A-C(F3A-A) + F3A-U(F3A-C)
        # with transient error -> F3A-A records "cancelled" and F3A-U gets full 3-attempt budget.
        srv_3a = FlakyServices(fail_calls=4)
        hass_3a = types.SimpleNamespace(
            data={},
            services=srv_3a,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord_3a = mod.SituarenessCoordinator(
            hass_3a,
            live_cfg,
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )
        f3a_a = make("adv43c03-3a-a", -120, kind="Alert")

        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3a_a]),
        ):
            await coord_3a._async_update_data()
        self.assertEqual(coord_3a.outbox[0]["attempts"], 1)

        Clock.current = t0 + timedelta(minutes=1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3a_a]),
        ):
            await coord_3a._async_update_data()
        self.assertEqual(coord_3a.outbox[0]["attempts"], 2)

        Clock.current = t0 + timedelta(minutes=2)
        f3a_c = make("adv43c03-3a-c", -60, [f3a_a], kind="Cancel")
        f3a_u = make("adv43c03-3a-u", -30, [f3a_c], kind="Update")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3a_c, f3a_u]),
        ):
            h3a = await coord_3a._async_update_data()
        self.assertIn("cancelled", h3a["expired_unsent_reasons"])
        self.assertEqual(len(coord_3a.outbox), 1)
        self.assertEqual(coord_3a.outbox[0]["incident_id"], f3a_u["id"])
        self.assertEqual(coord_3a.outbox[0]["attempts"], 1)

        # Second attempt fails transiently (attempts == 2), third succeeds.
        Clock.current = t0 + timedelta(minutes=3)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3a_u]),
        ):
            await coord_3a._async_update_data()
        self.assertEqual(coord_3a.outbox[0]["attempts"], 2)

        Clock.current = t0 + timedelta(minutes=4)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3a_u]),
        ):
            h3a_ok = await coord_3a._async_update_data()
        self.assertEqual(coord_3a.outbox, [])
        self.assertEqual(h3a_ok["delivery_failures"], 0)
        self.assertEqual(len(srv_3a.calls), 1)

        # Sub-case 3b: F3B-A created ~14m59.9s before Poll 2 (attempts == 2);
        # Poll 2 brings F3B-C(F3B-A) + F3B-U(F3B-C) with >0.15s before delivery ->
        # F3B-U gets fresh created == now targets and delivers without "age" expiry.
        Clock.current = t0
        srv_3b = FlakyServices(fail_calls=3)
        hass_3b = types.SimpleNamespace(
            data={},
            services=srv_3b,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        coord_3b = mod.SituarenessCoordinator(
            hass_3b,
            live_cfg,
            Store(),
            {"initialized": True, "was_live": True, "records": {}},
        )
        f3b_a = make("adv43c03-3b-a", -120, kind="Alert")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3b_a]),
        ):
            await coord_3b._async_update_data()
        Clock.current = t0 + timedelta(minutes=1)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3b_a]),
        ):
            await coord_3b._async_update_data()
        self.assertEqual(coord_3b.outbox[0]["attempts"], 2)

        # Advance to 14m59.9s after t0; Poll 3 queues F3B-U with fresh created == poll2_now
        # and records "cancelled" for F3B-A.
        poll2_now = t0 + timedelta(minutes=14, seconds=59, milliseconds=900)
        Clock.current = poll2_now
        f3b_c = make("adv43c03-3b-c", -60, [f3b_a], kind="Cancel")
        f3b_u = make("adv43c03-3b-u", -30, [f3b_c], kind="Update")
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3b_c, f3b_u]),
        ):
            h3b = await coord_3b._async_update_data()

        self.assertEqual(h3b["expired_unsent_reasons"], ["cancelled"])
        self.assertNotIn("age", h3b["expired_unsent_reasons"])
        self.assertEqual(len(coord_3b.outbox), 1)
        self.assertEqual(coord_3b.outbox[0]["incident_id"], f3b_u["id"])
        self.assertEqual(coord_3b.outbox[0]["attempts"], 1)
        self.assertEqual(coord_3b.outbox[0]["created"], poll2_now.isoformat())

        # Advance >0.15s past the 15-minute mark from t0 (t0 + 15m00.15s) and deliver F3B-U.
        Clock.current = poll2_now + timedelta(milliseconds=250)
        ok_3b = Services()
        coord_3b.hass = types.SimpleNamespace(
            data={},
            services=ok_3b,
            async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
            config_entries=types.SimpleNamespace(
                async_update_entry=lambda ent, data=None: setattr(ent, "data", data)
            ),
        )
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[f3b_u]),
        ):
            h3b_ok = await coord_3b._async_update_data()

        self.assertEqual(len(ok_3b.calls), 1)
        self.assertEqual(coord_3b.outbox, [])
        self.assertEqual(h3b_ok["delivery_failures"], 0)
        self.assertNotIn("age", h3b_ok["expired_unsent_reasons"])

    async def test_adv44b_01_quarantined_retry_does_not_migrate_to_sibling_expiry_update_or_on_cancel(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 23, 30, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def make(name, seconds, refs=(), kind="Update", expires_delta=1800):
            ev = d.normalize(feature())
            ev.update(id="https://api.weather.gov/alerts/" + name, message_type=kind)
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", expires_delta),
                ("ends", expires_delta),
            ]:
                ev[field] = (Clock.current + timedelta(seconds=delta)).isoformat()
            ev["cap_identity"] = ["nws@example.test", name, ev["sent"]]
            ev["references"] = [ref["id"] for ref in refs]
            ev["reference_identities"] = [ref["cap_identity"] for ref in refs]
            ev["cap_references_valid"] = True
            return ev

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                raise RuntimeError("delivery failure")

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one", "mobile_app_two"],
            "tts_entity": None,
        }

        root = make("adv44b01-root", -120, kind="Alert")
        sib_a = make("adv44b01-a", -100, [root], kind="Update")
        sib_b = make("adv44b01-b", -80, [root], kind="Update")
        sib_b2 = make("adv44b01-b2", -60, [sib_b], kind="Update", expires_delta=3600)
        cancel_a = make("adv44b01-c2", -40, [sib_a], kind="Cancel")

        hass = types.SimpleNamespace(
            data={},
            services=FailingServices(),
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

        # Poll 1: root + A; A fails delivery -> 2 pending outbox items on A.
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[root, sib_a]),
        ):
            await coord._async_update_data()
        self.assertEqual(len(coord.outbox), 2)
        self.assertTrue(all(x["incident_id"] == sib_a["id"] for x in coord.outbox))

        # Poll 2: A is quarantined while suspended retries remain on A.
        Clock.current = t0 + timedelta(seconds=30)
        q_a = collector.CollectedEvents([], 1, [[sib_a["id"]]], False)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=q_a),
        ):
            await coord._async_update_data()
        self.assertEqual(coord.records[sib_a["id"]]["state"], "quarantined")
        self.assertEqual(len(coord.outbox), 2)

        # Poll 3: B becomes active while A remains quarantined in prior_records;
        # suspended retries remain on A with 0 live calls.
        Clock.current = t0 + timedelta(seconds=60)
        ok_srv = Services()
        coord.hass.services = ok_srv
        q_b = collector.CollectedEvents([sib_b], 1, [[sib_a["id"]]], False)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=q_b),
        ):
            await coord._async_update_data()
        self.assertEqual(ok_srv.calls, [])
        self.assertEqual(coord.records[sib_a["id"]]["state"], "quarantined")
        self.assertEqual(coord.records[sib_b["id"]]["state"], "active")
        self.assertEqual(len(coord.outbox), 2)

        # Path 1a: B2 (expiry-only update of B, not in prior_records) arrives while A remains
        # quarantined -> 0 live calls, suspended retries remain on A.
        Clock.current = t0 + timedelta(seconds=90)
        ok_srv.calls.clear()
        q_b2 = collector.CollectedEvents([sib_b2], 1, [[sib_a["id"]]], False)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=q_b2),
        ):
            await coord._async_update_data()
        self.assertEqual(ok_srv.calls, [])
        self.assertEqual(len(coord.outbox), 2)
        self.assertTrue(all(x["incident_id"] == sib_a["id"] for x in coord.outbox))

        # Path 1b: C2 cancels A ("quarantined" -> "cancelled") alongside active B2 ->
        # 0 live calls, expired_unsent == 2, expired_unsent_reasons == ["cancelled"].
        Clock.current = t0 + timedelta(seconds=120)
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=[cancel_a, sib_b2]),
        ):
            h_cancel = await coord._async_update_data()
        self.assertEqual(ok_srv.calls, [])
        self.assertEqual(coord.outbox, [])
        self.assertEqual(h_cancel["expired_unsent"], 2)
        self.assertEqual(h_cancel["expired_unsent_reasons"], ["cancelled"])

    async def test_adv44b_02_collector_id_cap_overflow_propagates_order_invariantly_for_invalid_cancel(
        self,
    ):
        from datetime import datetime, timedelta, timezone
        import json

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

        now = datetime(2026, 11, 18, 23, 45, tzinfo=timezone.utc)
        cfut_id = "https://api.weather.gov/alerts/adv44b02-cfut"
        r1_id = "https://api.weather.gov/alerts/adv44b02-r1"

        def make_feat(name):
            feat = feature()
            feat["id"] = "https://api.weather.gov/alerts/" + name
            return feat

        m0 = make_feat("adv44b02-m0")
        m0["properties"]["messageType"] = "Update"
        m0["properties"]["references"] = [{"@id": cfut_id}, {"@id": r1_id}]
        m0["properties"]["headline"] = 123

        filler = []
        for i in range(1, 5002):
            m = make_feat(f"adv44b02-m{i}")
            m["properties"]["messageType"] = "Update"
            m["properties"]["headline"] = 123
            filler.append(m)

        cfut = make_feat("adv44b02-cfut")
        cfut["properties"]["messageType"] = "Cancel"
        cfut["properties"]["sent"] = (now + timedelta(hours=2)).isoformat()
        cfut["properties"]["effective"] = (now - timedelta(minutes=10)).isoformat()
        cfut["properties"]["onset"] = (now - timedelta(minutes=10)).isoformat()
        cfut["properties"]["expires"] = (now + timedelta(hours=3)).isoformat()
        cfut["properties"]["ends"] = (now + timedelta(hours=3)).isoformat()
        cfut["properties"]["references"] = [{"@id": r1_id}]

        for order_name, feats in [
            ("order_a", [m0, *filler, cfut]),
            ("order_b", [*filler, m0, cfut]),
        ]:
            with self.subTest(order=order_name):
                payload = json.dumps(
                    {"type": "FeatureCollection", "features": feats}
                ).encode()

                class Resp:
                    status = 200

                    def __init__(self, body):
                        self._body = body

                    class _Content:
                        def __init__(self, body):
                            self._body = body

                        async def iter_chunked(self, _n):
                            yield self._body

                    @property
                    def content(self):
                        return self._Content(self._body)

                    async def __aenter__(self):
                        return self

                    async def __aexit__(self, *args):
                        return False

                class Sess:
                    def get(self, *args, **kwargs):
                        return Resp(payload)

                collected = await collector.fetch(Sess(), ["NY"])
                (
                    _,
                    _conflicting_cancel,
                    _recoverable,
                    malformed_cancel,
                    quarantine_ambiguous,
                ) = mod._resolve_and_scan_candidates(
                    {}, collected, collected.all_events, now
                )
                self.assertTrue(malformed_cancel)
                self.assertTrue(quarantine_ambiguous)

    async def test_adv44b_05_malformed_feature_colliding_with_prior_cancel_latches_conflicting_cancellation(
        self,
    ):
        from datetime import datetime, timedelta, timezone
        import json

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

        t0 = datetime(2026, 11, 18, 23, 50, tzinfo=timezone.utc)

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
        root_feat = feature()
        root_feat["id"] = "https://api.weather.gov/alerts/adv44b05-root"
        root = d.normalize(root_feat)
        c1_id = "https://api.weather.gov/alerts/adv44b05-c1"
        c1_feat = feature()
        c1_feat["id"] = c1_id
        c1 = d.normalize(c1_feat)
        c1.update(
            id=c1_id,
            message_type="Cancel",
            sent=(t0 - timedelta(seconds=30)).isoformat(),
            cap_identity=["nws@example.test", "adv44b05-c1", c1["sent"]],
            references=[root["id"]],
            reference_identities=[root["cap_identity"]],
            cap_references_valid=True,
        )

        class Resp:
            status = 200

            def __init__(self, body):
                self._body = body

            class _Content:
                def __init__(self, body):
                    self._body = body

                async def iter_chunked(self, _n):
                    yield self._body

            @property
            def content(self):
                return self._Content(self._body)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class Sess:
            def __init__(self, body):
                self._body = body

            def get(self, *args, **kwargs):
                return Resp(self._body)

        corrupt_c1 = {"type": "Feature", "id": c1_id, "properties": "corrupt"}
        unrelated_malformed = [
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/adv44b05-bad-{i}",
                "properties": "corrupt",
            }
            for i in range(5001)
        ]

        for mode, feats in [
            ("solo", [corrupt_c1]),
            ("after_5001_malformed", [*unrelated_malformed, corrupt_c1]),
        ]:
            with self.subTest(mode=mode):
                Clock.current = t0
                hass = types.SimpleNamespace(
                    data={},
                    services=Services(),
                    async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                    config_entries=types.SimpleNamespace(
                        async_update_entry=lambda ent, data=None: setattr(
                            ent, "data", data
                        )
                    ),
                )
                coord = mod.SituarenessCoordinator(
                    hass,
                    live_cfg,
                    Store(),
                    {"initialized": True, "was_live": True, "records": {}},
                )
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=[root, c1]),
                ):
                    await coord._async_update_data()
                self.assertTrue(coord.records[c1_id]["cancel_message"])

                Clock.current = t0 + timedelta(seconds=30)
                payload = json.dumps(
                    {"type": "FeatureCollection", "features": feats}
                ).encode()
                collected = await collector.fetch(Sess(payload), ["NY"])
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=collected),
                ):
                    health = await coord._async_update_data()
                self.assertTrue(health["evidence_degraded"])
                self.assertEqual(health["degraded_reason"], "conflicting_cancellation")
                self.assertTrue(health["cancellation_uncertain"])

    async def test_adv45_01_quarantine_all_and_raw_non_cancel_ref_do_not_corrupt_persisted_cancel(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def make(name, seconds, refs=(), kind="Alert"):
            ev = d.normalize(feature())
            ev.update(id="https://api.weather.gov/alerts/" + name, message_type=kind)
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", 1800),
                ("ends", 1800),
            ]:
                ev[field] = (Clock.current + timedelta(seconds=delta)).isoformat()
            ev["cap_identity"] = ["nws@example.test", name, ev["sent"]]
            ev["references"] = [ref["id"] for ref in refs]
            ev["reference_identities"] = [ref["cap_identity"] for ref in refs]
            ev["cap_references_valid"] = True
            return ev

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }
        r1 = make("adv4501-r1", -120, kind="Alert")
        a1 = make("adv4501-a1", -90, [r1], kind="Update")
        c1 = make("adv4501-c1", -60, [a1], kind="Cancel")
        s1 = make("adv4501-s1", -30, [r1], kind="Alert")
        bad_non_cancel = "https://api.weather.gov/alerts/adv4501-bad-update"

        for variant in ("quarantine_all", "raw_non_cancel_ref"):
            with self.subTest(variant=variant):
                Clock.current = t0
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
                coord = mod.SituarenessCoordinator(
                    hass,
                    live_cfg,
                    Store(),
                    {"initialized": True, "was_live": True, "records": {}},
                )

                # Poll 0: R1, A1, C1 -> C1 is persisted as cancel_message=True without uncertain_targets.
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=[r1, a1, c1]),
                ):
                    await coord._async_update_data()
                self.assertTrue(coord.records[c1["id"]]["cancel_message"])
                self.assertIsNone(coord.records[c1["id"]].get("uncertain_targets"))

                # Poll 1: transient quarantine_all=True or raw non-cancel ref to C1.
                Clock.current = t0 + timedelta(seconds=30)
                if variant == "quarantine_all":
                    poll1 = collector.CollectedEvents([], 1, [], True)
                else:
                    poll1 = collector.CollectedEvents(
                        [],
                        1,
                        [[bad_non_cancel, c1["id"]]],
                        False,
                        quarantined_feature_ids={bad_non_cancel},
                    )
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=poll1),
                ):
                    await coord._async_update_data()
                self.assertIsNone(coord.records[c1["id"]].get("uncertain_targets"))

                # Poll 2: clean poll with S1(R1) + exact replay of C1 -> S1 delivers live.
                Clock.current = t0 + timedelta(seconds=60)
                srv.calls.clear()
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=[s1, c1]),
                ):
                    health = await coord._async_update_data()
                self.assertIsNone(coord.records[c1["id"]].get("uncertain_targets"))
                self.assertEqual(coord.records[s1["id"]]["state"], "active")
                self.assertEqual(health["planned_count"], 1)
                self.assertEqual(len(srv.calls), 1)
                self.assertFalse(
                    d.conflicting_prior_cancel(c1, coord.records[c1["id"]])
                )

    async def test_adv45_02_quarantined_outbox_does_not_migrate_on_ended_or_absent_or_ineligible_across_polls(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def make(name, seconds, refs=(), kind="Update", expires_delta=1800):
            ev = d.normalize(feature())
            ev.update(
                id="https://api.weather.gov/alerts/" + name,
                message_type=kind,
            )
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", expires_delta),
                ("ends", expires_delta),
            ]:
                ev[field] = (Clock.current + timedelta(seconds=delta)).isoformat()
            ev["cap_identity"] = ["nws@example.test", name, ev["sent"]]
            ev["references"] = [ref["id"] for ref in refs]
            ev["reference_identities"] = [ref["cap_identity"] for ref in refs]
            ev["cap_references_valid"] = True
            return ev

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                raise RuntimeError("delivery failure")

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one", "mobile_app_two"],
            "tts_entity": None,
        }

        for mode in ("ended_or_absent", "ineligible"):
            with self.subTest(mode=mode):
                Clock.current = t0
                root = make("adv4502-root", -120, kind="Alert")
                a1 = make(
                    "adv4502-a1",
                    -90,
                    [root],
                    kind="Update",
                    expires_delta=45 if mode == "ineligible" else 1800,
                )
                s1 = make("adv4502-s1", -60, [root], kind="Update")

                hass = types.SimpleNamespace(
                    data={},
                    services=FailingServices(),
                    async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                    config_entries=types.SimpleNamespace(
                        async_update_entry=lambda ent, data=None: setattr(
                            ent, "data", data
                        )
                    ),
                )
                coord = mod.SituarenessCoordinator(
                    hass,
                    live_cfg,
                    Store(),
                    {"initialized": True, "was_live": True, "records": {}},
                )

                # Poll 1: A1 fails delivery -> 2 pending retries on A1.
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=[root, a1]),
                ):
                    await coord._async_update_data()
                self.assertEqual(len(coord.outbox), 2)
                self.assertTrue(all(x["incident_id"] == a1["id"] for x in coord.outbox))

                # Poll 2: A1 quarantined (by CBAD with S1 delivering in ended_or_absent;
                # by non-cancel quarantine in ineligible so A1 can transition to ineligible).
                Clock.current = t0 + timedelta(seconds=30)
                ok_srv = Services()
                coord.hass.services = ok_srv
                if mode == "ended_or_absent":
                    cbad_id = "https://api.weather.gov/alerts/adv4502-cbad"
                    q_poll = collector.CollectedEvents(
                        [s1],
                        1,
                        [[cbad_id, a1["id"]]],
                        False,
                        quarantined_cancel_lineages=[[cbad_id, a1["id"]]],
                        quarantined_feature_ids={cbad_id},
                    )
                    with (
                        patch.object(mod, "datetime", Clock),
                        patch.object(mod, "fetch", return_value=q_poll),
                    ):
                        await coord._async_update_data()
                    self.assertEqual(len(ok_srv.calls), 2)
                    self.assertEqual(coord.records[s1["id"]]["state"], "active")
                    self.assertTrue(
                        all(x.get("migration_blocked") is True for x in coord.outbox)
                    )
                else:
                    q_poll = collector.CollectedEvents([], 1, [[a1["id"]]], False)
                    with (
                        patch.object(mod, "datetime", Clock),
                        patch.object(mod, "fetch", return_value=q_poll),
                    ):
                        await coord._async_update_data()
                    self.assertEqual(ok_srv.calls, [])
                self.assertEqual(coord.records[a1["id"]]["state"], "quarantined")
                self.assertEqual(len(coord.outbox), 2)

                # Poll 3: A1 transitions from quarantined to ended_or_absent or ineligible while S1 stays active -> 0 calls.
                Clock.current = t0 + timedelta(seconds=60)
                ok_srv.calls.clear()
                poll3_events = [s1] if mode == "ended_or_absent" else [s1, a1]
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=poll3_events),
                ):
                    await coord._async_update_data()
                self.assertEqual(ok_srv.calls, [])
                self.assertEqual(coord.records[a1["id"]]["state"], mode)
                self.assertEqual(coord.records[s1["id"]]["state"], "active")

                # Poll 4: clean repeat while A1 stays ended_or_absent/ineligible within 15m -> 0 calls.
                Clock.current = t0 + timedelta(seconds=90)
                ok_srv.calls.clear()
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=poll3_events),
                ):
                    await coord._async_update_data()
                self.assertEqual(ok_srv.calls, [])

    async def test_adv45_03_conflicting_valid_cancel_overflow_does_not_falsely_reject_malformed_cancel_ack(
        self,
    ):
        import asyncio
        import copy
        from datetime import datetime, timedelta, timezone
        import json
        import tempfile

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

        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        class Response:
            def __init__(self, body):
                self.status = 200
                self._body = body

            class _Content:
                def __init__(self, body):
                    self._body = body

                async def iter_chunked(self, _n):
                    yield self._body

            @property
            def content(self):
                return self._Content(self._body)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class Session:
            def __init__(self, response):
                self._response = response

            def get(self, *args, **kwargs):
                return self._response

        fillers = []
        for idx in range(5000):
            f = feature()
            fid = f"adv4503-fill-{idx}"
            f["id"] = f"https://api.weather.gov/alerts/{fid}"
            f["properties"]["id"] = fid
            f["properties"]["headline"] = 123
            fillers.append(f)

        cx_id = "https://api.weather.gov/alerts/adv4503-cx"
        valid_alert = feature()
        valid_alert["id"] = cx_id
        valid_alert["properties"]["id"] = "adv4503-cx"
        valid_alert["properties"]["event"] = "Severe Thunderstorm Warning"
        valid_alert["properties"]["sent"] = (t0 - timedelta(minutes=2)).isoformat()

        valid_cancel = copy.deepcopy(valid_alert)
        valid_cancel["properties"]["messageType"] = "Cancel"
        valid_cancel["properties"]["event"] = "Tornado Warning"
        valid_cancel["properties"]["references"] = [
            {"@id": "https://api.weather.gov/alerts/adv4503-root"}
        ]

        for label, pair in (
            ("cancel_then_alert", [valid_cancel, valid_alert]),
            ("alert_then_cancel", [valid_alert, valid_cancel]),
        ):
            with self.subTest(order=label):
                payload = json.dumps(
                    {"type": "FeatureCollection", "features": [*fillers, *pair]}
                ).encode()
                collected = await collector.fetch(
                    Session(Response(payload)),
                    ["NY"],
                )
                with tempfile.TemporaryDirectory() as tmp:
                    hass = types.SimpleNamespace(
                        data={},
                        services=Services(),
                        state="running",
                        config=types.SimpleNamespace(
                            path=lambda *parts, base=tmp: str(
                                Path(base).joinpath(*parts)
                            )
                        ),
                        config_entries=types.SimpleNamespace(
                            async_update_entry=lambda ent, data=None: setattr(
                                ent, "data", dict(data)
                            )
                        ),
                        async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                    )
                    cfg = {
                        **config(),
                        "acknowledge_degraded_at": (
                            t0 - timedelta(minutes=5)
                        ).isoformat(),
                    }
                    persisted = {
                        "initialized": True,
                        "was_live": False,
                        "records": {},
                        "degraded": True,
                        "degraded_reason": "malformed_cancellation",
                        "degraded_at": (t0 - timedelta(minutes=10)).isoformat(),
                        "degraded_until": (t0 + timedelta(days=7)).isoformat(),
                    }
                    entry = types.SimpleNamespace(
                        entry_id=f"adv4503-{label}",
                        data={"journal_initialized": True},
                    )
                    with (
                        patch.object(mod, "datetime", Clock),
                        patch.object(mod, "fetch", return_value=collected),
                    ):
                        coord = mod.SituarenessCoordinator(
                            hass, cfg, Store(), persisted, entry=entry
                        )
                        health = await coord._async_update_data()
                    self.assertEqual(
                        health["degraded_reason"], "conflicting_cancellation"
                    )
                    self.assertFalse(health["acknowledge_rejected"])

    async def test_adv46_01_transient_quarantine_recovery_and_direct_supersession_migrate_outbox(
        self,
    ):
        from datetime import datetime, timedelta, timezone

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

        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        def make(name, seconds, refs=(), kind="Update"):
            ev = d.normalize(feature())
            ev.update(id="https://api.weather.gov/alerts/" + name, message_type=kind)
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", 1800),
                ("ends", 1800),
            ]:
                ev[field] = (Clock.current + timedelta(seconds=delta)).isoformat()
            ev["cap_identity"] = ["nws@example.test", name, ev["sent"]]
            ev["references"] = [ref["id"] for ref in refs]
            ev["reference_identities"] = [ref["cap_identity"] for ref in refs]
            ev["cap_references_valid"] = True
            return ev

        class FailingServices(Services):
            async def async_call(self, *args, **kwargs):
                raise RuntimeError("delivery failure")

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }

        for mode in (
            "recover_then_supersede",
            "direct_supersede_from_quarantine",
            "two_poll_quarantine_then_direct_supersede",
        ):
            with self.subTest(mode=mode):
                Clock.current = t0
                a1 = make("adv4601-a1", -120, kind="Alert")
                a2 = make("adv4601-a2", -60, [a1], kind="Update")
                hass = types.SimpleNamespace(
                    data={},
                    services=FailingServices(),
                    async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                    config_entries=types.SimpleNamespace(
                        async_update_entry=lambda ent, data=None: setattr(
                            ent, "data", data
                        )
                    ),
                )
                coord = mod.SituarenessCoordinator(
                    hass,
                    live_cfg,
                    Store(),
                    {"initialized": True, "was_live": True, "records": {}},
                )

                # Poll 1: A1 fails delivery -> 1 pending retry on A1.
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=[a1]),
                ):
                    await coord._async_update_data()
                self.assertEqual(len(coord.outbox), 1)
                self.assertEqual(coord.outbox[0]["incident_id"], a1["id"])

                # Poll 2 (and Poll 3 for two_poll_quarantine): transient quarantine_all.
                q_polls = (
                    2 if mode == "two_poll_quarantine_then_direct_supersede" else 1
                )
                for idx in range(q_polls):
                    Clock.current = t0 + timedelta(seconds=30 * (idx + 1))
                    q_res = collector.CollectedEvents([], 1, [], True)
                    with (
                        patch.object(mod, "datetime", Clock),
                        patch.object(mod, "fetch", return_value=q_res),
                    ):
                        await coord._async_update_data()
                    self.assertEqual(coord.records[a1["id"]]["state"], "quarantined")
                    self.assertFalse(coord.outbox[0].get("migration_blocked"))

                if mode == "recover_then_supersede":
                    Clock.current = t0 + timedelta(seconds=60)
                    with (
                        patch.object(mod, "datetime", Clock),
                        patch.object(mod, "fetch", return_value=[a1]),
                    ):
                        await coord._async_update_data()
                    self.assertEqual(coord.records[a1["id"]]["state"], "active")
                    self.assertFalse(coord.outbox[0].get("migration_blocked"))

                # Final poll: equivalent Actual Update A2 supersedes A1 with healthy delivery.
                Clock.current = t0 + timedelta(seconds=120)
                ok_srv = Services()
                coord.hass.services = ok_srv
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=[a2]),
                ):
                    health = await coord._async_update_data()
                self.assertEqual(coord.records[a1["id"]]["state"], "superseded")
                self.assertEqual(coord.records[a2["id"]]["state"], "active")
                self.assertEqual(len(ok_srv.calls), 1)
                self.assertEqual(ok_srv.calls[0][2]["data"]["url"], a2["id"])
                self.assertEqual(coord.outbox, [])
                self.assertEqual(health["expired_unsent"], 0)

    async def test_adv46_02_malformed_actual_cancel_collision_latches_conflicting_cancellation_and_blocks_renewal(
        self,
    ):
        from datetime import datetime, timedelta, timezone
        import json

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

        t0 = datetime(2026, 11, 18, 23, 55, tzinfo=timezone.utc)

        class Clock(datetime):
            current = t0

            @classmethod
            def now(cls, tz=None):
                if tz is not None and cls.current.tzinfo is None:
                    return cls.current.replace(tzinfo=tz)
                return cls.current

        class Response:
            def __init__(self, body):
                self.status = 200
                self._body = body

            class _Content:
                def __init__(self, body):
                    self._body = body

                async def iter_chunked(self, _n):
                    yield self._body

            @property
            def content(self):
                return self._Content(self._body)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class Session:
            def __init__(self, body):
                self._body = body

            def get(self, *args, **kwargs):
                return Response(self._body)

        def make_feat(name, seconds, refs=(), kind="Update"):
            f = feature()
            f["id"] = f"https://api.weather.gov/alerts/{name}"
            f["properties"]["id"] = name
            f["properties"]["messageType"] = kind
            for field, delta in [
                ("sent", seconds),
                ("effective", -120),
                ("onset", -60),
                ("expires", 1800),
                ("ends", 1800),
            ]:
                f["properties"][field] = (
                    Clock.current + timedelta(seconds=delta)
                ).isoformat()
            f["properties"]["references"] = [
                {
                    "@id": r["id"],
                    "identifier": r["properties"]["id"],
                    "sender": r["properties"]["sender"],
                    "sent": r["properties"]["sent"],
                }
                for r in refs
            ]
            return f

        live_cfg = {
            **config(),
            "live_enabled": True,
            "commissioning_passed": True,
            "phones": ["mobile_app_one"],
            "tts_entity": None,
        }

        malformed_5001 = [
            {
                "type": "Feature",
                "id": f"https://api.weather.gov/alerts/adv4602-fill-{i}",
                "properties": "corrupt",
            }
            for i in range(5001)
        ]

        # Subtest 1: Valid C1(A1) persisted, then Poll 2 sends malformed Cancel C1(B1) + renewal U1(C1).
        for mode in ("solo", "before_overflow", "after_overflow"):
            with self.subTest(case=f"valid_cancel_plus_renewal_{mode}"):
                Clock.current = t0
                a1_feat = make_feat("adv4602-a1", -120, kind="Alert")
                c1_feat = make_feat("adv4602-c1", -60, refs=[a1_feat], kind="Cancel")
                u1_feat = make_feat("adv4602-u1", -30, refs=[c1_feat], kind="Update")
                b1_id = "https://api.weather.gov/alerts/adv4602-b1"
                mal_c1 = {
                    "type": "Feature",
                    "id": c1_feat["id"],
                    "properties": {
                        "status": "Actual",
                        "messageType": "Cancel",
                        "headline": 123,
                        "references": [{"@id": b1_id}],
                    },
                }

                ok_srv = Services()
                hass = types.SimpleNamespace(
                    data={},
                    services=ok_srv,
                    async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                    config_entries=types.SimpleNamespace(
                        async_update_entry=lambda ent, data=None: setattr(
                            ent, "data", data
                        )
                    ),
                )
                coord = mod.SituarenessCoordinator(
                    hass,
                    live_cfg,
                    Store(),
                    {"initialized": True, "was_live": True, "records": {}},
                )
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(
                        mod,
                        "fetch",
                        return_value=[d.normalize(a1_feat), d.normalize(c1_feat)],
                    ),
                ):
                    await coord._async_update_data()
                self.assertEqual(coord.records[c1_feat["id"]]["cancel_message"], True)

                Clock.current = t0 + timedelta(seconds=30)
                if mode == "solo":
                    feats = [mal_c1, u1_feat]
                elif mode == "before_overflow":
                    feats = [mal_c1, u1_feat, *malformed_5001]
                else:
                    feats = [*malformed_5001, mal_c1, u1_feat]
                payload = json.dumps(
                    {"type": "FeatureCollection", "features": feats}
                ).encode()
                collected = await collector.fetch(Session(payload), ["NY"])
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=collected),
                ):
                    health = await coord._async_update_data()
                self.assertTrue(health["evidence_degraded"])
                self.assertEqual(health["degraded_reason"], "conflicting_cancellation")
                self.assertTrue(health["cancellation_uncertain"])
                self.assertEqual(coord.records[u1_feat["id"]]["state"], "quarantined")
                self.assertEqual(ok_srv.calls, [])

        # Subtest 2: Targetless persisted cancel uncertain_targets=[] collision latches conflicting_cancellation and preserves [].
        for mode in ("solo", "overflow"):
            with self.subTest(case=f"targetless_cancel_{mode}"):
                Clock.current = t0
                c_empty_id = "https://api.weather.gov/alerts/adv4602-empty"
                b1_id = "https://api.weather.gov/alerts/adv4602-b1"
                mal_empty = {
                    "type": "Feature",
                    "id": c_empty_id,
                    "properties": {
                        "status": "Actual",
                        "messageType": "Cancel",
                        "headline": 123,
                        "references": [{"@id": b1_id}],
                    },
                }
                persisted = {
                    "initialized": True,
                    "was_live": True,
                    "records": {
                        c_empty_id: {
                            "state": "cancelled",
                            "actions": {},
                            "affected": [],
                            "lineage": [c_empty_id],
                            "cancel_message": True,
                            "cancellation_expired": False,
                            "uncertain_targets": [],
                            "reasons": ["quarantined cancellation evidence"],
                            "inactive_since": t0.isoformat(),
                            "updated": t0.isoformat(),
                        }
                    },
                }
                ok_srv = Services()
                hass = types.SimpleNamespace(
                    data={},
                    services=ok_srv,
                    async_add_executor_job=lambda fn, *a: asyncio.to_thread(fn, *a),
                    config_entries=types.SimpleNamespace(
                        async_update_entry=lambda ent, data=None: setattr(
                            ent, "data", data
                        )
                    ),
                )
                coord = mod.SituarenessCoordinator(hass, live_cfg, Store(), persisted)
                Clock.current = t0 + timedelta(seconds=30)
                feats = [mal_empty] if mode == "solo" else [*malformed_5001, mal_empty]
                payload = json.dumps(
                    {"type": "FeatureCollection", "features": feats}
                ).encode()
                collected = await collector.fetch(Session(payload), ["NY"])
                with (
                    patch.object(mod, "datetime", Clock),
                    patch.object(mod, "fetch", return_value=collected),
                ):
                    health = await coord._async_update_data()
                self.assertEqual(health["degraded_reason"], "conflicting_cancellation")
                self.assertEqual(coord.records[c_empty_id]["uncertain_targets"], [])

        # Subtest 3: Benign exact tombstone replay does not escalate to conflicting_cancellation.
        Clock.current = t0
        a1_id = "https://api.weather.gov/alerts/adv4602-tomb-a1"
        c_mal_feat = {
            "type": "Feature",
            "id": "https://api.weather.gov/alerts/adv4602-cmal",
            "properties": {
                "status": "Actual",
                "messageType": "Cancel",
                "headline": 123,
                "references": [{"@id": a1_id}],
            },
        }
        s1_feat = make_feat("adv4602-tomb-s1", -30, kind="Alert")
        s2_feat = make_feat("adv4602-tomb-s2", -15, kind="Alert")
        ok_srv = Services()
        hass = types.SimpleNamespace(
            data={},
            services=ok_srv,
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
            {"type": "FeatureCollection", "features": [c_mal_feat, s1_feat]}
        ).encode()
        col1 = await collector.fetch(Session(payload1), ["NY"])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col1),
        ):
            h1 = await coord._async_update_data()
        self.assertFalse(h1["evidence_degraded"])
        self.assertIsNone(h1["degraded_reason"])
        self.assertEqual([c[2]["data"]["url"] for c in ok_srv.calls], [s1_feat["id"]])

        Clock.current = t0 + timedelta(seconds=30)
        payload2 = json.dumps(
            {"type": "FeatureCollection", "features": [c_mal_feat, s2_feat]}
        ).encode()
        col2 = await collector.fetch(Session(payload2), ["NY"])
        with (
            patch.object(mod, "datetime", Clock),
            patch.object(mod, "fetch", return_value=col2),
        ):
            h2 = await coord._async_update_data()
        self.assertFalse(h2["evidence_degraded"])
        self.assertIsNone(h2["degraded_reason"])
        self.assertEqual(
            [c[2]["data"]["url"] for c in ok_srv.calls],
            [s1_feat["id"], s2_feat["id"]],
        )
