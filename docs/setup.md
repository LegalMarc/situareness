# Install and operate the room

## What runs where

The packaged `extension/` contains the room and requires no application server, API key, account, or runtime npm dependencies. Its toolbar button opens or reuses a room tab. Browser collection can continue when the tab closes while Chrome and the profile are running and the computer is awake; it stops when Chrome exits or the computer sleeps.

Home Assistant is a separately installed monitor, independent of Chrome and shadow by default. The room displays HA status as **not connected** by default; an optional, explicitly opt-in authenticated read-only bridge (`lib/ha-bridge.js`, configured in Settings -> **Filters & permissions**) polls `GET /api/states/<entity_id>` with browser-local bearer credentials that are never stored inside `config`, never exported, and never able to trigger household outputs. See [Home Assistant setup](ha/README.md).

## Load into Chrome

1. Open `chrome://extensions` in Chrome and enable Developer mode.
2. Select **Load unpacked** and choose the project's `extension` directory.
3. Pin Situareness and use its toolbar button to open the room.

After a code change, reload the extension. Settings persist in that Chrome profile. Export them before removing the extension if needed.

## Settings and privacy

The room supports a tabbed configuration view (**Places & sources**, **Coverage & skill**, and **Filters & permissions**) covering public locality presets (NYC, Washington DC, Chicago, Los Angeles), editable watched locations with explicit identifier namespaces (`county_fips`, `same_codes`, `nws_zones`, and `local_evacuation_zones`), source enablement and polling cadence backed by a separately versioned `runtime_source_registry` (`config/source-registry.json`, `extension/defaults/source-registry.json`), transparent USGS magnitude/proximity awareness filters, optional MV3 origin permissions, and a copyable companion-skill research prompt. The public examples in `config/watch-configuration.json` and `extension/defaults/config.json` use New York City and Washington, DC. A county or zone association is regional awareness only; it does not prove a particular household is exposed. The editor rejects private household footprints, coordinates, device enrollment, executable registry fields, credentials, and live actions.

Browser settings and exports still contain watched locations and are sensitive. Do not publish or share them as safe defaults. Store a local export at `ignored-resources/private-config/room.json`. Browser runtime settings live in Chrome storage; editing this file does not change the room until it is imported. The separate HA configuration working copy is `ignored-resources/private-config/home-assistant.json`; copy it privately to HA as `<config>/situareness.json`. Do not commit either file.

## Sources and freshness

The room reads NWS alerts, USGS `all_hour` earthquakes, BBC World and BBC US & Canada. NWS and USGS have one-minute default polling targets; BBC has five-minute targets. USGS reports events after they occur and is not an earthquake early-warning service. Provider propagation and caching, network conditions, Chrome scheduling and sleep add uncertain delay; the room does not guarantee the earliest report.

Source status, collection duration, HTTP `Date`/`Age`/`Cache-Control` cache metadata, separate source timestamps (`event_origin_at`, `issued_at`, `source_updated_at`, `first_seen_at`, `fetched_at`), errors, authentic-but-stale vs healthy-no-items state, clock-skew/unparseable flags, and truncation indicate what was retrieved. Issuance-to-first-seen delay is measured only when issuance semantics are established (NWS CAP `sent`); earthquake origin time (`usgs`) and RSS/Atom feeds (`nhc`, `spc`, `tsunami`, `local_rss`, `swpc`) are never substituted for CAP issuance delay. Cached results survive a failed fetch. Opt-in primary adapters (`Notify NYC` Everbridge CAP-RSS, `NOAA SWPC alerts`, `NHC Atlantic`, `SPC Watches`, `NTWC Tsunami`) ship disabled (`enabled: false`) behind explicit MV3 `optional_host_permissions`, while researched unsupported channels (`Alert DC` as `manual_only`) remain disabled proposals in the registry and sidebar coverage-gap list rather than active adapters. Delayed `FEMA IPAWS Archive` URLs are rejected as live sources. An empty view or absence from a bounded fetch is not an all-clear or proof of cancellation. Source links provide further context. `config/source-catalog.example.json` is research data (`v1`); `config/source-registry.json` (`registry_version: 1`) carries runtime provenance metadata. See [the primary-source roadmap](plans/primary-source-roadmap.md) and [the observational freshness report](reports/FRESHNESS.md).

The room defaults to the **Alerts & significant** view (official weather alerts, M 4.0+ earthquakes unless adjusted in **Filters & permissions**, optional coarse proximity filtering around watched sample regions, tsunami warnings/watches/advisories, space-weather warnings or `G4`/`G5`/`S4`/`S5`/`R4`/`R5` severe events, and active official protective `local_emergency` warnings/watches) while retaining secondary BBC news (with display deduplication across BBC World and BBC US & Canada in **News & context**), minor or distant earthquakes, space-weather informational notices, routine local notices/advisories, and hurricane/convective outlooks under **News & context** and **All (raw)**; these awareness view filters do not alter collection or Home Assistant eligibility. The topbar includes a local light/dark theme override that defaults to the system color scheme and persists in browser storage. Additional primary-source hosts require explicit opt-in Chrome `optional_host_permissions` granted via user gesture and packaged local adapters only.

Current NWS items from a fresh, successful source take retention priority over historical news and earthquake items. The room still bounds its stored collection to 500 events. A separate history-limit notice records the most recent global-cap loss and persists across restarts for up to seven days after that loss; removing all previous source identities clears it. Partial reconfiguration can retain the notice because the origin of already omitted history is unknown. It does not keep the freshness/failure banner permanently open. Per-provider truncation is reported separately. All cached items age out after seven days without a new collection. Retained non-expired items from a disabled, failed or overdue source are labeled as "Cached · source unavailable" rather than implying current confirmation, including NWS items also marked "Not in latest results". With every source disabled, collector health is neutral and the empty view explains that collection is disabled. Source fetch counts describe retrieved items and can exceed retained history. During a collector disconnect, cached source and item ages continue to update while the disconnect notice remains visible and collector controls remain disabled.

The optional **Open third-party context (non-authoritative)** link opens a separate display, initially World Monitor. The room labels it as non-authoritative. It is not an issuing authority, a source of automatic household alarms, or a claim of verified latency. Change the link through the advanced JSON editor in room settings. The display-link setting is `room.context_dashboard`; older imports using `primary_dashboard` are normalized to this name. Set it to `null` to hide the link; an explicit value takes precedence over a legacy key, including explicit `null`. HTTP(S) links remain supported for compatibility; use HTTPS where available.

## Develop and verify

With Node 22.19 or newer and Python 3.11 or newer:

```sh
npm ci
npx playwright install chromium
npm run check
python3 tools/check_public_hygiene.py
npm run test:browser
npm run package
```

`python3 tools/check_public_hygiene.py` checks tracked paths against private/generated exclusions, verifies `.gitignore` ignore rules, scans tracked UTF-8 staged Git index blobs and differing working-tree files for credential patterns, verifies reproducible ZIP digests, `manifest.json` parity, and archive entry safety via `tools/package.py`, and checks staged and working-tree `docs/INDEX.md` file references and relative links against `git ls-files`. Public CI in `.github/workflows/ci.yml` runs pinned `ruff==0.15.12` checks, `npm run check`, `python3 -X dev -W error -m unittest discover -s tests/ha -p 'test_*.py'`, `python3 tools/check_public_hygiene.py`, and `npm run test:browser` without live external network smoke tests or physical Home Assistant commissioning.

Browser tests use fixtures and isolated profiles. `node tools/live-browser-smoke.mjs` performs optional anonymous read-only collection. Packaging creates separate room and HA archives in `dist/`. See [the validation report](reports/VALIDATION.md) for recorded evidence and its limits. The [HA guide](ha/README.md) describes optional isolated tests against installed HA interfaces.

## Future work

The primary-source roadmap covers research, adapters and verification. O4 is a future managed-compute alternative; physical household commissioning remains separate from local automated tests.
