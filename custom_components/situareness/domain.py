"""Pure, conservative NWS alert policy. No Home Assistant dependencies."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from copy import deepcopy
from hashlib import sha256
import json
import math
import re
from urllib.parse import urlparse

from .nwws import extract_vtec

MAX_ACCEPTANCE_AGE = timedelta(days=7)
MAX_TIMESTAMP = datetime(9998, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
MAX_QUARANTINE_IDS = 5000
MAX_DURABLE_UNCERTAIN_TARGETS = 5000


def targets_digest(targets):
    """Return deterministic SHA-256 hex digest of a normalized target URL set."""
    normalized = sorted({t for t in (targets or ()) if isinstance(t, str)})
    return sha256(
        json.dumps(normalized, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if not parsed.tzinfo:
            return None
        utc = parsed.astimezone(timezone.utc)
        return utc if 2 <= utc.year <= 9998 else None
    except (AttributeError, TypeError, ValueError, OverflowError):
        return None


ALERT_URL_PREFIX = "https://api.weather.gov/alerts/"
ZONE_URL_RE = re.compile(
    r"^https://api\.weather\.gov/zones/(forecast|fire|coastal|offshore|public)/([A-Z]{2}[ZCM][0-9]{3})$"
)


def safe_url(value):
    if not isinstance(value, str) or any(ord(c) <= 32 or ord(c) >= 127 for c in value):
        return None
    try:
        u = urlparse(value)
        return (
            value
            if u.scheme == "https"
            and u.hostname == "api.weather.gov"
            and u.username is None
            and u.password is None
            and "@" not in u.netloc
            and u.port in (None, 443)
            else None
        )
    except (TypeError, ValueError):
        return None


def valid_alert_url(value):
    if (
        not isinstance(value, str)
        or not (len(ALERT_URL_PREFIX) < len(value) <= 512)
        or not value.startswith(ALERT_URL_PREFIX)
        or not safe_url(value)
    ):
        return None
    try:
        u = urlparse(value)
    except (TypeError, ValueError):
        return None
    return (
        value
        if not (u.params or u.query or u.fragment)
        and u.path == value[len("https://api.weather.gov") :]
        else None
    )


def valid_zone_url(value):
    """Validate official non-county NWS zone URLs; county zones never qualify alarms."""
    if not isinstance(value, str) or len(value) > 512 or not safe_url(value):
        return None
    match = ZONE_URL_RE.match(value)
    if not match:
        return None
    return value, match.group(1), match.group(2)


class CancellationEvidenceOverflow(ValueError):
    """Cancellation evidence cannot fit safely in the durable journal."""

    def __init__(
        self,
        message,
        records=None,
        dropped_horizon=None,
        plans=None,
        evicted_records=None,
    ):
        super().__init__(message)
        self.records = records
        self.dropped_horizon = dropped_horizon
        self.plans = list(plans or ())
        self.evicted_records = dict(evicted_records or {})


class OversizedFeature(ValueError):
    """A validly framed feature exceeds the per-lineage safety limit."""


def _valid_cap_token(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 512
        and all(32 < ord(c) < 127 and c not in ",<&" for c in value)
    )


def cap_identity(identifier, sender, sent):
    """Validate an NWS CAP identity tuple, normalizing its timestamp to UTC."""
    parsed = timestamp(sent)
    if not (_valid_cap_token(identifier) and _valid_cap_token(sender) and parsed):
        return None
    return [sender, identifier, parsed.isoformat()]


def normalize(feature):
    if not isinstance(feature, dict) or feature.get("type") != "Feature":
        return None
    p = feature.get("properties")
    if not isinstance(p, dict):
        return None
    identifier = valid_alert_url(feature.get("id"))
    if not identifier:
        return None
    for key in (
        "event",
        "status",
        "messageType",
        "sent",
        "effective",
        "onset",
        "expires",
        "ends",
        "urgency",
        "certainty",
        "instruction",
        "headline",
    ):
        value = p.get(key)
        if value is not None:
            if not isinstance(value, str):
                return None
            if len(value) > 10000:
                raise OversizedFeature("NWS property length limit exceeded")
    refs = p.get("references") if isinstance(p.get("references"), list) else []
    if len(refs) > 100 or any(
        isinstance(r, dict) and isinstance(r.get("@id"), str) and len(r["@id"]) > 512
        for r in refs
    ):
        raise OversizedFeature("NWS reference limit exceeded")
    references = [
        ref_id
        for r in refs
        if isinstance(r, dict)
        and (ref_id := valid_alert_url(r.get("@id"))) is not None
        and ref_id != identifier
    ]
    references_complete = (
        p.get("references") is None or isinstance(p.get("references"), list)
    ) and len(references) == len(refs)
    identity = cap_identity(p.get("id"), p.get("sender"), p.get("sent"))
    if identity and identifier != ALERT_URL_PREFIX + identity[1]:
        identity = None
    reference_identities = []
    for ref in refs:
        if not isinstance(ref, dict):
            reference_identities.append(None)
            continue
        ref_id = valid_alert_url(ref.get("@id"))
        ref_identity = cap_identity(
            ref.get("identifier"), ref.get("sender"), ref.get("sent")
        )
        if (
            ref_id is None
            or ref_id == identifier
            or (ref_identity and ref_id != ALERT_URL_PREFIX + ref_identity[1])
        ):
            ref_identity = None
        reference_identities.append(ref_identity)
    params = p.get("parameters")
    raw_vtec = params.get("VTEC") if isinstance(params, dict) else None
    if isinstance(raw_vtec, list):
        bounded_vtec = [x[:512] for x in raw_vtec[:50] if isinstance(x, str)]
    elif isinstance(raw_vtec, str):
        bounded_vtec = raw_vtec[:512]
    else:
        bounded_vtec = None
    vtec_entries = extract_vtec(bounded_vtec, limit=50)
    return {
        "id": identifier,
        "cap_identity": identity,
        "reference_identities": reference_identities,
        "cap_references_valid": (
            p.get("references") is None or isinstance(p.get("references"), list)
        )
        and all(reference_identities),
        "event": p.get("event"),
        "headline": p.get("headline"),
        "status": p.get("status"),
        "message_type": p.get("messageType"),
        "sent": p.get("sent"),
        "effective": p.get("effective"),
        "onset": p.get("onset"),
        "expires": p.get("expires"),
        "ends": p.get("ends"),
        "urgency": p.get("urgency"),
        "certainty": p.get("certainty"),
        "instruction": p.get("instruction"),
        "geometry": feature.get("geometry"),
        "affected_zones": list(
            dict.fromkeys(
                parsed[0]
                for z in (
                    p.get("affectedZones")
                    if isinstance(p.get("affectedZones"), list)
                    else ()
                )
                if (parsed := valid_zone_url(z)) is not None
            )
        )[:50],
        "vtec": vtec_entries,
        "correlation_key": vtec_entries[0]["correlation_key"] if vtec_entries else None,
        "references": references,
        "references_complete": references_complete,
    }


def _ring(point, ring):
    """Point-in-ring with boundaries included. Reject malformed coordinate sets."""
    if not isinstance(ring, list) or len(ring) < 4 or ring[0] != ring[-1]:
        raise ValueError("invalid ring")
    pts = []
    for coord in ring:
        if not isinstance(coord, list) or len(coord) < 2:
            raise ValueError("invalid coordinate")
        x, y = coord[:2]
        if (
            isinstance(x, bool)
            or isinstance(y, bool)
            or not isinstance(x, (int, float))
            or not isinstance(y, (int, float))
            or not math.isfinite(x)
            or not math.isfinite(y)
            or not (-180 <= x <= 180 and -90 <= y <= 90)
        ):
            raise ValueError("invalid coordinate")
        pts.append((x, y))
    if any(abs(a[0] - b[0]) > 180 for a, b in zip(pts, pts[1:])):
        raise ValueError("antimeridian geometry unsupported")
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1)
        if (
            abs(cross) < 1e-10
            and min(x1, x2) - 1e-10 <= x <= max(x1, x2) + 1e-10
            and min(y1, y2) - 1e-10 <= y <= max(y1, y2) + 1e-10
        ):
            return "boundary"
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return "inside" if inside else "outside"


def matches(point, geometry):
    """Only explicitly configured private points and valid NWS polygons qualify."""
    try:
        if not isinstance(point, list) or len(point) != 2:
            return False
        x, y = point
        if (
            isinstance(x, bool)
            or isinstance(y, bool)
            or not isinstance(x, (int, float))
            or not isinstance(y, (int, float))
            or not math.isfinite(x)
            or not math.isfinite(y)
            or not (-180 <= x <= 180 and -90 <= y <= 90)
        ):
            return False
        kind, coords = geometry["type"], geometry["coordinates"]
        polygons = (
            [coords] if kind == "Polygon" else coords if kind == "MultiPolygon" else []
        )
        if not isinstance(polygons, list) or not polygons:
            return False
        found = False
        for poly in polygons:
            if not isinstance(poly, list) or not poly:
                raise ValueError("invalid polygon")
            outer = _ring(point, poly[0])
            holes = [_ring(point, r) for r in poly[1:]]
            # Hole boundaries are ambiguous: fail closed.
            if outer != "outside" and all(h == "outside" for h in holes):
                found = True
        return found
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def cap_event_valid(event, now=None):
    """Require internally consistent, chronologically directed CAP tuples."""
    identity = event.get("cap_identity")
    refs = event.get("reference_identities")
    references = event.get("references")
    if (
        not isinstance(identity, list)
        or len(identity) != 3
        or cap_identity(identity[1], identity[0], identity[2]) != identity
        or not valid_alert_url(event.get("id"))
        or event.get("id") != ALERT_URL_PREFIX + identity[1]
        or timestamp(event.get("sent")) != timestamp(identity[2])
        or event.get("cap_references_valid") is not True
        or not isinstance(refs, list)
        or not isinstance(references, list)
        or len(refs) != len(references)
    ):
        return False
    if now is not None:
        sent_ts = timestamp(identity[2])
        if sent_ts is None or sent_ts > now + timedelta(minutes=5):
            return False
    if event.get("message_type") in ("Update", "Cancel") and not refs:
        return False
    for ref, url in zip(refs, references):
        if (
            not isinstance(ref, list)
            or len(ref) != 3
            or cap_identity(ref[1], ref[0], ref[2]) != ref
            or not valid_alert_url(url)
            or url == event.get("id")
            or url != ALERT_URL_PREFIX + ref[1]
            or ref[2] >= identity[2]
        ):
            return False
    return True


def base_eligibility_reasons(event, config, now):
    """Return non-geometry CAP, rule, urgency/certainty, and window ineligibility reasons."""
    reasons = []
    if not cap_event_valid(event):
        reasons.append("invalid or incomplete CAP identity or references")
    if event.get("status") != "Actual" or event.get("message_type") not in (
        "Alert",
        "Update",
    ):
        reasons.append("not an actual alert or update")
    prefixes = config.get("approved_rules", {}).get(event.get("event"), [])
    instruction = event.get("instruction")
    if not prefixes:
        reasons.append("event not approved")
    if not isinstance(instruction, str) or not instruction.strip():
        reasons.append("missing official protective instruction")
    elif not any(
        instruction.strip().casefold().startswith(prefix.strip().casefold())
        for prefix in prefixes
    ):
        reasons.append("instruction does not match an approved protective action")
    if event.get("urgency") not in ("Immediate", "Expected") or event.get(
        "certainty"
    ) not in ("Observed", "Likely"):
        reasons.append("urgency or certainty not sufficient")
    sent, effective, expires = (
        timestamp(event.get(k)) for k in ("sent", "effective", "expires")
    )
    onset = timestamp(event.get("onset")) if event.get("onset") else effective
    ends = timestamp(event.get("ends")) if event.get("ends") else expires
    if (
        not all((sent, effective, expires, onset, ends))
        or sent > now + timedelta(minutes=5)
        or now - sent > MAX_ACCEPTANCE_AGE
        or effective > now
        or expires <= now
        or ends <= now
        or onset > now + timedelta(hours=6)
        or sent >= expires
        or effective >= expires
        or onset >= ends
        or effective >= ends
    ):
        reasons.append("outside action window or missing valid times")
    return reasons


def qualify(event, config, now, zone_geometries=None):
    reasons = base_eligibility_reasons(event, config, now)
    if event.get("geometry") is not None:
        affected = sorted(
            k
            for k, v in config.get("locations", {}).items()
            if matches(v.get("point"), event.get("geometry"))
        )
    elif config.get("allow_zone_geometry_qualification") is True and isinstance(
        zone_geometries, dict
    ):
        from .zones import match_point_in_zones

        allowed_urls = set(event.get("affected_zones") or ())
        matched_records = [
            rec
            for rec in (zone_geometries.get(event.get("id")) or ())
            if isinstance(rec, dict) and rec.get("zone_url") in allowed_urls
        ]
        affected = sorted(
            k
            for k, v in config.get("locations", {}).items()
            if match_point_in_zones(v.get("point"), matched_records, now)
        )
    else:
        affected = []
    if not affected:
        reasons.append("no matching private household footprint")
    return {
        "qualifies": not reasons,
        "reasons": reasons,
        "affected": affected if not reasons else [],
    }


def fingerprint(event, decision):
    # A changed protective instruction or newly affected household merits reevaluation.
    value = [event.get(k) for k in ("event", "instruction", "urgency", "certainty")] + [
        decision["affected"]
    ]
    return sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=True).encode()
    ).hexdigest()


def action_history(record):
    """Return the last qualified action(s), including legacy journal records."""
    if isinstance(record.get("actions"), dict):
        return record["actions"]
    action = record.get("action_fingerprint")
    if not action and semantic_state(record) in ("active", "ended_or_absent"):
        action = record.get("fingerprint")
    return (
        {action: record.get("action_affected", record.get("affected", []))}
        if action
        else {}
    )


def semantic_state(record):
    """Keep local collection uncertainty separate from source inactivity."""
    state = record.get("state")
    if state in ("quarantined", "unconfirmed"):
        return record.get("prior_state") or "ineligible"
    return state


def suspend_record(record, state, now):
    previous = semantic_state(record)
    inactive_since = record.get("inactive_since")
    if previous in ("ineligible", "ended_or_absent") and not inactive_since:
        inactive_since = record.get("updated")
    return {
        **record,
        "actions": action_history(record),
        "state": state,
        "prior_state": previous,
        "inactive_since": inactive_since,
        "updated": now.isoformat(),
    }


def action_identity(event):
    """Material wording independent of temporary geometry or urgency changes."""
    value = [event.get("event"), event.get("instruction")]
    return sha256(json.dumps(value, ensure_ascii=True).encode()).hexdigest()


def lineage_index(records, events):
    """Union shared identifiers once; return component IDs and member records."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(ids):
        if not ids:
            return
        anchor = ids[0]
        find(anchor)
        for value in ids[1:]:
            a, b = find(anchor), find(value)
            if a != b:
                parent[b] = a

    for eid, record in records.items():
        union([eid, *record.get("lineage", [])])
    for event in events:
        union([event["id"], *event.get("references", [])])
    members = {}
    for eid in records:
        members.setdefault(find(eid), []).append(eid)
    return {eid: find(eid) for eid in parent}, members


def cancellation_horizon(group_ids, records, now=None):
    """Return the retention horizon across all timestamps in a lineage component."""
    timestamps = []
    for eid in group_ids:
        record = records.get(eid)
        if not isinstance(record, dict):
            continue
        obs = timestamp(record.get("updated"))
        if obs is None and isinstance(now, datetime):
            obs = now
        if obs is not None:
            try:
                upper = min(obs + timedelta(minutes=5), MAX_TIMESTAMP)
            except OverflowError:
                upper = MAX_TIMESTAMP
        else:
            upper = MAX_TIMESTAMP
        record_timestamps = []
        for key in ("ends", "expires", "sent"):
            parsed = timestamp(record.get(key))
            if parsed is not None:
                record_timestamps.append(min(parsed, upper))
        refs = record.get("cap_references")
        if isinstance(refs, list):
            for ref in refs:
                if isinstance(ref, list) and len(ref) == 3:
                    parsed = timestamp(ref[2])
                    if parsed is not None:
                        record_timestamps.append(min(parsed, upper))
        if (
            not record_timestamps or record.get("uncertain_targets") is not None
        ) and obs is not None:
            record_timestamps.append(min(obs, MAX_TIMESTAMP))
        timestamps.extend(record_timestamps)
    if not timestamps:
        return None
    try:
        return min(max(timestamps) + MAX_ACCEPTANCE_AGE, MAX_TIMESTAMP)
    except OverflowError:
        return MAX_TIMESTAMP


def conflicting_prior_cancel(event, old):
    """Return True if an incoming event conflicts with persisted cancellation state."""
    if old is None:
        return False
    event_refs = (
        event.get("reference_identities") if event.get("cap_references_valid") else None
    )
    event_targets = sorted(set(event.get("references", [])))
    old_targets = old.get("uncertain_targets")
    old_digest = old.get("uncertain_targets_digest")
    prior_conflicted = "conflicting cancellation evidence" in (old.get("reasons") or ())
    event_lineage = sorted({event["id"], *event_targets})
    matches = (
        not prior_conflicted
        and event.get("status") == "Actual"
        and event.get("message_type") == "Cancel"
        and event.get("cap_identity") == old.get("cap_identity")
        and event_refs == old.get("cap_references")
        and (
            (
                isinstance(old_targets, list)
                and (
                    targets_digest(event_targets) == old_digest
                    if isinstance(old_digest, str)
                    else event_targets == sorted(set(old_targets))
                )
            )
            or (
                old_targets is None
                and (
                    event_refs is not None
                    or old.get("lineage") is None
                    or event_lineage == old.get("lineage")
                )
            )
        )
    )
    if (
        old.get("cancel_message")
        or old.get("cancellation_expired")
        or old.get("uncertain_targets") is not None
    ):
        return not matches
    if "cancel_message" not in old:
        return False
    return event.get("status") == "Actual" and event.get("message_type") == "Cancel"


def _targetless_cancel(record):
    """Return True when a persisted cancel record is explicitly targetless ([])."""
    return bool(
        record
        and isinstance(record.get("uncertain_targets"), list)
        and len(record["uncertain_targets"]) == 0
        and not record.get("uncertain_targets_digest")
    )


def _cancellation_analysis(
    records,
    events,
    groups,
    now=None,
    quarantine_cancel_lineages=(),
    invalid_ids=(),
    colliding_cancel_ids=(),
):
    """Analyze explicit cancellations, continuing post-cancel segments, and timestamps."""

    identity_cache = {}

    def valid_identity(value):
        if (
            not isinstance(value, list)
            or len(value) != 3
            or not all(isinstance(v, str) for v in value)
        ):
            return False
        key = tuple(value)
        if key not in identity_cache:
            identity_cache[key] = cap_identity(value[1], value[0], value[2]) == value
        return identity_cache[key]

    nodes = {}
    cancellations = []
    seeded_cancelled_identities = {}
    seeded_cancelled_ids = set()
    seeded_uncertain_ids = set()
    ambiguous_groups = set()
    bad_cancel_eids = set()
    for ids in quarantine_cancel_lineages:
        if ids:
            seeded_uncertain_ids.update(ids)
            cancellations.extend(ids)
    for eid in colliding_cancel_ids:
        seeded_uncertain_ids.add(eid)
        cancellations.append(eid)
    for eid, record in records.items():
        identity = record.get("cap_identity")
        refs = record.get("cap_references")
        is_cancel = record.get("cancel_message") is True
        is_cancelled_record = record.get("state") == "cancelled" and not is_cancel
        if (
            valid_identity(identity)
            and eid == "https://api.weather.gov/alerts/" + identity[1]
            and isinstance(refs, list)
            and all(map(valid_identity, refs))
            and (
                not is_cancel
                or (
                    eid not in invalid_ids
                    and eid not in seeded_uncertain_ids
                    and all(ref[2] < identity[2] for ref in refs)
                    and record.get("uncertain_targets") is None
                )
            )
        ):
            nodes[eid] = (tuple(identity), [tuple(r) for r in refs], is_cancel)
            if is_cancel:
                cancellations.append(eid)
            elif is_cancelled_record:
                seeded_cancelled_identities[tuple(identity)] = groups.get(eid)
                cancellations.append(eid)
        elif is_cancel:
            bad_cancel_eids.add(eid)
            targets = record.get("uncertain_targets")
            if (
                targets is None
                and isinstance(refs, list)
                and all(map(valid_identity, refs))
            ):
                targets = [ALERT_URL_PREFIX + r[1] for r in refs]
            non_self_targets = [t for t in (targets or ()) if t != eid]
            if non_self_targets:
                seeded_uncertain_ids.update([eid, *non_self_targets])
                cancellations.extend([eid, *non_self_targets])
            else:
                ambiguous_groups.add(groups.get(eid))
        elif is_cancelled_record:
            seeded_cancelled_ids.add(eid)
            cancellations.append(eid)
        record_uncertain_targets = record.get("uncertain_targets")
        if record_uncertain_targets is not None:
            if record_uncertain_targets:
                seeded_uncertain_ids.update([eid, *record_uncertain_targets])
                cancellations.extend([eid, *record_uncertain_targets])
            else:
                seeded_uncertain_ids.add(eid)
                cancellations.append(eid)
                ambiguous_groups.add(groups.get(eid))
    for event in events:
        eid = event["id"]
        is_cancel = (
            event.get("status") == "Actual" and event.get("message_type") == "Cancel"
        )
        if eid in records and conflicting_prior_cancel(event, records[eid]):
            prior_rec = records[eid]
            non_self_refs = [r for r in (event.get("references") or ()) if r != eid]
            if prior_rec.get("cancel_message"):
                bad_cancel_eids.add(eid)
                prior_cap_targets = [
                    ALERT_URL_PREFIX + r[1]
                    for r in (prior_rec.get("cap_references") or [])
                    if isinstance(r, list) and len(r) == 3 and isinstance(r[1], str)
                ]
                prior_targets = [
                    *(prior_rec.get("uncertain_targets") or []),
                    *prior_cap_targets,
                ]
                seeded_uncertain_ids.update([eid, *prior_targets])
                cancellations.extend([eid, *prior_targets])
            if non_self_refs and is_cancel:
                seeded_uncertain_ids.update(non_self_refs)
                if not prior_rec.get("cancel_message"):
                    seeded_uncertain_ids.add(eid)
                cancellations.extend([eid, *non_self_refs])
            else:
                if not prior_rec.get("cancel_message"):
                    seeded_uncertain_ids.add(eid)
                ambiguous_groups.add(groups.get(eid))
            continue
        if event.get("status") != "Actual":
            continue
        identity = event.get("cap_identity")
        can_supersede = _actual_superseding(event)
        refs = event.get("reference_identities") if can_supersede else []
        event_refs = event.get("references") if can_supersede else []
        valid = (
            cap_event_valid(event, now)
            and (
                not is_cancel
                or (
                    eid not in invalid_ids
                    and eid not in seeded_uncertain_ids
                    and records.get(eid, {}).get("uncertain_targets") is None
                )
            )
            and valid_identity(identity)
            and eid == ALERT_URL_PREFIX + identity[1]
            and timestamp(event.get("sent")) == timestamp(identity[2])
            and event.get("cap_references_valid")
            and isinstance(refs, list)
            and all(map(valid_identity, refs))
            and event_refs == [ALERT_URL_PREFIX + ref[1] for ref in refs]
        )
        if not valid:
            if is_cancel:
                bad_cancel_eids.add(eid)
                nodes.pop(eid, None)
                non_self_refs = [r for r in (event.get("references") or ()) if r != eid]
                if non_self_refs:
                    seeded_uncertain_ids.update([eid, *non_self_refs])
                    cancellations.extend([eid, *non_self_refs])
                else:
                    ambiguous_groups.add(groups.get(eid))
            continue
        node = (tuple(identity), [tuple(r) for r in refs], is_cancel)
        if eid in nodes and nodes[eid] != node:
            ambiguous_groups.add(groups.get(eid))
        else:
            nodes[eid] = node
        if is_cancel:
            cancellations.append(eid)
    identities = {}
    for eid, (identity, _, _) in nodes.items():
        identities.setdefault(identity, []).append(eid)
    by_identifier = {}
    for identity in identities:
        by_identifier.setdefault(identity[1], set()).add(identity)
    for eid, (identity, refs, is_cancel) in nodes.items():
        if is_cancel and (
            not refs
            or any(ref[2] >= identity[2] for ref in refs)
            or (now is not None and timestamp(identity[2]) > now + timedelta(minutes=5))
            or any(
                (known := by_identifier.get(ref[1])) and ref not in known
                for ref in refs
            )
        ):
            bad_cancel_eids.add(eid)
    non_cancel_refs_by_identifier = {}
    all_valid_refs_by_identifier = {}
    for eid, (_, refs, is_cancel) in nodes.items():
        for ref in refs:
            if not is_cancel:
                non_cancel_refs_by_identifier.setdefault(ref[1], set()).add(ref)
            if eid not in bad_cancel_eids:
                all_valid_refs_by_identifier.setdefault(ref[1], set()).add(ref)
    uncertain = set()
    for eid, (identity, refs, is_cancel) in nodes.items():
        for ref in refs:
            known = by_identifier.get(ref[1])
            all_valid_refs = all_valid_refs_by_identifier.get(ref[1], set())
            if is_cancel:
                if ref[2] >= identity[2]:
                    bad_cancel_eids.add(eid)
                    seeded_uncertain_ids.add(ALERT_URL_PREFIX + ref[1])
                if (known and ref not in known) or len(all_valid_refs) > 1:
                    bad_cancel_eids.add(eid)
                    seeded_uncertain_ids.add(ALERT_URL_PREFIX + ref[1])
                    uncertain.update(known or ())
                    uncertain.update(all_valid_refs)
            else:
                non_cancel_refs = non_cancel_refs_by_identifier.get(ref[1], set())
                if ref[2] >= identity[2]:
                    ambiguous_groups.add(groups.get(eid))
                if (known and ref not in known) or len(non_cancel_refs) > 1:
                    ambiguous_groups.add(groups.get(eid))
                    seeded_uncertain_ids.add(ALERT_URL_PREFIX + ref[1])
                elif len(all_valid_refs) > 1:
                    seeded_uncertain_ids.add(ALERT_URL_PREFIX + ref[1])
                    uncertain.add(identity)
    valid_cancels = {
        identity
        for eid, (identity, refs, is_cancel) in nodes.items()
        if is_cancel
        and refs
        and eid not in bad_cancel_eids
        and eid not in seeded_uncertain_ids
        and groups.get(eid) not in ambiguous_groups
        and (now is None or timestamp(identity[2]) <= now + timedelta(minutes=5))
    }
    cancelled = set(seeded_cancelled_identities)
    cancelled_by_group = {}
    cancelled_at_by_identity = {}
    for identity, grp in seeded_cancelled_identities.items():
        cancelled_by_group.setdefault(grp, set()).add(identity)
    children = {}
    for eid, (identity, refs, is_cancel) in nodes.items():
        if is_cancel:
            if (
                not refs
                or eid in bad_cancel_eids
                or eid in seeded_uncertain_ids
                or any(ref[2] >= identity[2] for ref in refs)
                or (
                    now is not None
                    and timestamp(identity[2]) > now + timedelta(minutes=5)
                )
            ):
                if refs:
                    seeded_uncertain_ids.add(eid)
                    seeded_uncertain_ids.update(
                        "https://api.weather.gov/alerts/" + r[1] for r in refs
                    )
                    uncertain.add(identity)
                    uncertain.update(refs)
                else:
                    ambiguous_groups.add(groups.get(eid))
            else:
                cancelled.update(refs)
                cancelled_by_group.setdefault(groups.get(eid), set()).update(refs)
                cancel_ts = timestamp(identity[2])
                if cancel_ts is not None:
                    for ref in refs:
                        prev_ts = cancelled_at_by_identity.get(ref)
                        if prev_ts is None or cancel_ts > prev_ts:
                            cancelled_at_by_identity[ref] = cancel_ts
            continue
        # An update that explicitly references a valid earlier Cancel is new
        # evidence. Other older references may supply history, not a path that
        # overrides the renewal boundary.
        if not any(ref in valid_cancels for ref in refs):
            for ref in refs:
                children.setdefault(ref, set()).add(identity)
    for eid, record in records.items():
        identity = record.get("cap_identity")
        if (
            record.get("state") == "cancelled"
            and record.get("cancel_message") is not True
            and valid_identity(identity)
        ):
            ident = tuple(identity)
            if ident in cancelled and ident not in cancelled_at_by_identity:
                ts = timestamp(record.get("cancelled_at"))
                if ts is not None:
                    cancelled_at_by_identity[ident] = ts
    # If a referenced predecessor is missing, it may conceal a path from a
    # cancelled message. A predecessor strictly older than every cancelled
    # identity cannot descend from one under CAP's directed time ordering.
    cancellation_groups = {groups.get(eid) for eid in cancellations} | ambiguous_groups
    for eid, (identity, refs, is_cancel) in nodes.items():
        group_targets = cancelled_by_group.get(groups.get(eid), set())
        if not is_cancel and group_targets:
            earliest = min(target[2] for target in group_targets)
            if any(
                ref not in identities and ref not in cancelled and ref[2] >= earliest
                for ref in refs
            ):
                uncertain.add(identity)
        if (
            not is_cancel
            and not any(ref in valid_cancels for ref in refs)
            and any(
                "https://api.weather.gov/alerts/" + ref[1] in seeded_uncertain_ids
                for ref in refs
            )
        ):
            uncertain.add(identity)
    for target_eid in seeded_uncertain_ids:
        if target_eid in nodes and not nodes[target_eid][2]:
            uncertain.add(nodes[target_eid][0])
    hard_uncertain = set(uncertain)
    for eid, (identity, _, is_cancel) in nodes.items():
        if not is_cancel and (
            groups.get(eid) in ambiguous_groups
            or eid in seeded_uncertain_ids
            or timestamp(identity[2]) is None
        ):
            hard_uncertain.add(identity)
    tainted_from_hard = set(hard_uncertain)
    hard_pending = list(hard_uncertain)
    while hard_pending:
        parent = hard_pending.pop()
        for child in children.get(parent, ()):
            if child not in tainted_from_hard:
                tainted_from_hard.add(child)
                hard_pending.append(child)
    failed_cancel_timing = set()
    for anc in cancelled:
        anc_ts = cancelled_at_by_identity.get(anc)
        anc_pending = [anc]
        anc_visited = {anc}
        while anc_pending:
            parent = anc_pending.pop()
            for child in children.get(parent, ()):
                if child not in anc_visited:
                    anc_visited.add(child)
                    anc_pending.append(child)
                    if child not in cancelled:
                        child_ts = timestamp(child[2])
                        if anc_ts is None or child_ts is None or child_ts < anc_ts:
                            failed_cancel_timing.add(child)
    pending = list(cancelled | uncertain)
    visited = set(pending)
    while pending:
        parent = pending.pop()
        for child in children.get(parent, ()):
            if child not in visited:
                visited.add(child)
                uncertain.add(child)
                pending.append(child)
    direct_ids = {
        eid for identity in cancelled for eid in identities.get(identity, ())
    } | seeded_cancelled_ids
    continuing_uncertain_ids = {
        eid
        for identity in uncertain
        if identity not in cancelled
        and identity not in tainted_from_hard
        and identity not in failed_cancel_timing
        for eid in identities.get(identity, ())
        if eid in nodes
        and not nodes[eid][2]
        and eid not in seeded_uncertain_ids
        and groups.get(eid) not in ambiguous_groups
    } - direct_ids
    uncertain_ids = (
        {eid for identity in uncertain for eid in identities.get(identity, ())}
        | seeded_uncertain_ids
    ) - direct_ids
    # A prior record with no directed identity metadata cannot be interpreted
    # as a sibling or descendant of a cancellation in its old component.
    uncertain_ids.update(
        eid
        for eid, record in records.items()
        if groups.get(eid) in cancellation_groups
        and eid not in nodes
        and not record.get("cancel_message")
    )
    uncertain_ids.update(
        event["id"]
        for event in events
        if groups.get(event["id"]) in cancellation_groups and event["id"] not in nodes
    )
    uncertain_ids.update(eid for eid in groups if groups.get(eid) in ambiguous_groups)
    continuing_uncertain_ids &= uncertain_ids
    cancelled_at_by_eid = {
        eid: ts
        for ident, ts in cancelled_at_by_identity.items()
        for eid in identities.get(ident, ())
        if eid in direct_ids
    }
    return direct_ids, uncertain_ids, continuing_uncertain_ids, cancelled_at_by_eid


def cancellation_evidence(
    records, events, groups, now=None, quarantine_cancel_lineages=()
):
    """Find explicit cancelled messages and directed, uncertain successors.

    Persisted edges are only authoritative when recorded with complete CAP
    tuples. Old journal lineage sets do not establish directed relationships.
    """
    direct_ids, uncertain_ids, _, _ = _cancellation_analysis(
        records,
        events,
        groups,
        now=now,
        quarantine_cancel_lineages=quarantine_cancel_lineages,
    )
    return direct_ids, uncertain_ids


def _invalid_graph_ids(prior, graph_events, now=None):
    known_identities = {
        eid: record.get("cap_identity")
        for eid, record in prior.items()
        if isinstance(record.get("cap_identity"), list)
    }
    known_references = {
        eid: record["cap_references"]
        for eid, record in prior.items()
        if isinstance(record.get("cap_references"), list)
    }
    invalid_ids = set()
    for source in graph_events:
        if conflicting_prior_cancel(source, prior.get(source["id"])):
            invalid_ids.add(source["id"])
            continue
        if prior.get(source["id"], {}).get("uncertain_targets") is not None:
            invalid_ids.add(source["id"])
            continue
        if not cap_event_valid(source, now):
            invalid_ids.add(source["id"])
            continue
        known = known_identities.get(source["id"])
        if known is not None and known != source["cap_identity"]:
            invalid_ids.add(source["id"])
            continue
        known_identities[source["id"]] = source["cap_identity"]
        source_refs = (
            source.get("reference_identities") if _actual_superseding(source) else []
        )
        if (
            source["id"] in known_references
            and known_references[source["id"]] != source_refs
        ):
            invalid_ids.add(source["id"])
            continue
        known_references[source["id"]] = source_refs
    for source in graph_events:
        if source["id"] in invalid_ids:
            continue
        if any(
            ref in known_identities and known_identities[ref] != identity
            for ref, identity in zip(
                source["references"], source["reference_identities"]
            )
        ):
            invalid_ids.add(source["id"])
    referenced_identities = {}
    for eid, ident in known_identities.items():
        if isinstance(ident, list) and len(ident) == 3:
            referenced_identities.setdefault(eid, set()).add(tuple(ident))
    for eid, record in prior.items():
        if record.get("uncertain_targets") is not None or (
            "conflicting cancellation evidence" in (record.get("reasons") or ())
        ):
            continue
        refs = record.get("cap_references")
        if not isinstance(refs, list):
            continue
        for ref in refs:
            if (
                isinstance(ref, list)
                and len(ref) == 3
                and cap_identity(ref[1], ref[0], ref[2]) == ref
            ):
                ref_url = ALERT_URL_PREFIX + ref[1]
                if valid_alert_url(ref_url):
                    referenced_identities.setdefault(ref_url, set()).add(tuple(ref))
    for source in graph_events:
        if source["id"] in invalid_ids or not _actual_superseding(source):
            continue
        for ref, identity in zip(source["references"], source["reference_identities"]):
            referenced_identities.setdefault(ref, set()).add(tuple(identity))
    for source in graph_events:
        if source["id"] in invalid_ids:
            continue
        if any(
            len(referenced_identities.get(ref, ())) > 1 for ref in source["references"]
        ):
            invalid_ids.add(source["id"])
    return invalid_ids


def classify_poll_quarantine(
    prior,
    graph_events,
    now,
    quarantine_lineages=(),
    quarantine_cancel_lineages=(),
    quarantine_ambiguous=False,
    has_conflicting_cancel=False,
    id_cap_overflow=False,
    has_malformed_cancel=None,
):
    """Classify semantic quarantine failures and track the shared 5,000-ID poll budget."""
    prior_map = prior or {}
    graph_list = list(graph_events)
    seen_ids = set()
    id_cap_overflow = bool(id_cap_overflow)
    overflow = bool(quarantine_ambiguous) or id_cap_overflow
    malformed_cancel_overflow = False
    conflicting_cancel_overflow = False
    has_prior_cancel_conflict = bool(has_conflicting_cancel)
    has_invalid_cancel = (
        bool(has_malformed_cancel)
        if has_malformed_cancel is not None
        else bool(quarantine_cancel_lineages)
    )
    semantic_quarantine_lineages = []

    def account_ids(ids):
        nonlocal overflow, id_cap_overflow
        fits = True
        for qid in ids:
            if qid in seen_ids:
                continue
            if len(seen_ids) < MAX_QUARANTINE_IDS:
                seen_ids.add(qid)
            else:
                overflow = True
                id_cap_overflow = True
                fits = False
                break
        return fits

    for ids in (*quarantine_lineages, *quarantine_cancel_lineages):
        account_ids(ids)

    invalid_ids = _invalid_graph_ids(prior_map, graph_list, now=now)
    for source in graph_list:
        eid = source["id"]
        if eid not in invalid_ids:
            continue
        is_cancel = (
            source.get("status") == "Actual" and source.get("message_type") == "Cancel"
        )
        is_prior_conflict = conflicting_prior_cancel(source, prior_map.get(eid))
        non_self_refs = [r for r in (source.get("references") or ()) if r != eid]
        if is_cancel or is_prior_conflict:
            if is_prior_conflict:
                has_prior_cancel_conflict = True
            else:
                has_invalid_cancel = True
            fits = account_ids([eid, *non_self_refs] if is_cancel else [eid])
            if not fits:
                if is_prior_conflict:
                    conflicting_cancel_overflow = True
                else:
                    malformed_cancel_overflow = True
        else:
            lineage = (
                [eid, *non_self_refs]
                if source.get("status") not in ("Test", "Exercise", "System")
                and source.get("message_type") != "Alert"
                else [eid]
            )
            account_ids(lineage)
            semantic_quarantine_lineages.append(lineage)

    if id_cap_overflow:
        if has_prior_cancel_conflict:
            conflicting_cancel_overflow = True
        if has_invalid_cancel:
            malformed_cancel_overflow = True

    return {
        "invalid_ids": invalid_ids,
        "semantic_quarantine_lineages": semantic_quarantine_lineages,
        "quarantine_ambiguous": overflow,
        "id_cap_overflow": id_cap_overflow,
        "malformed_cancel_overflow": malformed_cancel_overflow,
        "conflicting_cancel_overflow": conflicting_cancel_overflow,
    }


def _actual_superseding(event):
    return event.get("status") == "Actual" and event.get("message_type") in (
        "Update",
        "Cancel",
    )


def resolve_candidates(previous, events, graph_events=None, now=None):
    """Restore predecessors hidden by a graph update rejected against prior state."""
    if graph_events is None:
        return list(events)
    graph_list = list(graph_events)
    invalid_ids = _invalid_graph_ids(previous or {}, graph_list, now=now)
    by_graph_id = {e["id"]: e for e in graph_list}
    valid_superseded = set()
    for source in graph_list:
        if source["id"] in invalid_ids or not _actual_superseding(source):
            continue
        references = list(
            zip(source.get("references", []), source.get("reference_identities", []))
        )
        if any(
            (existing := by_graph_id.get(ref)) is not None
            and (
                existing["id"] in invalid_ids
                or existing.get("cap_identity") != identity
            )
            for ref, identity in references
        ):
            continue
        valid_superseded.update(ref for ref, _ in references)
    result = []
    seen_ids = set()
    for e in events:
        eid = e["id"]
        if eid not in valid_superseded and eid not in seen_ids:
            result.append(e)
            seen_ids.add(eid)
    for e in graph_list:
        eid = e["id"]
        if eid not in valid_superseded and eid not in seen_ids:
            result.append(e)
            seen_ids.add(eid)
    return result


def _expire_cancellation_horizons(prior, records, members, active_feed_groups, now):
    """Expire absent cancellation components past the 7-day acceptance horizon."""
    for group, ids in members.items():
        if group in active_feed_groups:
            continue
        if not any(
            prior[eid].get("cancel_message")
            or prior[eid].get("uncertain_targets") is not None
            or (
                prior[eid].get("state") == "cancelled"
                and not prior[eid].get("cancellation_expired")
            )
            for eid in ids
        ):
            continue
        horizon = cancellation_horizon(ids, prior, now=now)
        if horizon is None or now > horizon:
            for eid in ids:
                if (
                    prior[eid].get("cancel_message")
                    or prior[eid].get("uncertain_targets") is not None
                ):
                    prior[eid]["cancel_message"] = False
                    records[eid]["cancel_message"] = False
                    records[eid]["cancellation_expired"] = True
                    prior[eid].pop("uncertain_targets", None)
                    records[eid].pop("uncertain_targets", None)
                    prior[eid].pop("uncertain_targets_digest", None)
                    records[eid].pop("uncertain_targets_digest", None)
                if prior[eid].get("state") == "cancelled":
                    since = (
                        records[eid].get("inactive_since")
                        or records[eid].get("cancelled_at")
                        or records[eid].get("updated")
                        or now.isoformat()
                    )
                    prior[eid]["state"] = "ended_or_absent"
                    prior[eid]["inactive_since"] = since
                    records[eid]["state"] = "ended_or_absent"
                    records[eid]["inactive_since"] = since
                    records[eid]["updated"] = now.isoformat()
                    prior[eid].pop("cancelled_at", None)
                    records[eid].pop("cancelled_at", None)


def _cancel_record_identity(
    eid, event, old_record, refs, invalid_cancel=False, keep_prior_identity=False
):
    """Resolve persisted lineage, CAP identity/references, and uncertain cancel targets."""
    prior_rec = old_record or {}
    if invalid_cancel:
        lineage = prior_rec.get("lineage", [eid]) if old_record else [eid]
        if prior_rec.get("cancel_message"):
            cap_id = prior_rec.get("cap_identity")
            cap_refs = prior_rec.get("cap_references")
            if _targetless_cancel(prior_rec):
                uncertain_targets = []
            else:
                prior_cap_targets = [
                    "https://api.weather.gov/alerts/" + r[1]
                    for r in (cap_refs or [])
                    if isinstance(r, list) and len(r) == 3
                ]
                uncertain_targets = sorted(
                    {
                        *(prior_rec.get("uncertain_targets") or []),
                        *prior_cap_targets,
                        *refs,
                    }
                )
        else:
            cap_id = event.get("cap_identity")
            cap_refs = (
                event.get("reference_identities")
                if event.get("cap_references_valid")
                else None
            )
            uncertain_targets = sorted(set(refs))
        return lineage, cap_id, cap_refs, uncertain_targets
    lineage = (
        prior_rec.get("lineage", [eid])
        if keep_prior_identity
        else sorted({eid, *refs})
        if _actual_superseding(event)
        else [eid]
    )
    cap_id = (
        prior_rec.get("cap_identity")
        if keep_prior_identity
        else event.get("cap_identity")
    )
    cap_refs = (
        prior_rec.get("cap_references")
        if keep_prior_identity
        else (event.get("reference_identities") if _actual_superseding(event) else [])
        if event.get("cap_references_valid")
        else None
    )
    uncertain_targets = (
        prior_rec.get("uncertain_targets") if keep_prior_identity else None
    )
    return lineage, cap_id, cap_refs, uncertain_targets


def _quarantined_record(
    eid,
    event,
    old_record,
    fp,
    refs,
    cancelled,
    reasons,
    now,
    *,
    keep_prior_identity=False,
    keep_prior_timestamps=False,
    invalid_cancel=False,
    preserve_cancel_flag=False,
):
    """Build a quarantined record preserving bounded action history and identity rules."""
    prior_rec = old_record or {}
    lineage, cap_id, cap_refs, uncertain_targets = _cancel_record_identity(
        eid,
        event,
        prior_rec,
        refs,
        invalid_cancel=invalid_cancel,
        keep_prior_identity=keep_prior_identity,
    )
    cancel_flag = (
        prior_rec.get("cancel_message", False)
        if preserve_cancel_flag
        else (cancelled or prior_rec.get("cancel_message", False))
    )
    expired_flag = (
        prior_rec.get("cancellation_expired", False)
        if preserve_cancel_flag
        else False
        if (cancelled or prior_rec.get("cancel_message"))
        else prior_rec.get("cancellation_expired", False)
    )
    record = {
        **suspend_record(prior_rec, "quarantined", now),
        "fingerprint": fp,
        "actions": action_history(prior_rec),
        "action_identity": prior_rec.get("action_identity"),
        "lineage": lineage,
        "reasons": reasons,
        "cap_identity": cap_id,
        "cap_references": cap_refs,
        "cancel_message": cancel_flag,
        "cancellation_expired": expired_flag,
        "affected": [],
    }
    for key in ("sent", "expires", "ends"):
        record[key] = (
            prior_rec.get(key)
            if keep_prior_timestamps
            else event.get(key)
            if event.get(key) is not None
            else prior_rec.get(key)
        )
    if uncertain_targets is not None:
        record["uncertain_targets"] = uncertain_targets
        prior_digest = prior_rec.get("uncertain_targets_digest")
        if not keep_prior_identity and (
            not prior_digest or targets_digest(uncertain_targets) == prior_digest
        ):
            record.pop("uncertain_targets_digest", None)
        elif isinstance(prior_digest, str):
            record["uncertain_targets_digest"] = targets_digest(uncertain_targets)
    return record


def _bound_records(
    records,
    graph_events,
    groups,
    seen,
    planned_in_poll,
    now,
    plans=None,
    quarantine_all=False,
    previous_ids=(),
    evicted_out=None,
    outbox_ids=(),
    outbox_fps=None,
    outbox_blocked=(),
    prior_records=None,
):
    """Enforce the 1,000-record cap, raising overflow if protected history exceeds it."""

    def _is_actionable_record(record):
        state = record.get("state")
        if state in ("active", "cancelled"):
            return True
        if record.get("cancel_message") or record.get("uncertain_targets") is not None:
            return True
        if state in ("quarantined", "unconfirmed"):
            if record.get("prior_state") == "active":
                return True
            if action_history(record):
                since = timestamp(record.get("inactive_since") or record.get("updated"))
                if (
                    since is not None
                    and since <= now
                    and now - since <= timedelta(minutes=15)
                ):
                    return True
            return not quarantine_all and state == "quarantined"
        if state in ("ineligible", "ended_or_absent") and action_history(record):
            since = timestamp(record.get("inactive_since") or record.get("updated"))
            return (
                since is not None
                and since <= now
                and now - since <= timedelta(minutes=15)
            )
        return False

    cancellation_groups = {
        groups.get(eid)
        for eid, record in records.items()
        if record.get("cancel_message")
        or record.get("state") == "cancelled"
        or record.get("uncertain_targets") is not None
    }
    actionable_groups = {
        groups.get(eid)
        for eid, record in records.items()
        if _is_actionable_record(record)
    }
    current_graph_ids = {event["id"] for event in graph_events}
    protected = {
        eid
        for eid, record in records.items()
        if groups.get(eid) in cancellation_groups
        or _is_actionable_record(record)
        or (
            (eid in seen or eid in current_graph_ids)
            and groups.get(eid) in actionable_groups
        )
    }

    active_outbox_ids = (
        {eid for eid in (outbox_ids or ()) if eid in previous_ids}
        if previous_ids
        else set()
    )
    blocked_set = set(outbox_blocked or ())
    promoted_outbox_successors = set()
    if active_outbox_ids:
        pid_group_fps = {}
        wanted_gfps = set()
        for pid in sorted(active_outbox_ids):
            prec = records.get(pid)
            if not prec or prec.get("state") != "superseded":
                continue
            pg = groups.get(pid)
            fps = (
                outbox_fps.get(pid)
                if isinstance(outbox_fps, dict) and pid in outbox_fps
                else action_history(prec).keys()
            )
            gfps = [
                (pg, fp) for fp in sorted(fps or ()) if (pg, fp) not in planned_in_poll
            ]
            if gfps:
                pid_group_fps[pid] = gfps
                wanted_gfps.update(gfps)
        if wanted_gfps:
            sup_children = {}
            for rid, rec in records.items():
                if (
                    rec.get("state") in ("active", "ineligible", "superseded")
                    and rec.get("cancel_message") is not True
                    and isinstance(rec.get("cap_references"), list)
                ):
                    for ref in rec["cap_references"]:
                        if (
                            isinstance(ref, list)
                            and len(ref) == 3
                            and isinstance(ref[1], str)
                        ):
                            ref_id = ALERT_URL_PREFIX + ref[1]
                            if ref_id != rid:
                                sup_children.setdefault(ref_id, set()).add(rid)
            for src in graph_events:
                seid = src["id"]
                if (
                    src.get("status") == "Actual"
                    and src.get("message_type") == "Update"
                    and records.get(seid, {}).get("state")
                    in ("active", "ineligible", "superseded")
                ):
                    for ref in src.get("references") or ():
                        if isinstance(ref, str) and ref != seid:
                            sup_children.setdefault(ref, set()).add(seid)

            def _direct_reachable(start_id):
                reachable = set()
                queue = [start_id]
                visited = {start_id}
                qidx = 0
                while qidx < len(queue):
                    cur = queue[qidx]
                    qidx += 1
                    for nxt in sorted(sup_children.get(cur, ())):
                        if nxt in visited:
                            continue
                        nxt_rec = records.get(nxt, {})
                        if (
                            nxt_rec.get("state")
                            not in ("active", "ineligible", "superseded")
                            or nxt_rec.get("cancel_message") is True
                        ):
                            continue
                        visited.add(nxt)
                        reachable.add(nxt)
                        queue.append(nxt)
                return reachable

            candidates_by_gfp = {}
            for eid, rec in records.items():
                if eid in active_outbox_ids:
                    continue
                st = rec.get("state")
                if not (
                    st == "active"
                    or (
                        st in ("quarantined", "unconfirmed")
                        and rec.get("prior_state") == "active"
                    )
                ):
                    continue
                eg = groups.get(eid)
                for fp in action_history(rec):
                    if (eg, fp) in wanted_gfps:
                        candidates_by_gfp.setdefault((eg, fp), []).append(eid)
            for pid, gfps in pid_group_fps.items():
                cands = []
                for gfp in gfps:
                    cands.extend(candidates_by_gfp.get(gfp, ()))
                if not cands:
                    continue
                cand_set = set(cands)
                reachable = _direct_reachable(pid)
                direct_cands = [eid for eid in cand_set if eid in reachable]
                requires_direct = (pid in blocked_set) or (
                    (prior_records or {}).get(pid, {}).get("state") == "quarantined"
                )
                pool = (
                    direct_cands
                    if direct_cands
                    else []
                    if requires_direct
                    else list(cand_set)
                )
                if pool:
                    best = min(
                        pool,
                        key=lambda eid: (records[eid].get("state") != "active", eid),
                    )
                    promoted_outbox_successors.add(best)

    def sort_key(item):
        eid, rec = item
        state = rec.get("state")
        has_active_outbox = (
            eid in active_outbox_ids
            and (
                state == "active"
                or (
                    state in ("quarantined", "unconfirmed")
                    and rec.get("prior_state") == "active"
                )
            )
        ) or eid in promoted_outbox_successors
        return (
            has_active_outbox,
            eid in protected,
            _is_actionable_record(rec),
            eid in seen,
            eid in current_graph_ids,
            bool(rec.get("cancel_message")),
            state == "cancelled",
            state == "active",
            state in ("quarantined", "unconfirmed"),
            bool(action_history(rec)),
            rec.get("updated", ""),
        )

    sorted_items = sorted(records.items(), key=sort_key, reverse=True)
    bounded = dict(sorted_items[:1000])
    dropped_items = sorted_items[1000:]
    bridge_ids = set()
    if promoted_outbox_successors:
        bqueue = sorted(promoted_outbox_successors)
        bvisited = set(bqueue)
        bidx = 0
        while bidx < len(bqueue) and len(bridge_ids) < 1000:
            cur = bqueue[bidx]
            bidx += 1
            rec = records.get(cur, {})
            if rec.get("cancel_message") is True:
                continue
            for ref in rec.get("cap_references") or ():
                if isinstance(ref, list) and len(ref) == 3 and isinstance(ref[1], str):
                    ref_id = ALERT_URL_PREFIX + ref[1]
                    if ref_id in bvisited or ref_id not in records:
                        continue
                    bvisited.add(ref_id)
                    ref_rec = records[ref_id]
                    if (
                        ref_rec.get("state") == "superseded"
                        and ref_rec.get("cancel_message") is not True
                    ):
                        if ref_id not in bounded:
                            if len(bridge_ids) >= 1000:
                                break
                            bridge_ids.add(ref_id)
                        bqueue.append(ref_id)
    dropped_prior = (
        {
            eid: rec
            for eid, rec in dropped_items
            if eid in previous_ids or eid in bridge_ids
        }
        if (previous_ids or bridge_ids)
        else {}
    )
    if evicted_out is not None:
        evicted_out.clear()
        evicted_out.update(dropped_prior)
    records_overflow = len(protected) > 1000
    total_uncertain = sum(
        len(rec.get("uncertain_targets") or ()) for rec in bounded.values()
    )
    uncertain_overflow = total_uncertain > MAX_DURABLE_UNCERTAIN_TARGETS
    truncated_groups = set()
    if uncertain_overflow:
        remaining = MAX_DURABLE_UNCERTAIN_TARGETS
        for eid, rec in list(bounded.items()):
            targets = rec.get("uncertain_targets")
            if not targets:
                continue
            if len(targets) <= remaining:
                remaining -= len(targets)
                continue
            copied = dict(rec)
            copied["uncertain_targets_digest"] = (
                rec.get("uncertain_targets_digest")
                if eid not in seen
                and isinstance(rec.get("uncertain_targets_digest"), str)
                else targets_digest(targets)
            )
            if remaining > 0:
                copied["uncertain_targets"] = list(targets[:remaining])
                remaining = 0
            else:
                copied["uncertain_targets"] = []
            bounded[eid] = copied
            truncated_groups.add(groups.get(eid))
    if records_overflow or uncertain_overflow:
        all_members_by_group = {}
        for eid in records:
            all_members_by_group.setdefault(groups.get(eid), []).append(eid)
        dropped_groups = {
            groups.get(eid) for eid, _ in dropped_items if eid in protected
        } | truncated_groups
        dropped_component_horizons = [
            h
            for g in dropped_groups
            if (
                h := cancellation_horizon(
                    all_members_by_group.get(g, []), records, now=now
                )
            )
            is not None
        ]
        try:
            default_horizon = min(now + MAX_ACCEPTANCE_AGE, MAX_TIMESTAMP)
        except OverflowError:
            default_horizon = MAX_TIMESTAMP
        dropped_horizon = min(
            max([default_horizon, *dropped_component_horizons]), MAX_TIMESTAMP
        )
        for eid, rec in bounded.items():
            if rec.get("state") in ("cancelled", "quarantined"):
                continue
            if "cancellation scope uncertain" in (rec.get("reasons") or ()):
                continue
            if rec.get("updated") == now.isoformat():
                rec_actions = rec.get("actions")
                if isinstance(rec_actions, dict):
                    for fp in list(rec_actions):
                        if (groups.get(eid), fp) in planned_in_poll:
                            rec_actions.pop(fp, None)
        raise CancellationEvidenceOverflow(
            "current messages and cancellation evidence exceed journal limit",
            records=bounded,
            dropped_horizon=dropped_horizon,
            plans=plans,
            evicted_records=dropped_prior,
        )
    return bounded


def reconcile(
    previous,
    events,
    config,
    now,
    baseline=False,
    activate=False,
    partial=False,
    quarantine_lineages=(),
    quarantine_all=False,
    graph_events=None,
    quarantine_cancel_lineages=(),
    id_cap_overflow=False,
    evicted_out=None,
    outbox_ids=(),
    outbox_fps=None,
    outbox_blocked=(),
    zone_geometries=None,
):
    """Reconcile bounded history; quarantined inputs cannot end unrelated records."""
    graph_events = list(events if graph_events is None else graph_events)
    records = deepcopy(previous or {})
    prior = {eid: dict(record) for eid, record in records.items()}
    events = resolve_candidates(prior, events, graph_events, now=now)
    # Cancels are source evidence even when a later message references them.
    present = {event["id"] for event in events}
    events = list(events) + [
        event
        for event in graph_events
        if event["id"] not in present
        and event.get("status") == "Actual"
        and event.get("message_type") == "Cancel"
    ]
    plans = []
    q_info = classify_poll_quarantine(
        prior,
        graph_events,
        now,
        quarantine_lineages=quarantine_lineages,
        quarantine_cancel_lineages=quarantine_cancel_lineages,
        quarantine_ambiguous=quarantine_all,
        id_cap_overflow=id_cap_overflow,
    )
    invalid_ids = q_info["invalid_ids"]
    semantic_quarantine_lineages = q_info["semantic_quarantine_lineages"]
    effective_quarantine_all = bool(quarantine_all or q_info["quarantine_ambiguous"])

    def actual_cancel(source):
        return (
            source.get("status") == "Actual" and source.get("message_type") == "Cancel"
        )

    # Invalid/conflicting or non-superseding messages cannot establish lineage edges across siblings.
    grouping_events = [
        {**source, "references": []}
        if source["id"] in invalid_ids or not _actual_superseding(source)
        else source
        for source in graph_events
    ]
    groups, members = lineage_index(prior, grouping_events)
    for event in events:
        groups.setdefault(event["id"], event["id"])
    for ids in (*quarantine_lineages, *quarantine_cancel_lineages):
        for qid in ids:
            groups.setdefault(qid, qid)
    active_feed_groups = {
        groups[source["id"]] for source in graph_events if source["id"] in groups
    } | {
        groups[qid]
        for ids in quarantine_cancel_lineages
        for qid in ids
        if qid in groups
    }
    _expire_cancellation_horizons(prior, records, members, active_feed_groups, now)
    trusted_events = [
        source
        for source in graph_events
        if source["id"] not in invalid_ids
        or actual_cancel(source)
        or conflicting_prior_cancel(source, prior.get(source["id"]))
    ]
    quarantined_cancel_heads = {
        ids[0]
        for ids in quarantine_lineages
        if ids
        and (
            prior.get(ids[0], {}).get("cancel_message") is True
            or prior.get(ids[0], {}).get("uncertain_targets") is not None
        )
    }
    (
        cancelled_ids,
        uncertain_ids,
        continuing_uncertain_ids,
        cancelled_at_by_eid,
    ) = _cancellation_analysis(
        prior,
        trusted_events,
        groups,
        now,
        quarantine_cancel_lineages=quarantine_cancel_lineages,
        invalid_ids=invalid_ids,
        colliding_cancel_ids=quarantined_cancel_heads,
    )
    present_ids = {e["id"] for e in events}
    valid_referenced_in_poll = {
        ref
        for e in events
        if e["id"] not in invalid_ids
        and _actual_superseding(e)
        and e["id"] not in (uncertain_ids - continuing_uncertain_ids)
        and e["id"] not in cancelled_ids
        for ref in e.get("references", [])
    }
    if effective_quarantine_all:
        quarantined_record_ids = set(records)
        quarantined_event_ids = set(present_ids)
    else:
        quarantined_event_ids = {ids[0] for ids in quarantine_lineages if ids} | {
            ids[0] for ids in quarantine_cancel_lineages if ids
        }
        quarantined_record_ids = set()
        for ids in (*quarantine_lineages, *semantic_quarantine_lineages):
            if not ids:
                continue
            if ids[0] in records:
                quarantined_record_ids.add(ids[0])
            for ref_id in ids[1:]:
                if (
                    ref_id in records
                    and ref_id not in present_ids
                    and ref_id not in valid_referenced_in_poll
                ):
                    quarantined_record_ids.add(ref_id)
        for ids in quarantine_cancel_lineages:
            for cid in ids:
                if cid in records and cid not in present_ids:
                    quarantined_record_ids.add(cid)
    planned_in_poll = set()
    seen = set()
    referenced = set()
    inactive_states = {"ineligible", "ended_or_absent", "quarantined", "unconfirmed"}
    summaries = {}

    def merge_bounded(target, source):
        for key, value in source.items():
            target[key] = value
            if len(target) > 100:
                break

    for group, ids in members.items():
        summary = {
            "has_active": False,
            "active": {},
            "inactive": {},
            "active_identity": {},
            "inactive_identity": {},
            "pre_cancel_actions": {},
            "inactive_since": None,
        }
        for record_id in ids:
            record = prior[record_id]
            state = semantic_state(record)
            is_withheld_uncertain = record.get(
                "state"
            ) == "quarantined" and "cancellation scope uncertain" in record.get(
                "reasons", []
            )
            if (
                record_id in cancelled_ids
                or state == "cancelled"
                or (
                    record_id in uncertain_ids
                    and record_id not in continuing_uncertain_ids
                )
                or is_withheld_uncertain
            ):
                merge_bounded(summary["pre_cancel_actions"], action_history(record))
                continue
            if state == "superseded":
                continue
            bucket = "inactive" if state in inactive_states else "active"
            if bucket == "inactive":
                since = timestamp(record.get("inactive_since") or record.get("updated"))
                if not since or since > now or now - since > timedelta(minutes=15):
                    continue
                summary["inactive_since"] = min(
                    summary["inactive_since"] or since, since
                )
            else:
                summary["has_active"] |= state == "active"
            history = action_history(record)
            merge_bounded(summary[bucket], history)
            by_identity = summary[bucket + "_identity"]
            merge_bounded(
                by_identity.setdefault(record.get("action_identity"), {}), history
            )
        summaries[group] = summary
    # Keep verified source edges for messages hidden by the candidate filter.
    # They can be needed to classify a delayed cancellation after a restart.
    candidate_ids = {event["id"] for event in events}
    for source in graph_events:
        eid = source["id"]
        if (
            eid not in records
            and eid not in candidate_ids
            and eid not in invalid_ids
            and source.get("status") == "Actual"
            and source.get("message_type") in ("Alert", "Update", "Cancel")
        ):
            can_supersede = _actual_superseding(source)
            records[eid] = {
                "state": "superseded",
                "actions": {},
                "lineage": sorted({eid, *source.get("references", [])})
                if can_supersede
                else [eid],
                "cap_identity": source.get("cap_identity"),
                "cap_references": source.get("reference_identities")
                if can_supersede and source.get("cap_references_valid")
                else []
                if source.get("cap_references_valid")
                else None,
                "cancel_message": False,
                "sent": source.get("sent"),
                "expires": source.get("expires"),
                "ends": source.get("ends"),
                "updated": now.isoformat(),
            }
        elif (
            eid in records
            and eid not in candidate_ids
            and eid not in invalid_ids
            and eid not in cancelled_ids
            and eid not in uncertain_ids
            and eid not in quarantined_record_ids
            and source.get("status") == "Actual"
            and source.get("message_type") == "Update"
            and _actual_superseding(source)
            and source.get("cap_references_valid") is True
            and records[eid].get("cancel_message") is not True
            and records[eid].get("state") != "cancelled"
            and records[eid].get("uncertain_targets") is None
            and records[eid].get("cap_references") is None
            and (
                records[eid].get("cap_identity") is None
                or records[eid].get("cap_identity") == source.get("cap_identity")
            )
            and not conflicting_prior_cancel(source, prior.get(eid))
        ):
            records[eid]["cap_identity"] = source.get("cap_identity")
            records[eid]["cap_references"] = source.get("reference_identities")
            records[eid]["lineage"] = sorted(
                {
                    *(records[eid].get("lineage") or [eid]),
                    eid,
                    *source.get("references", []),
                }
            )

    for eid in quarantined_record_ids:
        if records[eid].get("state") not in ("cancelled", "superseded"):
            records[eid] = suspend_record(records[eid], "quarantined", now)
    for event in events:
        eid = event["id"]
        group = groups[eid]
        refs = event.get("references", [])
        decision = qualify(event, config, now, zone_geometries=zone_geometries)
        fp = fingerprint(event, decision)
        identity = action_identity(event)
        cancelled = (
            event.get("status") == "Actual" and event.get("message_type") == "Cancel"
        )
        summary = summaries.get(group, {})
        blocked = eid in cancelled_ids
        uncertain = eid in uncertain_ids and not cancelled
        identity_uncertain = not cancelled and eid in invalid_ids
        invalid_cancel = cancelled and (eid in invalid_ids or eid in uncertain_ids)
        old_prior = prior.get(eid)
        if conflicting_prior_cancel(event, old_prior):
            if old_prior.get("cancel_message"):
                conflict_record = {
                    **old_prior,
                    "state": "cancelled",
                    "actions": {},
                    "affected": [],
                    "cancel_message": True,
                    "cancellation_expired": False,
                    "lineage": old_prior.get("lineage", [eid]),
                    "reasons": ["conflicting cancellation evidence"],
                    "updated": now.isoformat(),
                }
                if _targetless_cancel(old_prior):
                    conflict_record["uncertain_targets"] = []
                else:
                    old_cap_targets = [
                        "https://api.weather.gov/alerts/" + r[1]
                        for r in (old_prior.get("cap_references") or [])
                        if isinstance(r, list) and len(r) == 3 and isinstance(r[1], str)
                    ]
                    merged_targets = sorted(
                        {
                            *(old_prior.get("uncertain_targets") or []),
                            *old_cap_targets,
                            *(refs if cancelled else ()),
                        }
                    )
                    if merged_targets:
                        conflict_record["uncertain_targets"] = merged_targets
                    if isinstance(old_prior.get("uncertain_targets_digest"), str):
                        conflict_record["uncertain_targets_digest"] = targets_digest(
                            conflict_record.get("uncertain_targets") or []
                        )
                records[eid] = conflict_record
            else:
                quarantined_conflict = _quarantined_record(
                    eid,
                    event,
                    old_prior,
                    fp,
                    refs,
                    cancelled,
                    ["conflicting cancellation evidence"],
                    now,
                    keep_prior_identity=True,
                    keep_prior_timestamps=True,
                    preserve_cancel_flag=True,
                )
                if _targetless_cancel(old_prior):
                    quarantined_conflict["uncertain_targets"] = []
                elif cancelled and refs:
                    quarantined_conflict["uncertain_targets"] = sorted(
                        {*(old_prior.get("uncertain_targets") or []), *refs}
                    )
                    if isinstance(old_prior.get("uncertain_targets_digest"), str):
                        quarantined_conflict["uncertain_targets_digest"] = (
                            targets_digest(quarantined_conflict["uncertain_targets"])
                        )
                records[eid] = quarantined_conflict
            seen.add(eid)
            continue
        continuing_uncertain = (
            uncertain
            and eid in continuing_uncertain_ids
            and eid not in quarantined_event_ids
            and not identity_uncertain
        )
        continuing_withheld = continuing_uncertain and fp in summary.get(
            "pre_cancel_actions", {}
        )
        if (
            eid in quarantined_event_ids
            or identity_uncertain
            or (uncertain and not continuing_uncertain)
            or continuing_withheld
        ):
            reason = (
                "invalid or incomplete CAP identity or references"
                if identity_uncertain
                else "cancellation scope uncertain"
                if uncertain
                else "lineage quarantined"
            )
            quarantined_rec = _quarantined_record(
                eid,
                event,
                records.get(eid, {}),
                fp,
                refs,
                cancelled,
                [reason],
                now,
                keep_prior_identity=identity_uncertain,
                keep_prior_timestamps=identity_uncertain,
                invalid_cancel=invalid_cancel,
            )
            if continuing_withheld and fp in summary.get("pre_cancel_actions", {}):
                merged_actions = dict(quarantined_rec.get("actions", {}))
                if len(merged_actions) < 100 and fp not in merged_actions:
                    merged_actions[fp] = summary["pre_cancel_actions"][fp]
                quarantined_rec["actions"] = merged_actions
            elif (
                activate
                and not effective_quarantine_all
                and not uncertain
                and not continuing_withheld
                and reason != "cancellation scope uncertain"
            ):
                quarantined_rec["actions"] = {}
            records[eid] = quarantined_rec
            seen.add(eid)
            continue
        actions = {}

        def include_bucket(bucket):
            if decision["qualifies"]:
                merge_bounded(actions, summary.get(bucket, {}))
            else:
                indexed = summary.get(bucket + "_identity", {})
                merge_bounded(actions, indexed.get(identity, {}))

        include_bucket("active")
        inactive_dates = []
        if not summary.get("has_active"):
            include_bucket("inactive")
            if summary.get("inactive_since"):
                inactive_dates.append(summary["inactive_since"])
        else:
            bridge_ids = {eid, *refs} if _actual_superseding(event) else {eid}
            for record_id in bridge_ids:
                record = prior.get(record_id, {})
                if semantic_state(record) not in inactive_states:
                    continue
                since = timestamp(record.get("inactive_since") or record.get("updated"))
                if not since or since > now or now - since > timedelta(minutes=15):
                    continue
                inactive_dates.append(since)
                if decision["qualifies"] or record.get("action_identity") == identity:
                    merge_bounded(actions, action_history(record))
        if (
            old_prior
            and semantic_state(old_prior) == "superseded"
            and (decision["qualifies"] or old_prior.get("action_identity") == identity)
        ):
            merge_bounded(actions, action_history(old_prior))
        if len(actions) > 100:
            records[eid] = _quarantined_record(
                eid,
                event,
                records.get(eid, {}),
                fp,
                refs,
                cancelled,
                ["action history limit exceeded"],
                now,
                invalid_cancel=invalid_cancel,
            )
            seen.add(eid)
            continue
        equivalent = fp in actions or (group, fp) in planned_in_poll
        if (
            decision["qualifies"]
            and not blocked
            and not baseline
            and (activate or not equivalent)
            and (group, fp) not in planned_in_poll
        ):
            plans.append(
                {
                    "id": eid,
                    "phones": list(config.get("phones", [])),
                    "affected": decision["affected"],
                    "instruction": event["instruction"],
                    "event": event["event"],
                    "fingerprint": fp,
                }
            )
            planned_in_poll.add((group, fp))
        if cancelled:
            actions = {}
        elif blocked:
            actions = dict(action_history(old_prior)) if old_prior else {}
        elif decision["qualifies"]:
            actions = {fp: decision["affected"]}
        inactive_since = min(inactive_dates, default=now).isoformat()
        lineage, cap_id, cap_refs, uncertain_targets = _cancel_record_identity(
            eid, event, old_prior, refs, invalid_cancel=invalid_cancel
        )
        record = {
            "state": "cancelled"
            if cancelled or blocked
            else "active"
            if decision["qualifies"]
            else "ineligible",
            "fingerprint": fp,
            "actions": actions,
            "action_identity": identity,
            "inactive_since": None
            if decision["qualifies"] and not blocked
            else inactive_since,
            "lineage": lineage,
            "cap_identity": cap_id,
            "cap_references": cap_refs,
            "cancel_message": cancelled,
            "cancellation_expired": False,
            "sent": event.get("sent"),
            "expires": event.get("expires"),
            "ends": event.get("ends"),
            "reasons": ["message explicitly referenced by cancellation"]
            if blocked and not cancelled
            else decision["reasons"],
            "affected": decision["affected"] if not blocked else [],
            "updated": now.isoformat(),
        }
        if uncertain_targets is not None:
            record["uncertain_targets"] = uncertain_targets
        if blocked and not cancelled:
            cancel_ts = cancelled_at_by_eid.get(eid)
            cancelled_at = (
                cancel_ts.isoformat()
                if cancel_ts is not None
                else (old_prior.get("cancelled_at") if old_prior else None)
            )
            if cancelled_at is not None:
                record["cancelled_at"] = cancelled_at
        records[eid] = record
        seen.add(eid)
        if not (cancelled or blocked) and _actual_superseding(event):
            referenced.update(ref for ref in refs if ref != eid)
    for eid in cancelled_ids:
        if eid in records and not records[eid].get("cancel_message"):
            cancel_ts = cancelled_at_by_eid.get(eid)
            cancelled_at = (
                cancel_ts.isoformat()
                if cancel_ts is not None
                else records[eid].get("cancelled_at")
            )
            updated_rec = {
                **records[eid],
                "state": "cancelled",
                "actions": dict(action_history(records[eid])),
                "inactive_since": records[eid].get("inactive_since") or now.isoformat(),
                "affected": [],
                "reasons": ["message explicitly referenced by cancellation"],
            }
            if cancelled_at is not None:
                updated_rec["cancelled_at"] = cancelled_at
            records[eid] = updated_rec
    quarantined_cancel_targets = {}
    for ids in quarantine_cancel_lineages:
        if not ids:
            continue
        cid = ids[0]
        bucket = quarantined_cancel_targets.setdefault(cid, set())
        for target in ids[1:]:
            if target != cid:
                bucket.add(target)
    for cid in quarantined_cancel_heads:
        quarantined_cancel_targets.setdefault(cid, set())
    for cid, targets in quarantined_cancel_targets.items():
        if not targets and cid not in records:
            continue
        seen.add(cid)
        old = records.get(cid)
        if _targetless_cancel(old):
            merged_targets = []
        else:
            old_uncertain = (old.get("uncertain_targets") or []) if old else []
            old_cap_targets = (
                [
                    "https://api.weather.gov/alerts/" + r[1]
                    for r in (old.get("cap_references") or [])
                    if isinstance(r, list) and len(r) == 3 and isinstance(r[1], str)
                ]
                if old
                else []
            )
            merged_targets = sorted({*old_uncertain, *old_cap_targets, *targets})
        if old is None:
            records[cid] = {
                "state": "cancelled",
                "actions": {},
                "affected": [],
                "lineage": [cid],
                "cancel_message": True,
                "cancellation_expired": False,
                "uncertain_targets": merged_targets,
                "reasons": ["quarantined cancellation evidence"],
                "inactive_since": now.isoformat(),
                "updated": now.isoformat(),
            }
        elif old.get("cancel_message"):
            old_digest = old.get("uncertain_targets_digest")
            is_benign_tombstone_replay = (
                old.get("cap_identity") is None
                and old.get("cap_references") is None
                and old.get("reasons") == ["quarantined cancellation evidence"]
                and isinstance(old.get("uncertain_targets"), list)
                and bool(targets)
                and (
                    targets_digest(targets) == old_digest
                    if isinstance(old_digest, str)
                    else (
                        bool(old["uncertain_targets"])
                        and targets == set(old["uncertain_targets"])
                    )
                )
            )
            updated_rec = {
                **old,
                "state": "cancelled",
                "actions": {},
                "affected": [],
                "lineage": old.get("lineage") or [cid],
                "cancel_message": True,
                "cancellation_expired": False,
                "uncertain_targets": merged_targets,
                "reasons": [
                    "quarantined cancellation evidence"
                    if is_benign_tombstone_replay
                    else "conflicting cancellation evidence"
                ],
                "inactive_since": old.get("inactive_since") or now.isoformat(),
                "updated": now.isoformat(),
            }
            if is_benign_tombstone_replay:
                updated_rec.pop("uncertain_targets_digest", None)
            elif isinstance(old.get("uncertain_targets_digest"), str):
                updated_rec["uncertain_targets_digest"] = targets_digest(merged_targets)
            records[cid] = updated_rec
        else:
            updated_rec = suspend_record(old, "quarantined", now)
            updated_rec["reasons"] = ["conflicting cancellation evidence"]
            if merged_targets or old.get("uncertain_targets") is not None:
                updated_rec["uncertain_targets"] = merged_targets
                if isinstance(old.get("uncertain_targets_digest"), str):
                    updated_rec["uncertain_targets_digest"] = targets_digest(
                        merged_targets
                    )
            records[cid] = updated_rec
    current_cancel_groups = {
        groups.get(source["id"]) for source in trusted_events if actual_cancel(source)
    } | {groups.get(cid) for ids in quarantine_cancel_lineages for cid in ids}
    current_cancel_targets = {
        ref
        for source in trusted_events
        if actual_cancel(source)
        for ref in source.get("references", [])
    } | {cid for ids in quarantine_cancel_lineages for cid in ids}
    uncertain_handled = set()
    for eid in uncertain_ids - cancelled_ids:
        if (
            eid in seen
            or eid not in records
            or records[eid].get("cancel_message")
            or (
                eid in continuing_uncertain_ids
                and records[eid].get("state") != "quarantined"
            )
        ):
            continue
        group_has_current_cancel = (
            groups.get(eid) in current_cancel_groups or eid in current_cancel_targets
        )
        record_unconfirmed = (
            effective_quarantine_all
            or (partial and not quarantine_lineages and not quarantine_cancel_lineages)
            or eid in quarantined_record_ids
        )
        if records[eid].get("state") == "active" or group_has_current_cancel:
            inactive_since = records[eid].get("inactive_since") or now.isoformat()
            records[eid] = suspend_record(records[eid], "quarantined", now)
            records[eid]["inactive_since"] = inactive_since
            records[eid]["reasons"] = ["cancellation scope uncertain"]
            uncertain_handled.add(eid)
        elif not record_unconfirmed and records[eid].get("state") in (
            "quarantined",
            "unconfirmed",
        ):
            inactive_since = records[eid].get("inactive_since") or now.isoformat()
            records[eid].update(
                state="ended_or_absent",
                inactive_since=inactive_since,
                reasons=["cancellation scope uncertain"],
                updated=now.isoformat(),
            )
            uncertain_handled.add(eid)
    ref_queue = list(referenced)
    ref_idx = 0
    while ref_idx < len(ref_queue):
        ref = ref_queue[ref_idx]
        ref_idx += 1
        if ref not in records or ref in seen or ref in uncertain_handled:
            continue
        ref_rec = records[ref]
        ref_state = ref_rec.get("state")
        ref_unconfirmed = (
            effective_quarantine_all
            or (partial and not quarantine_lineages and not quarantine_cancel_lineages)
            or ref in quarantined_record_ids
        )
        if (
            ref_state == "cancelled"
            or (ref_state == "quarantined" and ref_unconfirmed)
            or ref_rec.get("cancel_message") is True
            or ref in cancelled_ids
        ):
            continue
        ref_rec["state"] = "superseded"
        if ref in uncertain_ids or ref in quarantined_record_ids:
            continue
        for cap_ref in ref_rec.get("cap_references") or ():
            if (
                isinstance(cap_ref, list)
                and len(cap_ref) == 3
                and isinstance(cap_ref[1], str)
            ):
                parent_id = ALERT_URL_PREFIX + cap_ref[1]
                if parent_id != ref and parent_id not in referenced:
                    referenced.add(parent_id)
                    ref_queue.append(parent_id)
    for eid, record in records.items():
        if eid in seen or eid in uncertain_handled:
            continue
        record_unconfirmed = (
            effective_quarantine_all
            or (partial and not quarantine_lineages and not quarantine_cancel_lineages)
            or eid in quarantined_record_ids
        )
        if record.get("state") == "active":
            if record_unconfirmed:
                records[eid] = suspend_record(record, "unconfirmed", now)
            else:
                record.update(
                    state="ended_or_absent",
                    inactive_since=now.isoformat(),
                    updated=now.isoformat(),
                )
        elif not record_unconfirmed and record.get("state") in (
            "unconfirmed",
            "quarantined",
        ):
            since = (
                record.get("inactive_since")
                if semantic_state(record) in ("ineligible", "ended_or_absent")
                else now.isoformat()
            )
            record.update(
                state="ended_or_absent", inactive_since=since, updated=now.isoformat()
            )
    if activate and not effective_quarantine_all:
        for rid, rec in records.items():
            if (
                rec.get("state") != "cancelled"
                and rid not in cancelled_ids
                and (rid not in uncertain_ids or rid in continuing_uncertain_ids)
                and "cancellation scope uncertain" not in (rec.get("reasons") or ())
            ):
                group = groups.get(rid)
                rec["actions"] = {
                    fp: affected
                    for fp, affected in action_history(rec).items()
                    if (group, fp) in planned_in_poll
                }
    records = _bound_records(
        records,
        graph_events,
        groups,
        seen,
        planned_in_poll,
        now,
        plans=plans,
        quarantine_all=effective_quarantine_all,
        previous_ids=set(prior),
        evicted_out=evicted_out,
        outbox_ids=outbox_ids,
        outbox_fps=outbox_fps,
        outbox_blocked=outbox_blocked,
        prior_records=prior,
    )
    return records, plans
