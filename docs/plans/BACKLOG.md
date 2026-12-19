# Situareness Backlog & Multi-Domain Architecture Plan

Status: **Phases 0–5 implemented & software-verified on `wip/backlog-grind-20261218` (December 19, 2026).** Phase 6 (`HW-001`–`HW-006`) remains **hardware-dependent / deferred** (except software ECPA compliance audit in `tools/check_ecpa_compliance.py`). Household outputs remain disabled (`live_enabled: false`, `commissioning_passed: false`, zero horn controls).

Public hygiene rule: Examples use **New York City** and **Washington, DC** only. No personal location footprints, household identifiers, credentials, or private config paths belong in this document.

---

## Resolved Architectural Decisions & Conflict Resolutions

| Conflict Area | Existing Baseline | Proposed Blueprint | Resolved Decision |
| --- | --- | --- | --- |
| **1. Runtime Architecture** | ADR 0002 / O3: Chrome extension + HA only; no local server or SQLite. | Always-on 4 GB Rust appliance (`situarenessd`) with SQLite WAL + R*Tree, PMTiles, and SDR/STT. | **Hybrid**: Keep standalone browser-only O3 mode working without hardware, and add optional LAN Appliance mode (`situarenessd` + SQLite/PMTiles/SDR/STT). |
| **2. HA Alarm Authority** | ADR 0001 / `o3-mvp.md`: HA qualifies NWS CAP only; phones + affected speakers only; no horns, lighting, or UPS; dual live gates default `false`. | Level 1 red lighting flash, Level 2 amber LEDs/quiet-hours pushes, UPS automations, and multi-sensor Rule 1 blackout escalation. | **Strict Level 1 + Opt-In Later**: Keep Level 1 HA alarms strictly `originator` / `authorized_distributor` (plus optional off-grid `sameold` NOAA SAME relay). Keep Level 2 precursors, multi-sensor correlations, and non-critical alerts in Chrome first; make HA Level 2 notifications, amber LEDs, and UPS automations opt-in in Phase 5. Keep zero horn controls, dual live gates, and hard compile-time exclusion of `osint_estimate` and `auto_stt`. |
| **3. Chrome Extension UX** | Toolbar click opens/reuses full-tab `room.html` with 3 feed views (`Alerts & significant`, `News & context`, `All (raw)`). | 440×580 px Quick-Peek Popup + Full-Tab MapLibre Situation Room + Source Health Inspector. | **Direct Full-Tab (No Popup)**: Keep toolbar click opening/reusing the full-tab Situation Room directly (no `default_popup`). Add strict-CSP MapLibre GL JS v6 tactical map, Source Health / RF / Parser-Drift Inspector, and Level 1 / Level 2 / Level 3 + Provenance tabs inside the full tab. |
| **4. Source Licensing & Scraping** | Roadmap S2/S4: Prefer official machine-readable feeds; avoid guessed HTML scrapes and unverified commercial APIs. | 50 Part B sources mixing open APIs, paid/partner feeds, and HTML-scraped endpoints. | **All 50 Ticketed Actively**: Every source `SRC-01`–`SRC-50` is an active ticket, explicitly tagged with Provenance Role, Tier, Live Endpoint Verification requirement, Commercial/Partner Licensing prerequisite where applicable, and mandatory loud `PARSER_BROKEN` canary quarantine for HTML-scraped endpoints. |
| **5. Public Hygiene** | `AGENTS.md`: Sample locations are NYC and Washington, DC only. | Draft blueprint referenced suburban municipalities and private neighborhoods. | **Sanitized to NYC / DC**: Backlog and public docs use only NYC (e.g., FDNY UHF dispatch) and Washington, DC (e.g., DC FEMS P25) as sample references. Personal footprints remain strictly local/private. |

---

## Recommended Implementation Order (Software-First Vertical Slices)

| Phase | Goal | Tickets | Parallelizable Lanes |
| --- | --- | --- | --- |
| **Phase 0** | Close 2 deferred HA multi-poll edge cases before enabling live HA outputs | `BKL-001`–`BKL-002` | Standalone HA patch |
| **Phase 1** | Part A Severity Taxonomy, Provenance Guardrails, Anti-Fatigue rules, S1 Registry, S2 Location Setup | `TAX-001`–`TAX-005` | Schema/contract (`TAX-001..003`) then UI wiring (`TAX-004..005`) |
| **Phase 2** | Chrome MV3 v2 Full-Tab Situation Room + Top-10 Quick-Win Sources + Remaining Part B Sources | `UX-001`–`UX-006`, `SRC-01`–`SRC-50` | UI shell (`UX-001..006`) ∥ Top-10 open adapters ∥ partner/canary adapters |
| **Phase 3** | Optional LAN Rust Appliance (`situarenessd`), SQLite WAL+R*Tree, PMTiles, Cameras, Correlation Rules, mDNS/LNA | `APP-001`–`APP-007` | Core/store/PMTiles ∥ camera ring buffer ∥ correlation engine |
| **Phase 4** | Indoor RTL-SDR Rust DSP + On-Device CPU INT8 STT + ECPA Hard Red Lines | `RF-001`–`RF-007`, `STT-001`–`STT-005` | `sameold`/Goertzel/AIS/ADS-B ∥ audio conditioning/STT/Opus |
| **Phase 5** | Optional Decoupled HA Plane 2 Relay, Read-Only Health Bridge, S3 NWWS-OI/Zones, Opt-In HA Actuators | `HA-001`–`HA-005` | HA relay + health bridge ∥ S3 NWWS-OI/zones ∥ opt-in L2/LED/UPS |
| **Phase 6** | Commercial 4 GB Hardware Lock, Mainline Linux 6.12+ LTS, Thermal/EMI, pSLC/RAUC OTA, FCC Part 15B SDoC | `HW-001`–`HW-006` | Hardware/EMI bench ∥ OS/RAUC image ∥ compliance documentation |

**Recommended first vertical slice after manual testing**: `TAX-001` + `TAX-002` + `UX-002` (Severity & Provenance schema in `extension/lib/` + `L1/L2/L3` & Provenance badges in the existing full-tab room), followed immediately by `SRC-06` (511NY), `SRC-16` (Cloudflare Radar), and `SRC-20` (Hyperscaler Status JSONs).

---

## Phase 0 — Deferred Home Assistant Edge Cases (`[Implemented — Software Verified]`)

- **`BKL-001` [High | HA]** — *Clear stale `migration_blocked` and preserve retries across non-cancellation quarantine transitions*
  - **Refs**: `custom_components/situareness/__init__.py` (`_migrate_outbox_with_index`), `domain.py` (`reconcile`), `docs/reports/REVIEW.md` (`adv-neon-11` finding 1).
  - **Acceptance**: Direct `Actual Update` supersession and sibling deduplication during/after non-cancellation quarantine never silently drop unexhausted retries (`expired_unsent == 0, partial == False` regression eliminated); `migration_blocked` clears safely once a record recovers to `active` without active cancellation conflict.
- **`BKL-002` [Medium | HA]** — *Separate `uncertain_targets` overflow truncation from targetless `[]` sentinel*
  - **Refs**: `custom_components/situareness/domain.py` (`_bound_records`, `_targetless_cancel`, `conflicting_prior_cancel`), `__init__.py` (`_unrecoverable_prior_cancel_conflict`), `docs/reports/REVIEW.md` (`adv-neon-11` finding 2).
  - **Acceptance**: Add an explicit boolean flag (e.g., `uncertain_targets_truncated: true` or `targetless_cancel: true`) so >5,000-target overflow truncation never collides with an empty targetless `Actual Cancel` sentinel or falsely escalates `cancellation_evidence_overflow` to `conflicting_cancellation`.

---

## Phase 1 — Part A Taxonomy, Provenance & S1/S2 Foundations (`[Implemented — Software Verified]`)

- **`TAX-001` [P0 | Core Schema]** — *Unified 3-tier severity & action-label taxonomy*
  - Synthesize OASIS CAP v1.2 (Severity/Urgency/Certainty + NWS IBW tags), FEMA NIMS descending numbering (`LEVEL 1` highest → `LEVEL 3` lowest) with **mandatory explicit action labels** (`LEVEL 1: IMMEDIATE PROTECTIVE ACTION`, `LEVEL 2: ELEVATED PRECURSOR / SYSTEMIC`, `LEVEL 3: PASSIVE LIVE MONITORING`), CISA NCISS / DHS NTAS, NYSE Rule 7.12 (7%/13%/20%), NERC EEA 1–3, WHO PHEIC, and USCG MARSEC 1–3.
  - **Acceptance**: Shared JSON schema & validators used by both extension and future Rust core; numeric levels never rendered without explicit action strings.
- **`TAX-002` [P0 | Core Safety]** — *Zero-trust Provenance Role tagging & Golden Rule enforcement*
  - Tag every ingested item at ingestion with `originator`, `authorized_distributor`, `secondary_aggregator`, `osint_estimate`, or `auto_stt`.
  - **Acceptance**: Unit tests prove `osint_estimate`, `auto_stt`, and uncorroborated `secondary_aggregator` items are structurally barred from `LEVEL 1` (and `auto_stt` from `LEVEL 1` and `LEVEL 2`).
- **`TAX-003` [P0 | Policy]** — *Anti-fatigue, spatial deduplication, escalation-only, and cooldown rules*
  - 30-second sliding hash window deduplication for identical CAP identifiers or overlapping polygons across feeds (e.g., NWS API vs. NWWS-OI).
  - Escalation-only re-alerting for persistent `LEVEL 2` events (re-alert only on escalation to `LEVEL 1` or net-new protective action).
  - 4-hour per-domain notification cooldown for identical `LEVEL 2` systemic precursors.
- **`TAX-004` [P1 | Roadmap S1]** — *Versioned source registry & 6-stage measured freshness*
  - Promote `config/source-catalog.example.json` into a versioned runtime registry with migration from existing browser `sources` list.
  - Capture `event_origin_at`, `issued_at`, `source_updated_at`, `first_seen_at`, `fetched_at`, HTTP `Date`/`Age`/cache headers, and collection duration. Keep unsupported entries disabled and visible as coverage gaps.
- **`TAX-005` [P1 | Roadmap S2]** — *Location setup & namespace-explicit jurisdiction config*
  - Convert settings modal to location-oriented setup view with explicit identifier namespaces (Census county vs. NWS forecast zone vs. SAME code vs. local evacuation zone), stale-association invalidation on place change, and companion-skill prompt generation. Never infer household footprints from city centers.

---

## Phase 2 — Chrome MV3 v2 Full-Tab Situation Room (No Popup) (`[Implemented — Software Verified]`)

*Decision*: Keep toolbar click opening/reusing the full-tab Situation Room directly (no 440×580 `default_popup`).

- **`UX-001` [P0 | Shell]** — *Full-tab MV3 v2 layout & appliance telemetry bar*
  - Preserve direct full-tab opening/reuse; add optional top telemetry bar (standalone vs. connected LAN appliance RAM/temp/uptime, SDR lock pill, watched-location switcher, dark/light toggle, optional read-only HA status pill omitted in standalone mode).
  - Keep `minimum_chrome_version: "123"`, external `theme-init.js`, and zero unsafe HTML sinks (`innerHTML`/`eval`).
- **`UX-002` [P0 | Triage UI]** — *Level 1 / Level 2 / Level 3 tabs, explicit action labels, and Provenance Role pills*
  - Replace/upgrade the current 3 views with `L1 / L2 / L3` triage strip, pinned `#B91C1C` full-width `LEVEL 1` banner (primary CAP/SAME only), provenance pills (`ORIGINATOR`, `AUTH_DIST`, `SECONDARY`, `OSINT_EST`, `[AUTO STT · UNVERIFIED]`), multi-stage arrival lag (`origin → seen +Δs`), `[View CAP XML]`, and `[Zoom Polygon]` actions. Retain raw unfiltered inspection.
- **`UX-003` [P0 | Accessibility]** — *Verified WCAG 2.1 AA/AAA design token set (Dark default + High-Glare Light)*
  - Adopt the verified contrast tokens (every pair ≥ 6.37:1): Canvas `#0B1117`/`#F8FAFC`, Card `#131B24`/`#FFFFFF`, Primary `#F1F5F9`/`#0F172A`, Secondary `#94A3B8`/`#475569`, L1 `#FFFFFF` on `#B91C1C`, L2 `#FBBF24`/`#92400E`, L3 `#34D399`/`#065F46`, RF `#38BDF8`/`#075985`, `PARSER_BROKEN` `#FDA4AF` on `#3B0A16` / `#9F1239` on `#FFE4E6`, `OSINT_EST` `#C4B5FD` on `#1E1633` / `#5B21B6` on `#EDE9FE`.
- **`UX-004` [P1 | Map]** — *Strict-CSP bundled MapLibre GL JS v6 tactical canvas*
  - Bundle `maplibre-gl.mjs`, `maplibre-gl-worker.mjs`, and `maplibre-gl-shared.mjs` locally (no CDN scripts); configure `setWorkerUrl()` and custom `addProtocol()` for local PMTiles v3 basemaps + 50–100 MB Cache API LRU radar loops.
  - Layer toggles: MRMS Radar (`z9`, 12-frame loop with 50% opacity `STALE` watermark), NWS/IPAWS polygons, Kubra outages, Cameras, GOES-19 IR, ADS-B 1090, Marine AIS.
  - Persistent privacy pill (`Local PMTiles Basemap · Outbound Capped z9, 3×3 Ring`).
- **`UX-005` [P1 | Inspector]** — *Source Health, Multi-Stage Latency, RF Signal & Parser-Drift Inspector view*
  - Four KPI cards (active vs. broken sources, push vs. pull median lag, dual-SDR lock/drops/PPM, eMMC wear/RAUC slot).
  - Prominent crimson `PARSER_BROKEN` banner after 2 consecutive schema/DOM canary failures (names selector, preserves `STALE` snapshot, bars "0 alerts" false comfort and HA Plane 2 feed).
  - Filterable source table (`All`, `Errors / Drift`, `RF & STT`, `Plane 2 Eligible`), stacked latency bars, `[↻ Probe All]`, and RF/STT diagnostics strip.
- **`UX-006` [P1 | Permissions]** — *Dynamic `optional_host_permissions` onboarding*
  - Keep install-time `host_permissions` minimal; request new external source origins and discovered LAN appliance origins dynamically on user gesture via `chrome.permissions.request()`.

---

## Phase 2 (Data) — Part B "Next 50" Real-Time Sources (`[Implemented — Software Verified Adapters; Live Verification/Licensing Per Flag]`)

Legend: ★ = **Top-10 Quick-Win MVP** | `[V]` = Requires live endpoint verification before enablement | `[L]` = Commercial/partner license prerequisite | `[C]` = Requires `PARSER_BROKEN` HTML/schema canary quarantine.

### Domain 1: Live Visual & Optical Verification (Cameras & Webcams)
| Ticket | Source | Provenance | Tier | Transport / Endpoint | Flags / Notes |
| --- | --- | --- | --- | --- | --- |
| `SRC-01` | ★ ALERTCalifornia / ALERTWildfire | `originator` | L2 | REST JSON + JPEG / HLS (`cameras.alertcalifornia.org/api/v3/cameras`) | `[V]` Commercial terms check for bulk polling; JPEG polling friendly |
| `SRC-02` | HPWREN | `originator` | L2 | HTTP JPEG directory pulls (`hpwren.ucsd.edu/cameras/`) | `[V]` Open research network; 1–2m cadence |
| `SRC-03` | FAA WeatherCams | `originator` | L3 | REST JSON + JPEG (`weathercams.faa.gov/api/`) | `[V]` Public rate-limited; 10m cadence |
| `SRC-04` | ★ USGS HIVIS (Hydrologic Imagery) | `originator` | L2/L3 | REST JSON + public S3 JPEG (`apps.usgs.gov/hivis/api/`) | `[V]` Public domain; 15–60m (5m in flood stage) |
| `SRC-05` | NOAA/NDBC BuoyCAMs | `originator` | L3 | HTTP JPEG (`ndbc.noaa.gov/buoycam.php?station=[ID]`) | `[V]` Public domain; hourly daytime |
| `SRC-06` | ★ State DOT 511 Cameras (e.g., 511NY, Caltrans) | `originator` | L3 | JSON/XML JPEG or on-demand HLS (`511ny.org/api/getcameras`) | `[V]` Free developer key (511NY); NYC/DC urban corridors |
| `SRC-07` | Yellowstone/HVO Volcano Cams | `originator` | L2/L3 | Static HTTP JPEG (`volcanoes.usgs.gov/vsc/captures/`) | `[V]` Public domain; 1–5m cadence |
| `SRC-08` | EarthCam / Port & City Aggregators | `secondary_aggregator` | L3 | Private API (HLS/WebRTC/RTMP) | `[V][L]` Paid commercial license; browser handles HLS |

### Domain 2: Extreme Cyber Risk, 0-Days & Critical Infrastructure Advisories
| Ticket | Source | Provenance | Tier | Transport / Endpoint | Flags / Notes |
| --- | --- | --- | --- | --- | --- |
| `SRC-09` | ★ CISA Emergency Directives & BODs | `originator` | L2 | Atom/JSON (`cisa.gov/sites/default/files/feeds/emergency_directives.xml`) | `[V]` Public domain; 15m cadence |
| `SRC-10` | NVD CVE 2.0 JSON API | `originator` | L3 | REST JSON 2.0 (`services.nvd.nist.gov/rest/json/cves/2.0`) | Free key recommended; filter CVSS ≥ 9.8 locally |
| `SRC-11` | FIRST EPSS | `secondary_aggregator` | L3 | REST JSON (`api.first.org/data/v1/epss`) | Public API; daily + correlation input (`Rule 3`) |
| `SRC-12` | SANS ISC InfoCon | `secondary_aggregator` | L2/L3 | XML/Text (`isc.sans.edu/api/infocon`) | Open (`User-Agent` required); 5–15m cadence |
| `SRC-13` | Shadowserver Daily Reports / Alerts | `secondary_aggregator` | L3 | Authenticated REST JSON (`api.shadowserver.org`) | `[V][L]` Partner/enterprise access required |
| `SRC-14` | ★ Router/OS Vendor PSIRTs (Cisco, Apple, MS, ASUS) | `originator` | L2 | CSAF JSON / RSS | `[V]` Public feeds; 15–30m cadence |
| `SRC-15` | CERT/CC Vulnerability Notes | `authorized_distributor` | L2/L3 | Atom/RSS/JSON (`kb.cert.org/vuls/atom/`) | `[V]` Public; 30m cadence |

### Domain 3: Internet, Telecom, DNS, Cloud & Payment Rail Outages
| Ticket | Source | Provenance | Tier | Transport / Endpoint | Flags / Notes |
| --- | --- | --- | --- | --- | --- |
| `SRC-16` | ★ Cloudflare Radar API | `secondary_aggregator` | L2 | REST JSON (`api.cloudflare.com/client/v4/radar/annotations/outages`) | Free API token; 1–5m cadence (`Rule 1`) |
| `SRC-17` | IODA (Internet Outage Detection) | `secondary_aggregator` | L2 | REST JSON (`api.ioda.inetintel.cc.gatech.edu/v2/outages/alerts`) | Open research API; 5m cadence (`Rule 1`) |
| `SRC-18` | RIPE RIS Live | `originator` | L3 | WebSocket JSON (`wss://ris-live.ripe.net/v1/ws/`) | Open; requires local filtering to avoid saturation |
| `SRC-19` | ThousandEyes / Cisco Outages Map | `secondary_aggregator` | L2 | Enterprise Webhook / REST API | `[V][L]` Paid enterprise license |
| `SRC-20` | ★ Hyperscaler Status JSONs (AWS, Azure, GCP) | `originator` | L2 | Public JSON/RSS (`status.aws.amazon.com/data.json`, etc.) | 1–2m cadence; high consumer impact |
| `SRC-21` | Downdetector Enterprise Signal | `secondary_aggregator` | L2/L3 | Enterprise REST / Webhooks | `[V][L]` Commercial data agreement |
| `SRC-22` | Payment Rail Statuses (Visa, MC, Stripe) | `originator` | L2 | Statuspage JSON (`status.stripe.com/api/v2/status.json`) | `[V]` Public (Stripe); partner APIs for card networks |

### Domain 4: Financial Market Shocks, Circuit Breakers & Liquidity Stress
| Ticket | Source | Provenance | Tier | Transport / Endpoint | Flags / Notes |
| --- | --- | --- | --- | --- | --- |
| `SRC-23` | ★ NYSE / Nasdaq / SIP Trading Halts | `originator` | L2 | RSS/CSV/JSON (`nasdaqtrader.com/rss.aspx?feed=tradehalts`) | `[V]` Delayed public RSS; paid SIP for sub-second (`Rule 5`) |
| `SRC-24` | CME Group Market Regulation / Halts | `originator` | L2 | RSS/FIX/Vendor WS (`cmegroup.com/rss`) | `[V]` Delayed RSS free; live fee for real-time |
| `SRC-25` | Federal Reserve Services Status (Fedwire/ACH) | `originator` | L2 | HTML/JSON/RSS (`frbservices.org/app/status/serviceStatus.do`) | `[V][C]` Requires parser + `PARSER_BROKEN` canary (`Rule 5`) |
| `SRC-26` | FDIC Bank Failures & Press Releases | `originator` | L2 | REST JSON (`api.fdic.gov/banks/failures`) | Public API, no auth; 15–30m (`Rule 5`) |
| `SRC-27` | EIA Weekly / Emergency Energy Updates | `originator` | L3 | REST JSON v2 (`api.eia.gov/v2/`) | Free API key; hourly / event-driven |
| `SRC-28` | CBOE VIX & Treasury Dislocation Feeds | `authorized_distributor` | L3 | WebSocket/REST JSON (e.g., Polygon/Alpaca) | `[V][L]` Retail/commercial vendor API key |

### Domain 5: Geopolitical, Military Readiness & Global Security Precursors
| Ticket | Source | Provenance | Tier | Transport / Endpoint | Flags / Notes |
| --- | --- | --- | --- | --- | --- |
| `SRC-29` | ★ DHS NTAS Advisories | `originator` | L2 | XML/Atom (`dhs.gov/ntas/1.1/feed.xml`) | `[V]` Public domain; 5–15m cadence |
| `SRC-30` | US State Dept Travel Advisories & STEP | `originator` | L2/L3 | XML/RSS (`travel.state.gov/_res/rss/TAsTWs.xml`) | Public domain; 15m cadence |
| `SRC-31` | USCG MARSEC Levels (Homeport) | `originator` | L2 | HTML / XML (`homeport.uscg.mil`) | `[V][C]` Requires parser + `PARSER_BROKEN` canary |
| `SRC-32` | FAA Conflict Zone NOTAMs / SFARs | `originator` | L2 | REST JSON/XML (`api.faa.gov/s/notam`) | `[V]` FAA developer portal API key |
| `SRC-33` | IAEA Incident & Emergency Centre News | `originator` | L2 | RSS/Atom (`iaea.org/feeds/topnews`) | `[V]` Public feed; 10–15m cadence |
| `SRC-34` | ★ ADS-B Emergency Squawks (`airplanes.live` / ADSBx) | `secondary_aggregator` | L3 | REST JSON / WS (`api.airplanes.live/v2/squawk/7700`) | `[V]` Community API free; commercial license for ADSBx |
| `SRC-35` | AIS Maritime Chokepoint & Dark-Ship Feeds | `secondary_aggregator` | L3 | WebSocket JSON (`wss://stream.aisstream.io/v0/stream`) | Free key (AISStream); commercial for Spire; bbox-filter |
| `SRC-36` | Private DEFCON Estimators | `osint_estimate` | L3 | RSS/JSON | `[V][C]` Strictly barred from Level 1/2 alarms |
| `SRC-37` | Polymarket Tail-Risk Spikes | `osint_estimate` | L3 | CLOB WS/REST (`clob.polymarket.com`) | `[V]` Strictly labeled `osint_estimate`; L3 context only |

### Domain 6: Public Safety Dispatch, Radio, 911 CAD & Hyperlocal Ground Truth
| Ticket | Source | Provenance | Tier | Transport / Endpoint | Flags / Notes |
| --- | --- | --- | --- | --- | --- |
| `SRC-38` | ★ PulsePoint Public Agency CAD | `authorized_distributor` | L2/L3 | REST JSON | `[V][L]` Commercial/municipal agreement required (`Rule 2`) |
| `SRC-39` | Municipal Open 911 CAD Portals (e.g., DC/NYC/major metros) | `originator` | L2/L3 | Socrata / ArcGIS REST JSON | `[V]` Public domain; app token recommended (`Rule 2`) |
| `SRC-40` | OpenMHz / Broadcastify Live Audio & Metadata | `secondary_aggregator` | L3 | Icecast MP3/AAC + JSON talkgroup metadata | `[V][L]` Commercial feed API key; audio relay only |
| `SRC-41` | Waze for Cities Partner Data Feed | `secondary_aggregator` | L2/L3 | REST JSON / GeoJSON | `[V][L]` Municipal/commercial partner agreement (`Rule 4`) |

### Domain 7: Supply Chain, Fuel, Water, Food & Public Health Early Warning
| Ticket | Source | Provenance | Tier | Transport / Endpoint | Flags / Notes |
| --- | --- | --- | --- | --- | --- |
| `SRC-42` | openFDA Food & Drug Class I Recalls | `originator` | L2/L3 | REST JSON (`api.fda.gov/food/enforcement.json?search=classification:"Class+I"`) | Free key recommended; hourly cadence |
| `SRC-43` | CDC NWSS / WastewaterSCAN | `originator` | L3 | Socrata JSON (`data.cdc.gov/resource/2ew6-ywp6.json`) | `[V]` Public domain; daily/weekly |
| `SRC-44` | GasBuddy Fuel Availability / Outage Tracker | `secondary_aggregator` | L2 | Commercial REST JSON | `[V][L]` Commercial licensing required |
| `SRC-45` | WHO Disease Outbreak News (DONs) | `originator` | L2 | REST JSON / RSS (`who.int/api/news/diseaseoutbreaknews`) | `[V]` Public domain; 15–30m cadence |
| `SRC-46` | State/Local Boil-Water Advisory Boards | `originator` | L1/L2 | ArcGIS FeatureServer (GeoJSON) | `[V]` State-specific endpoints; verify authority per utility |

### Domain 8: Crowd-Sourced & Sensor-Network Environmental Early Signals
| Ticket | Source | Provenance | Tier | Transport / Endpoint | Flags / Notes |
| --- | --- | --- | --- | --- | --- |
| `SRC-47` | Blitzortung Real-Time Lightning | `secondary_aggregator` | L2/L3 | WebSocket JSON | `[V][L]` Commercial agreement for non-contributor apps |
| `SRC-48` | CWOP / APRS-IS Weather Stream | `secondary_aggregator` | L3 | Raw TCP (`rotate.aprs2.net:14580`) | Free/open (callsign/passcode); radius-filter locally |
| `SRC-49` | Safecast Radiation API | `osint_estimate` | L3 | REST JSON (`api.safecast.org/measurements.json`) | Public API (CC0); complements official EPA RadNet |
| `SRC-50` | EMSC LastQuake / USGS DYFI | `originator` / `secondary_aggregator` | L2/L3 | WebSocket (`wss://www.seismicportal.eu/standing_order/websocket`) / GeoJSON | Open; distinguish USGS (originator) vs. EMSC (secondary) |

---

## Phase 3 — Optional LAN 4 GB Rust Appliance (`situarenessd`) (`[Implemented — Software Verified]`)

- **`APP-001` [P1 | Core Workspace]** — *Single-binary `situarenessd` Cargo workspace*
  - Crates: `situareness-core` (domain/schema/ProvenanceAuthority), `situareness-ingest` (Tokio push/pull + jittered HTTP via `reqwest`/`rustls`), `situareness-rf`, `situareness-stt`, `situareness-store`, `situareness-server` (`axum`).
- **`APP-002` [P1 | Storage]** — *Split SQLite WAL + R*Tree durability architecture*
  - `awareness.db` (`PRAGMA journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`, 5-min `wal_checkpoint(TRUNCATE)`, R*Tree spatial index).
  - `appliance_state.db` (`synchronous=FULL` + `SQLITE_POWERSAFE_OVERWRITE` for pairing tokens, locations, Plane 2 CAP/SAME outbox).
- **`APP-003` [P1 | Maps]** — *Local Protomaps v4 PMTiles v3 HTTP Range server*
  - Regional 1–5 GB extract via Rust `pmtiles` crate using `FileBackend` + bounded `MokaCache` (avoid `MmapBackend` blocking faults on async workers); external radar fetches stay coarsened (`z ≤ 9–10`, shuffled 3×3 rings).
- **`APP-004` [P1 | Cameras]** — *Low-bandwidth camera ring buffer & privacy-preserving selection*
  - Download statutory camera GeoJSON metadata (DOT 511, ALERTCalifornia, USGS HIVIS, FAA WeatherCams); keep nearest 5–10 within 25 miles + NWS warning-polygon intersections.
  - Poll static JPEGs into bounded tmpfs ring buffer (10 frames/camera; 60–180s in L3, 10–15s in L1/L2). Offload live HLS playback to browser `hls.js`. **Strictly exclude residential/unsecured IP cameras.**
- **`APP-005` [P1 | Correlation]** — *Deterministic 5-rule signal correlation engine*
  - Implement in `situareness-core` with Chrome alerting first (HA escalation opt-in in Phase 5):
    - **Rule 1 (Regional Blackout)**: Utility Kubra >15% county AND (Cloudflare Radar OR IODA >30% drop) AND ≥2 DOT 511 cameras HTTP 404/timeout.
    - **Rule 2 (Unwarned Wildfire Proximity)**: NASA FIRMS/GOES hotspot <15 mi AND PulsePoint/Open 911 "Vegetation Fire" AND nearby ALERTCalifornia/HPWREN cam.
    - **Rule 3 (Severe Cyber Precursor)**: CISA ED / Vendor PSIRT out-of-band SOHO/OS patch AND (EPSS >0.70 OR SANS InfoCon ≥ Yellow).
    - **Rule 4 (Confirmed Flash Flood)**: NWS Flash Flood Warning AND USGS RTFI streamgage ≥ Flood Stage AND Waze "Road Flooded" >3 within 5 mi → bypass cooldown & pin HIVIS cam.
    - **Rule 5 (Systemic Financial/Liquidity Stress)**: NYSE Rule 7.12 halt OR (Fedwire/ACH outage >30m AND FDIC bank failure notice).
- **`APP-006` [P1 | Discovery & Auth]** — *mDNS discovery, physical-button PIN pairing, and CSRF lock*
  - `mdns-sd` (`_situareness._tcp.local.`), 5-minute physical-button pairing window, 6-digit chassis PIN, 256-bit Bearer Token persisted in `chrome.storage.local`, strict `Access-Control-Allow-Origin: chrome-extension://<ID>`.
- **`APP-007` [P1 | Chrome LNA]** — *Chrome 142–156 Local Network Access compliance verification*
  - Keep 100% of LAN `fetch`, SSE, and WebSocket traffic inside extension contexts (`optional_host_permissions`), zero LAN fetches from content scripts; verify on Chrome Stable & Beta.

---

## Phase 4 — Indoor RTL-SDR Rust DSP & On-Device CPU INT8 STT (`[Implemented — Software Verified DSP/STT & ECPA Gate; Hardware Bench Deferred]`)

- **`RF-001` [P1 | USB & Topology]** — *Pure-Rust USB SDR ingestion (`desperado`/`nusb`) & multi-dongle profiles*
  - Support Nooelec NESDR SMArt v5 (recommended OEM pairing, R860, ±0.5 PPM TCXO) plus user-owned RTL-SDR Blog V3/V4/V4L; blacklist `dvb_usb_rtl28xxu` and `rtl2832`.
  - Disable hardware AGC; fixed-LO tuning (single-dongle `162.200 MHz` for NWR+AIS; dual-dongle adds NYC `482.700 MHz` FDNY UHF profile, DC `769–860 MHz` P25 profile, or `1090 MHz` ADS-B).
- **`RF-002` [P1 | DSP]** — *Fixed-center polyphase channelizer (`rustfft` + FIR/NCO)*
  - Dedicated `std::thread` per dongle with CPU affinity; slice 2.4 MS/s stream into 8–16 baseband 24–48 kHz channels avoiding ±15 kHz DC spike and PLL retune blind windows.
- **`RF-003` [P1 | SAME/EAS]** — *`sameold` 520.83-baud AFSK demodulator & 3-burst bit-voter*
  - Parse Originator/Event/FIPS/Duration via `sameplace`, suppress 10.86s duplicates, and tag as deterministic off-grid corroboration (supplementing, never sole-replacing, certified weather radios).
- **`RF-004` [P1 | Tones]** — *Custom Rust Goertzel alarm & two-tone sequential paging detector*
  - Detect 1050 Hz NWR WAT (8–10s), 853+960 Hz Broadcast EAS (8–25s), and Quick-Call II / Type 99 Fire/EMS paging using 100 ms windows and >0.70 in-band energy ratio.
- **`RF-005` [P2 | Maritime/Aviation]** — *`rs162` Marine AIS & `rs1090` ADS-B decoders*
  - Decode AIS Types 1–27/SART/MOB/EPIRB on Dongle #1 (zero extra dongle) and ADS-B 7700/7600/7500 squawks on Dongle #2 profile.
- **`RF-006` [P2 | Optional P25]** — *Isolated optional `trunk-recorder` / `gophertrunk` P25 Phase I/II helper*
  - For open digital systems (e.g., DC FEMS P25 Phase I), pass PCM + talkgroup metadata over localhost to STT; avoid Java `sdrtrunk` on 4 GB RAM.
- **`RF-007` [P0 | Legal Red Line]** — *ECPA / 47 U.S.C. § 605 compile-time & CI enforcement*
  - **Hard red line**: Permanently forbid POCSAG/FLEX alphanumeric/numeric pager decoders and encrypted voice decryption (`P25 ALGID != 0x80` / DMR privacy bit immediately muted & discarded). Keep public-safety audio/STT strictly LAN-local (no cloud upload/rebroadcast). Include ITU-R P.2109-2 indoor antenna setup guidance (window placement, SAW filter for 1090 MHz, FM notch filter for R860).
- **`STT-001` [P1 | Audio]** — *8-stage Rust radio audio conditioning pipeline*
  - FM/NBFM quadrature demod + 75 µs / LMR de-emphasis → carrier/noise-variance squelch with 200 ms pre-roll → 300–3000 Hz 4th-order Butterworth bandpass + −18 dBFS AGC → `nnnoiseless` RNNoise denoising (with per-channel bypass) → 48→16 kHz resampling → static/squelch-tail trimming (drop `<0.6s` or punctuation-only).
- **`STT-002` [P1 | VAD/STT]** — *Silero VAD + `sherpa-onnx` CPU INT8 STT (`num_threads = 3` max)*
  - Primary streamer: Zipformer EN 20M INT8 (`modified_beam_search` + auto-generated 15 km OSM/PMTiles `local_hotwords.txt`).
  - Default batch re-scorer: SenseVoice Small INT8 (measured 0.175 RTF on 4× Cortex-A55); optional 4 GB Pro tier: Parakeet TDT 0.11B INT8 (or 0.6B on CM5). Explicitly **reject RK3566 vendor RKNN NPU** due to BSP lock-in and documented segfaults.
- **`STT-003` [P1 | Audio Buffer]** — *`rusty-opus` / `ropus` 500-clip tmpfs Opus verification ring buffer*
  - 16 kHz mono 16–24 kbps CBR in Ogg (~9.7–14.6 MiB in tmpfs for 500×10s clips) for instant 1-click HTML5 `<audio>` ear verification in Chrome with zero eMMC wear.
- **`STT-004` [P0 | Trust Gate]** — *Immutable `[AUTO STT · UNVERIFIED]` provenance quarantine*
  - Type-system guarantee barring all STT transcripts from `LEVEL 1` and `LEVEL 2` HA alarms; always render with audio replay link.
- **`STT-005` [P2 | Optional Fallback]** — *Optional `whisper-rs` config guardrails for CM5/x86 tiers*
  - Only enabled on higher-IPC CPUs (`no_context = true`, `no_speech_thold = 0.6`, `entropy_thold = 2.4`, `logprob_thold = -1.0`).

---

## Phase 5 — Optional Home Assistant Plane 2 Integration & S3 (`[Implemented — Software Verified; Opt-In Disabled by Default]`)

- **`HA-001` [P1 | Relay]** — *Authenticated `/api/v1/ha/envelopes` raw CAP/SAME relay*
  - Forward ONLY verbatim raw signed CAP XML (NWWS-OI/IPAWS) and 3-burst voted `sameold` SAME headers — never STT transcripts, scrapers, or `osint_estimate` feeds. HA independently validates footprints, `(sender, identifier, sent)` dedup, and keeps its native 60s `api.weather.gov` HTTP poll backstop active.
- **`HA-002` [P1 | Bridge]** — *Authenticated read-only `GET /api/situareness/health` bridge*
  - Expose HA `ARMED` / `DEGRADED` / `SHADOW` status to the appliance/Chrome room with zero write privileges (Roadmap S6 prerequisite).
- **`HA-003` [P1 | Roadmap S3]** — *NWWS-OI XMPP transport comparison & official zone-geometry proof*
  - Authorized enrollment only; measure API vs. NWWS-OI arrival deltas; validate zone-geometry provenance/freshness before qualifying zone-only alerts.
- **`HA-004` [P2 | Opt-In L2]** — *Opt-in HA Level 2 notifications, quiet-hours queueing, amber LEDs, and UPS automations*
  - Default **disabled**; separately gated behind explicit user opt-in and commissioning (preserving `ADR 0001` defaults and zero horn controls).
- **`HA-005` [P2 | Commissioning]** — *Roadmap S6 household acknowledgment, bounded repeats & physical verification checklist*
  - Quiet maintenance alerts for stale/dead collectors, separate acknowledgment, locked-screen iPhone checks (Wi-Fi/cellular), and coordinated speaker tests.

---

## Phase 6 — Commercial 4 GB Hardware Lock, OTA & US Compliance (`[Hardware-Dependent — Deferred; Software ECPA Gate Active]`)

- **`HW-001` [P2 | Dev Board]** — *Mainline Linux 6.12+ LTS image on Orange Pi 3B V2.1 (4 GB + 32 GB eMMC)*
  - Prototype & 72-hour soak with dual NESDR SMArt v5 dongles verifying zero USB bulk drops, <62 °C junction temp, and dispatch WER on target board.
- **`HW-002` [P2 | Prod SKU]** — *Ethernet-only No-WiFi production hardware lock (SKU-A, BYO-SDR)*
  - Target wireless-free Radxa CM3 `RM116-D4E32` + minimal GbE/dual-USB-2.0 carrier (supply through Sept 2029; avoids $12k Bluetooth SIG fee + modular RF filings), FriendlyElec NanoPi R5S pilot option, or RPi CM5 No-WiFi Pro tier (Jan 2036). Independent 1.0 A current-limited USB 2.0 load switches per SDR port.
- **`HW-003` [P2 | Thermal/EMI]** — *Fanless CNC aluminum heatsink enclosure & RF/EMI shielding*
  - Anodized finned enclosure (~110×80×32 mm, ~6.8 °C/W total RthJA, ~12.6 °C margin below 80 °C throttle at 30 °C ambient), grounded Faraday cage, USB 3.0 PHYs disabled, rear-digital / front-RF split, Fair-Rite Mix 31/43 ferrites (avoid Mix 61 on GbE; Mix 75/77 on PSU only).
- **`HW-004` [P2 | Flash/OTA]** — *8 GB hybrid pSLC `/data` + SquashFS/dm-verity + RAUC v1.15 A/B OTA*
  - 32 GB industrial eMMC split into RO A/B OS slots + regional PMTiles + 8 GB hybrid pSLC `/data` with Reliable Write; volatile `systemd-journald` (32 MiB), tile/camera caches, and Opus buffer on tmpfs+ZRAM. U-Boot boot counters + `rauc status mark-good` health gate verifying daemon, SQLite, and SDR enumeration; test randomized wall-power cuts.
- **`HW-005` [P2 | Safety/EMC]** — *UL 62368-1 LPS PSU & FCC Part 15 Subpart B SDoC*
  - Ship with pre-certified 5 V / 3 A (15 W max) Class II PS1/ES1 USB-C adapter; complete 1-day EMC pre-scan + accredited Part 15B SDoC (~$4k modeled NRE), US Responsible Party folder (47 CFR § 2.1077), § 15.19 label. Do **not** pre-bundle uncertified scanning receivers inside SKU-A (`47 CFR § 15.101(a)` still requires TCB Certification despite Jan 2026 removal of § 15.121).
- **`HW-006` [P3 | Pilot]** — *Binary compliance audit & 100–500 unit pilot batch*
  - Confirm zero POCSAG/FLEX or radio-decryption modules in production binaries; validate landed BOM cost (~$92–$136/unit target range modeled) prior to pilot production.
