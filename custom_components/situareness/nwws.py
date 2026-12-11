"""Optional credential-gated NWWS-OI WMO/AWIPS parser, backoff state, and comparator."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
import re
from statistics import median
import xml.etree.ElementTree as ET

MAX_STANZA_BYTES = 256 * 1024
MAX_TRACKED_ARRIVALS = 5000
VTEC_RE = re.compile(
    r"/([OTEX])\.([A-Z]{3})\.([A-Z0-9]{4})\.([A-Z]{2})\.([A-Z])\.([0-9]{4})\.([0-9]{6}T[0-9]{4}Z)-([0-9]{6}T[0-9]{4}Z|000000T0000Z)/"
)
DOCTYPES_RE = re.compile(r"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)


def extract_vtec(
    text_or_values: str | list[str] | tuple[str, ...] | None,
    limit: int | None = 50,
) -> list[dict]:
    """Extract bounded structured VTEC tuples from WMO text or CAP VTEC parameter values."""
    if isinstance(text_or_values, str):
        values = (text_or_values,)
    elif isinstance(text_or_values, (list, tuple)):
        values = text_or_values
    else:
        return []
    matches: list[dict] = []
    for raw in values:
        if not isinstance(raw, str):
            continue
        for m in VTEC_RE.finditer(raw):
            matches.append(
                {
                    "product_class": m.group(1),
                    "action": m.group(2),
                    "office": m.group(3),
                    "phenomena": m.group(4),
                    "significance": m.group(5),
                    "etn": m.group(6),
                    "begin_raw": m.group(7),
                    "end_raw": m.group(8),
                    "correlation_key": (
                        f"{m.group(3)}:{m.group(4)}:{m.group(5)}:{m.group(6)}"
                    ),
                }
            )
            if limit is not None and len(matches) >= limit:
                return matches
    return matches


def parse_wmo_awips_stanza(raw_xml: str | bytes, received_at: datetime) -> dict:
    """Parse an NWWS-OI <x xmlns='nwws-oi'> stanza safely without DTD/XXE expansion."""
    raw_bytes = raw_xml.encode("utf-8") if isinstance(raw_xml, str) else raw_xml
    if (
        not isinstance(raw_bytes, (bytes, bytearray))
        or len(raw_bytes) > MAX_STANZA_BYTES
    ):
        raise ValueError("NWWS-OI stanza exceeds maximum size bound")
    text_xml = raw_bytes.decode("utf-8", errors="strict")
    if DOCTYPES_RE.search(text_xml):
        raise ValueError("DTD and entity declarations are rejected in NWWS-OI stanzas")
    root = ET.fromstring(text_xml)
    if root.tag not in ("x", "{nwws-oi}x"):
        raise ValueError("Expected NWWS-OI <x> element")
    product_text = (root.text or "").strip()
    if not product_text:
        raise ValueError("NWWS-OI stanza contains empty WMO/AWIPS product body")

    cccc = (root.attrib.get("cccc") or "").strip().upper()
    ttaaii = (root.attrib.get("ttaaii") or "").strip().upper()
    awips_id = (
        (root.attrib.get("awips_id") or root.attrib.get("awipsid") or "")
        .strip()
        .upper()
    )
    stanza_id = (root.attrib.get("id") or "").strip()
    issue = (root.attrib.get("issue") or "").strip()
    if not cccc or not ttaaii or not stanza_id:
        raise ValueError("NWWS-OI stanza missing required WMO metadata attributes")

    vtec_matches = extract_vtec(product_text, limit=None)

    correlation_keys = list(dict.fromkeys(v["correlation_key"] for v in vtec_matches))
    if not correlation_keys:
        correlation_keys = [f"{cccc}:{awips_id or ttaaii}:{issue or stanza_id}"]

    return {
        "transport": "nwws_oi",
        "stanza_id": stanza_id,
        "cccc": cccc,
        "ttaaii": ttaaii,
        "awips_id": awips_id or None,
        "issue": issue or None,
        "received_at": received_at.isoformat(),
        "vtec": vtec_matches,
        "correlation_keys": correlation_keys,
        "has_cancel_vtec": any(v["action"] in ("CAN", "EXP") for v in vtec_matches),
        "cap_authoritative": False,
        "body": product_text,
    }


class NwwsConnectionState:
    """Track credentialed NWWS-OI stream status, backoff, and gap windows without erasing CAP state."""

    def __init__(
        self, enabled: bool = False, credentials_configured: bool = False
    ) -> None:
        self.enabled = bool(enabled)
        self.credentials_configured = bool(credentials_configured)
        self.status = "disabled"
        self.consecutive_failures = 0
        self.last_connected_at: str | None = None
        self.last_disconnected_at: str | None = None
        self.gap_windows: list[dict[str, str]] = []
        self._active_gap_start: str | None = None

    def mark_connected(self, now: datetime) -> None:
        if not self.enabled or not self.credentials_configured:
            raise ValueError(
                "NWWS-OI cannot connect without explicit enabled flag and credentials"
            )
        if self._active_gap_start is not None:
            self.gap_windows.append(
                {"started_at": self._active_gap_start, "ended_at": now.isoformat()}
            )
            if len(self.gap_windows) > 100:
                self.gap_windows = self.gap_windows[-100:]
            self._active_gap_start = None
        self.status = "connected"
        self.consecutive_failures = 0
        self.last_connected_at = now.isoformat()

    def mark_failure(self, now: datetime) -> int:
        if self._active_gap_start is None:
            self._active_gap_start = now.isoformat()
        self.status = "degraded"
        self.consecutive_failures += 1
        self.last_disconnected_at = now.isoformat()
        return self.next_backoff_seconds()

    def next_backoff_seconds(self) -> int:
        if self.consecutive_failures <= 0:
            return 0
        return int(min(300, 5 * (2 ** (self.consecutive_failures - 1))))

    def health_snapshot(self) -> dict:
        return {
            "enabled": self.enabled,
            "credentials_configured": self.credentials_configured,
            "status": self.status,
            "nwws_degraded": self.enabled and self.status == "degraded",
            "consecutive_failures": self.consecutive_failures,
            "next_backoff_seconds": self.next_backoff_seconds(),
            "last_connected_at": self.last_connected_at,
            "last_disconnected_at": self.last_disconnected_at,
            "gap_count": len(self.gap_windows),
        }


class TransportComparator:
    """Measure observed API-vs-NWWS arrivals without assuming latency superiority."""

    def __init__(self, max_entries: int = MAX_TRACKED_ARRIVALS) -> None:
        self.max_entries = max(1, int(max_entries))
        self._arrivals: OrderedDict[str, dict[str, datetime]] = OrderedDict()

    def record(
        self, correlation_key: str, transport: str, observed_at: datetime
    ) -> None:
        if transport not in ("api", "nwws"):
            raise ValueError(f"Unsupported transport: {transport}")
        if not isinstance(correlation_key, str) or not correlation_key:
            return
        bucket = self._arrivals.get(correlation_key)
        if bucket is None:
            bucket = {}
            self._arrivals[correlation_key] = bucket
            while len(self._arrivals) > self.max_entries:
                self._arrivals.popitem(last=False)
        else:
            self._arrivals.move_to_end(correlation_key)
        existing = bucket.get(transport)
        if existing is None or observed_at < existing:
            bucket[transport] = observed_at

    def summary(self) -> dict:
        api_first = 0
        nwws_first = 0
        tie = 0
        api_only: list[str] = []
        nwws_only: list[str] = []
        deltas_ms: list[float] = []
        for key, times in sorted(self._arrivals.items()):
            api_t = times.get("api")
            nwws_t = times.get("nwws")
            if api_t is not None and nwws_t is not None:
                delta_ms = (api_t - nwws_t).total_seconds() * 1000.0
                deltas_ms.append(delta_ms)
                if abs(delta_ms) < 1.0:
                    tie += 1
                elif nwws_t < api_t:
                    nwws_first += 1
                else:
                    api_first += 1
            elif api_t is not None:
                api_only.append(key)
            elif nwws_t is not None:
                nwws_only.append(key)
        return {
            "total_correlated": len(self._arrivals),
            "api_first": api_first,
            "nwws_first": nwws_first,
            "tie": tie,
            "api_only_count": len(api_only),
            "nwws_only_count": len(nwws_only),
            "missing_from_nwws": api_only,
            "missing_from_api": nwws_only,
            "median_api_minus_nwws_ms": round(median(deltas_ms), 2)
            if deltas_ms
            else None,
        }


def reconcile_cross_transport(
    api_events: list[dict],
    nwws_products: list[dict],
    existing_lineages: dict[str, dict] | None = None,
) -> dict[str, dict]:
    """Fold API CAP events and optional NWWS products into one incident lineage map.

    CAP/API remains authoritative for CAP cancellation and eligibility; NWWS sightings
    attach corroborating WMO evidence to the correlated lineage rather than inventing
    synthetic CAP cancellations from raw WMO text.
    """
    lineages: dict[str, dict] = {
        k: {
            **v,
            "cap_ids": list(v.get("cap_ids") or ()),
            "nwws_stanzas": list(v.get("nwws_stanzas") or ()),
            "seen_transports": list(v.get("seen_transports") or ()),
        }
        for k, v in (existing_lineages or {}).items()
    }
    for ev in api_events or ():
        corr_key = ev.get("correlation_key") or ev.get("id")
        if not corr_key:
            continue
        entry = lineages.setdefault(
            corr_key,
            {
                "correlation_key": corr_key,
                "cap_ids": [],
                "nwws_stanzas": [],
                "seen_transports": [],
                "state": ev.get("state", "active"),
            },
        )
        if ev.get("id") and ev["id"] not in entry["cap_ids"]:
            entry["cap_ids"].append(ev["id"])
        if "api" not in entry["seen_transports"]:
            entry["seen_transports"].append("api")
        if ev.get("message_type") == "Cancel" or ev.get("state") == "cancelled":
            entry["state"] = "cancelled"
        elif entry.get("state") != "cancelled" and ev.get("state"):
            entry["state"] = ev["state"]

    for prod in nwws_products or ():
        for corr_key in prod.get("correlation_keys") or ():
            entry = lineages.setdefault(
                corr_key,
                {
                    "correlation_key": corr_key,
                    "cap_ids": [],
                    "nwws_stanzas": [],
                    "seen_transports": [],
                    "state": "nwws_observed_only",
                },
            )
            sid = prod.get("stanza_id")
            if sid and sid not in entry["nwws_stanzas"]:
                entry["nwws_stanzas"].append(sid)
            if "nwws" not in entry["seen_transports"]:
                entry["seen_transports"].append("nwws")
    return lineages
