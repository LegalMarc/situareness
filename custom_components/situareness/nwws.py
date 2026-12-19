"""HA-003: Opt-in NWWS-OI WMO/CAP parser, official zone-geometry validator, and arrival delta metrics.

Disabled by default (``nwws_enabled: False``). Authorized enrollment only.
Zone-only alerts cannot qualify unless the zone geometry carries verified
official provenance, an official NWS/NOAA HTTPS source URL, and passes
freshness validation.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from statistics import median
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

from .domain import MAX_ACCEPTANCE_AGE, matches, timestamp
from .relay import ALLOWED_PROVENANCE, parse_cap_xml

DEFAULT_NWWS_ENABLED = False
DEFAULT_ZONE_MAX_AGE_DAYS = 30
MAX_DELTA_ENTRIES = 500

# WMO abbreviated heading line: TTAAII CCCC DDHHMM [BBB]
_WMO_HEADER_RE = re.compile(
    r"^(?P<ttaaii>[A-Z]{4}[0-9]{2})\s+(?P<cccc>[A-Z]{4})\s+"
    r"(?P<ddhhmm>[0-9]{6})(?:\s+(?P<bbb>[A-Z]{3}))?$"
)
_ZONE_ID_RE = re.compile(r"^[A-Z]{2}[ZC][0-9]{3}$")
_OFFICIAL_HOSTS = ("weather.gov", "noaa.gov")
_XXE_TOKENS = ("<!DOCTYPE", "<!ENTITY", "SYSTEM ", "PUBLIC ")


def nwws_enabled(config: dict | None) -> bool:
    """Return True only when NWWS-OI ingestion is explicitly opted in."""
    return isinstance(config, dict) and config.get("nwws_enabled") is True


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[1] if "}" in tag else tag


def parse_nwws_product(
    raw_product: str,
    *,
    provenance: str = "originator",
    now: datetime | None = None,
) -> dict:
    """Parse an NWWS-OI XMPP stanza or WMO-headed CAP XML product.

    Enforces ``originator``/``authorized_distributor`` provenance and
    7-day/+5-minute CAP freshness bounds.
    """
    if provenance not in ALLOWED_PROVENANCE:
        raise ValueError(f"disallowed NWWS-OI provenance: {provenance!r}")
    if not isinstance(raw_product, str) or not raw_product.strip():
        raise ValueError("NWWS-OI product must be a non-empty string")
    upper = raw_product.upper()
    if any(token in upper for token in _XXE_TOKENS):
        raise ValueError("NWWS-OI payload must not contain DOCTYPE or ENTITY")

    text = raw_product.strip()
    wmo_meta: dict[str, str | None] = {
        "ttaaii": None,
        "cccc": None,
        "ddhhmm": None,
        "awipsid": None,
        "issue": None,
        "stanza_id": None,
    }
    cap_xml = text

    if (
        text.startswith("<")
        and "<alert" in text
        and not text.lstrip().startswith("<alert")
    ):
        # Attempt NWWS-OI XMPP <x xmlns="nwws-oi" ...> wrapper extraction.
        try:
            wrapper = ET.fromstring(text)
        except ET.ParseError as exc:
            raise ValueError(f"malformed NWWS-OI stanza XML: {exc}") from exc
        if _strip_ns(wrapper.tag) == "x":
            wmo_meta["ttaaii"] = wrapper.attrib.get("ttaaii")
            wmo_meta["cccc"] = wrapper.attrib.get("cccc")
            wmo_meta["awipsid"] = wrapper.attrib.get("awipsid")
            wmo_meta["issue"] = wrapper.attrib.get("issue")
            wmo_meta["stanza_id"] = wrapper.attrib.get("id")
            inner = (wrapper.text or "").strip()
            if inner:
                cap_xml = inner
            else:
                alert_child = next(
                    (c for c in wrapper if _strip_ns(c.tag) == "alert"), None
                )
                if alert_child is None:
                    raise ValueError("NWWS-OI stanza missing CAP <alert> payload")
                cap_xml = ET.tostring(alert_child, encoding="unicode")

    if not cap_xml.lstrip().startswith("<"):
        lines = cap_xml.splitlines()
        wmo_match = _WMO_HEADER_RE.fullmatch(lines[0].strip()) if lines else None
        if not wmo_match:
            raise ValueError("invalid WMO header on NWWS-OI product")
        wmo_meta["ttaaii"] = wmo_match.group("ttaaii")
        wmo_meta["cccc"] = wmo_match.group("cccc")
        wmo_meta["ddhhmm"] = wmo_match.group("ddhhmm")
        xml_start = cap_xml.find("<")
        if xml_start < 0:
            raise ValueError("WMO product missing embedded CAP XML")
        cap_xml = cap_xml[xml_start:].strip()

    event = parse_cap_xml(cap_xml)
    check_now = now or datetime.now(timezone.utc)
    sent_ts = timestamp(event.get("sent"))
    if sent_ts is None:
        raise ValueError("NWWS-OI CAP product missing valid sent timestamp")
    if sent_ts > check_now + timedelta(minutes=5):
        raise ValueError("NWWS-OI CAP product sent timestamp is in the future")
    if check_now - sent_ts > MAX_ACCEPTANCE_AGE:
        raise ValueError("NWWS-OI CAP product exceeds 7-day freshness bound")

    event["transport"] = "nwws_oi"
    event["provenance"] = provenance
    event["wmo"] = wmo_meta
    return event


def _is_official_nws_url(url: str) -> bool:
    if not isinstance(url, str):
        return False
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    return any(
        host == suffix or host.endswith(f".{suffix}") for suffix in _OFFICIAL_HOSTS
    )


def validate_zone_geometry(
    zone_record: dict,
    *,
    now: datetime | None = None,
    max_age_days: int = DEFAULT_ZONE_MAX_AGE_DAYS,
) -> dict:
    """Validate an official NWS forecast/county zone geometry record.

    Checks zone ID format (e.g. ``NYZ072``, ``DCZ001``), official provenance,
    official ``weather.gov``/``noaa.gov`` HTTPS source URL, freshness window,
    and Polygon/MultiPolygon geometry structure.
    """
    reasons: list[str] = []
    if not isinstance(zone_record, dict):
        return {
            "valid": False,
            "zone_id": None,
            "reasons": ["zone record must be an object"],
        }

    zone_id = zone_record.get("zone_id")
    if not isinstance(zone_id, str) or not _ZONE_ID_RE.fullmatch(zone_id):
        reasons.append("invalid zone_id format")

    provenance = zone_record.get("provenance")
    if provenance not in ALLOWED_PROVENANCE:
        reasons.append("unverified zone geometry provenance")

    source_url = zone_record.get("source_url")
    if not _is_official_nws_url(source_url or ""):
        reasons.append(
            "zone geometry source_url must be official HTTPS weather.gov/noaa.gov"
        )

    updated_ts = timestamp(
        zone_record.get("updated_at") or zone_record.get("issued_at")
    )
    check_now = now or datetime.now(timezone.utc)
    if updated_ts is None:
        reasons.append("missing or invalid zone geometry timestamp")
    elif updated_ts > check_now + timedelta(minutes=5):
        reasons.append("zone geometry timestamp is in the future")
    elif check_now - updated_ts > timedelta(days=max_age_days):
        reasons.append("zone geometry exceeds freshness bound")

    geometry = zone_record.get("geometry")
    if not isinstance(geometry, dict) or geometry.get("type") not in (
        "Polygon",
        "MultiPolygon",
    ):
        reasons.append("zone geometry must be Polygon or MultiPolygon")
    elif (
        not isinstance(geometry.get("coordinates"), list) or not geometry["coordinates"]
    ):
        reasons.append("zone geometry coordinates are empty")

    return {
        "valid": not reasons,
        "zone_id": zone_id if isinstance(zone_id, str) else None,
        "reasons": reasons,
    }


def match_point_in_verified_zone(
    point: list[float],
    zone_record: dict,
    *,
    now: datetime | None = None,
    max_age_days: int = DEFAULT_ZONE_MAX_AGE_DAYS,
) -> dict:
    """Match a household point against a zone only if official geometry validation passes."""
    validation = validate_zone_geometry(zone_record, now=now, max_age_days=max_age_days)
    if not validation["valid"]:
        return {
            "matched": False,
            "verified": False,
            "zone_id": validation["zone_id"],
            "reasons": validation["reasons"],
        }
    hit = matches(point, zone_record["geometry"])
    return {
        "matched": bool(hit),
        "verified": True,
        "zone_id": validation["zone_id"],
        "reasons": [] if hit else ["point outside verified zone geometry"],
    }


class ArrivalDeltaTracker:
    """Track NWS API vs. NWWS-OI stream arrival deltas for S3 comparison."""

    def __init__(self, max_entries: int = MAX_DELTA_ENTRIES) -> None:
        self._max_entries = max(1, int(max_entries))
        self._records: dict[str, dict[str, datetime]] = {}

    def _ensure_slot(self, identifier: str) -> dict[str, datetime]:
        if identifier not in self._records and len(self._records) >= self._max_entries:
            oldest = next(iter(self._records))
            del self._records[oldest]
        return self._records.setdefault(identifier, {})

    def record_nwws(self, identifier: str, seen_at: datetime) -> float | None:
        """Record NWWS-OI arrival time; return (api - nwws) seconds if API already seen."""
        slot = self._ensure_slot(identifier)
        slot.setdefault("nwws", seen_at)
        return self.delta_seconds(identifier)

    def record_api(self, identifier: str, seen_at: datetime) -> float | None:
        """Record NWS API arrival time; return (api - nwws) seconds if NWWS already seen."""
        slot = self._ensure_slot(identifier)
        slot.setdefault("api", seen_at)
        return self.delta_seconds(identifier)

    def delta_seconds(self, identifier: str) -> float | None:
        """Positive delta means NWWS-OI arrived ahead of the NWS HTTP API poll."""
        slot = self._records.get(identifier)
        if not slot or "nwws" not in slot or "api" not in slot:
            return None
        return (slot["api"] - slot["nwws"]).total_seconds()

    def summary(self) -> dict:
        """Return bounded aggregate API-vs-stream arrival delta metrics."""
        deltas = [
            (slot["api"] - slot["nwws"]).total_seconds()
            for slot in self._records.values()
            if "nwws" in slot and "api" in slot
        ]
        if not deltas:
            return {
                "tracked_count": len(self._records),
                "matched_count": 0,
                "median_delta_seconds": None,
                "min_delta_seconds": None,
                "max_delta_seconds": None,
                "nwws_faster_count": 0,
            }
        return {
            "tracked_count": len(self._records),
            "matched_count": len(deltas),
            "median_delta_seconds": round(float(median(deltas)), 3),
            "min_delta_seconds": round(float(min(deltas)), 3),
            "max_delta_seconds": round(float(max(deltas)), 3),
            "nwws_faster_count": sum(1 for d in deltas if d > 0),
        }
