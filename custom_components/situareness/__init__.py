"""Independent NWS monitoring for Home Assistant."""

import asyncio
from collections import deque
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
import json
import logging
from pathlib import Path
import time
import uuid

try:
    import aiohttp

    _AIOHTTP_CLIENT_ERRORS = (aiohttp.ClientError,)
except ImportError:
    _AIOHTTP_CLIENT_ERRORS = ()
from homeassistant.components import persistent_notification
from homeassistant.const import Platform
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from .collector import fetch
from .commissioning import (
    AcknowledgmentRegistry,
    MAINTENANCE_CHANNEL,
    MAX_ACKNOWLEDGMENTS,
    OutputStopState,
    RepeatPolicy,
    SilenceRegistry,
    build_stop_commands,
    enrollment_readiness,
    evaluate_maintenance_notice,
    plan_repeats,
)
from .config import validate
from .const import DOMAIN
from .delivery import (
    MAX_AGE,
    MAX_ATTEMPTS,
    _active_target_record,
    deliver_one,
    expired_by_age,
    expiry_reason,
    live,
    outbox_item_key,
    pending_valid,
    targets,
)
from .domain import (
    ALERT_URL_PREFIX,
    CancellationEvidenceOverflow,
    MAX_ACCEPTANCE_AGE,
    MAX_DURABLE_UNCERTAIN_TARGETS,
    MAX_TIMESTAMP,
    action_history,
    base_eligibility_reasons,
    classify_poll_quarantine,
    conflicting_prior_cancel,
    lineage_index,
    qualify,
    reconcile,
    resolve_candidates,
    targets_digest,
    timestamp,
)
from .nwws import (
    NwwsConnectionState,
    TransportComparator,
    parse_wmo_awips_stanza,
    reconcile_cross_transport,
)
from .zones import ZoneGeometryCache, fetch_zone_geometry

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.SENSOR]
MAX_ZONE_FETCHES_PER_POLL = 25
MAX_ZONE_POLL_SECONDS = 25.0
_FETCH_STOPPED = object()
PERSISTED_DEGRADED_REASONS = {
    "cancellation_evidence_overflow",
    "outbox_overflow",
    "malformed_cancellation",
    "conflicting_cancellation",
    "journal_lost",
}
VALID_RECORD_STATES = {
    "active",
    "ineligible",
    "ended_or_absent",
    "quarantined",
    "unconfirmed",
    "superseded",
    "cancelled",
}
VALID_EXPIRY_REASONS = (
    "age",
    "clock_rollback",
    "target_removed",
    "exhausted",
    "cancelled",
)


def _clamp_add(base, delta):
    try:
        return min(base + delta, MAX_TIMESTAMP)
    except OverflowError:
        return MAX_TIMESTAMP


_EVIDENCE_REASON_RANK = {
    "conflicting_cancellation": 4,
    "malformed_cancellation": 3,
    "journal_lost": 2,
    "cancellation_evidence_overflow": 1,
}
_UNSET = object()
_SETUP_RETRY_UNSUBS = {}
_MAINTENANCE_NOTIFIED_HASS = set()
_REGISTERED_SERVICES_HASS = set()
_SERVICE_NAMES = (
    "acknowledge_alert",
    "silence_scope",
    "clear_silence",
    "stop_outputs",
)


def _read_config(path):
    try:
        with Path(path).open(encoding="utf-8") as stream:
            return validate(json.load(stream))
    except FileNotFoundError:
        return validate({})


def _valid_persisted_store(persisted):
    if persisted is None:
        return True
    if not isinstance(persisted, dict):
        return False
    for bool_key in ("degraded", "initialized", "was_live"):
        if bool_key in persisted and not isinstance(persisted[bool_key], bool):
            return False
    for key in (
        "degraded_at",
        "degraded_until",
        "acknowledged_degraded_at",
        "last_degraded_poll",
        "expired_unsent_at",
        "expired_unsent_until",
        "last_success_at",
    ):
        val = persisted.get(key)
        if val is not None and (not isinstance(val, str) or timestamp(val) is None):
            return False
    reason = persisted.get("degraded_reason")
    if reason is not None and (
        not isinstance(reason, str) or reason not in PERSISTED_DEGRADED_REASONS
    ):
        return False
    if persisted.get("initialized") is True and "records" not in persisted:
        return False
    if "records" in persisted:
        records = persisted["records"]
        if not isinstance(records, dict):
            return False
        total_uncertain_targets = 0
        for eid, record in records.items():
            if not isinstance(eid, str) or not isinstance(record, dict):
                return False
            state = record.get("state")
            if not isinstance(state, str) or state not in VALID_RECORD_STATES:
                return False
            if "updated" in record and (
                not isinstance(record["updated"], str)
                or timestamp(record["updated"]) is None
            ):
                return False
            if (
                "prior_state" in record
                and record["prior_state"] is not None
                and (
                    not isinstance(record["prior_state"], str)
                    or record["prior_state"] not in VALID_RECORD_STATES
                )
            ):
                return False
            for opt_str_key in (
                "fingerprint",
                "action_identity",
                "action_fingerprint",
                "sent",
                "expires",
                "ends",
                "inactive_since",
            ):
                if (
                    opt_str_key in record
                    and record[opt_str_key] is not None
                    and not isinstance(record[opt_str_key], str)
                ):
                    return False
            if (
                "cancelled_at" in record
                and record["cancelled_at"] is not None
                and (
                    not isinstance(record["cancelled_at"], str)
                    or timestamp(record["cancelled_at"]) is None
                )
            ):
                return False
            if (
                "action_affected" in record
                and record["action_affected"] is not None
                and (
                    not isinstance(record["action_affected"], list)
                    or not all(isinstance(v, str) for v in record["action_affected"])
                )
            ):
                return False
            for bool_key in ("cancel_message", "cancellation_expired"):
                if bool_key in record and not isinstance(record[bool_key], bool):
                    return False
            for list_key in ("lineage", "reasons", "affected", "uncertain_targets"):
                if list_key in record and (
                    not isinstance(record[list_key], list)
                    or not all(isinstance(v, str) for v in record[list_key])
                ):
                    return False
            if "uncertain_targets" in record:
                total_uncertain_targets += len(record["uncertain_targets"])
                if total_uncertain_targets > MAX_DURABLE_UNCERTAIN_TARGETS:
                    return False
            if (
                "uncertain_targets_digest" in record
                and record["uncertain_targets_digest"] is not None
            ):
                digest_val = record["uncertain_targets_digest"]
                if (
                    not isinstance(digest_val, str)
                    or len(digest_val) != 64
                    or any(c not in "0123456789abcdef" for c in digest_val)
                    or not isinstance(record.get("uncertain_targets"), list)
                ):
                    return False
            if "actions" in record:
                actions = record["actions"]
                if not isinstance(actions, dict) or not all(
                    isinstance(k, str)
                    and isinstance(v, list)
                    and all(isinstance(x, str) for x in v)
                    for k, v in actions.items()
                ):
                    return False
            if "cap_identity" in record and record["cap_identity"] is not None:
                ident = record["cap_identity"]
                if (
                    not isinstance(ident, list)
                    or len(ident) != 3
                    or not all(isinstance(x, str) for x in ident)
                ):
                    return False
            if "cap_references" in record and record["cap_references"] is not None:
                refs = record["cap_references"]
                if not isinstance(refs, list) or not all(
                    isinstance(ref, list)
                    and len(ref) == 3
                    and all(isinstance(x, str) for x in ref)
                    for ref in refs
                ):
                    return False
    if "outbox" in persisted:
        outbox = persisted["outbox"]
        if not isinstance(outbox, list) or len(outbox) > 5000:
            return False
        for item in outbox:
            if not isinstance(item, dict):
                return False
            for str_key in (
                "key",
                "incident_id",
                "fingerprint",
                "kind",
                "target",
                "created",
                "event",
                "instruction",
                "source_url",
            ):
                if not isinstance(item.get(str_key), str):
                    return False
            if (
                "affected_names" not in item
                or not isinstance(item["affected_names"], list)
                or not all(isinstance(n, str) for n in item["affected_names"])
            ):
                return False
            if timestamp(item.get("created")) is None:
                return False
            if "location" not in item or not (
                item["location"] is None or isinstance(item["location"], str)
            ):
                return False
            attempts = item.get("attempts")
            if not isinstance(attempts, int) or isinstance(attempts, bool):
                return False
            if "migration_blocked" in item and not isinstance(
                item["migration_blocked"], bool
            ):
                return False
            if "repeat_index" in item:
                rep_idx = item["repeat_index"]
                if (
                    isinstance(rep_idx, bool)
                    or not isinstance(rep_idx, int)
                    or not 1 <= rep_idx <= 5
                ):
                    return False
    if "outcomes" in persisted:
        outcomes = persisted["outcomes"]
        if not isinstance(outcomes, list) or not all(
            isinstance(item, dict)
            and (
                "reason" not in item
                or (
                    isinstance(item["reason"], str)
                    and item["reason"] in VALID_EXPIRY_REASONS
                )
            )
            for item in outcomes
        ):
            return False
    if "consumed_acknowledgements" in persisted:
        consumed = persisted["consumed_acknowledgements"]
        if (
            not isinstance(consumed, list)
            or len(consumed) > 100
            or not all(
                isinstance(x, str) and len(x) <= 100 and timestamp(x) is not None
                for x in consumed
            )
        ):
            return False
    if "expired_unsent" in persisted:
        expired_val = persisted["expired_unsent"]
        if (
            isinstance(expired_val, bool)
            or not isinstance(expired_val, int)
            or expired_val < 0
        ):
            return False
    if (
        "expired_unsent_reasons" in persisted
        and persisted["expired_unsent_reasons"] is not None
    ):
        reasons = persisted["expired_unsent_reasons"]
        if (
            not isinstance(reasons, list)
            or len(reasons) > len(VALID_EXPIRY_REASONS)
            or not all(
                isinstance(r, str) and r in VALID_EXPIRY_REASONS for r in reasons
            )
        ):
            return False
    if "save_id" in persisted and persisted["save_id"] is not None:
        save_id = persisted["save_id"]
        if not isinstance(save_id, str) or len(save_id) > 64:
            return False
    if "last_maintenance_notice_at" in persisted:
        maint_at = persisted["last_maintenance_notice_at"]
        if maint_at is not None and (
            not isinstance(maint_at, str) or timestamp(maint_at) is None
        ):
            return False
    if "acknowledgments" in persisted:
        try:
            AcknowledgmentRegistry.from_list(persisted["acknowledgments"])
        except (ValueError, TypeError):
            return False
    if "silences" in persisted:
        try:
            SilenceRegistry.from_list(persisted["silences"])
        except (ValueError, TypeError):
            return False
    if "stopped_outputs" in persisted:
        try:
            OutputStopState.from_list(persisted["stopped_outputs"])
        except (ValueError, TypeError):
            return False
    if "repeat_state" in persisted:
        if not _valid_repeat_state_list(persisted["repeat_state"]):
            return False
    return True


def _valid_repeat_state_list(entries):
    if not isinstance(entries, list) or len(entries) > MAX_ACKNOWLEDGMENTS:
        return False
    for entry in entries:
        if not isinstance(entry, dict):
            return False
        iid = entry.get("incident_id")
        fp = entry.get("fingerprint")
        first_at = entry.get("first_delivered_at")
        sent = entry.get("repeats_sent")
        if (
            not isinstance(iid, str)
            or not iid.strip()
            or len(iid) > 512
            or not isinstance(fp, str)
            or not fp.strip()
            or len(fp) > 256
            or not isinstance(first_at, str)
            or timestamp(first_at) is None
            or isinstance(sent, bool)
            or not isinstance(sent, int)
            or not 0 <= sent <= 5
        ):
            return False
    return True


def _merge_consumed_acks(*sources):
    by_val = {}
    for source in sources:
        items = (
            source
            if isinstance(source, (list, tuple))
            else [source]
            if isinstance(source, str)
            else ()
        )
        for val in items:
            if isinstance(val, str) and len(val) <= 100:
                ts = timestamp(val)
                if ts is not None:
                    canonical = ts.isoformat()
                    if canonical in by_val:
                        del by_val[canonical]
                    by_val[canonical] = ts
    ranked = sorted(
        ((ts, idx, val) for idx, (val, ts) in enumerate(by_val.items())),
        key=lambda entry: (entry[0], entry[1]),
    )
    return [val for _, _, val in ranked[-100:]]


def _outbox_signature(groups, item, records=None):
    rep = item.get("repeat_index")
    if (
        records is not None
        and records.get(item["incident_id"], {}).get("state") == "quarantined"
    ):
        return (
            "quarantined",
            item["incident_id"],
            item["fingerprint"],
            item["kind"],
            item["target"],
            item["location"],
            rep,
        )
    return (
        groups.get(item["incident_id"]) or ("evicted", item["incident_id"]),
        item["fingerprint"],
        item["kind"],
        item["target"],
        item["location"],
        rep,
    )


def _withholding_snapshot(acknowledgments, silences, stopped_outputs, now):
    """Build an immutable thread-safe withholding snapshot, or None when empty."""
    if not (acknowledgments or silences or stopped_outputs):
        return None
    ack_keys = frozenset(
        (e["incident_id"], e["fingerprint"]) for e in acknowledgments.to_list()
    )
    stop_keys = frozenset(
        (e["incident_id"], e["fingerprint"]) for e in stopped_outputs.to_list()
    )
    inc_silences = set()
    evt_silences = set()
    loc_silences = set()
    for entry in silences.active(now):
        scope_type = entry["scope_type"]
        val = entry["scope_value"]
        if scope_type == "incident":
            inc_silences.add(val)
        elif scope_type == "event":
            evt_silences.add(val)
        elif scope_type == "location":
            loc_silences.add(val)
    if not (ack_keys or stop_keys or inc_silences or evt_silences or loc_silences):
        return None
    return (
        ack_keys,
        stop_keys,
        frozenset(inc_silences),
        frozenset(evt_silences),
        frozenset(loc_silences),
    )


def _lineage_candidates(record_id, records):
    """Return record_id and transitive lineage ancestors in BFS order without cycles."""
    if not isinstance(record_id, str) or not record_id:
        return []
    records = records or {}
    queue = deque([record_id])
    visited = {record_id}
    ordered = [record_id]
    while queue:
        cur = queue.popleft()
        rec = records.get(cur)
        lineage = rec.get("lineage") if isinstance(rec, dict) else None
        if not isinstance(lineage, (list, tuple, set)):
            continue
        for anc in lineage:
            if isinstance(anc, str) and anc and anc not in visited:
                visited.add(anc)
                ordered.append(anc)
                queue.append(anc)
    return ordered


def _item_is_withheld(item, records, rules, *, permanent_only=False):
    if rules is None or not isinstance(item, dict):
        return False
    ack_keys, stop_keys, inc_silences, evt_silences, loc_silences = rules
    iid = item.get("incident_id")
    fp = item.get("fingerprint")
    candidates = _lineage_candidates(iid, records)
    if any(
        (cand_id, fp) in ack_keys or (cand_id, fp) in stop_keys
        for cand_id in candidates
    ):
        return True
    if permanent_only:
        return False
    if (
        any(cand_id in inc_silences for cand_id in candidates)
        or item.get("event") in evt_silences
    ):
        return True
    if not loc_silences:
        return False
    if item.get("kind") == "speaker":
        return item.get("location") in loc_silences
    rec = (records or {}).get(iid)
    if not isinstance(rec, dict):
        rec = {}
    affected = rec.get("affected") or action_history(rec).get(fp) or ()
    return bool(affected) and all(loc in loc_silences for loc in affected)


def _non_self_references(event):
    return [r for r in (event.get("references") or ()) if r != event.get("id")]


def _unrecoverable_prior_cancel_conflict(event, old):
    if not conflicting_prior_cancel(event, old):
        return False
    if (
        isinstance(old.get("uncertain_targets"), list)
        and len(old["uncertain_targets"]) == 0
    ) or isinstance(old.get("uncertain_targets_digest"), str):
        return True
    old_has_targets = bool(
        old.get("cap_references")
        or old.get("uncertain_targets")
        or len(old.get("lineage", [])) > 1
    )
    is_actual_cancel = (
        event.get("status") == "Actual" and event.get("message_type") == "Cancel"
    )
    return (
        not is_actual_cancel
        or not _non_self_references(event)
        or not event.get("references_complete", True)
        or (old.get("cancel_message") is True and not old_has_targets)
    )


def _resolve_and_scan_candidates(records, events, source_events, now):
    candidate_events = resolve_candidates(records, events, source_events, now=now)
    conflicting_cancel = bool(
        getattr(events, "conflicting_cancellation", False)
    ) or any(
        _unrecoverable_prior_cancel_conflict(event, records.get(event["id"]))
        for event in source_events
    )
    recoverable_prior_conflict = any(
        conflicting_prior_cancel(event, records.get(event["id"]))
        and not _unrecoverable_prior_cancel_conflict(event, records.get(event["id"]))
        for event in source_events
    )
    malformed_cancel = bool(getattr(events, "uncertain_cancellation", False)) or any(
        event.get("status") == "Actual"
        and event.get("message_type") == "Cancel"
        and (
            not _non_self_references(event)
            or not event.get("references_complete", True)
        )
        for event in source_events
    )
    cancel_targets_by_head = {}
    for lineage in getattr(events, "quarantined_cancel_lineages", ()):
        if not lineage:
            continue
        cid = lineage[0]
        bucket = cancel_targets_by_head.setdefault(cid, set())
        bucket.update(t for t in lineage[1:] if t != cid)
    all_quarantined_heads = (
        set(getattr(events, "quarantined_feature_ids", ()))
        | {
            lineage[0]
            for lineage in getattr(events, "quarantined_lineages", ())
            if lineage
        }
        | set(cancel_targets_by_head)
    )
    unrecoverable_cancel_ids = set(getattr(events, "unrecoverable_cancel_ids", ()))
    has_malformed_prior_cancel_conflict = False
    unrecoverable_malformed_prior_conflict = False
    for head_id in all_quarantined_heads:
        old = records.get(head_id)
        if not (
            old
            and (
                old.get("cancel_message") is True
                or old.get("cancellation_expired") is True
                or old.get("uncertain_targets") is not None
            )
        ):
            continue
        incoming_targets = cancel_targets_by_head.get(head_id)
        old_targets = old.get("uncertain_targets")
        old_digest = old.get("uncertain_targets_digest")
        is_clean_tombstone = (
            old.get("cancel_message") is True
            and not old.get("cancellation_expired")
            and old.get("cap_identity") is None
            and old.get("cap_references") is None
            and isinstance(old_targets, list)
            and (bool(old_targets) or isinstance(old_digest, str))
        )
        targets_match = (
            targets_digest(incoming_targets) == old_digest
            if isinstance(old_digest, str)
            else (bool(old_targets) and incoming_targets == set(old_targets))
        )
        if (
            is_clean_tombstone
            and old.get("reasons") == ["quarantined cancellation evidence"]
            and bool(incoming_targets)
            and targets_match
            and head_id not in unrecoverable_cancel_ids
        ):
            continue
        has_malformed_prior_cancel_conflict = True
        if (
            is_clean_tombstone
            and bool(old_targets)
            and not isinstance(old_digest, str)
            and bool(incoming_targets)
            and head_id not in unrecoverable_cancel_ids
        ):
            recoverable_prior_conflict = True
        else:
            unrecoverable_malformed_prior_conflict = True
    conflicting_cancel = conflicting_cancel or unrecoverable_malformed_prior_conflict
    q_info = classify_poll_quarantine(
        records,
        source_events,
        now,
        quarantine_lineages=getattr(events, "quarantined_lineages", ()),
        quarantine_cancel_lineages=getattr(events, "quarantined_cancel_lineages", ()),
        quarantine_ambiguous=bool(getattr(events, "quarantine_ambiguous", False)),
        has_conflicting_cancel=(
            bool(getattr(events, "has_conflicting_cancel", False))
            or has_malformed_prior_cancel_conflict
        ),
        id_cap_overflow=bool(getattr(events, "id_cap_overflow", False)),
        has_malformed_cancel=getattr(events, "has_malformed_cancel", None),
    )
    effective_quarantine_ambiguous = bool(q_info["quarantine_ambiguous"])
    conflicting_cancel = conflicting_cancel or bool(
        q_info["conflicting_cancel_overflow"]
    )
    malformed_cancel = malformed_cancel or bool(q_info["malformed_cancel_overflow"])
    return (
        candidate_events,
        conflicting_cancel,
        recoverable_prior_conflict,
        malformed_cancel,
        effective_quarantine_ambiguous,
    )


def _repeat_outbox_item_key(
    incident_id, fingerprint, kind, target, location, repeat_index
):
    """Compute a deterministic key for an initial or repeat outbox target slot."""
    if repeat_index is None:
        return outbox_item_key(incident_id, fingerprint, kind, target, location)
    return hashlib.sha256(
        json.dumps(
            [
                incident_id,
                fingerprint,
                kind,
                target,
                location,
                "repeat",
                repeat_index,
            ]
        ).encode()
    ).hexdigest()


def _migrated_candidate(item, successor):
    candidate = {
        **item,
        "incident_id": successor,
        "source_url": successor,
    }
    if successor != item.get("incident_id"):
        candidate["key"] = _repeat_outbox_item_key(
            successor,
            item.get("fingerprint"),
            item.get("kind"),
            item.get("target"),
            item.get("location"),
            item.get("repeat_index"),
        )
    return candidate


def _advance_degraded_created(
    item, check_records, config, check_time, now, degraded_delta
):
    if degraded_delta is None or not pending_valid(
        item, check_records, config, check_time, allow_suspended=True
    ):
        return item
    created_ts = timestamp(item.get("created"))
    if created_ts is None:
        return item
    return {
        **item,
        "created": min(now, created_ts + degraded_delta).isoformat(),
    }


def _migrate_outbox_with_index(
    outbox,
    records,
    events,
    now,
    config,
    degraded_delta=None,
    plans=(),
    prior_records=None,
    evicted_records=None,
    withholding=None,
):
    groups, _ = lineage_index(records, [])
    if not live(config):
        return groups, [], 0, []
    evicted_map = {
        eid: rec for eid, rec in (evicted_records or {}).items() if eid not in records
    }
    eval_records = {**evicted_map, **records} if evicted_map else records
    mig_groups = lineage_index(eval_records, [])[0] if evicted_map else groups
    planned_group_fps = {
        (mig_groups.get(plan["id"]), plan["fingerprint"])
        for plan in plans
        if isinstance(plan, dict) and "id" in plan and "fingerprint" in plan
    }
    event_index = {}
    for event in events:
        eid = event["id"]
        record = records.get(eid, {})
        if record.get("state") in ("active", "ineligible"):
            for fp in action_history(record):
                event_index.setdefault((mig_groups[eid], fp), []).append(eid)
    for ids in event_index.values():
        ids.sort(key=lambda eid: (records[eid]["state"] != "active", eid))
    superseding_children = {}
    for rid, rec in eval_records.items():
        if (
            rec.get("state") in ("active", "ineligible", "superseded")
            and rec.get("cancel_message") is not True
            and isinstance(rec.get("cap_references"), list)
        ):
            for ref in rec["cap_references"]:
                if isinstance(ref, list) and len(ref) == 3 and isinstance(ref[1], str):
                    ref_id = ALERT_URL_PREFIX + ref[1]
                    if ref_id != rid:
                        superseding_children.setdefault(ref_id, set()).add(rid)
    for event in events:
        eid = event["id"]
        if (
            event.get("status") == "Actual"
            and event.get("message_type") == "Update"
            and eval_records.get(eid, {}).get("state") in ("active", "ineligible")
        ):
            for ref in event.get("references") or ():
                if isinstance(ref, str) and ref != eid:
                    superseding_children.setdefault(ref, set()).add(eid)

    def _direct_successors(incident_id, candidate_ids):
        reachable = set()
        queue = deque([incident_id])
        visited = {incident_id}
        while queue:
            cur = queue.popleft()
            for nxt in sorted(superseding_children.get(cur, ())):
                if nxt in visited:
                    continue
                nxt_rec = eval_records.get(nxt, {})
                if (
                    nxt_rec.get("state") not in ("active", "ineligible", "superseded")
                    or nxt_rec.get("cancel_message") is True
                ):
                    continue
                visited.add(nxt)
                reachable.add(nxt)
                queue.append(nxt)
        return [eid for eid in candidate_ids if eid != incident_id and eid in reachable]

    check_time = now - degraded_delta if degraded_delta is not None else now
    candidates = []
    cancelled_unique = {}
    expired_unique = {}
    for item in outbox:
        if not isinstance(item, dict):
            continue
        incident = item.get("incident_id")
        incident_rec = eval_records.get(incident, {})
        incident_state = incident_rec.get("state")
        group_fp = (mig_groups.get(incident), item.get("fingerprint"))
        prior_state = (
            prior_records.get(incident, {}).get("state")
            if prior_records is not None
            else None
        )
        successors = event_index.get(group_fp, [])
        if incident_state in ("cancelled", "quarantined"):
            can_migrate = (
                not item.get("migration_blocked")
                and group_fp not in planned_group_fps
                and prior_state != "quarantined"
            )
            active_siblings = (
                [
                    eid
                    for eid in successors
                    if eid != incident and records.get(eid, {}).get("state") == "active"
                ]
                if can_migrate
                else []
            )
            migrated_candidate = None
            for successor in active_siblings:
                candidate = _migrated_candidate(item, successor)
                if pending_valid(
                    candidate, records, config, check_time, allow_suspended=True
                ):
                    migrated_candidate = candidate
                    break
            if migrated_candidate is not None:
                item = migrated_candidate
            elif incident_state == "quarantined" and (
                bool(item.get("migration_blocked"))
                or group_fp in planned_group_fps
                or any(
                    eid != incident and records.get(eid, {}).get("state") == "active"
                    for eid in successors
                )
            ):
                item = {**item, "migration_blocked": True}
            elif incident_state == "cancelled":
                if prior_records is not None and not _active_target_record(
                    item, prior_records
                ):
                    continue
                fp_val = item.get("fingerprint")
                inc_actions = action_history(incident_rec)
                if not isinstance(fp_val, str) or fp_val not in inc_actions:
                    continue
                active_view = {
                    **eval_records,
                    incident: {
                        **incident_rec,
                        "state": "active",
                        "fingerprint": fp_val,
                        "affected": inc_actions.get(fp_val, []),
                    },
                }
                check_records = (
                    prior_records if prior_records is not None else active_view
                )
                item = _advance_degraded_created(
                    item, check_records, config, check_time, now, degraded_delta
                )
                key = _outbox_signature(mig_groups, item, eval_records)
                if pending_valid(
                    item, active_view, config, now, allow_suspended=True
                ) and not _item_is_withheld(item, active_view, withholding):
                    prior_can = cancelled_unique.get(key)
                    if prior_can is None or item["attempts"] > prior_can["attempts"]:
                        cancelled_unique[key] = item
                elif expired_by_age(
                    item, active_view, config, now
                ) and not _item_is_withheld(item, active_view, withholding):
                    reason = expiry_reason(item, active_view, config, now) or "age"
                    prior_exp = expired_unique.get(key)
                    if prior_exp is None or item["attempts"] > prior_exp[0]["attempts"]:
                        expired_unique[key] = (item, reason)
                continue
        elif incident_state == "active" and records.get(incident, {}).get(
            "fingerprint"
        ) == item.get("fingerprint"):
            pass
        else:
            direct_successors = (
                _direct_successors(incident, successors)
                if successors and group_fp not in planned_group_fps
                else []
            )
            migrated_direct = None
            for successor in direct_successors:
                candidate = _migrated_candidate(item, successor)
                if pending_valid(
                    candidate, records, config, check_time, allow_suspended=True
                ):
                    migrated_direct = candidate
                    break
            if migrated_direct is not None:
                item = migrated_direct
            elif (
                successors
                and not item.get("migration_blocked")
                and prior_state != "quarantined"
                and group_fp not in planned_group_fps
            ):
                candidate = _migrated_candidate(item, successors[0])
                if pending_valid(
                    candidate, records, config, check_time, allow_suspended=True
                ):
                    item = candidate
            elif prior_state == "quarantined" and incident_state in (
                "ended_or_absent",
                "ineligible",
            ):
                item = {**item, "migration_blocked": True}
        if _active_target_record(item, eval_records):
            item = _advance_degraded_created(
                item, eval_records, config, check_time, now, degraded_delta
            )
        candidates.append(item)
    migrated = []
    for item in candidates:
        if pending_valid(item, records, config, now, allow_suspended=True):
            migrated.append(item)
        elif expired_by_age(item, eval_records, config, now) and not _item_is_withheld(
            item, eval_records, withholding
        ):
            key = _outbox_signature(mig_groups, item, eval_records)
            reason = expiry_reason(item, eval_records, config, now) or "age"
            prior_exp = expired_unique.get(key)
            if prior_exp is None or item["attempts"] > prior_exp[0]["attempts"]:
                expired_unique[key] = (item, reason)
    unique = {}
    for item in migrated:
        key = _outbox_signature(mig_groups, item, eval_records)
        if key in unique:
            prior_item = unique[key]
            # Keep the strictest retry bounds when lineages merge.
            prior_created_ts = timestamp(prior_item["created"]) or MAX_TIMESTAMP
            item_created_ts = timestamp(item["created"]) or MAX_TIMESTAMP
            earliest_created = (
                prior_item["created"]
                if prior_created_ts <= item_created_ts
                else item["created"]
            )
            unique[key] = {
                **prior_item,
                "created": earliest_created,
                "attempts": max(prior_item["attempts"], item["attempts"]),
            }
        else:
            unique[key] = item
    expired_entries = [
        (item, reason)
        for key, (item, reason) in expired_unique.items()
        if key not in unique
    ]
    cancelled_items = [
        item
        for key, item in cancelled_unique.items()
        if key not in unique and key not in expired_unique
    ]
    expired_outcomes = [
        {
            "key": x["key"],
            "accepted": False,
            "expired": True,
            "reason": reason,
            "attempt": x["attempts"],
            "at": now.isoformat(),
        }
        for x, reason in expired_entries
    ] + [
        {
            "key": x["key"],
            "accepted": False,
            "expired": True,
            "reason": "cancelled",
            "attempt": x["attempts"],
            "at": now.isoformat(),
        }
        for x in cancelled_items
    ]
    return (
        groups,
        list(unique.values()),
        len(expired_entries) + len(cancelled_items),
        expired_outcomes,
    )


def _plan_targets(plan, config, now):
    items = targets(plan, config, now)
    repeat_index = plan.get("repeat_index")
    if repeat_index is None:
        return items
    return [
        {
            **item,
            "key": _repeat_outbox_item_key(
                plan["id"],
                plan["fingerprint"],
                item["kind"],
                item["target"],
                item["location"],
                repeat_index,
            ),
            "repeat_index": repeat_index,
        }
        for item in items
    ]


def _build_planned_items(
    outbox,
    records,
    plans,
    config,
    groups,
    now,
    *,
    prepare_pre_drain=False,
    withholding=None,
):
    existing = {_outbox_signature(groups, item, records) for item in outbox}
    seen_in_plans = set(existing)
    planned_items = []
    projected_count = len(outbox)
    for plan in plans:
        new_items = []
        for item in _plan_targets(plan, config, now):
            if _item_is_withheld(item, records, withholding, permanent_only=True):
                continue
            sig = _outbox_signature(groups, item, records)
            if sig not in seen_in_plans:
                new_items.append((item, sig))
                seen_in_plans.add(sig)
        planned_items.append((plan, new_items))
        projected_count += len(new_items)
    pre_drain_records = None
    if (
        prepare_pre_drain
        and projected_count > 5000
        and any(
            pending_valid(x, records, config, now)
            and not _item_is_withheld(x, records, withholding)
            for x in outbox
        )
    ):
        pre_drain_records = deepcopy(records)
    return existing, planned_items, projected_count, pre_drain_records


def _count_deliverable(
    outbox,
    records,
    candidate_events,
    config,
    health_now,
    zone_geometries=None,
    withholding=None,
):
    if not outbox:
        return 0
    active_outbox_ids = {
        item["incident_id"]
        for item in outbox
        if records.get(item["incident_id"], {}).get("state") == "active"
    }
    if not active_outbox_ids:
        return 0
    current_eligible = {
        event["id"]
        for event in candidate_events
        if event["id"] in active_outbox_ids
        and qualify(event, config, health_now, zone_geometries=zone_geometries)[
            "qualifies"
        ]
    }
    return sum(
        item["incident_id"] in current_eligible
        and pending_valid(item, records, config, health_now)
        and not _item_is_withheld(item, records, withholding)
        for item in outbox
    )


def _strip_withheld_actions(records, plans, groups, now, *, strip_prior_shadow=False):
    withheld_keys = {
        (groups.get(plan["id"]), plan["fingerprint"])
        for plan in plans
        if plan.get("repeat_index") is None
    }
    now_iso = now.isoformat()
    for eid, record in records.items():
        if record.get("state") in ("cancelled", "quarantined"):
            continue
        if "cancellation scope uncertain" in (record.get("reasons") or ()):
            continue
        if strip_prior_shadow or record.get("updated") == now_iso:
            rec_actions = record.get("actions")
            if isinstance(rec_actions, dict):
                for fp in list(rec_actions):
                    if (groups.get(eid), fp) in withheld_keys:
                        rec_actions.pop(fp, None)


def _select_deliverable_batch(
    outbox,
    records,
    config,
    now,
    max_attempts,
    exclude_keys=(),
    candidate_events=(),
    withholding=None,
):
    excluded = set(exclude_keys)
    deliverable_items = [
        x
        for x in outbox
        if x["key"] not in excluded
        and pending_valid(x, records, config, now)
        and not _item_is_withheld(x, records, withholding)
    ]
    deliverable_items.sort(key=lambda x: x.get("attempts", 0) > 0)
    batch = deliverable_items[:max_attempts]
    by_id = {event["id"]: event for event in candidate_events}
    return batch, by_id


def _has_corrupt_store_backup(storage_dir, prefix):
    directory = Path(storage_dir)
    if not directory.is_dir():
        return False
    return any(directory.glob(f"{prefix}.corrupt.*"))


def _clear_corrupt_store_backups(storage_dir, prefix):
    directory = Path(storage_dir)
    if not directory.is_dir():
        return True
    ok = True
    for candidate in directory.glob(f"{prefix}.corrupt.*"):
        try:
            candidate.unlink()
        except OSError as err:
            _LOGGER.warning(
                "Could not remove corrupt store backup %s: %s", candidate.name, err
            )
            ok = False
    return ok


def _verify_store_save(store_path, save_id):
    """Confirm that Home Assistant Store committed save_id to the filesystem.

    The coordinator constructs Store with private=True, atomic_writes=True, and
    serialize_in_event_loop=False so JSON serialization and atomic write/fsync
    run off the event loop. Because Store._async_handle_write_data catches and
    logs SerializationError and WriteError without raising, checking Store.path
    for the save_id field (scanning the final 4 KiB tail first and falling back
    to a bounded chunked binary scan without full JSON deserialization) detects
    swallowed write failures independently of key order or trailing fields when
    HA is not deferring writes for CoreState.stopping shutdown.
    """
    path = Path(store_path)
    sid = save_id.encode("ascii")
    needles = (b'"save_id": "' + sid + b'"', b'"save_id":"' + sid + b'"')
    try:
        with path.open("rb") as stream:
            stream.seek(0, 2)
            size = stream.tell()
            tail_start = max(0, size - 4096)
            stream.seek(tail_start)
            tail = stream.read()
            if any(needle in tail for needle in needles):
                return
            if tail_start > 0:
                stream.seek(0)
                overlap = b""
                remaining = tail_start + 128
                while remaining > 0:
                    chunk = stream.read(min(65536, remaining))
                    if not chunk:
                        break
                    window = overlap + chunk
                    if any(needle in window for needle in needles):
                        return
                    overlap = window[-128:]
                    remaining -= len(chunk)
    except OSError as err:
        raise OSError("Store write was not committed") from err
    raise OSError("Store write was not committed")


def _is_hass_stopping(hass):
    state = getattr(hass, "state", None)
    for candidate in (
        state,
        getattr(state, "value", None),
        getattr(state, "name", None),
    ):
        if isinstance(candidate, str) and candidate.lower() in (
            "stopping",
            "final_write",
            "stopped",
        ):
            return True
    return False


def _clear_retry_listener(hass, entry_id):
    unsub = _SETUP_RETRY_UNSUBS.pop((id(hass), entry_id), None)
    if unsub is not None:
        try:
            unsub()
        except ValueError:
            pass


class SituarenessCoordinator(DataUpdateCoordinator):
    def __init__(
        self,
        hass,
        config,
        store,
        persisted,
        entry=None,
        has_corrupt_backup=False,
        persisted_valid=None,
    ):
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(minutes=1),
        )
        self.config = config
        self.store = store
        self._entry = entry
        had_malformed_entry = (
            self._entry is not None and "malformed_store_at" in self._entry.data
        )
        if persisted_valid is None:
            persisted_valid = _valid_persisted_store(persisted)
        if not persisted_valid:
            detect_now = datetime.now(timezone.utc)
            persisted_deg_at = (
                persisted.get("degraded_at") if isinstance(persisted, dict) else None
            )
            entry_deg_at = (
                self._entry.data.get("malformed_store_at")
                if self._entry is not None
                else None
            )
            stable_at = (
                persisted_deg_at
                if isinstance(persisted_deg_at, str)
                and timestamp(persisted_deg_at) is not None
                else entry_deg_at
                if isinstance(entry_deg_at, str) and timestamp(entry_deg_at) is not None
                else detect_now.isoformat()
            )
            self.records = {}
            self.outbox = []
            self.outcomes = []
            self.initialized = False
            self.was_live = False
            self.degraded = True
            self.degraded_reason = "malformed_store"
            self.degraded_at = stable_at
            self.degraded_until = None
            self.acknowledged_degraded_at = None
            self.last_degraded_poll = None
            self.expired_unsent = 0
            self.expired_unsent_at = None
            self.expired_unsent_until = None
            self.expired_unsent_reasons = []
            self.acknowledgments = AcknowledgmentRegistry()
            self.silences = SilenceRegistry()
            self.stopped_outputs = OutputStopState()
            self.last_maintenance_notice_at = None
            self._repeat_state = {}
            self._last_success_at = None
            if self._entry is not None and (
                self._entry.data.get("malformed_store_at") != stable_at
                or self._entry.data.get("journal_initialized") is not True
                or "journal_lost_at" in self._entry.data
            ):
                new_data = {
                    k: v for k, v in self._entry.data.items() if k != "journal_lost_at"
                }
                new_data["malformed_store_at"] = stable_at
                new_data["journal_initialized"] = True
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data=new_data,
                )
        elif (
            self._entry is not None
            and self._entry.data.get("journal_initialized") is True
            and (persisted is None or persisted == {})
        ):
            detect_now = datetime.now(timezone.utc)
            entry_lost_at = self._entry.data.get("journal_lost_at")
            entry_ts = (
                timestamp(entry_lost_at) if isinstance(entry_lost_at, str) else None
            )
            if (
                entry_ts is not None
                and entry_ts <= detect_now
                and detect_now - entry_ts <= MAX_ACCEPTANCE_AGE
            ):
                stable_lost_at = entry_lost_at
                lost_ts = entry_ts
            else:
                stable_lost_at = detect_now.isoformat()
                lost_ts = detect_now
            lost_until = _clamp_add(max(lost_ts, detect_now), MAX_ACCEPTANCE_AGE)
            self.records = {}
            self.outbox = []
            self.outcomes = []
            self.initialized = True
            self.was_live = live(self.config)
            self.degraded = True
            self.degraded_reason = "journal_lost"
            self.degraded_at = stable_lost_at
            self.degraded_until = lost_until.isoformat()
            self.acknowledged_degraded_at = None
            self.last_degraded_poll = detect_now.isoformat()
            self.expired_unsent = 0
            self.expired_unsent_at = None
            self.expired_unsent_until = None
            self.expired_unsent_reasons = []
            self.acknowledgments = AcknowledgmentRegistry()
            self.silences = SilenceRegistry()
            self.stopped_outputs = OutputStopState()
            self.last_maintenance_notice_at = None
            self._repeat_state = {}
            self._last_success_at = None
            if (
                self._entry.data.get("journal_lost_at") != stable_lost_at
                or "malformed_store_at" in self._entry.data
            ):
                new_data = {
                    k: v
                    for k, v in self._entry.data.items()
                    if k != "malformed_store_at"
                }
                new_data["journal_lost_at"] = stable_lost_at
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data=new_data,
                )
        else:
            persisted = persisted if isinstance(persisted, dict) else {}
            self.records = persisted.get("records", {})
            self.outbox = persisted.get("outbox", [])
            self.outcomes = persisted.get("outcomes", [])
            self.initialized = persisted.get("initialized") is True or (
                "initialized" not in persisted and bool(self.records or self.outbox)
            )
            # An absent legacy gate marker is not a new live-mode transition.
            self.was_live = persisted.get("was_live") is True or (
                "was_live" not in persisted and self.initialized
            )
            self.degraded = persisted.get("degraded") is True
            self.degraded_reason = (
                (persisted.get("degraded_reason") or "cancellation_evidence_overflow")
                if self.degraded
                else None
            )
            self.degraded_at = persisted.get("degraded_at") if self.degraded else None
            self.degraded_until = (
                persisted.get("degraded_until") if self.degraded else None
            )
            self.acknowledged_degraded_at = persisted.get("acknowledged_degraded_at")
            self.last_degraded_poll = (
                (persisted.get("last_degraded_poll") or self.degraded_at)
                if (self.degraded and self.degraded_reason != "outbox_overflow")
                else None
            )
            load_expired = persisted.get("expired_unsent", 0)
            raw_expired_at = persisted.get("expired_unsent_at")
            raw_expired_until = persisted.get("expired_unsent_until")
            expired_until_ts = (
                timestamp(raw_expired_until)
                if isinstance(raw_expired_until, str)
                else None
            )
            if load_expired > 0 and (
                expired_until_ts is None
                or datetime.now(timezone.utc) <= expired_until_ts
            ):
                self.expired_unsent = load_expired
                self.expired_unsent_at = raw_expired_at
                self.expired_unsent_until = raw_expired_until
                raw_reasons = persisted.get("expired_unsent_reasons")
                self.expired_unsent_reasons = [
                    r
                    for r in VALID_EXPIRY_REASONS
                    if isinstance(raw_reasons, list) and r in raw_reasons
                ]
            else:
                self.expired_unsent = 0
                self.expired_unsent_at = None
                self.expired_unsent_until = None
                self.expired_unsent_reasons = []
            self.acknowledgments = AcknowledgmentRegistry.from_list(
                persisted.get("acknowledgments", [])
            )
            self.silences = SilenceRegistry.from_list(
                persisted.get("silences", []), now=datetime.now(timezone.utc)
            )
            self.stopped_outputs = OutputStopState.from_list(
                persisted.get("stopped_outputs", [])
            )
            self.last_maintenance_notice_at = persisted.get(
                "last_maintenance_notice_at"
            )
            self._repeat_state = {
                (e["incident_id"], e["fingerprint"]): dict(e)
                for e in persisted.get("repeat_state", [])
            }
            raw_last_success = persisted.get("last_success_at")
            self._last_success_at = (
                timestamp(raw_last_success)
                if isinstance(raw_last_success, str)
                else None
            )
            if (
                self._entry is not None
                and bool(persisted)
                and (
                    self._entry.data.get("journal_initialized") is not True
                    or "journal_lost_at" in self._entry.data
                )
            ):
                new_data = {
                    k: v for k, v in self._entry.data.items() if k != "journal_lost_at"
                }
                new_data["journal_initialized"] = True
                self.hass.config_entries.async_update_entry(
                    self._entry,
                    data=new_data,
                )
        self._needs_corrupt_cleanup = bool(has_corrupt_backup or had_malformed_entry)
        self._journal_lost_saved = not (
            self.degraded
            and self.degraded_reason == "journal_lost"
            and (persisted is None or persisted == {})
        )
        entry_ack = (
            self._entry.data.get("acknowledged_degraded_at")
            if self._entry is not None
            else None
        )
        entry_consumed = (
            self._entry.data.get("consumed_acknowledgements")
            if self._entry is not None
            else None
        )
        store_consumed = (
            persisted.get("consumed_acknowledgements")
            if isinstance(persisted, dict)
            else None
        )
        store_ack = (
            persisted.get("acknowledged_degraded_at")
            if isinstance(persisted, dict)
            else None
        )
        self.consumed_acknowledgements = _merge_consumed_acks(
            store_consumed,
            store_ack,
            entry_consumed,
            entry_ack,
        )
        if self.degraded_reason != "malformed_store":
            self.acknowledged_degraded_at = (
                self.consumed_acknowledgements[-1]
                if self.consumed_acknowledgements
                else None
            )
        self.acknowledge_rejected = False
        self._config_ack_rejected = False
        self._ack_cleared_on_load = False
        self._ack_cleared_reason = None
        self._try_acknowledge(datetime.now(timezone.utc), entry_ack=entry_ack)
        self.session = async_get_clientsession(hass)
        self._refresh_lock = asyncio.Lock()
        self._fetch_task = None
        self._stopping = False
        self._last_quarantine_ambiguous = False
        self._overflow_concurrent = False
        self._notified_degraded_state = None
        self._checked_notification_clear = False
        self._notified_maintenance_state = None
        repeat_cfg = (
            config.get("repeat_policy")
            if isinstance(config.get("repeat_policy"), dict)
            else {}
        )
        self._repeat_policy = RepeatPolicy(
            max_repeats=repeat_cfg.get("max_repeats", 0),
            interval_seconds=repeat_cfg.get("interval_seconds", 300),
        )
        nwws_cfg = (
            config.get("nwws_oi") if isinstance(config.get("nwws_oi"), dict) else {}
        )
        self._zone_cache = ZoneGeometryCache()
        self._nwws_state = NwwsConnectionState(
            enabled=bool(nwws_cfg.get("enabled", False)),
            credentials_configured=bool(nwws_cfg.get("credentials_configured", False)),
        )
        self._transport_comparator = TransportComparator()
        self._nwws_products = deque(maxlen=200)
        self._cross_transport_lineages = {}
        self._latest_zone_geometries = {}
        self._sync_degraded_notification()

    def _bound_cross_transport_lineages(self, max_entries: int = 1000) -> None:
        if len(self._cross_transport_lineages) > max_entries:
            self._cross_transport_lineages = dict(
                list(self._cross_transport_lineages.items())[-max_entries:]
            )

    def record_nwws_stanza(self, raw_xml: str | bytes, received_at: datetime) -> dict:
        """Parse an NWWS-OI stanza and fold it into connection, comparator, and lineage state."""
        product = parse_wmo_awips_stanza(raw_xml, received_at)
        if self._nwws_state.enabled and self._nwws_state.credentials_configured:
            self._nwws_state.mark_connected(received_at)
        self._nwws_products.append(product)
        for corr_key in product.get("correlation_keys") or ():
            self._transport_comparator.record(corr_key, "nwws", received_at)
        self._cross_transport_lineages = reconcile_cross_transport(
            api_events=(),
            nwws_products=[product],
            existing_lineages=self._cross_transport_lineages,
        )
        self._bound_cross_transport_lineages()
        return product

    def _record_api_cross_transport(
        self, candidate_events, source_events, records, now
    ) -> None:
        """Record API arrival timings and reconcile cross-transport lineage snapshots."""
        api_lineage_events = []
        seen_ids = set()
        for ev in candidate_events or ():
            eid = ev.get("id")
            if not eid:
                continue
            seen_ids.add(eid)
            corr_key = ev.get("correlation_key")
            if not corr_key:
                continue
            self._transport_comparator.record(corr_key, "api", now)
            api_lineage_events.append(
                {
                    "id": eid,
                    "correlation_key": corr_key,
                    "message_type": ev.get("message_type"),
                    "state": records.get(eid, {}).get("state", "active"),
                }
            )
        for ev in source_events or ():
            eid = ev.get("id")
            if not eid or eid in seen_ids:
                continue
            if ev.get("status") == "Actual" and ev.get("message_type") == "Cancel":
                corr_key = ev.get("correlation_key")
                if not corr_key:
                    continue
                self._transport_comparator.record(corr_key, "api", now)
                api_lineage_events.append(
                    {
                        "id": eid,
                        "correlation_key": corr_key,
                        "message_type": ev.get("message_type"),
                        "state": "cancelled",
                    }
                )
        self._cross_transport_lineages = reconcile_cross_transport(
            api_events=api_lineage_events,
            nwws_products=list(self._nwws_products),
            existing_lineages=self._cross_transport_lineages,
        )
        self._bound_cross_transport_lineages()

    def _s3_health_metrics(self) -> dict:
        """Return redacted non-secret S3 zone cache and NWWS comparison metrics."""
        comp = self._transport_comparator.summary()
        nwws_snap = self._nwws_state.health_snapshot()
        return {
            "zone_cache_count": len(self._zone_cache),
            "nwws_status": nwws_snap["status"],
            "nwws_degraded": nwws_snap["nwws_degraded"],
            "nwws_gap_count": nwws_snap["gap_count"],
            "transport_comparison": {
                k: comp[k]
                for k in (
                    "total_correlated",
                    "api_first",
                    "nwws_first",
                    "tie",
                    "api_only_count",
                    "nwws_only_count",
                    "median_api_minus_nwws_ms",
                )
            },
        }

    def _maintenance_settings(self) -> tuple[int, int, list[str]]:
        maint_cfg = (
            self.config.get("maintenance")
            if isinstance(self.config.get("maintenance"), dict)
            else {}
        )
        stale_secs = maint_cfg.get("stale_after_seconds", 300)
        cooldown_secs = maint_cfg.get("cooldown_seconds", 900)
        phones = [p for p in maint_cfg.get("phones", ()) if isinstance(p, str) and p]
        return stale_secs, cooldown_secs, phones

    def _s6_health_metrics(self, now=None) -> dict:
        """Return redacted S6 maintenance, acknowledgment, silence, stop, and readiness metrics."""
        check_now = now if now is not None else datetime.now(timezone.utc)
        stale_secs, cooldown_secs, _ = self._maintenance_settings()
        notice = evaluate_maintenance_notice(
            self._last_success_at,
            check_now,
            self.degraded,
            self.degraded_reason,
            stale_after_seconds=stale_secs,
            last_notice_at=None,
            cooldown_seconds=cooldown_secs,
        )
        readiness = enrollment_readiness(self.config)
        return {
            "maintenance_status": notice["reason"] if notice is not None else "ok",
            "acknowledged_count": len(self.acknowledgments),
            "active_silences_count": len(self.silences.active(check_now)),
            "output_stopped_count": len(self.stopped_outputs),
            "repeat_policy_enabled": self._repeat_policy.max_repeats > 0,
            "enrollment_ready": readiness["ready"],
        }

    def _withholding_rules(self, now=None):
        check_now = now if now is not None else datetime.now(timezone.utc)
        return _withholding_snapshot(
            self.acknowledgments,
            self.silences,
            self.stopped_outputs,
            check_now,
        )

    def _sync_maintenance_notification(self, notice) -> None:
        if notice is not None and notice["reason"] == "stale_collector":
            state = (notice["reason"], notice["title"], notice["message"])
            if self._notified_maintenance_state != state:
                persistent_notification.async_create(
                    self.hass,
                    notice["message"],
                    title=notice["title"],
                    notification_id=MAINTENANCE_CHANNEL,
                )
                self._notified_maintenance_state = state
                if self.hass is not None:
                    _MAINTENANCE_NOTIFIED_HASS.add(id(self.hass))
        else:
            _dismiss_maintenance_notification(self.hass)
            self._notified_maintenance_state = None

    def _prepare_maintenance(self, now, *, last_success=_UNSET):
        effective_last_success = (
            self._last_success_at if last_success is _UNSET else last_success
        )
        stale_secs, cooldown_secs, _ = self._maintenance_settings()
        status_notice = evaluate_maintenance_notice(
            effective_last_success,
            now,
            self.degraded,
            self.degraded_reason,
            stale_after_seconds=stale_secs,
            last_notice_at=None,
            cooldown_seconds=cooldown_secs,
        )
        if status_notice is None:
            return None, None, self.last_maintenance_notice_at
        send_notice = evaluate_maintenance_notice(
            effective_last_success,
            now,
            self.degraded,
            self.degraded_reason,
            stale_after_seconds=stale_secs,
            last_notice_at=self.last_maintenance_notice_at,
            cooldown_seconds=cooldown_secs,
        )
        new_maint_at = (
            now.isoformat()
            if send_notice is not None
            else self.last_maintenance_notice_at
        )
        return status_notice, send_notice, new_maint_at

    async def _dispatch_maintenance(
        self, status_notice, send_notice, now, *, persist_notice_time: bool = False
    ) -> None:
        self._sync_maintenance_notification(status_notice)
        if send_notice is None:
            return
        new_notice_at = now.isoformat()
        self.last_maintenance_notice_at = new_notice_at
        _, _, maint_phones = self._maintenance_settings()
        if live(self.config) and maint_phones and not self._stopping:
            payload = {
                "title": send_notice["title"],
                "message": send_notice["message"],
            }
            services = getattr(self.hass, "services", None)
            if services is not None and callable(getattr(services, "async_call", None)):
                for phone in maint_phones:
                    try:
                        await asyncio.wait_for(
                            services.async_call(
                                "notify", phone, payload, blocking=True
                            ),
                            timeout=15,
                        )
                    except Exception as err:
                        _LOGGER.warning(
                            "Maintenance notify failed (%s)", type(err).__name__
                        )
        if (
            persist_notice_time
            and not self._stopping
            and not (self.degraded and self.degraded_reason == "malformed_store")
            and (
                status_notice["reason"] == "stale_collector"
                or (live(self.config) and maint_phones)
            )
        ):
            try:
                await self._save(
                    dict(self.records),
                    list(self.outbox),
                    list(self.outcomes),
                    preserve_lost_at=(self.degraded_reason == "journal_lost"),
                    last_maintenance_notice_at=new_notice_at,
                    was_live=self.was_live,
                )
            except Exception as err:
                _LOGGER.debug(
                    "Maintenance timestamp save skipped (%s)", type(err).__name__
                )

    async def _evaluate_and_notify_maintenance(
        self, now, *, persist_notice_time: bool = True
    ) -> None:
        status_notice, send_notice, _ = self._prepare_maintenance(now)
        await self._dispatch_maintenance(
            status_notice,
            send_notice,
            now,
            persist_notice_time=persist_notice_time,
        )

    async def _resolve_poll_zone_geometries(
        self, candidate_events, now, deadline: float | None = None
    ) -> dict:
        """Resolve official non-county zone geometries within per-poll bounds."""
        if self.config.get("allow_zone_geometry_qualification") is not True:
            return {}
        if deadline is None:
            deadline = time.monotonic() + MAX_ZONE_POLL_SECONDS
        zone_geometries: dict[str, list[dict]] = {}
        failed_urls: set[str] = set()
        fetches_attempted = 0
        budget_exhausted = False
        for event in candidate_events or ():
            if (
                self._stopping
                or budget_exhausted
                or fetches_attempted >= MAX_ZONE_FETCHES_PER_POLL
                or time.monotonic() >= deadline
            ):
                break
            if event.get("geometry") is not None:
                continue
            affected_zones = event.get("affected_zones") or ()
            if not affected_zones:
                continue
            if base_eligibility_reasons(event, self.config, now):
                continue
            fresh, missing = self._zone_cache.resolve_alert_zones(affected_zones, now)
            resolved = [dict(rec) for rec in fresh]
            for url in missing:
                if self._stopping:
                    break
                remaining = deadline - time.monotonic()
                if fetches_attempted >= MAX_ZONE_FETCHES_PER_POLL or remaining <= 0:
                    budget_exhausted = True
                    break
                if url in failed_urls:
                    continue
                fetches_attempted += 1
                stale = self._zone_cache.get_stale(url)
                etag = stale.get("etag") if isinstance(stale, dict) else None
                try:
                    async with asyncio.timeout(remaining):
                        record = await fetch_zone_geometry(
                            self.session, url, now, etag=etag
                        )
                except (
                    ValueError,
                    TimeoutError,
                    OSError,
                    *_AIOHTTP_CLIENT_ERRORS,
                ) as err:
                    _LOGGER.debug(
                        "Skipping zone geometry fetch (%s)", type(err).__name__
                    )
                    failed_urls.add(url)
                    continue
                if record.get("not_modified"):
                    refreshed = self._zone_cache.refresh_ttl(
                        url, now, etag=record.get("etag")
                    )
                    if refreshed is not None:
                        resolved.append(dict(refreshed))
                elif self._zone_cache.put(record, now):
                    resolved.append(dict(record))
            if not self._stopping and resolved:
                zone_geometries[event["id"]] = resolved
        return zone_geometries

    def _record_consumed_ack(self, ack):
        ack_ts = timestamp(ack) if isinstance(ack, str) and len(ack) <= 100 else None
        ack = ack_ts.isoformat() if ack_ts is not None else ack
        self.consumed_acknowledgements = _merge_consumed_acks(
            self.consumed_acknowledgements, ack
        )
        self.acknowledged_degraded_at = ack
        if self._entry is not None and (
            self._entry.data.get("acknowledged_degraded_at") != ack
            or self._entry.data.get("consumed_acknowledgements")
            != self.consumed_acknowledgements
        ):
            self.hass.config_entries.async_update_entry(
                self._entry,
                data={
                    **self._entry.data,
                    "acknowledged_degraded_at": ack,
                    "consumed_acknowledgements": list(self.consumed_acknowledgements),
                },
            )

    def _try_acknowledge(self, current_now, entry_ack=None):
        if entry_ack is None and self._entry is not None:
            entry_ack = self._entry.data.get("acknowledged_degraded_at")
        ack = self.config.get("acknowledge_degraded_at")
        if ack is None:
            self._config_ack_rejected = False
            self.acknowledge_rejected = False
            return False
        ack_ts = timestamp(ack) if isinstance(ack, str) and len(ack) <= 100 else None
        self._config_ack_rejected = bool(ack_ts is None or ack_ts > current_now)
        if ack_ts is None:
            self.acknowledge_rejected = True
            return False
        ack = ack_ts.isoformat()
        entry_ack_ts = (
            timestamp(entry_ack)
            if isinstance(entry_ack, str) and len(entry_ack) <= 100
            else None
        )
        norm_entry_ack = (
            entry_ack_ts.isoformat() if entry_ack_ts is not None else entry_ack
        )
        ack_at_ts = (
            timestamp(self.acknowledged_degraded_at)
            if isinstance(self.acknowledged_degraded_at, str)
            and len(self.acknowledged_degraded_at) <= 100
            else None
        )
        norm_ack_at = (
            ack_at_ts.isoformat()
            if ack_at_ts is not None
            else self.acknowledged_degraded_at
        )
        if not self.degraded:
            if self.expired_unsent > 0:
                already_used = ack in self.consumed_acknowledgements or ack in (
                    norm_ack_at,
                    norm_entry_ack,
                )
                exp_at_ts = (
                    timestamp(self.expired_unsent_at)
                    if isinstance(self.expired_unsent_at, str)
                    else None
                )
                if (
                    already_used
                    or exp_at_ts is None
                    or ack_ts > current_now
                    or ack_ts < exp_at_ts
                ):
                    self._record_consumed_ack(ack)
                    self.acknowledge_rejected = True
                    return False
                self.consumed_acknowledgements = _merge_consumed_acks(
                    self.consumed_acknowledgements, ack
                )
                self.acknowledged_degraded_at = ack
                self.acknowledge_rejected = False
                self.expired_unsent = 0
                self.expired_unsent_at = None
                self.expired_unsent_until = None
                self.expired_unsent_reasons = []
                return True
            self._record_consumed_ack(ack)
            self.acknowledge_rejected = ack_ts > current_now
            return False
        if (
            self.degraded_reason == "malformed_store"
            or ack in self.consumed_acknowledgements
            or ack in (norm_ack_at, norm_entry_ack)
        ):
            if self.degraded_reason != "malformed_store":
                self._record_consumed_ack(ack)
            self.acknowledge_rejected = True
            return False
        degraded_at_ts = timestamp(self.degraded_at)
        if degraded_at_ts is None or not (degraded_at_ts <= ack_ts <= current_now):
            self._record_consumed_ack(ack)
            self.acknowledge_rejected = True
            return False
        exp_at_ts = (
            timestamp(self.expired_unsent_at)
            if isinstance(self.expired_unsent_at, str)
            else None
        )
        if self.expired_unsent > 0 and (
            exp_at_ts is not None and exp_at_ts <= ack_ts <= current_now
        ):
            self.expired_unsent = 0
            self.expired_unsent_at = None
            self.expired_unsent_until = None
            self.expired_unsent_reasons = []
        self.consumed_acknowledgements = _merge_consumed_acks(
            self.consumed_acknowledgements, ack
        )
        self.acknowledged_degraded_at = ack
        self._ack_cleared_on_load = True
        self._ack_cleared_reason = self.degraded_reason
        self._clear_degraded_state(ack_rejected=False)
        return True

    def _clear_degraded_state(self, *, ack_rejected=None):
        self.degraded = False
        self.degraded_reason = None
        self.degraded_at = None
        self.degraded_until = None
        if ack_rejected is not None:
            self.acknowledge_rejected = ack_rejected

    async def _save(
        self,
        records,
        outbox,
        outcomes,
        *,
        preserve_lost_at=False,
        last_degraded_poll=_UNSET,
        expired_state=None,
        degraded_state=None,
        clear_ack_on_load=False,
        was_live=_UNSET,
        repeat_state=_UNSET,
        last_maintenance_notice_at=_UNSET,
        acknowledgments=_UNSET,
        silences=_UNSET,
        stopped_outputs=_UNSET,
        last_success_at=_UNSET,
    ):
        target_last_poll = (
            self.last_degraded_poll
            if last_degraded_poll is _UNSET
            else last_degraded_poll
        )
        target_was_live = live(self.config) if was_live is _UNSET else was_live
        target_repeat_state = (
            self._repeat_state if repeat_state is _UNSET else repeat_state
        )
        target_maint_at = (
            self.last_maintenance_notice_at
            if last_maintenance_notice_at is _UNSET
            else last_maintenance_notice_at
        )
        target_acknowledgments = (
            self.acknowledgments if acknowledgments is _UNSET else acknowledgments
        )
        target_silences = self.silences if silences is _UNSET else silences
        target_stopped_outputs = (
            self.stopped_outputs if stopped_outputs is _UNSET else stopped_outputs
        )
        target_last_success_at = (
            self._last_success_at if last_success_at is _UNSET else last_success_at
        )
        serialized_last_success_at = (
            target_last_success_at.isoformat()
            if callable(getattr(target_last_success_at, "isoformat", None))
            else target_last_success_at
        )
        if expired_state is None:
            exp_count = self.expired_unsent
            exp_at = self.expired_unsent_at
            exp_until = self.expired_unsent_until
            exp_reasons = list(self.expired_unsent_reasons)
            exp_ack_rej = self.acknowledge_rejected
        else:
            exp_count, exp_at, exp_until, exp_reasons, exp_ack_rej = expired_state
        if degraded_state is None:
            deg_flag = self.degraded
            deg_reason = self.degraded_reason
            deg_at = self.degraded_at
            deg_until = self.degraded_until
            deg_ack_rej = None
        else:
            deg_flag, deg_reason, deg_at, deg_until, deg_ack_rej = degraded_state
        if deg_ack_rej is not None:
            final_ack_rej = (
                bool(deg_ack_rej or exp_ack_rej)
                if not deg_flag and exp_count > 0
                else deg_ack_rej
            )
        else:
            final_ack_rej = exp_ack_rej
        save_id = uuid.uuid4().hex
        payload = {
            "records": dict(records),
            "outbox": [dict(item) for item in outbox],
            "outcomes": [dict(item) for item in outcomes[-100:]],
            "initialized": True,
            "was_live": target_was_live,
            "degraded": deg_flag,
            "degraded_reason": deg_reason,
            "degraded_at": deg_at,
            "degraded_until": deg_until,
            "acknowledged_degraded_at": self.acknowledged_degraded_at,
            "consumed_acknowledgements": list(self.consumed_acknowledgements),
            "last_degraded_poll": target_last_poll,
            "expired_unsent": exp_count,
            "expired_unsent_at": exp_at,
            "expired_unsent_until": exp_until,
            "expired_unsent_reasons": list(exp_reasons),
            "acknowledgments": target_acknowledgments.to_list(),
            "silences": target_silences.to_list(),
            "stopped_outputs": target_stopped_outputs.to_list(),
            "last_maintenance_notice_at": target_maint_at,
            "last_success_at": serialized_last_success_at,
            "save_id": save_id,
        }
        if target_repeat_state:
            payload["repeat_state"] = [
                dict(entry) for entry in target_repeat_state.values()
            ]
        await self.store.async_save(payload)
        store_path = getattr(self.store, "path", None)
        if isinstance(store_path, (str, Path)) and not _is_hass_stopping(self.hass):
            await self.hass.async_add_executor_job(
                _verify_store_save, store_path, save_id
            )
        (
            self.records,
            self.outbox,
            self.outcomes,
            self.initialized,
            self.was_live,
            self.degraded,
            self.degraded_reason,
            self.degraded_at,
            self.degraded_until,
            self.last_degraded_poll,
            self.expired_unsent,
            self.expired_unsent_at,
            self.expired_unsent_until,
            self.expired_unsent_reasons,
            self.acknowledge_rejected,
            self._repeat_state,
            self.last_maintenance_notice_at,
            self.acknowledgments,
            self.silences,
            self.stopped_outputs,
            self._last_success_at,
        ) = (
            records,
            outbox,
            outcomes[-100:],
            True,
            target_was_live,
            deg_flag,
            deg_reason,
            deg_at,
            deg_until,
            target_last_poll,
            exp_count,
            exp_at,
            exp_until,
            list(exp_reasons),
            final_ack_rej,
            target_repeat_state,
            target_maint_at,
            target_acknowledgments,
            target_silences,
            target_stopped_outputs,
            target_last_success_at,
        )
        if clear_ack_on_load:
            self._ack_cleared_on_load = False
            self._ack_cleared_reason = None
        if self._needs_corrupt_cleanup:
            cleaned = True
            if self._entry is not None and hasattr(self.hass, "config"):
                cleaned = await self.hass.async_add_executor_job(
                    _clear_corrupt_store_backups,
                    self.hass.config.path(".storage"),
                    f"{DOMAIN}.{self._entry.entry_id}",
                )
            if cleaned:
                self._needs_corrupt_cleanup = False
        clear_lost_at = not preserve_lost_at
        needs_entry_ack = self._entry is not None and (
            (
                isinstance(self.acknowledged_degraded_at, str)
                and self._entry.data.get("acknowledged_degraded_at")
                != self.acknowledged_degraded_at
            )
            or (
                bool(self.consumed_acknowledgements)
                and self._entry.data.get("consumed_acknowledgements")
                != self.consumed_acknowledgements
            )
        )
        if self._entry is not None and (
            self._entry.data.get("journal_initialized") is not True
            or "malformed_store_at" in self._entry.data
            or (clear_lost_at and "journal_lost_at" in self._entry.data)
            or needs_entry_ack
        ):
            new_data = {
                k: v
                for k, v in self._entry.data.items()
                if k != "malformed_store_at"
                and (not clear_lost_at or k != "journal_lost_at")
            }
            new_data["journal_initialized"] = True
            if isinstance(self.acknowledged_degraded_at, str):
                new_data["acknowledged_degraded_at"] = self.acknowledged_degraded_at
            if self.consumed_acknowledgements:
                new_data["consumed_acknowledgements"] = list(
                    self.consumed_acknowledgements
                )
            self.hass.config_entries.async_update_entry(self._entry, data=new_data)

    def _compute_expired_unsent(self, poll_expired, now, outcomes=()):
        if poll_expired > 0:
            existing_at = (
                timestamp(self.expired_unsent_at)
                if isinstance(self.expired_unsent_at, str)
                else None
            )
            existing_until = (
                timestamp(self.expired_unsent_until)
                if isinstance(self.expired_unsent_until, str)
                else None
            )
            if (
                self.expired_unsent > 0
                and existing_until is None
                and existing_at is not None
            ):
                existing_until = _clamp_add(existing_at, MAX_ACCEPTANCE_AGE)
            prior_active = self.expired_unsent > 0 and (
                existing_until is None or now <= existing_until
            )
            base_count = self.expired_unsent if prior_active else 0
            base_reasons = set(self.expired_unsent_reasons) if prior_active else set()
            new_at = (
                max(existing_at, now).isoformat()
                if (prior_active and existing_at is not None)
                else now.isoformat()
            )
            new_count = base_count + poll_expired
            new_reasons = [
                o.get("reason")
                for o in outcomes
                if isinstance(o, dict) and o.get("reason") in VALID_EXPIRY_REASONS
            ]
            if not new_reasons:
                new_reasons = ["age"]
            combined = base_reasons | set(new_reasons)
            ordered_reasons = [r for r in VALID_EXPIRY_REASONS if r in combined]
            until = _clamp_add(now, MAX_ACCEPTANCE_AGE)
            if prior_active and existing_until is not None:
                until = min(max(until, existing_until), MAX_TIMESTAMP)
            return (
                new_count,
                new_at,
                until.isoformat(),
                ordered_reasons,
                self.acknowledge_rejected,
            )
        if self.expired_unsent > 0:
            new_at = (
                now.isoformat()
                if (
                    not isinstance(self.expired_unsent_at, str)
                    or timestamp(self.expired_unsent_at) is None
                )
                else self.expired_unsent_at
            )
            until = (
                timestamp(self.expired_unsent_until)
                if isinstance(self.expired_unsent_until, str)
                else None
            )
            if until is None:
                base_at = timestamp(new_at) or now
                until = _clamp_add(base_at, MAX_ACCEPTANCE_AGE)
            if now > until:
                new_ack_rej = (
                    self._config_ack_rejected
                    if not self.degraded
                    else self.acknowledge_rejected
                )
                return 0, None, None, [], new_ack_rej
            return (
                self.expired_unsent,
                new_at,
                until.isoformat(),
                list(self.expired_unsent_reasons),
                self.acknowledge_rejected,
            )
        return (
            self.expired_unsent,
            self.expired_unsent_at,
            self.expired_unsent_until,
            list(self.expired_unsent_reasons),
            self.acknowledge_rejected,
        )

    def _sync_degraded_notification(
        self,
        quarantine_ambiguous=None,
        expired_unsent=None,
        overflow_concurrent=None,
    ):
        if quarantine_ambiguous is None:
            quarantine_ambiguous = self._last_quarantine_ambiguous
        else:
            quarantine_ambiguous = bool(quarantine_ambiguous)
            self._last_quarantine_ambiguous = quarantine_ambiguous
        if overflow_concurrent is None:
            overflow_concurrent = self._overflow_concurrent
        else:
            overflow_concurrent = bool(overflow_concurrent)
            self._overflow_concurrent = overflow_concurrent
        if expired_unsent is None:
            expired_unsent = self.expired_unsent
        expired_count = int(expired_unsent or 0)
        reasons = tuple(self.expired_unsent_reasons) if expired_count > 0 else ()
        max_age_mins = int(MAX_AGE.total_seconds() // 60)
        cause_labels = {
            "age": f"aged past the {max_age_mins}-minute delivery window",
            "clock_rollback": "invalidated by backward clock rollback (created > now)",
            "target_removed": "dropped after target removal from situareness.json",
            "exhausted": f"exhausted all {MAX_ATTEMPTS} delivery attempts (MAX_ATTEMPTS = {MAX_ATTEMPTS})",
            "cancelled": "cancelled by source before delivery completed",
        }
        cause_text = "; ".join(cause_labels[r] for r in reasons) if reasons else ""
        if expired_count > 0:
            if not reasons or reasons == ("age",):
                expired_note = f" {expired_count} queued target(s) expired unsent past the {max_age_mins}-minute delivery window."
            else:
                expired_note = (
                    f" {expired_count} queued target(s) expired unsent ({cause_text})."
                )
        else:
            expired_note = ""
        if self.degraded:
            is_live = live(self.config)
            is_quarantine_ambiguous = bool(quarantine_ambiguous)
            state = (
                self.degraded_reason,
                is_live,
                self.acknowledge_rejected,
                overflow_concurrent,
                is_quarantine_ambiguous
                if self.degraded_reason == "outbox_overflow"
                else False,
                expired_count,
                reasons,
            )
            if self._notified_degraded_state != state:
                rej_note = (
                    "Configured acknowledge_degraded_at did not clear this state "
                    "(malformed_store cannot be acknowledged, or acknowledge_degraded_at was invalid/missing timezone offset, "
                    "in the future, preceded degraded_at, was already consumed, or the triggering condition remained active and re-latched). "
                    if self.acknowledge_rejected
                    else ""
                )
                if self.degraded_reason == "outbox_overflow":
                    title = "Situareness delivery outbox full"
                    lead = (
                        "Situareness outbox reached the 5,000-target limit; overflowing alert plans are withheld while "
                        "bounded delivery continues: "
                        if is_live
                        else (
                            "Situareness monitoring is degraded in shadow mode (live output disabled): "
                            "the outbox reached the 5,000-target limit and overflowing alert plans are withheld. When live output is enabled, "
                            "bounded delivery attempts "
                        )
                    )
                    quarantine_note = (
                        " Output is currently blocked for this poll because Situareness could not determine safe scope "
                        "for one or more malformed NWS features, so all alert lineages are suspended."
                        if is_quarantine_ambiguous
                        else ""
                    )
                    message = (
                        lead
                        + f"up to 100 queued targets per poll (30s deadline, {max_age_mins}-minute MAX_AGE), "
                        + f"so queued targets (including first attempts) beyond ~1,500 attempts per {max_age_mins}-minute window "
                        + "(or fewer under slow timeouts) can expire unsent (expired_unsent)."
                        + quarantine_note
                        + expired_note
                        + " "
                        + rej_note
                        + "This clears automatically on any poll where current plans fit within the 5,000-target limit; "
                        "one-shot acknowledge_degraded_at in situareness.json "
                        "(degraded_at <= acknowledge_degraded_at <= reload time) takes effect permanently on reload "
                        "only once outbox overflow has cleared (otherwise the next poll re-latches with a new degraded_at). "
                        "Continue using independent official alert channels."
                    )
                else:
                    title = "Situareness monitoring degraded"
                    prefix = (
                        f"Situareness output is blocked (reason: {self.degraded_reason}). "
                        if is_live
                        else (
                            "Situareness monitoring is degraded in shadow mode with live output disabled "
                            f"(reason: {self.degraded_reason}). "
                        )
                    )
                    if self.degraded_reason == "malformed_store":
                        message = (
                            prefix
                            + rej_note
                            + "Manual store repair or replacement (deleting the store file and any .corrupt.* backups in .storage, "
                            "which enters journal_lost on reload requiring a seven-day hold or reload acknowledgement) "
                            "or removing and re-adding the integration entry (which discards tombstones and can allow "
                            "currently qualifying in-window alerts to re-evaluate) is required."
                            + expired_note
                            + " Continue using independent official alert channels."
                        )
                    else:
                        tail = (
                            "Output remains withheld until "
                            if is_live
                            else "Monitoring remains degraded in shadow mode until "
                        )
                        if self.degraded_reason == "journal_lost":
                            if overflow_concurrent:
                                recovery_guidance = (
                                    "protected history fits within 1,000 records and the seven-day degraded_until horizon "
                                    "(or the latest evicted component horizon) expires on a clean poll, "
                                    "or until one-shot acknowledge_degraded_at in situareness.json "
                                    "(degraded_at <= acknowledge_degraded_at <= reload time) takes effect permanently on reload "
                                    "once protected records no longer exceed 1,000 "
                                    "(otherwise the next poll re-latches as cancellation_evidence_overflow with a new degraded_at; "
                                    "acknowledging early discards missing and evicted tombstones)."
                                )
                            else:
                                recovery_guidance = (
                                    "the seven-day degraded_until horizon expires on a clean poll, "
                                    "or until one-shot acknowledge_degraded_at in situareness.json "
                                    "(degraded_at <= acknowledge_degraded_at <= reload time) takes effect permanently on reload "
                                    "(acknowledging early discards missing historical tombstones)."
                                )
                        elif self.degraded_reason == "cancellation_evidence_overflow":
                            recovery_guidance = (
                                "protected history fits within 1,000 records (and 5,000 durable uncertain_targets) and degraded_until "
                                "(at least seven days or the latest evicted component horizon) expires, "
                                "or until one-shot acknowledge_degraded_at in situareness.json "
                                "(degraded_at <= acknowledge_degraded_at <= reload time) takes effect permanently on reload "
                                "once protected records no longer exceed 1,000 "
                                "(otherwise the next poll re-latches with a new degraded_at; acknowledging early discards evicted tombstones)."
                            )
                        else:
                            recovery_guidance = (
                                "the triggering condition clears (and protected history fits within 1,000 records "
                                "if history also overflowed) and degraded_until (at least seven days, "
                                "or the latest evicted component horizon if history also overflowed) expires, "
                                "or until one-shot acknowledge_degraded_at in situareness.json "
                                "(degraded_at <= acknowledge_degraded_at <= reload time) takes effect permanently on reload "
                                "once the triggering feed condition has left the feed and protected records fit within 1,000 "
                                "(otherwise the next poll re-latches with a new degraded_at)."
                            )
                        message = (
                            prefix
                            + rej_note
                            + tail
                            + recovery_guidance
                            + expired_note
                            + " Continue using independent official alert channels."
                        )
                persistent_notification.async_create(
                    self.hass,
                    message,
                    title=title,
                    notification_id="situareness_degraded",
                )
                self._notified_degraded_state = state
                self._checked_notification_clear = False
        elif quarantine_ambiguous:
            is_live = live(self.config)
            state = (
                "quarantine_ambiguous",
                is_live,
                self.acknowledge_rejected,
                expired_count,
                reasons,
            )
            if self._notified_degraded_state != state:
                shadow_note = (
                    " (Shadow mode: live output is disabled.)" if not is_live else ""
                )
                msg = (
                    "Situareness could not determine safe scope for one or more malformed NWS features, "
                    "so all alert lineages are suspended for this poll."
                    + shadow_note
                    + " Continue using independent official alert channels."
                )
                if self.acknowledge_rejected:
                    msg += (
                        " Configured acknowledge_degraded_at in situareness.json was also rejected "
                        "(invalid, missing a timezone offset, over-length, in the future, "
                        "earlier than expired_unsent_at, or already consumed; consumed if valid ISO-8601)."
                    )
                msg += expired_note
                persistent_notification.async_create(
                    self.hass,
                    msg,
                    title="Situareness alert scope ambiguous",
                    notification_id="situareness_degraded",
                )
                self._notified_degraded_state = state
                self._checked_notification_clear = False
        elif self.acknowledge_rejected:
            is_live = live(self.config)
            state = ("acknowledge_rejected", is_live, expired_count, reasons)
            if self._notified_degraded_state != state:
                shadow_note = (
                    " (Shadow mode: live output is disabled.)" if not is_live else ""
                )
                if expired_count > 0:
                    msg = (
                        "Configured acknowledge_degraded_at in situareness.json was invalid, "
                        "missing a timezone offset, over-length, in the future, earlier than expired_unsent_at, "
                        "missing expired_unsent_at, or already consumed; consumed if valid ISO-8601, "
                        "so it did not clear latched expired_unsent. "
                        "Set a new one-shot acknowledge_degraded_at with expired_unsent_at <= acknowledge_degraded_at <= reload time "
                        "or wait for the seven-day hold to expire."
                        + expired_note
                        + shadow_note
                        + " Continue using independent official alert channels."
                    )
                else:
                    msg = (
                        "Configured acknowledge_degraded_at in situareness.json was invalid, "
                        "missing a timezone offset, over-length, or in the future, so it was rejected "
                        "(and consumed if valid ISO-8601). Situareness monitoring remains online."
                        + shadow_note
                    )
                persistent_notification.async_create(
                    self.hass,
                    msg,
                    title="Situareness acknowledgement rejected",
                    notification_id="situareness_degraded",
                )
                self._notified_degraded_state = state
                self._checked_notification_clear = False
        elif expired_count > 0:
            is_live = live(self.config)
            state = ("expired_unsent", is_live, expired_count, reasons)
            if self._notified_degraded_state != state:
                shadow_note = (
                    " (Shadow mode: live output is disabled.)" if not is_live else ""
                )
                if not reasons or reasons == ("age",):
                    msg = (
                        f"{expired_count} queued qualifying alert target(s) aged past the {max_age_mins}-minute delivery window "
                        "before delivery completed. Partial/expired_unsent remains elevated until acknowledged on reload "
                        "(acknowledge_degraded_at in situareness.json, expired_unsent_at <= acknowledge_degraded_at <= reload time) "
                        "or seven days pass without new expirations."
                        + shadow_note
                        + " Continue using independent official alert channels."
                    )
                else:
                    msg = (
                        f"{expired_count} queued qualifying alert target(s) expired unsent before delivery completed ({cause_text}). "
                        "Partial/expired_unsent remains elevated until acknowledged on reload "
                        "(acknowledge_degraded_at in situareness.json, expired_unsent_at <= acknowledge_degraded_at <= reload time) "
                        "or seven days pass without new expirations."
                        + shadow_note
                        + " Continue using independent official alert channels."
                    )
                persistent_notification.async_create(
                    self.hass,
                    msg,
                    title="Situareness alert targets expired unsent",
                    notification_id="situareness_degraded",
                )
                self._notified_degraded_state = state
                self._checked_notification_clear = False
        elif (
            self._notified_degraded_state is not None
            or not self._checked_notification_clear
        ):
            persistent_notification.async_dismiss(self.hass, "situareness_degraded")
            self._notified_degraded_state = None
            self._checked_notification_clear = True

    async def async_stop(self):
        self._stopping = True
        if self._fetch_task is not None and not self._fetch_task.done():
            self._fetch_task.cancel()
        async with self._refresh_lock:
            pass
        _dismiss_degraded_notification(self.hass)
        _dismiss_maintenance_notification(self.hass)
        self._notified_degraded_state = None
        self._notified_maintenance_state = None

    def resume_after_failed_unload(self):
        self._stopping = False
        self._sync_degraded_notification()

    async def _async_update_data(self):
        async with self._refresh_lock:
            if self._stopping:
                return self._stopped_poll_result()
            return await self._update_once()

    def _stopped_poll_result(self):
        return (
            self.data
            if getattr(self, "data", None) is not None
            else self._stopped_health()
        )

    def _degraded_health(
        self,
        events=None,
        candidate_events=None,
        records=None,
        now=None,
        *,
        triggered_now=False,
        recoverable_prior_conflict=False,
        planned_count=0,
        withheld_count=0,
        delivery_attempts=0,
        delivery_failures=0,
        deliverable=None,
        expired_unsent=None,
        quarantine_ambiguous=None,
    ):
        """Expose a redacted durable degraded state without delivering (except bounded queued delivery during outbox_overflow)."""
        if expired_unsent is None:
            expired_unsent = self.expired_unsent
        if quarantine_ambiguous is None:
            quarantine_ambiguous = bool(getattr(events, "quarantine_ambiguous", False))
        else:
            quarantine_ambiguous = bool(quarantine_ambiguous)
        previous = getattr(self, "data", None) or {}
        shown = candidate_events if candidate_events is not None else events
        record_map = records if records is not None else self.records
        quarantined_count = 0
        event_summaries = []
        if shown is not None:
            quarantined_count = getattr(events, "quarantined", 0) + (
                len(shown)
                if quarantine_ambiguous
                else sum(
                    record_map.get(e["id"], {}).get("state") == "quarantined"
                    for e in shown
                )
            )
            event_summaries = [
                {
                    "id": e["id"],
                    "event": (e["event"] or "")[:100],
                    "headline": (e["headline"] or "")[:160],
                    "sent": e["sent"],
                    "expires": e["expires"],
                    "state": (
                        record_map[e["id"]].get("state", "unknown")
                        if e["id"] in record_map
                        else ("quarantined" if quarantine_ambiguous else "unknown")
                    ),
                    "reasons": (
                        record_map[e["id"]].get("reasons", [])
                        if e["id"] in record_map
                        else (["lineage quarantined"] if quarantine_ambiguous else [])
                    ),
                }
                for e in shown[:25]
            ]
        cancellation_uncertain = (
            (
                triggered_now
                and self.degraded_reason
                in (
                    "cancellation_evidence_overflow",
                    "malformed_cancellation",
                    "conflicting_cancellation",
                )
            )
            or bool(getattr(events, "quarantined_cancel_lineages", ()))
            or recoverable_prior_conflict
            or any(
                r.get("state") == "quarantined"
                and "cancellation scope uncertain" in r.get("reasons", [])
                for r in record_map.values()
            )
            or any(
                record_map.get(e["id"], {}).get("uncertain_targets") is not None
                for e in (shown or ())
            )
        )
        is_outbox_overflow = self.degraded_reason == "outbox_overflow"
        if is_outbox_overflow:
            if deliverable is None:
                deliverable = _count_deliverable(
                    self.outbox,
                    record_map,
                    candidate_events or (),
                    self.config,
                    datetime.now(timezone.utc),
                    zone_geometries=self._latest_zone_geometries,
                    withholding=self._withholding_rules(now),
                )
            suspended = len(self.outbox) - deliverable
            active_count = (
                sum(record_map.get(e["id"], {}).get("state") == "active" for e in shown)
                if shown is not None
                else None
            )
        else:
            deliverable = 0
            suspended = len(self.outbox)
            active_count = None
        return {
            "last_success": (
                now.isoformat()
                if events is not None and now is not None
                else previous.get("last_success")
            ),
            "event_count": len(shown) if shown is not None else 0,
            "source_feature_count": (
                getattr(events, "source_count", len(events))
                if events is not None
                else 0
            ),
            "active_count": active_count,
            "partial": (
                bool(quarantined_count)
                or quarantine_ambiguous
                or cancellation_uncertain
                or is_outbox_overflow
                or bool(expired_unsent)
            ),
            "quarantined_count": quarantined_count,
            "quarantine_ambiguous": quarantine_ambiguous,
            "cancellation_uncertain": cancellation_uncertain,
            "evidence_degraded": not is_outbox_overflow,
            "output_blocked": not is_outbox_overflow or quarantine_ambiguous,
            "degraded_reason": self.degraded_reason,
            "degraded_at": self.degraded_at,
            "degraded_until": self.degraded_until,
            "acknowledge_rejected": self.acknowledge_rejected,
            "shadow": not live(self.config),
            "events": event_summaries,
            "planned_count": planned_count,
            "withheld_count": withheld_count,
            "pending_count": len(self.outbox),
            "deliverable_count": deliverable,
            "suspended_count": suspended,
            "delivery_attempts": delivery_attempts,
            "delivery_failures": delivery_failures,
            "expired_unsent": expired_unsent,
            "expired_unsent_reasons": list(self.expired_unsent_reasons),
            "expired_unsent_at": self.expired_unsent_at,
            "expired_unsent_until": self.expired_unsent_until,
            **self._s3_health_metrics(),
            **self._s6_health_metrics(now),
        }

    def _stopped_health(self):
        """Expose a redacted non-degraded snapshot when stopped before first poll."""
        if self.degraded:
            return self._degraded_health(deliverable=0)
        record_map = self.records or {}
        quarantined_recs = [
            r
            for r in record_map.values()
            if isinstance(r, dict) and r.get("state") == "quarantined"
        ]
        quarantined_count = len(quarantined_recs)
        cancellation_uncertain = any(
            "cancellation scope uncertain" in (r.get("reasons") or ())
            for r in quarantined_recs
        )
        return {
            "last_success": None,
            "event_count": 0,
            "source_feature_count": 0,
            "active_count": None,
            "partial": bool(self.expired_unsent or quarantined_count),
            "quarantined_count": quarantined_count,
            "quarantine_ambiguous": False,
            "cancellation_uncertain": cancellation_uncertain,
            "evidence_degraded": False,
            "output_blocked": False,
            "degraded_reason": None,
            "degraded_at": None,
            "degraded_until": None,
            "acknowledge_rejected": self.acknowledge_rejected,
            "shadow": not live(self.config),
            "events": [],
            "planned_count": 0,
            "withheld_count": 0,
            "pending_count": len(self.outbox),
            "deliverable_count": 0,
            "suspended_count": len(self.outbox),
            "delivery_attempts": 0,
            "delivery_failures": 0,
            "expired_unsent": self.expired_unsent,
            "expired_unsent_reasons": list(self.expired_unsent_reasons),
            "expired_unsent_at": self.expired_unsent_at,
            "expired_unsent_until": self.expired_unsent_until,
            **self._s3_health_metrics(),
            **self._s6_health_metrics(),
        }

    def _compute_degraded_latch(self, reason, now, until=None, matched_reasons=None):
        default_window = MAX_AGE if reason == "outbox_overflow" else MAX_ACCEPTANCE_AGE
        fallback_until = _clamp_add(now, default_window)
        candidate_until = (
            min(max(until, fallback_until), MAX_TIMESTAMP)
            if until is not None
            else fallback_until
        )
        same_reason = self.degraded and self.degraded_reason == reason
        preserve_degraded_at = self.degraded and (
            same_reason
            or (
                self.degraded_reason != "outbox_overflow"
                and reason != "outbox_overflow"
            )
        )
        if self.degraded and (same_reason or reason != "outbox_overflow"):
            existing_until = timestamp(self.degraded_until)
        else:
            existing_until = None
        new_until = min(
            max(existing_until, candidate_until)
            if existing_until is not None
            else candidate_until,
            MAX_TIMESTAMP,
        )
        degraded_at = (
            self.degraded_at
            if (preserve_degraded_at and timestamp(self.degraded_at) is not None)
            else now.isoformat()
        )
        reasons_in_poll = set(matched_reasons) if matched_reasons else {reason}
        ack_rejected = (
            True
            if (
                self._ack_cleared_on_load
                and self._ack_cleared_reason in reasons_in_poll
            )
            else None
        )
        return (True, reason, degraded_at, new_until.isoformat(), ack_rejected)

    def _is_item_withheld(self, item, now, *, records=None) -> bool:
        rules = self._withholding_rules(now)
        return _item_is_withheld(
            item, records if records is not None else self.records, rules
        )

    @staticmethod
    def _is_better_repeat_state(candidate, current_best):
        if current_best is None:
            return True
        cand_sent = candidate.get("repeats_sent", 0)
        best_sent = current_best.get("repeats_sent", 0)
        if cand_sent != best_sent:
            return cand_sent > best_sent
        cand_ts = timestamp(candidate.get("first_delivered_at"))
        best_ts = timestamp(current_best.get("first_delivered_at"))
        if cand_ts is not None and best_ts is not None:
            return cand_ts < best_ts
        return cand_ts is not None and best_ts is None

    def _plan_repeat_items(self, records, candidate_events, now):
        """Return due repeat plans and newly updated repeat_state deltas (at most one per active incident)."""
        if self._repeat_policy.max_repeats <= 0 or not live(self.config):
            return [], None
        ev_by_id = {
            ev["id"]: ev
            for ev in candidate_events
            if isinstance(ev, dict) and "id" in ev
        }
        repeat_plans = []
        repeat_deltas = {}
        for eid, rec in records.items():
            if not isinstance(rec, dict) or rec.get("state") != "active":
                continue
            fp = rec.get("fingerprint")
            ev = ev_by_id.get(eid)
            if not isinstance(fp, str) or not fp or ev is None:
                continue
            candidates = _lineage_candidates(eid, records)
            state = None
            for cand_id in candidates:
                cand_state = repeat_deltas.get(
                    (cand_id, fp), self._repeat_state.get((cand_id, fp))
                )
                if cand_state is not None and self._is_better_repeat_state(
                    cand_state, state
                ):
                    state = {**cand_state, "incident_id": eid}
            if state is None:
                continue
            acknowledged = any(
                self.acknowledgments.is_acknowledged(cid, fp) for cid in candidates
            )
            stopped = any(
                self.stopped_outputs.is_stopped(cid, fp) for cid in candidates
            )
            silenced = any(
                self.silences.is_silenced(
                    cid, ev.get("event"), rec.get("affected") or None, now
                )
                for cid in candidates
            )
            desc = plan_repeats(
                self._repeat_policy,
                self.config,
                rec,
                eid,
                fp,
                state.get("first_delivered_at"),
                state.get("repeats_sent", 0),
                now,
                acknowledged,
                silenced,
                stopped,
            )
            if desc is None:
                continue
            repeat_plans.append(
                {
                    "id": eid,
                    "phones": list(self.config.get("phones", [])),
                    "affected": list(rec.get("affected", [])),
                    "instruction": ev["instruction"],
                    "event": ev["event"],
                    "fingerprint": fp,
                    "repeat_index": desc["repeat_index"],
                }
            )
            repeat_deltas[(eid, fp)] = {
                "incident_id": eid,
                "fingerprint": fp,
                "first_delivered_at": state["first_delivered_at"],
                "repeats_sent": desc["repeat_index"],
            }
        if not repeat_plans:
            return [], None
        return repeat_plans, repeat_deltas

    def _refresh_commissioning_snapshot(self, now=None) -> None:
        if isinstance(getattr(self, "data", None), dict):
            check_now = now if now is not None else datetime.now(timezone.utc)
            rules = self._withholding_rules(check_now)
            is_output_blocked = (
                self.degraded and self.degraded_reason != "outbox_overflow"
            ) or self.data.get("output_blocked") is True
            if is_output_blocked:
                deliverable = 0
            elif isinstance(self.outbox, list):
                deliverable = sum(
                    pending_valid(x, self.records, self.config, check_now)
                    and not _item_is_withheld(x, self.records, rules)
                    for x in self.outbox
                )
            else:
                deliverable = self.data.get("deliverable_count", 0)
            self.data = {
                **self.data,
                "pending_count": len(self.outbox),
                "deliverable_count": deliverable,
                "suspended_count": max(0, len(self.outbox) - deliverable),
                **self._s6_health_metrics(check_now),
            }
            if callable(getattr(self, "async_update_listeners", None)):
                self.async_update_listeners()

    async def _persist_degraded_poll(
        self,
        records,
        plans,
        outbox,
        groups,
        events,
        candidate_events,
        now,
        *,
        triggered_now=False,
        recoverable_prior_conflict=False,
        expired_unsent=0,
        expired_outcomes=(),
        degraded_state=None,
        overflow_concurrent=False,
        quarantine_ambiguous=None,
    ):
        if quarantine_ambiguous is None:
            quarantine_ambiguous = bool(getattr(events, "quarantine_ambiguous", False))
        else:
            quarantine_ambiguous = bool(quarantine_ambiguous)
        await self.hass.async_add_executor_job(
            _strip_withheld_actions, records, plans, groups, now
        )
        if self._stopping:
            return self._stopped_poll_result()
        expired_state = self._compute_expired_unsent(
            expired_unsent, now, expired_outcomes
        )
        status_notice, send_notice, new_maint_at = self._prepare_maintenance(
            now, last_success=now
        )
        try:
            await self._save(
                records,
                outbox,
                list(self.outcomes) + list(expired_outcomes),
                last_degraded_poll=now.isoformat(),
                expired_state=expired_state,
                degraded_state=degraded_state,
                clear_ack_on_load=True,
                was_live=self.was_live and live(self.config),
                last_maintenance_notice_at=new_maint_at,
                last_success_at=now,
            )
        except Exception as save_err:
            raise UpdateFailed(
                "Could not persist cancellation evidence safety state"
            ) from save_err
        await self._dispatch_maintenance(
            status_notice, send_notice, now, persist_notice_time=False
        )
        self._sync_degraded_notification(
            quarantine_ambiguous=quarantine_ambiguous,
            expired_unsent=self.expired_unsent,
            overflow_concurrent=overflow_concurrent,
        )
        return self._degraded_health(
            events=events,
            candidate_events=candidate_events,
            records=records,
            now=now,
            triggered_now=triggered_now,
            recoverable_prior_conflict=recoverable_prior_conflict,
            planned_count=0,
            withheld_count=len(plans),
            delivery_attempts=0,
            delivery_failures=0,
            expired_unsent=self.expired_unsent,
            quarantine_ambiguous=quarantine_ambiguous,
        )

    async def _queue_outbox_plans(
        self,
        records,
        plans,
        outbox,
        candidate_events,
        groups,
        now,
        *,
        extra_outcomes=(),
        extra_expired=0,
        attempted_keys=None,
        pending_degraded=None,
        strip_prior_shadow=False,
    ):
        """Queue plans atomically up to 5,000 targets; drain pending deliverable work first if needed."""
        attempts = failures = 0
        if not live(self.config) or not plans:
            return (
                outbox,
                False,
                [],
                records,
                attempts,
                failures,
                False,
            )

        withholding = self._withholding_rules(now)
        (
            existing,
            planned_items,
            projected_count,
            pre_drain_records,
        ) = await self.hass.async_add_executor_job(
            partial(
                _build_planned_items,
                outbox,
                records,
                plans,
                self.config,
                groups,
                now,
                prepare_pre_drain=True,
                withholding=withholding,
            )
        )
        if self._stopping:
            return outbox, False, [], records, 0, 0, False
        already_delivered = False
        if pre_drain_records is not None:
            await self.hass.async_add_executor_job(
                partial(
                    _strip_withheld_actions,
                    records,
                    plans,
                    groups,
                    now,
                    strip_prior_shadow=strip_prior_shadow,
                )
            )
            if self._stopping:
                return outbox, False, [], records, 0, 0, False
            expired_state = self._compute_expired_unsent(
                extra_expired, now, extra_outcomes
            )
            await self._save(
                records,
                outbox,
                list(self.outcomes) + list(extra_outcomes),
                last_degraded_poll=None,
                expired_state=expired_state,
                degraded_state=pending_degraded,
            )
            attempts, failures = await self._deliver_outbox_batch(
                candidate_events, now, attempted_keys=attempted_keys
            )
            already_delivered = True
            records = pre_drain_records
            outbox = list(self.outbox)
            existing, planned_items, _, _ = await self.hass.async_add_executor_job(
                partial(
                    _build_planned_items,
                    outbox,
                    records,
                    plans,
                    self.config,
                    groups,
                    now,
                    withholding=withholding,
                )
            )

        outbox_overflow = False
        dropped_plans = []
        for plan, new_items in planned_items:
            if not new_items:
                continue
            if len(outbox) + len(new_items) <= 5000:
                for item, sig in new_items:
                    outbox.append(item)
                    existing.add(sig)
            else:
                outbox_overflow = True
                dropped_plans.append(plan)
        return (
            outbox,
            outbox_overflow,
            dropped_plans,
            records,
            attempts,
            failures,
            already_delivered,
        )

    async def _finish_poll_delivery(
        self,
        candidate_events,
        now,
        already_delivered,
        attempts,
        failures,
        plans,
        exclude_keys,
    ):
        if not already_delivered:
            return await self._deliver_outbox_batch(candidate_events, now)
        if attempts < 100 and plans:
            rem_attempts, rem_failures = await self._deliver_outbox_batch(
                candidate_events,
                now,
                max_attempts=100 - attempts,
                deadline=now + timedelta(seconds=30),
                exclude_keys=exclude_keys,
            )
            return attempts + rem_attempts, failures + rem_failures
        return attempts, failures

    async def _deliver_outbox_batch(
        self,
        candidate_events,
        now,
        *,
        max_attempts=100,
        deadline=None,
        attempted_keys=None,
        exclude_keys=(),
    ):
        """Deliver one bounded poll batch (max 100 targets, 30s deadline)."""
        attempts = failures = 0
        if max_attempts <= 0:
            return attempts, failures
        # Expired items and each completed 10-target delivery group are coalesced into one save;
        # a crash between service call and save may duplicate that group.
        batch, by_id = await self.hass.async_add_executor_job(
            _select_deliverable_batch,
            self.outbox,
            self.records,
            self.config,
            now,
            max_attempts,
            exclude_keys,
            candidate_events,
            self._withholding_rules(now),
        )
        if deadline is None:
            deadline = now + timedelta(seconds=30)
        for offset in range(0, len(batch), 10):
            if self._stopping:
                break
            current = datetime.now(timezone.utc)
            if current >= deadline:
                break
            group = []
            expired_slots = set()
            expired_outcomes = []
            qualified_by_id = {}
            for item in batch[offset : offset + 10]:
                incident_id = item["incident_id"]
                event = by_id.get(incident_id)
                if self._is_item_withheld(item, current):
                    continue
                if event is not None and pending_valid(
                    item, self.records, self.config, current
                ):
                    is_qualified = qualified_by_id.get(incident_id)
                    if is_qualified is None:
                        is_qualified = qualify(
                            event,
                            self.config,
                            current,
                            zone_geometries=self._latest_zone_geometries,
                        )["qualifies"]
                        qualified_by_id[incident_id] = is_qualified
                    if is_qualified:
                        group.append(item)
                elif not pending_valid(
                    item, self.records, self.config, current, allow_suspended=True
                ):
                    expired_slots.add((item["key"], item.get("incident_id")))
                    if not self._is_item_withheld(item, current) and expired_by_age(
                        item, self.records, self.config, current
                    ):
                        expired_outcomes.append(
                            {
                                "key": item["key"],
                                "accepted": False,
                                "expired": True,
                                "reason": expiry_reason(
                                    item, self.records, self.config, current
                                )
                                or "age",
                                "attempt": item["attempts"],
                                "at": current.isoformat(),
                            }
                        )
            if not group:
                if expired_slots or expired_outcomes:
                    remaining = [
                        x
                        for x in self.outbox
                        if (x["key"], x.get("incident_id")) not in expired_slots
                    ]
                    expired_state = self._compute_expired_unsent(
                        len(expired_outcomes), current, expired_outcomes
                    )
                    await self._save(
                        self.records,
                        remaining,
                        self.outcomes + expired_outcomes,
                        expired_state=expired_state,
                    )
                continue
            results = await asyncio.gather(
                *(deliver_one(self.hass.services, item, self.config) for item in group)
            )
            processed_slots = set()
            requeued = []
            new_outcomes = []
            post_now = current
            repeat_state_update = _UNSET
            for item, accepted in zip(group, results):
                if accepted is None:
                    break
                attempts += 1
                failures += not accepted
                processed_slots.add((item["key"], item.get("incident_id")))
                if attempted_keys is not None:
                    attempted_keys.add(item["key"])
                updated = {**item, "attempts": item["attempts"] + 1}
                now_after = datetime.now(timezone.utc)
                post_now = now_after
                if (
                    accepted
                    and self._repeat_policy.max_repeats > 0
                    and item.get("repeat_index") is None
                ):
                    if repeat_state_update is _UNSET:
                        repeat_state_update = {
                            k: dict(v) for k, v in self._repeat_state.items()
                        }
                    rkey = (item["incident_id"], item["fingerprint"])
                    if rkey not in repeat_state_update:
                        if len(repeat_state_update) >= MAX_ACKNOWLEDGMENTS:
                            repeat_state_update.pop(next(iter(repeat_state_update)))
                        repeat_state_update[rkey] = {
                            "incident_id": item["incident_id"],
                            "fingerprint": item["fingerprint"],
                            "first_delivered_at": now_after.isoformat(),
                            "repeats_sent": 0,
                        }
                outcome = {
                    "key": item["key"],
                    "accepted": accepted,
                    "attempt": updated["attempts"],
                    "at": now_after.isoformat(),
                }
                if not accepted and pending_valid(
                    updated, self.records, self.config, now_after
                ):
                    requeued.append(updated)
                elif not accepted:
                    drop_reason = expiry_reason(
                        updated,
                        self.records,
                        self.config,
                        now_after,
                        check_exhausted=True,
                    )
                    if drop_reason is None and not pending_valid(
                        updated,
                        self.records,
                        self.config,
                        now_after,
                        allow_suspended=True,
                    ):
                        drop_reason = expiry_reason(
                            {**item, "attempts": 0},
                            self.records,
                            self.config,
                            now_after,
                        )
                    if drop_reason is not None:
                        outcome["expired"] = True
                        outcome["reason"] = drop_reason
                new_outcomes.append(outcome)
            if processed_slots or expired_slots or new_outcomes or expired_outcomes:
                removed_slots = processed_slots | expired_slots
                remaining = [
                    x
                    for x in self.outbox
                    if (x["key"], x.get("incident_id")) not in removed_slots
                ] + requeued
                all_expired = expired_outcomes + [
                    o for o in new_outcomes if o.get("expired")
                ]
                expired_state = self._compute_expired_unsent(
                    len(all_expired), post_now, all_expired
                )
                await self._save(
                    self.records,
                    remaining,
                    self.outcomes + expired_outcomes + new_outcomes,
                    expired_state=expired_state,
                    repeat_state=repeat_state_update,
                )
        return attempts, failures

    def _healthy_snapshot(
        self,
        events,
        candidate_events,
        records,
        plans,
        now,
        attempts,
        failures,
        recoverable_prior_conflict,
        *,
        deliverable=None,
        expired_unsent=None,
        quarantine_ambiguous=None,
    ):
        """Build the redacted healthy coordinator snapshot and sync notifications."""
        if expired_unsent is None:
            expired_unsent = self.expired_unsent
        if quarantine_ambiguous is None:
            quarantine_ambiguous = bool(getattr(events, "quarantine_ambiguous", False))
        else:
            quarantine_ambiguous = bool(quarantine_ambiguous)
        if deliverable is None:
            deliverable = _count_deliverable(
                self.outbox,
                records,
                candidate_events,
                self.config,
                datetime.now(timezone.utc),
                zone_geometries=self._latest_zone_geometries,
                withholding=self._withholding_rules(now),
            )
        quarantine_count = getattr(events, "quarantined", 0) + (
            len(candidate_events)
            if quarantine_ambiguous
            else sum(
                records.get(e["id"], {}).get("state") == "quarantined"
                for e in candidate_events
            )
        )
        cancellation_uncertain = (
            bool(getattr(events, "quarantined_cancel_lineages", ()))
            or recoverable_prior_conflict
            or any(
                record.get("state") == "quarantined"
                and "cancellation scope uncertain" in record.get("reasons", [])
                for record in records.values()
            )
            or any(
                records.get(e["id"], {}).get("uncertain_targets") is not None
                for e in candidate_events
            )
        )
        partial = (
            bool(quarantine_count)
            or cancellation_uncertain
            or quarantine_ambiguous
            or bool(expired_unsent)
        )
        self._sync_degraded_notification(
            quarantine_ambiguous=quarantine_ambiguous, expired_unsent=expired_unsent
        )
        return {
            "last_success": now.isoformat(),
            "event_count": len(candidate_events),
            "source_feature_count": getattr(
                events, "source_count", len(candidate_events)
            ),
            "active_count": sum(
                records.get(e["id"], {}).get("state") == "active"
                for e in candidate_events
            ),
            "partial": partial,
            "cancellation_uncertain": cancellation_uncertain,
            "evidence_degraded": False,
            "output_blocked": quarantine_ambiguous,
            "degraded_reason": self.degraded_reason,
            "degraded_at": self.degraded_at,
            "degraded_until": self.degraded_until,
            "acknowledge_rejected": self.acknowledge_rejected,
            "quarantined_count": quarantine_count,
            "quarantine_ambiguous": quarantine_ambiguous,
            "shadow": not live(self.config),
            "events": [
                {
                    "id": e["id"],
                    "event": (e["event"] or "")[:100],
                    "headline": (e["headline"] or "")[:160],
                    "sent": e["sent"],
                    "expires": e["expires"],
                    "state": (
                        records[e["id"]].get("state", "ineligible")
                        if e["id"] in records
                        else ("quarantined" if quarantine_ambiguous else "ineligible")
                    ),
                    "reasons": (
                        records[e["id"]].get("reasons", [])
                        if e["id"] in records
                        else (
                            ["lineage quarantined"]
                            if quarantine_ambiguous
                            else qualify(
                                e,
                                self.config,
                                now,
                                zone_geometries=self._latest_zone_geometries,
                            )["reasons"]
                        )
                    ),
                }
                for e in candidate_events[:25]
            ],
            "planned_count": len(plans),
            "withheld_count": 0,
            "pending_count": len(self.outbox),
            "deliverable_count": deliverable,
            "suspended_count": len(self.outbox) - deliverable,
            "delivery_attempts": attempts,
            "delivery_failures": failures,
            "expired_unsent": expired_unsent,
            "expired_unsent_reasons": list(self.expired_unsent_reasons),
            "expired_unsent_at": self.expired_unsent_at,
            "expired_unsent_until": self.expired_unsent_until,
            **self._s3_health_metrics(),
            **self._s6_health_metrics(now),
        }

    async def _run_fetch_task(self, coro):
        """Await a cancellable fetch coroutine tracked by self._fetch_task."""
        self._fetch_task = asyncio.ensure_future(coro)
        try:
            return await self._fetch_task
        except asyncio.CancelledError:
            current_task = asyncio.current_task()
            if self._stopping and (
                current_task is None or current_task.cancelling() == 0
            ):
                return _FETCH_STOPPED
            raise
        finally:
            self._fetch_task = None

    async def _update_once(self):
        try:
            if self._stopping:
                return self._stopped_poll_result()
            if self.degraded:
                self._sync_degraded_notification()
            if self.degraded and self.degraded_reason == "malformed_store":
                await self._evaluate_and_notify_maintenance(
                    datetime.now(timezone.utc), persist_notice_time=False
                )
                return self._degraded_health()
            if self.degraded_reason == "journal_lost" and not self._journal_lost_saved:
                try:
                    await self._save(
                        dict(self.records),
                        list(self.outbox),
                        list(self.outcomes),
                        preserve_lost_at=True,
                        was_live=self.was_live and live(self.config),
                    )
                except Exception as save_err:
                    raise UpdateFailed(
                        "Could not persist cancellation evidence safety state"
                    ) from save_err
                self._journal_lost_saved = True
            events = await self._run_fetch_task(
                fetch(self.session, self.config["states"])
            )
            if events is _FETCH_STOPPED or self._stopping:
                return self._stopped_poll_result()
            now = datetime.now(timezone.utc)
            source_events = getattr(events, "all_events", events)
            (
                candidate_events,
                conflicting_cancel,
                recoverable_prior_conflict,
                malformed_cancel,
                is_quarantine_ambiguous,
            ) = await self.hass.async_add_executor_job(
                _resolve_and_scan_candidates,
                self.records,
                events,
                source_events,
                now,
            )
            if self._stopping:
                return self._stopped_poll_result()
            zone_geometries = await self._run_fetch_task(
                self._resolve_poll_zone_geometries(candidate_events, now)
            )
            if zone_geometries is _FETCH_STOPPED or self._stopping:
                return self._stopped_poll_result()
            self._latest_zone_geometries = zone_geometries
            # Initial shadow setup establishes a baseline; every subsequent restart reconciles normally.
            baseline = not self.initialized and not live(self.config)
            activating = live(self.config) and not self.was_live
            poll_evidence_reasons = set()
            if conflicting_cancel:
                poll_evidence_reasons.add("conflicting_cancellation")
            if malformed_cancel:
                poll_evidence_reasons.add("malformed_cancellation")
            degraded_trigger = (
                "conflicting_cancellation"
                if conflicting_cancel
                else "malformed_cancellation"
                if malformed_cancel
                else None
            )
            plans = []
            overflow_horizon = None
            evicted_records = {}
            outbox_ids = set()
            outbox_fps = {}
            outbox_blocked = set()
            for item in self.outbox:
                if isinstance(item, dict) and isinstance(item.get("incident_id"), str):
                    iid = item["incident_id"]
                    outbox_ids.add(iid)
                    if isinstance(item.get("fingerprint"), str):
                        outbox_fps.setdefault(iid, set()).add(item["fingerprint"])
                    if item.get("migration_blocked"):
                        outbox_blocked.add(iid)
            try:
                records, plans = await self.hass.async_add_executor_job(
                    partial(
                        reconcile,
                        self.records,
                        candidate_events,
                        self.config,
                        now,
                        baseline=baseline,
                        activate=activating,
                        partial=bool(getattr(events, "quarantined", 0)),
                        quarantine_lineages=getattr(events, "quarantined_lineages", ()),
                        quarantine_all=is_quarantine_ambiguous,
                        graph_events=source_events,
                        quarantine_cancel_lineages=getattr(
                            events, "quarantined_cancel_lineages", ()
                        ),
                        id_cap_overflow=bool(getattr(events, "id_cap_overflow", False)),
                        evicted_out=evicted_records,
                        outbox_ids=outbox_ids,
                        outbox_fps=outbox_fps,
                        outbox_blocked=outbox_blocked,
                        zone_geometries=zone_geometries,
                    )
                )
            except CancellationEvidenceOverflow as err:
                records = (
                    err.records if err.records is not None else deepcopy(self.records)
                )
                plans = list(getattr(err, "plans", None) or ())
                if getattr(err, "evicted_records", None):
                    evicted_records = dict(err.evicted_records)
                poll_evidence_reasons.add("cancellation_evidence_overflow")
                if degraded_trigger is None:
                    degraded_trigger = "cancellation_evidence_overflow"
                overflow_horizon = (
                    timestamp(err.dropped_horizon)
                    if isinstance(err.dropped_horizon, str)
                    else err.dropped_horizon
                )
            self._record_api_cross_transport(
                candidate_events, source_events, records, now
            )
            if self._stopping:
                return self._stopped_poll_result()
            if (
                degraded_trigger is not None
                and self.degraded
                and self.degraded_reason in _EVIDENCE_REASON_RANK
            ):
                existing_until = timestamp(self.degraded_until)
                if (existing_until is None or now <= existing_until) and (
                    _EVIDENCE_REASON_RANK.get(self.degraded_reason, 0)
                    > _EVIDENCE_REASON_RANK.get(degraded_trigger, 0)
                ):
                    degraded_trigger = self.degraded_reason
            pending_degraded = (
                self.degraded,
                self.degraded_reason,
                self.degraded_at,
                self.degraded_until,
                None,
            )
            if degraded_trigger is not None:
                pending_degraded = self._compute_degraded_latch(
                    degraded_trigger,
                    now,
                    overflow_horizon,
                    matched_reasons=poll_evidence_reasons,
                )
            elif self.degraded:
                horizon = (
                    MAX_AGE
                    if self.degraded_reason == "outbox_overflow"
                    else MAX_ACCEPTANCE_AGE
                )
                cand_at = self.degraded_at
                cand_until = self.degraded_until
                if cand_at is None:
                    cand_at = now.isoformat()
                    cand_until = _clamp_add(now, horizon).isoformat()
                elif cand_until is None:
                    base_at = timestamp(cand_at) or now
                    cand_until = _clamp_add(base_at, horizon).isoformat()
                until = timestamp(cand_until)
                if until is not None and now > until:
                    pending_degraded = (
                        False,
                        None,
                        None,
                        None,
                        self._config_ack_rejected,
                    )
                else:
                    pending_degraded = (
                        True,
                        self.degraded_reason,
                        cand_at,
                        cand_until,
                        None,
                    )
            degraded_delta = (
                now - last_ts
                if (
                    pending_degraded[1] != "outbox_overflow"
                    and self.last_degraded_poll is not None
                    and (last_ts := timestamp(self.last_degraded_poll)) is not None
                    and now > last_ts
                )
                else None
            )
            # Carry an undelivered item through equivalent NWS update identifiers.
            # Reconciled records contain only trusted Alert/Update edges;
            # raw source references could reconnect a quarantined forgery.
            withholding = self._withholding_rules(now)
            (
                groups,
                outbox,
                migrated_expired,
                migrated_expired_outcomes,
            ) = await self.hass.async_add_executor_job(
                partial(
                    _migrate_outbox_with_index,
                    self.outbox,
                    records,
                    candidate_events,
                    now,
                    self.config,
                    degraded_delta=degraded_delta,
                    plans=plans,
                    prior_records=self.records,
                    evicted_records=evicted_records,
                    withholding=withholding,
                )
            )
            if self._stopping:
                return self._stopped_poll_result()
            if pending_degraded[0] and pending_degraded[1] != "outbox_overflow":
                return await self._persist_degraded_poll(
                    records,
                    plans,
                    outbox,
                    groups,
                    events,
                    candidate_events,
                    now,
                    triggered_now=(degraded_trigger is not None),
                    recoverable_prior_conflict=recoverable_prior_conflict,
                    expired_unsent=migrated_expired,
                    expired_outcomes=migrated_expired_outcomes,
                    degraded_state=pending_degraded,
                    overflow_concurrent=(
                        "cancellation_evidence_overflow" in poll_evidence_reasons
                    ),
                    quarantine_ambiguous=is_quarantine_ambiguous,
                )
            repeat_plans, repeat_deltas = (
                ([], None)
                if is_quarantine_ambiguous
                else self._plan_repeat_items(records, candidate_events, now)
            )
            combined_plans = list(plans) + repeat_plans
            pre_drain_attempted_keys = set()
            (
                outbox,
                outbox_overflow,
                dropped_plans,
                records,
                attempts,
                failures,
                already_delivered,
            ) = await self._queue_outbox_plans(
                records,
                combined_plans,
                outbox,
                candidate_events,
                groups,
                now,
                extra_outcomes=migrated_expired_outcomes,
                extra_expired=migrated_expired,
                attempted_keys=pre_drain_attempted_keys,
                pending_degraded=pending_degraded,
                strip_prior_shadow=activating,
            )
            if repeat_deltas is not None and dropped_plans:
                dropped_repeats = {
                    (p["id"], p["fingerprint"])
                    for p in dropped_plans
                    if p.get("repeat_index") is not None
                }
                for key in dropped_repeats:
                    repeat_deltas.pop(key, None)
            repeat_arg = _UNSET
            if repeat_deltas:
                merged_repeat_state = {
                    k: dict(v) for k, v in self._repeat_state.items()
                }
                for rkey, rval in repeat_deltas.items():
                    if (
                        rkey not in merged_repeat_state
                        and len(merged_repeat_state) >= MAX_ACKNOWLEDGMENTS
                    ):
                        merged_repeat_state.pop(next(iter(merged_repeat_state)))
                    merged_repeat_state[rkey] = dict(rval)
                repeat_arg = merged_repeat_state
            if outbox_overflow:
                pending_degraded = self._compute_degraded_latch(
                    "outbox_overflow", now, now + MAX_AGE
                )
                await self.hass.async_add_executor_job(
                    partial(
                        _strip_withheld_actions,
                        records,
                        dropped_plans,
                        groups,
                        now,
                        strip_prior_shadow=activating,
                    )
                )
                if self._stopping:
                    return self._stopped_poll_result()
                outcomes_to_save = (
                    list(self.outcomes)
                    if already_delivered
                    else list(self.outcomes) + migrated_expired_outcomes
                )
                expired_state = (
                    self._compute_expired_unsent(
                        migrated_expired, now, migrated_expired_outcomes
                    )
                    if not already_delivered
                    else None
                )
                status_notice, send_notice, new_maint_at = self._prepare_maintenance(
                    now, last_success=now
                )
                await self._save(
                    records,
                    outbox,
                    outcomes_to_save,
                    last_degraded_poll=None,
                    expired_state=expired_state,
                    degraded_state=pending_degraded,
                    clear_ack_on_load=True,
                    repeat_state=repeat_arg,
                    last_maintenance_notice_at=new_maint_at,
                    last_success_at=now,
                )
                await self._dispatch_maintenance(
                    status_notice, send_notice, now, persist_notice_time=False
                )
                attempts, failures = await self._finish_poll_delivery(
                    candidate_events,
                    now,
                    already_delivered,
                    attempts,
                    failures,
                    combined_plans,
                    pre_drain_attempted_keys,
                )
                total_expired_unsent = self.expired_unsent
                deliverable = await self.hass.async_add_executor_job(
                    _count_deliverable,
                    self.outbox,
                    records,
                    candidate_events,
                    self.config,
                    datetime.now(timezone.utc),
                    zone_geometries,
                    self._withholding_rules(now),
                )
                self._sync_degraded_notification(
                    quarantine_ambiguous=is_quarantine_ambiguous,
                    expired_unsent=total_expired_unsent,
                )
                return self._degraded_health(
                    events=events,
                    candidate_events=candidate_events,
                    records=records,
                    now=now,
                    triggered_now=True,
                    recoverable_prior_conflict=recoverable_prior_conflict,
                    planned_count=len(plans) - len(dropped_plans),
                    withheld_count=len(dropped_plans),
                    delivery_attempts=attempts,
                    delivery_failures=failures,
                    deliverable=deliverable,
                    expired_unsent=total_expired_unsent,
                    quarantine_ambiguous=is_quarantine_ambiguous,
                )
            if self._stopping:
                return self._stopped_poll_result()
            if (
                pending_degraded[0]
                and pending_degraded[1] == "outbox_overflow"
                and not is_quarantine_ambiguous
            ):
                pending_degraded = (
                    False,
                    None,
                    None,
                    None,
                    self._config_ack_rejected,
                )
            outcomes_to_save = (
                list(self.outcomes)
                if already_delivered
                else list(self.outcomes) + migrated_expired_outcomes
            )
            expired_state = (
                self._compute_expired_unsent(
                    migrated_expired, now, migrated_expired_outcomes
                )
                if not already_delivered
                else None
            )
            status_notice, send_notice, new_maint_at = self._prepare_maintenance(
                now, last_success=now
            )
            await self._save(
                records,
                outbox,
                outcomes_to_save,
                last_degraded_poll=None,
                expired_state=expired_state,
                degraded_state=pending_degraded,
                clear_ack_on_load=True,
                was_live=(
                    (self.was_live and live(self.config))
                    if is_quarantine_ambiguous
                    else live(self.config)
                ),
                repeat_state=repeat_arg,
                last_maintenance_notice_at=new_maint_at,
                last_success_at=now,
            )
            await self._dispatch_maintenance(
                status_notice, send_notice, now, persist_notice_time=False
            )
            attempts, failures = await self._finish_poll_delivery(
                candidate_events,
                now,
                already_delivered,
                attempts,
                failures,
                combined_plans,
                pre_drain_attempted_keys,
            )
            total_expired_unsent = self.expired_unsent
            deliverable = await self.hass.async_add_executor_job(
                partial(
                    _count_deliverable,
                    self.outbox,
                    records,
                    candidate_events,
                    self.config,
                    datetime.now(timezone.utc),
                    zone_geometries,
                    withholding=self._withholding_rules(now),
                )
            )
            if self.degraded:
                self._sync_degraded_notification(
                    quarantine_ambiguous=is_quarantine_ambiguous,
                    expired_unsent=total_expired_unsent,
                )
                return self._degraded_health(
                    events=events,
                    candidate_events=candidate_events,
                    records=records,
                    now=now,
                    triggered_now=False,
                    recoverable_prior_conflict=recoverable_prior_conflict,
                    planned_count=0,
                    withheld_count=0,
                    delivery_attempts=attempts,
                    delivery_failures=failures,
                    deliverable=deliverable,
                    expired_unsent=total_expired_unsent,
                    quarantine_ambiguous=is_quarantine_ambiguous,
                )
            return self._healthy_snapshot(
                events,
                candidate_events,
                records,
                plans,
                now,
                attempts,
                failures,
                recoverable_prior_conflict,
                deliverable=deliverable,
                expired_unsent=total_expired_unsent,
                quarantine_ambiguous=is_quarantine_ambiguous,
            )
        except UpdateFailed:
            if not self._stopping:
                try:
                    await self._evaluate_and_notify_maintenance(
                        datetime.now(timezone.utc)
                    )
                except Exception:
                    pass
            raise
        except Exception as err:
            if not self._stopping:
                try:
                    await self._evaluate_and_notify_maintenance(
                        datetime.now(timezone.utc)
                    )
                except Exception:
                    pass
            raise UpdateFailed(
                f"NWS collection or state persistence failed: {type(err).__name__}"
            ) from err


async def async_setup_entry(hass, entry):
    try:
        try:
            config = await hass.async_add_executor_job(
                _read_config, hass.config.path("situareness.json")
            )
        except (ValueError, OSError, json.JSONDecodeError) as err:
            raise ConfigEntryNotReady(f"Invalid situareness.json: {err}") from err
        prefix = f"{DOMAIN}.{entry.entry_id}"
        store = Store(
            hass,
            1,
            prefix,
            private=True,
            atomic_writes=True,
            serialize_in_event_loop=False,
        )
        store_file_existed = await hass.async_add_executor_job(
            Path(hass.config.path(".storage", prefix)).exists
        )
        try:
            persisted = await store.async_load()
        except (json.JSONDecodeError, ValueError, NotImplementedError):
            persisted = ["unreadable"]
        except Exception as err:
            cause = getattr(err, "__cause__", None)
            if isinstance(err, OSError) or isinstance(cause, OSError):
                raise ConfigEntryNotReady(
                    f"Could not read persisted store: {err}"
                ) from err
            if (
                isinstance(cause, (ValueError, NotImplementedError))
                or type(err).__name__ == "UnsupportedStorageVersionError"
            ):
                persisted = ["unreadable"]
            else:
                raise ConfigEntryNotReady(
                    f"Could not load persisted store: {err}"
                ) from err
        has_corrupt_backup = await hass.async_add_executor_job(
            _has_corrupt_store_backup, hass.config.path(".storage"), prefix
        )
        persisted_valid = None
        if (persisted is None or persisted == {}) and has_corrupt_backup:
            if persisted is None and (
                store_file_existed
                or "malformed_store_at" in entry.data
                or entry.data.get("journal_initialized") is not True
            ):
                persisted = ["corrupt_json"]
        elif isinstance(persisted, dict) and persisted:
            persisted_valid = await hass.async_add_executor_job(
                _valid_persisted_store, persisted
            )
        coordinator = SituarenessCoordinator(
            hass,
            config,
            store,
            persisted,
            entry=entry,
            has_corrupt_backup=has_corrupt_backup,
            persisted_valid=persisted_valid,
        )
    except asyncio.CancelledError:
        _clear_retry_listener(hass, entry.entry_id)
        _dismiss_degraded_notification(hass)
        raise
    try:
        await coordinator.async_config_entry_first_refresh()
        hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
        _register_services(hass)
        try:
            await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
        except BaseException:
            hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
            if not hass.data.get(DOMAIN):
                _unregister_services(hass)
            _dismiss_degraded_notification(hass)
            _dismiss_maintenance_notification(hass)
            await coordinator.async_stop()
            raise
    except asyncio.CancelledError:
        coordinator._stopping = True
        if coordinator._fetch_task is not None and not coordinator._fetch_task.done():
            coordinator._fetch_task.cancel()
        _clear_retry_listener(hass, entry.entry_id)
        _dismiss_degraded_notification(hass)
        _dismiss_maintenance_notification(hass)
        coordinator._notified_degraded_state = None
        coordinator._notified_maintenance_state = None
        raise
    except Exception:
        _clear_retry_listener(hass, entry.entry_id)
        if callable(getattr(entry, "async_on_state_change", None)):
            unsub = None
            done = False
            key = (id(hass), entry.entry_id)

            def _safe_unsub():
                _SETUP_RETRY_UNSUBS.pop(key, None)
                if unsub is not None:
                    try:
                        unsub()
                    except ValueError:
                        pass

            def _on_entry_state_change():
                nonlocal done
                if done:
                    return
                state = getattr(entry, "state", None)
                state_val = getattr(state, "value", state)
                if state_val in (
                    "not_loaded",
                    "loaded",
                    "setup_error",
                    "migration_error",
                ):
                    done = True
                    if state_val != "loaded":
                        _dismiss_degraded_notification(hass)
                        _dismiss_maintenance_notification(hass)
                    try:
                        asyncio.get_running_loop().call_soon(_safe_unsub)
                    except RuntimeError:
                        _safe_unsub()

            unsub = entry.async_on_state_change(_on_entry_state_change)
            _SETUP_RETRY_UNSUBS[key] = unsub
        raise
    _clear_retry_listener(hass, entry.entry_id)
    return True


def _dismiss_degraded_notification(hass):
    persistent_notification.async_dismiss(hass, "situareness_degraded")


def _dismiss_maintenance_notification(hass):
    if hass is not None and id(hass) in _MAINTENANCE_NOTIFIED_HASS:
        _MAINTENANCE_NOTIFIED_HASS.discard(id(hass))
        persistent_notification.async_dismiss(hass, MAINTENANCE_CHANNEL)


def _validation_error(message):
    try:
        from homeassistant.exceptions import ServiceValidationError

        return ServiceValidationError(message)
    except ImportError:
        return ValueError(message)


def _active_coordinators(hass):
    return [
        coord
        for coord in (hass.data.get(DOMAIN, {}) or {}).values()
        if isinstance(coord, SituarenessCoordinator)
    ]


def _validate_nonempty_str(value, field_name, max_len=512):
    if not isinstance(value, str):
        raise _validation_error(f"{field_name} must be a string")
    stripped = value.strip()
    if (
        not stripped
        or len(stripped) > max_len
        or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in stripped)
    ):
        raise _validation_error(f"invalid {field_name}")
    return stripped


def _register_services(hass):
    services = getattr(hass, "services", None)
    if services is None or not callable(getattr(services, "async_register", None)):
        return
    has_service = getattr(services, "has_service", None)

    async def handle_acknowledge_alert(call):
        data = call.data if hasattr(call, "data") else {}
        incident_id = _validate_nonempty_str(
            data.get("incident_id"), "incident_id", max_len=512
        )
        raw_fp = data.get("fingerprint")
        fp = (
            _validate_nonempty_str(raw_fp, "fingerprint", max_len=256)
            if raw_fp is not None
            else None
        )
        raw_by = data.get("by")
        by = (
            _validate_nonempty_str(raw_by, "by", max_len=100)
            if raw_by is not None
            else None
        )
        now = datetime.now(timezone.utc)
        coordinators = _active_coordinators(hass)
        if not coordinators:
            return
        matched = 0
        for coord in coordinators:
            async with coord._refresh_lock:
                if coord._stopping:
                    continue
                target_fp = fp
                if target_fp is None:
                    rec = coord.records.get(incident_id, {})
                    if isinstance(rec, dict) and isinstance(
                        rec.get("fingerprint"), str
                    ):
                        target_fp = rec["fingerprint"]
                    else:
                        for item in coord.outbox:
                            if item.get("incident_id") == incident_id and isinstance(
                                item.get("fingerprint"), str
                            ):
                                target_fp = item["fingerprint"]
                                break
                if target_fp is None:
                    continue
                try:
                    next_acks = AcknowledgmentRegistry.from_list(
                        coord.acknowledgments.to_list()
                    )
                    next_acks.acknowledge(incident_id, target_fp, now, by=by)
                except ValueError as err:
                    raise _validation_error(str(err)) from err
                matched += 1
                if not (coord.degraded and coord.degraded_reason == "malformed_store"):
                    await coord._save(
                        dict(coord.records),
                        list(coord.outbox),
                        list(coord.outcomes),
                        was_live=coord.was_live,
                        acknowledgments=next_acks,
                    )
                else:
                    coord.acknowledgments = next_acks
                coord._refresh_commissioning_snapshot(now)
        if fp is None and matched == 0:
            raise _validation_error(
                "Unknown incident_id; provide fingerprint explicitly"
            )

    async def handle_silence_scope(call):
        data = call.data if hasattr(call, "data") else {}
        scope_type = data.get("scope_type")
        scope_value = data.get("scope_value")
        duration_minutes = data.get("duration_minutes")
        reason = data.get("reason")
        now = datetime.now(timezone.utc)
        try:
            SilenceRegistry().add(
                scope_type, scope_value, duration_minutes, now, reason=reason
            )
        except ValueError as err:
            raise _validation_error(str(err)) from err
        for coord in _active_coordinators(hass):
            async with coord._refresh_lock:
                if coord._stopping:
                    continue
                next_silences = SilenceRegistry.from_list(
                    coord.silences.to_list(), now=now
                )
                next_silences.add(
                    scope_type, scope_value, duration_minutes, now, reason=reason
                )
                if not (coord.degraded and coord.degraded_reason == "malformed_store"):
                    await coord._save(
                        dict(coord.records),
                        list(coord.outbox),
                        list(coord.outcomes),
                        was_live=coord.was_live,
                        silences=next_silences,
                    )
                else:
                    coord.silences = next_silences
                coord._refresh_commissioning_snapshot(now)

    async def handle_clear_silence(call):
        data = call.data if hasattr(call, "data") else {}
        scope_type = data.get("scope_type")
        scope_value = data.get("scope_value")
        if scope_value is None:
            raise _validation_error("scope_value is required")
        try:
            SilenceRegistry().clear(scope_type, scope_value)
        except ValueError as err:
            raise _validation_error(str(err)) from err
        now = datetime.now(timezone.utc)
        for coord in _active_coordinators(hass):
            async with coord._refresh_lock:
                if coord._stopping:
                    continue
                next_silences = SilenceRegistry.from_list(
                    coord.silences.to_list(), now=now
                )
                next_silences.clear(scope_type, scope_value)
                if not (coord.degraded and coord.degraded_reason == "malformed_store"):
                    await coord._save(
                        dict(coord.records),
                        list(coord.outbox),
                        list(coord.outcomes),
                        was_live=coord.was_live,
                        silences=next_silences,
                    )
                else:
                    coord.silences = next_silences
                coord._refresh_commissioning_snapshot(now)

    async def handle_stop_outputs(call):
        data = call.data if hasattr(call, "data") else {}
        raw_iid = data.get("incident_id")
        incident_id = (
            _validate_nonempty_str(raw_iid, "incident_id", max_len=512)
            if raw_iid is not None
            else None
        )
        raw_locs = data.get("locations")
        if raw_locs is None:
            loc_list = None
        elif isinstance(raw_locs, str):
            loc_list = [_validate_nonempty_str(raw_locs, "locations", max_len=64)]
        elif isinstance(raw_locs, (list, tuple, set, frozenset)) and raw_locs:
            loc_list = [
                _validate_nonempty_str(loc, "locations", max_len=64) for loc in raw_locs
            ]
        else:
            raise _validation_error(
                "locations must be a non-empty list of location IDs"
            )
        now = datetime.now(timezone.utc)
        coordinators = _active_coordinators(hass)
        if loc_list is not None and coordinators:
            known_locs = set()
            for coord in coordinators:
                known_locs.update((coord.config.get("locations") or {}).keys())
            unknown = [loc for loc in loc_list if loc not in known_locs]
            if unknown:
                raise _validation_error(f"Unknown location(s): {', '.join(unknown)}")
        loc_set = set(loc_list) if loc_list is not None else None
        for coord in coordinators:
            stop_cmds = []
            async with coord._refresh_lock:
                if coord._stopping:
                    continue
                next_stops = OutputStopState.from_list(coord.stopped_outputs.to_list())
                if incident_id is not None:
                    rec = coord.records.get(incident_id, {})
                    if isinstance(rec, dict) and isinstance(
                        rec.get("fingerprint"), str
                    ):
                        if loc_set is None or set(rec.get("affected", [])) <= loc_set:
                            next_stops.stop(incident_id, rec["fingerprint"], now)
                else:
                    for eid, rec in coord.records.items():
                        if (
                            isinstance(rec, dict)
                            and rec.get("state") == "active"
                            and isinstance(rec.get("fingerprint"), str)
                            and (
                                loc_set is None
                                or set(rec.get("affected", [])) <= loc_set
                            )
                        ):
                            next_stops.stop(eid, rec["fingerprint"], now)
                remaining_outbox = []
                for item in coord.outbox:
                    item_iid = item.get("incident_id")
                    item_fp = item.get("fingerprint")
                    rec_affected = set(
                        (coord.records.get(item_iid) or {}).get("affected", ())
                    )
                    iid_matches = incident_id is None or item_iid == incident_id
                    loc_matches = (
                        loc_set is None
                        or (
                            item.get("kind") == "speaker"
                            and item.get("location") in loc_set
                        )
                        or (bool(rec_affected) and rec_affected <= loc_set)
                    )
                    if iid_matches and loc_matches:
                        if (
                            isinstance(item_iid, str)
                            and isinstance(item_fp, str)
                            and (
                                loc_set is None
                                or not rec_affected
                                or rec_affected <= loc_set
                            )
                        ):
                            next_stops.stop(item_iid, item_fp, now)
                        continue
                    remaining_outbox.append(item)
                if not (coord.degraded and coord.degraded_reason == "malformed_store"):
                    await coord._save(
                        dict(coord.records),
                        remaining_outbox,
                        list(coord.outcomes),
                        was_live=coord.was_live,
                        stopped_outputs=next_stops,
                    )
                else:
                    coord.stopped_outputs = next_stops
                    coord.outbox = remaining_outbox
                coord._refresh_commissioning_snapshot(now)
                if live(coord.config):
                    stop_cmds = build_stop_commands(coord.config, locations=loc_list)
            if stop_cmds and callable(getattr(services, "async_call", None)):
                for cmd in stop_cmds:
                    try:
                        await asyncio.wait_for(
                            services.async_call(
                                cmd["domain"],
                                cmd["service"],
                                cmd["data"],
                                blocking=True,
                            ),
                            timeout=15,
                        )
                    except Exception as err:
                        _LOGGER.warning("Speaker stop failed (%s)", type(err).__name__)

    handlers = {
        "acknowledge_alert": handle_acknowledge_alert,
        "silence_scope": handle_silence_scope,
        "clear_silence": handle_clear_silence,
        "stop_outputs": handle_stop_outputs,
    }
    hass_id = id(hass)
    if not callable(has_service) and hass_id in _REGISTERED_SERVICES_HASS:
        return
    for name, handler in handlers.items():
        if callable(has_service) and has_service(DOMAIN, name):
            continue
        services.async_register(DOMAIN, name, handler)
    _REGISTERED_SERVICES_HASS.add(hass_id)


def _unregister_services(hass):
    _REGISTERED_SERVICES_HASS.discard(id(hass))
    services = getattr(hass, "services", None)
    if services is None or not callable(getattr(services, "async_remove", None)):
        return
    has_service = getattr(services, "has_service", None)
    for name in _SERVICE_NAMES:
        if callable(has_service) and not has_service(DOMAIN, name):
            continue
        services.async_remove(DOMAIN, name)


async def async_unload_entry(hass, entry):
    coord = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coord is not None:
        await coord.async_stop()
    try:
        unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    except Exception:
        if coord is not None:
            coord.resume_after_failed_unload()
        raise
    if unloaded:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        if not hass.data.get(DOMAIN):
            _unregister_services(hass)
        return True
    if coord is not None:
        coord.resume_after_failed_unload()
    return False


async def async_remove_entry(hass, entry):
    """Delete the private journal when the integration entry is removed."""
    _clear_retry_listener(hass, entry.entry_id)
    _dismiss_degraded_notification(hass)
    _dismiss_maintenance_notification(hass)
    prefix = f"{DOMAIN}.{entry.entry_id}"
    await Store(hass, 1, prefix, private=True).async_remove()
    await hass.async_add_executor_job(
        _clear_corrupt_store_backups, hass.config.path(".storage"), prefix
    )
