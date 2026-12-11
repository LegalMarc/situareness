# NWS zone geometry and NWWS Open Interface design

## Official NWS zone geometry (`zones.py`)

- When an NWS CAP alert includes polygon geometry, Home Assistant qualifies household exposure directly against that polygon using `domain.matches()`.
- For zone-only alerts lacking inline polygon geometry, `domain.qualify(..., zone_geometries=...)` only checks official zone geometry when explicitly enabled (`allow_zone_geometry_qualification: true`) and restricted to URLs present in the alert's own `affectedZones` list.
- Only official non-county zone endpoints under `https://api.weather.gov/zones/{forecast,fire,coastal,offshore,public}/{ZONE}` are permitted (`allow_redirects=False`, 4 MiB bound, 24-hour default TTL, effective/expiration check, and clock-skew guard).
- County zones (`/zones/county/...`) and browser FIPS awareness regions are explicitly rejected as household alarm proof.

## NWWS Open Interface comparison and reconciliation (`nwws.py`)

- **Enrollment prerequisites**: NWWS-OI requires NWS-issued credentials and explicit enablement (`enabled: true`, `credentials_configured: true`); zero credentials live in public configuration.
- **Safety and authority boundary**: `parse_wmo_awips_stanza()` rejects DTD/entity declarations and oversized payloads (`> 256 KiB`), extracting WMO/AWIPS headers and VTEC correlation keys without synthesizing CAP cancellations from raw WMO text.
- **Reconnection and degradation**: `NwwsConnectionState` applies bounded exponential backoff (`5s` doubling to `300s`), records disconnect/reconnect gap windows, and marks the optional stream degraded (`nwws_degraded: true`) without erasing or mutating existing CAP/API incident state.
- **Comparator and lineage**: `TransportComparator` measures observed `api_first`, `nwws_first`, `api_only`, and `nwws_only` arrivals without asserting universal latency superiority; `reconcile_cross_transport()` merges cross-transport updates, duplicates, reconnect gaps, and authoritative CAP cancellations into one incident lineage map.
