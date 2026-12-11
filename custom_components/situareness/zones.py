"""Official NWS zone-geometry resolution with provenance and bounded TTL."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Mapping
from datetime import datetime, timedelta
import json

from .domain import matches, timestamp, valid_zone_url

ALLOWED_ZONE_TYPES = frozenset({"forecast", "fire", "coastal", "offshore", "public"})
DEFAULT_ZONE_TTL = timedelta(hours=24)
MAX_ZONE_BYTES = 4 * 1024 * 1024
MAX_CACHED_ZONES = 256
ZONE_FETCH_TIMEOUT_SECONDS = 15


def _valid_polygon_geometry(geometry) -> bool:
    if not isinstance(geometry, dict):
        return False
    kind = geometry.get("type")
    coords = geometry.get("coordinates")
    if kind not in ("Polygon", "MultiPolygon") or not isinstance(coords, list):
        return False
    polygons = [coords] if kind == "Polygon" else coords
    if not polygons:
        return False
    for poly in polygons:
        if not isinstance(poly, list) or not poly:
            return False
        for ring in poly:
            if not isinstance(ring, list) or len(ring) < 4 or ring[0] != ring[-1]:
                return False
            for coord in ring:
                if not isinstance(coord, list) or len(coord) < 2:
                    return False
                x, y = coord[:2]
                if (
                    isinstance(x, bool)
                    or isinstance(y, bool)
                    or not isinstance(x, (int, float))
                    or not isinstance(y, (int, float))
                    or not (-180 <= x <= 180 and -90 <= y <= 90)
                ):
                    return False
    return True


def _decode_zone_json(raw_bytes: bytes) -> dict:
    """Decode UTF-8 zone GeoJSON bytes into a JSON object."""
    return json.loads(raw_bytes.decode("utf-8"))


def is_zone_fresh(
    record: dict | None,
    now: datetime,
    ttl: timedelta = DEFAULT_ZONE_TTL,
) -> bool:
    """Return True only when an official non-county zone record is verified and fresh."""
    if not isinstance(record, dict):
        return False
    parsed = valid_zone_url(record.get("zone_url"))
    if parsed is None:
        return False
    _, zone_type, zone_id = parsed
    if (
        zone_type not in ALLOWED_ZONE_TYPES
        or record.get("zone_type") != zone_type
        or record.get("zone_id") != zone_id
        or record.get("source") != "api.weather.gov"
    ):
        return False
    if not _valid_polygon_geometry(record.get("geometry")):
        return False
    fetched = (
        record["fetched_at"]
        if isinstance(record.get("fetched_at"), datetime)
        else timestamp(record.get("fetched_at"))
    )
    if fetched is None or fetched > now + timedelta(minutes=5) or now - fetched > ttl:
        return False
    if record.get("effective_date") is not None:
        eff = (
            record["effective_date"]
            if isinstance(record["effective_date"], datetime)
            else timestamp(record["effective_date"])
        )
        if eff is None or eff > now:
            return False
    if record.get("expiration_date") is not None:
        exp = (
            record["expiration_date"]
            if isinstance(record["expiration_date"], datetime)
            else timestamp(record["expiration_date"])
        )
        if exp is None or exp <= now:
            return False
    return True


class ZoneGeometryCache:
    """Bounded LRU store of provenance-tagged NWS zone geometries."""

    def __init__(
        self,
        max_entries: int = MAX_CACHED_ZONES,
        ttl: timedelta = DEFAULT_ZONE_TTL,
    ) -> None:
        self.max_entries = max(1, int(max_entries))
        self.ttl = ttl
        self._entries: OrderedDict[str, dict] = OrderedDict()

    def get_fresh(self, zone_url: str, now: datetime) -> dict | None:
        parsed = valid_zone_url(zone_url)
        if parsed is None:
            return None
        clean_url = parsed[0]
        record = self._entries.get(clean_url)
        if record is None or not is_zone_fresh(record, now, self.ttl):
            return None
        self._entries.move_to_end(clean_url)
        return record

    def get_stale(self, zone_url: str) -> dict | None:
        """Return a cached zone record even when expired so callers can read its ETag."""
        parsed = valid_zone_url(zone_url)
        if parsed is None:
            return None
        return self._entries.get(parsed[0])

    def refresh_ttl(
        self, zone_url: str, now: datetime, etag: str | None = None
    ) -> dict | None:
        """Refresh fetched_at and optional ETag on 304 Not Modified; fail closed if expired."""
        parsed = valid_zone_url(zone_url)
        if parsed is None:
            return None
        clean_url = parsed[0]
        existing = self._entries.get(clean_url)
        if existing is None:
            return None
        updated = {**existing, "fetched_at": now.isoformat()}
        if isinstance(etag, str) and etag.strip():
            updated["etag"] = etag.strip()[:200]
        if not is_zone_fresh(updated, now, self.ttl):
            self._entries.pop(clean_url, None)
            return None
        self._entries[clean_url] = updated
        self._entries.move_to_end(clean_url)
        return updated

    def put(self, record: dict, now: datetime) -> bool:
        if not is_zone_fresh(record, now, self.ttl):
            return False
        key = record["zone_url"]
        self._entries[key] = record
        self._entries.move_to_end(key)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        return True

    def invalidate(self, zone_url: str) -> bool:
        return self._entries.pop(zone_url, None) is not None

    def resolve_alert_zones(
        self, affected_zones: list[str] | tuple[str, ...], now: datetime
    ) -> tuple[list[dict], list[str]]:
        fresh: list[dict] = []
        missing: list[str] = []
        for raw_url in affected_zones or ():
            parsed = valid_zone_url(raw_url)
            if parsed is None:
                continue
            cached = self.get_fresh(parsed[0], now)
            if cached is not None:
                fresh.append(cached)
            else:
                missing.append(parsed[0])
        return fresh, missing

    def __len__(self) -> int:
        return len(self._entries)


async def fetch_zone_geometry(
    session,
    zone_url: str,
    now: datetime,
    etag: str | None = None,
) -> dict:
    """Fetch and validate an official non-county NWS zone geometry without redirects."""
    parsed = valid_zone_url(zone_url)
    if parsed is None:
        raise ValueError("Invalid or non-eligible NWS zone URL")
    clean_url, zone_type, zone_id = parsed
    headers = {"Accept": "application/geo+json"}
    if isinstance(etag, str) and etag.strip():
        headers["If-None-Match"] = etag.strip()[:200]
    async with asyncio.timeout(ZONE_FETCH_TIMEOUT_SECONDS):
        async with session.get(
            clean_url,
            headers=headers,
            allow_redirects=False,
        ) as response:
            resp_headers = getattr(response, "headers", None)
            raw_etag = (
                resp_headers.get("ETag") or resp_headers.get("etag")
                if isinstance(resp_headers, Mapping)
                else None
            )
            resp_etag = (
                raw_etag.strip()[:200]
                if isinstance(raw_etag, str) and raw_etag.strip()
                else None
            )
            if response.status == 304:
                return {
                    "not_modified": True,
                    "zone_url": clean_url,
                    "zone_type": zone_type,
                    "zone_id": zone_id,
                    "source": "api.weather.gov",
                    "fetched_at": now.isoformat(),
                    "etag": resp_etag
                    or (
                        etag.strip()[:200]
                        if isinstance(etag, str) and etag.strip()
                        else None
                    ),
                }
            if response.status != 200:
                raise ValueError(f"NWS zone endpoint returned HTTP {response.status}")
            chunks = []
            total = 0
            async for chunk in response.content.iter_chunked(65536):
                total += len(chunk)
                if total > MAX_ZONE_BYTES:
                    raise ValueError("NWS zone geometry exceeded size bound")
                chunks.append(chunk)
    data = await asyncio.to_thread(_decode_zone_json, b"".join(chunks))
    if not isinstance(data, dict):
        raise ValueError("Invalid NWS zone payload")
    geometry = data.get("geometry")
    if not _valid_polygon_geometry(geometry):
        raise ValueError("NWS zone payload missing valid polygon geometry")
    props = data.get("properties") if isinstance(data.get("properties"), dict) else {}
    return {
        "zone_url": clean_url,
        "zone_type": zone_type,
        "zone_id": zone_id,
        "source": "api.weather.gov",
        "geometry": geometry,
        "fetched_at": now.isoformat(),
        "effective_date": props.get("effectiveDate"),
        "expiration_date": props.get("expirationDate"),
        "etag": resp_etag,
    }


def match_point_in_zones(
    point: list[float] | None,
    zone_records: list[dict] | tuple[dict, ...],
    now: datetime,
    ttl: timedelta = DEFAULT_ZONE_TTL,
) -> bool:
    """Return True if point falls inside or on the boundary of any fresh official zone."""
    if not zone_records:
        return False
    return any(
        is_zone_fresh(record, now, ttl) and matches(point, record["geometry"])
        for record in zone_records
    )
