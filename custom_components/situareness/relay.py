"""HA-001: Authenticated Plane 2 raw CAP/SAME relay client and independent validator.

Accepts ONLY verbatim raw CAP XML (NWWS-OI/IPAWS), raw CAP GeoJSON features,
and 3-burst voted ``sameold`` NOAA SAME headers carrying ``originator`` or
``authorized_distributor`` provenance. Structurally rejects ``auto_stt``,
``osint_estimate``, ``secondary_aggregator``, scrapers, and any pre-computed
appliance alert verdicts.

Disabled by default (``appliance_url: None``). The native 60-second
``api.weather.gov`` HTTP poll backstop always remains active.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import math
import re
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

from .domain import MAX_ACCEPTANCE_AGE, matches, normalize, timestamp

DEFAULT_APPLIANCE_URL = None
RELAY_ENVELOPES_PATH = "/api/v1/ha/envelopes"
NATIVE_POLL_INTERVAL_SECONDS = 60
MAX_ENVELOPE_BYTES = 512 * 1024
MAX_ENVELOPES_PER_POLL = 500
MAX_DEDUP_ENTRIES = 5000
MIN_SAME_BURST_VOTES = 3

ALLOWED_PROVENANCE = frozenset({"originator", "authorized_distributor"})
REJECTED_PROVENANCE = frozenset(
    {"auto_stt", "osint_estimate", "secondary_aggregator", "scraper", "html_scrape"}
)
ALLOWED_ENVELOPE_KINDS = frozenset({"cap_xml", "cap_geojson", "same_header"})

# Canonical NOAA Weather Radio / EAS SAME header:
# ZCZC-ORG-EEE-PSSCCC[-PSSCCC...]+TTTT-JJJHHMM-LLLLLLLL-
_SAME_HEADER_RE = re.compile(
    r"^ZCZC-(?P<org>[A-Z]{3})-(?P<eee>[A-Z0-9]{3})-"
    r"(?P<fips>[0-9]{6}(?:-[0-9]{6})*)\+(?P<duration>[0-9]{4})-"
    r"(?P<issued>[0-9]{7})-(?P<callsign>[A-Za-z0-9/ ]{8})-$"
)
_SAME_ALLOWED_ORGS = frozenset({"WXR", "CIV", "PEP", "EAN"})
_SAME_TEST_EVENTS = frozenset({"RWT", "RMT", "DMO", "NPT", "NMN"})
_XXE_TOKENS = ("<!DOCTYPE", "<!ENTITY", "SYSTEM ", "PUBLIC ")
_CAP_TOKEN_RE = re.compile(r"^[\x21-\x7e]+$")


def relay_enabled(config: dict | None) -> bool:
    """Return True only when an explicit appliance_url is configured."""
    if not isinstance(config, dict):
        return False
    url = config.get("appliance_url")
    return isinstance(url, str) and bool(url.strip())


def native_poll_backstop_active(_config: dict | None = None) -> bool:
    """The native 60s api.weather.gov HTTP poll backstop is always active."""
    return True


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _child_text(elem: ET.Element, name: str) -> str | None:
    for child in elem:
        if _strip_ns(child.tag) == name and child.text is not None:
            text = child.text.strip()
            if text:
                return text
    return None


def _parse_cap_polygon(text: str) -> list[list[float]] | None:
    """Convert CAP 'lat,lon lat,lon ...' polygon text to a GeoJSON [lon, lat] ring."""
    ring: list[list[float]] = []
    for pair in text.strip().split():
        parts = pair.split(",")
        if len(parts) != 2:
            return None
        try:
            lat = float(parts[0])
            lon = float(parts[1])
        except ValueError:
            return None
        if (
            not math.isfinite(lat)
            or not math.isfinite(lon)
            or not -90.0 <= lat <= 90.0
            or not -180.0 <= lon <= 180.0
        ):
            return None
        ring.append([lon, lat])
    if len(ring) < 4:
        return None
    if ring[0] != ring[-1]:
        ring.append(ring[0])
    return ring


def _parse_cap_references(raw: str | None) -> list[str]:
    if not raw:
        return []
    refs: list[str] = []
    for token in raw.split():
        parts = token.split(",")
        if len(parts) != 3:
            continue
        sender, identifier, sent = parts
        if (
            sender
            and identifier
            and timestamp(sent) is not None
            and _CAP_TOKEN_RE.fullmatch(sender)
            and _CAP_TOKEN_RE.fullmatch(identifier)
        ):
            refs.append(f"https://api.weather.gov/alerts/{identifier}")
    return refs


def parse_cap_xml(raw_xml: str) -> dict:
    """Parse verbatim OASIS CAP v1.2 XML into a normalized event dictionary.

    Rejects DOCTYPE/ENTITY declarations, oversized XML, and malformed CAP fields.
    """
    if not isinstance(raw_xml, str) or not raw_xml.strip():
        raise ValueError("CAP XML payload must be a non-empty string")
    encoded = raw_xml.encode("utf-8")
    if len(encoded) > MAX_ENVELOPE_BYTES:
        raise ValueError("CAP XML payload exceeds size limit")
    upper = raw_xml.upper()
    if any(token in upper for token in _XXE_TOKENS):
        raise ValueError("CAP XML must not contain DOCTYPE or ENTITY declarations")
    try:
        root = ET.fromstring(raw_xml)
    except ET.ParseError as exc:
        raise ValueError(f"malformed CAP XML: {exc}") from exc
    if _strip_ns(root.tag) != "alert":
        raise ValueError("CAP XML root element must be <alert>")

    identifier = _child_text(root, "identifier")
    sender = _child_text(root, "sender")
    sent = _child_text(root, "sent")
    status = _child_text(root, "status")
    msg_type = _child_text(root, "msgType")
    if not all((identifier, sender, sent, status, msg_type)):
        raise ValueError("CAP XML missing required alert identity fields")
    assert identifier is not None and sender is not None and sent is not None
    if timestamp(sent) is None:
        raise ValueError("CAP XML sent timestamp is invalid")

    info = next((c for c in root if _strip_ns(c.tag) == "info"), None)
    if info is None:
        raise ValueError("CAP XML missing <info> block")

    event_name = _child_text(info, "event") or ""
    urgency = _child_text(info, "urgency") or ""
    severity = _child_text(info, "severity") or ""
    certainty = _child_text(info, "certainty") or ""
    effective = _child_text(info, "effective") or sent
    onset = _child_text(info, "onset") or effective
    expires = _child_text(info, "expires")
    instruction = _child_text(info, "instruction") or ""

    polygons: list[list[list[list[float]]]] = []
    geocodes: dict[str, list[str]] = {}
    for area in info:
        if _strip_ns(area.tag) != "area":
            continue
        for child in area:
            tag = _strip_ns(child.tag)
            if tag == "polygon" and child.text:
                ring = _parse_cap_polygon(child.text)
                if ring is not None:
                    polygons.append([ring])
            elif tag == "geocode":
                vname = _child_text(child, "valueName")
                val = _child_text(child, "value")
                if vname and val:
                    geocodes.setdefault(vname, []).append(val)

    geometry: dict | None = None
    if len(polygons) == 1:
        geometry = {"type": "Polygon", "coordinates": polygons[0]}
    elif len(polygons) > 1:
        geometry = {"type": "MultiPolygon", "coordinates": polygons}

    return {
        "id": f"https://api.weather.gov/alerts/{identifier}",
        "identifier": identifier,
        "sender": sender,
        "sent": sent,
        "status": status,
        "message_type": msg_type,
        "event": event_name,
        "urgency": urgency,
        "severity": severity,
        "certainty": certainty,
        "effective": effective,
        "onset": onset,
        "expires": expires,
        "ends": expires,
        "instruction": instruction,
        "references": _parse_cap_references(_child_text(root, "references")),
        "geometry": geometry,
        "geocodes": geocodes,
        "source_kind": "cap_xml",
    }


def parse_same_header(header: str, *, burst_votes: int, received_at: str) -> dict:
    """Parse and validate a 3-burst voted ``sameold`` NOAA SAME header."""
    if isinstance(burst_votes, bool) or not isinstance(burst_votes, int):
        raise ValueError("burst_votes must be an integer")
    if burst_votes < MIN_SAME_BURST_VOTES:
        raise ValueError(
            f"SAME header requires at least {MIN_SAME_BURST_VOTES} burst votes"
        )
    if not isinstance(header, str):
        raise ValueError("SAME header must be a string")
    cleaned = header.strip()
    match = _SAME_HEADER_RE.fullmatch(cleaned)
    if not match:
        raise ValueError("invalid NOAA SAME header grammar")
    org = match.group("org")
    if org not in _SAME_ALLOWED_ORGS:
        raise ValueError(f"unrecognized SAME originator: {org}")
    sent_ts = timestamp(received_at)
    if sent_ts is None:
        raise ValueError("invalid SAME received_at timestamp")
    eee = match.group("eee")
    fips_codes = [code for code in match.group("fips").split("-") if code]
    if not fips_codes or len(fips_codes) > 31:
        raise ValueError("invalid SAME FIPS code count")
    callsign = match.group("callsign").strip()
    issued = match.group("issued")
    duration_raw = match.group("duration")
    hours = int(duration_raw[:2])
    minutes = int(duration_raw[2:])
    if minutes >= 60:
        raise ValueError("invalid SAME duration")
    identifier = f"same:{org}:{eee}:{issued}:{callsign or 'UNKNOWN'}"
    return {
        "id": f"urn:situareness:same:{identifier}",
        "identifier": identifier,
        "sender": f"same.{org.lower()}.noaa.gov",
        "sent": sent_ts.isoformat(),
        "status": "Test" if eee in _SAME_TEST_EVENTS else "Actual",
        "message_type": "Alert",
        "event_code": eee,
        "originator": org,
        "fips_codes": fips_codes,
        "duration_minutes": hours * 60 + minutes,
        "callsign": callsign,
        "burst_votes": burst_votes,
        "raw_header": cleaned,
        "source_kind": "same_header",
    }


def dedup_key(event: dict) -> tuple[str, str, str]:
    """Return the canonical CAP/SAME deduplication tuple (sender, identifier, sent)."""
    sender = str(event.get("sender") or "")
    identifier = str(event.get("identifier") or event.get("id") or "")
    sent_ts = timestamp(event.get("sent"))
    sent_norm = (
        sent_ts.isoformat() if sent_ts is not None else str(event.get("sent") or "")
    )
    return (sender, identifier, sent_norm)


def _validate_footprint(event: dict, config: dict) -> list[str]:
    """Independently match household locations without trusting appliance verdicts."""
    locations = config.get("locations") if isinstance(config, dict) else {}
    if not isinstance(locations, dict):
        return []
    matched: list[str] = []
    if event.get("source_kind") == "same_header":
        event_fips = set(event.get("fips_codes") or ())
        for loc_id, loc in locations.items():
            if not isinstance(loc, dict):
                continue
            codes = loc.get("same_codes")
            if isinstance(codes, list) and any(
                isinstance(code, str) and code in event_fips for code in codes
            ):
                matched.append(loc_id)
        return sorted(matched)

    geometry = event.get("geometry")
    if not isinstance(geometry, dict):
        return []
    for loc_id, loc in locations.items():
        if not isinstance(loc, dict):
            continue
        point = loc.get("point")
        if point is not None and matches(point, geometry):
            matched.append(loc_id)
    return sorted(matched)


def parse_relay_envelope(
    envelope: dict,
    config: dict,
    *,
    now: datetime | None = None,
) -> dict:
    """Validate one relay envelope and return an independently verified event.

    Raises ``ValueError`` for disallowed provenance, unsupported kinds,
    unverified footprints, stale/future timestamps, or malformed payloads.
    """
    if not isinstance(envelope, dict):
        raise ValueError("relay envelope must be an object")
    provenance = envelope.get("provenance")
    if provenance in REJECTED_PROVENANCE or provenance not in ALLOWED_PROVENANCE:
        raise ValueError(f"disallowed relay provenance: {provenance!r}")
    kind = envelope.get("kind")
    if kind not in ALLOWED_ENVELOPE_KINDS:
        raise ValueError(f"unsupported relay envelope kind: {kind!r}")

    check_now = now or datetime.now(timezone.utc)
    if kind == "cap_xml":
        raw_xml = envelope.get("raw_xml")
        event = parse_cap_xml(raw_xml)
    elif kind == "cap_geojson":
        feature = envelope.get("feature")
        if not isinstance(feature, dict):
            raise ValueError("cap_geojson envelope requires a feature object")
        event = normalize(feature)
        event["source_kind"] = "cap_geojson"
    else:
        event = parse_same_header(
            envelope.get("header", ""),
            burst_votes=envelope.get("burst_votes", 0),
            received_at=envelope.get("received_at", ""),
        )

    sent_ts = timestamp(event.get("sent"))
    if sent_ts is None:
        raise ValueError("relay event missing valid sent timestamp")
    if sent_ts > check_now + timedelta(minutes=5):
        raise ValueError("relay event sent timestamp is too far in the future")
    if check_now - sent_ts > MAX_ACCEPTANCE_AGE:
        raise ValueError("relay event exceeds 7-day acceptance age")

    # Never trust appliance-computed affected locations; always recompute locally.
    event["affected"] = _validate_footprint(event, config)
    event["provenance"] = provenance
    event["dedup_key"] = dedup_key(event)
    return event


class RelayDeduplicator:
    """Bounded deduplicator keyed by (sender, identifier, sent)."""

    def __init__(self, max_entries: int = MAX_DEDUP_ENTRIES) -> None:
        self._max_entries = max(1, int(max_entries))
        self._seen: dict[tuple[str, str, str], datetime] = {}

    def seen_or_record(self, event: dict, *, now: datetime | None = None) -> bool:
        """Return True if already seen; otherwise record and return False."""
        key = dedup_key(event)
        if key in self._seen:
            return True
        if len(self._seen) >= self._max_entries:
            oldest_key = next(iter(self._seen))
            del self._seen[oldest_key]
        self._seen[key] = now or datetime.now(timezone.utc)
        return False

    def __len__(self) -> int:
        return len(self._seen)


def ingest_relay_batch(
    envelopes: list[dict],
    config: dict,
    *,
    deduplicator: RelayDeduplicator | None = None,
    now: datetime | None = None,
) -> dict:
    """Parse, validate, and deduplicate a batch of relay envelopes."""
    if not isinstance(envelopes, list):
        raise ValueError("envelopes must be a list")
    dedup = deduplicator if deduplicator is not None else RelayDeduplicator()
    accepted: list[dict] = []
    rejected: list[dict] = []
    duplicates = 0
    for idx, envelope in enumerate(envelopes[:MAX_ENVELOPES_PER_POLL]):
        try:
            event = parse_relay_envelope(envelope, config, now=now)
        except ValueError as exc:
            rejected.append({"index": idx, "reason": str(exc)})
            continue
        if dedup.seen_or_record(event, now=now):
            duplicates += 1
            continue
        accepted.append(event)
    return {
        "accepted": accepted,
        "rejected": rejected,
        "duplicates": duplicates,
        "native_poll_backstop_active": native_poll_backstop_active(config),
    }


def _validate_appliance_url(appliance_url: str) -> str:
    parsed = urlparse(appliance_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("appliance_url must be a valid http(s) URL")
    return appliance_url.strip().rstrip("/")


async def fetch_relay_envelopes(
    session,
    config: dict,
    *,
    bearer_token: str | None = None,
    deduplicator: RelayDeduplicator | None = None,
    now: datetime | None = None,
    timeout: float = 10.0,
) -> dict:
    """Fetch and validate envelopes from the optional LAN appliance relay.

    When ``appliance_url`` is ``None`` (default), performs no network I/O and
    returns an empty result with ``relay_enabled=False`` while keeping the
    native 60s NWS HTTP poll backstop active.
    """
    if not relay_enabled(config):
        return {
            "relay_enabled": False,
            "accepted": [],
            "rejected": [],
            "duplicates": 0,
            "error": None,
            "native_poll_backstop_active": True,
        }
    token = bearer_token if bearer_token is not None else config.get("appliance_token")
    if not isinstance(token, str) or not token.strip():
        return {
            "relay_enabled": True,
            "accepted": [],
            "rejected": [],
            "duplicates": 0,
            "error": "missing_bearer_token",
            "native_poll_backstop_active": True,
        }
    try:
        base_url = _validate_appliance_url(config["appliance_url"])
    except ValueError as exc:
        return {
            "relay_enabled": True,
            "accepted": [],
            "rejected": [],
            "duplicates": 0,
            "error": str(exc),
            "native_poll_backstop_active": True,
        }
    url = f"{base_url}{RELAY_ENVELOPES_PATH}"
    headers = {
        "Authorization": f"Bearer {token.strip()}",
        "Accept": "application/json",
    }
    try:
        async with asyncio.timeout(timeout):
            async with session.get(url, headers=headers) as resp:
                if getattr(resp, "status", 0) != 200:
                    return {
                        "relay_enabled": True,
                        "accepted": [],
                        "rejected": [],
                        "duplicates": 0,
                        "error": f"http_{getattr(resp, 'status', 0)}",
                        "native_poll_backstop_active": True,
                    }
                raw = await resp.read()
        if len(raw) > MAX_ENVELOPE_BYTES * 4:
            raise ValueError("relay response exceeds size budget")
        payload = json.loads(raw.decode("utf-8"))
        envelopes = payload.get("envelopes") if isinstance(payload, dict) else None
        if not isinstance(envelopes, list):
            raise ValueError("relay response missing envelopes list")
        result = ingest_relay_batch(
            envelopes, config, deduplicator=deduplicator, now=now
        )
        return {
            "relay_enabled": True,
            **result,
            "error": None,
        }
    except Exception as exc:
        return {
            "relay_enabled": True,
            "accepted": [],
            "rejected": [],
            "duplicates": 0,
            "error": str(exc) or type(exc).__name__,
            "native_poll_backstop_active": True,
        }
