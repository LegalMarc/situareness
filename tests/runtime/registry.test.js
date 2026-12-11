import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import {
  COARSE_LOCALITY_CENTERS,
  computeCoverageSummary,
  migrateSourcesToRegistry,
  PUBLIC_LOCALITIES,
  reconcileLocationChange,
  validateRegistryEntry,
  validateSourceRegistry,
} from "../../extension/lib/registry.js";
import {
  collectSource,
  retainEvents,
} from "../../extension/lib/collector.js";
import { describeSourceState, sourceFreshness } from "../../extension/lib/freshness.js";
import { normalizeJson } from "../../extension/lib/normalize.js";
import { validateConfig } from "../../extension/lib/config.js";
import {
  hasOriginPermission,
  originPatternForUrl,
  removeOriginPermission,
  requestOriginPermission,
} from "../../extension/lib/permissions.js";
import {
  buildCompanionSkillPrompt,
  isSignificantAlert,
  matchesEvent,
  parsePublicConfig,
  publicConfig,
} from "../../extension/ui/helpers.mjs";

const defaults = JSON.parse(
  await readFile(
    new URL("../../extension/defaults/config.json", import.meta.url),
  ),
);
const bundledRegistry = JSON.parse(
  await readFile(
    new URL("../../extension/defaults/source-registry.json", import.meta.url),
  ),
);

test("S1: source registry validates provenance, blocks executable fields, credentials, and enabled proposals", () => {
  const valid = validateSourceRegistry(bundledRegistry);
  assert.equal(valid.registry_version, 1);
  assert.equal(valid.entries.length, 10);
  assert.equal(
    valid.entries.filter((e) => e.runtime_support === "proposed" && !e.enabled).length,
    1,
  );
  const proposedEntry = bundledRegistry.entries.find(
    (e) => e.runtime_support === "proposed",
  );

  assert.throws(
    () =>
      validateRegistryEntry({
        ...bundledRegistry.entries[0],
        script: "alert(1)",
      }),
    /executable/,
  );
  assert.throws(
    () =>
      validateRegistryEntry({
        ...proposedEntry,
        enabled: true,
        interval_minutes: 5,
      }),
    /disabled|supported/i,
  );
  for (const badUrl of [
    "https://api.weather.gov/alerts/active?api_key=secret123",
    "https://api.weather.gov/alerts/active?access_token=secret123",
    "https://api.weather.gov/alerts/active?client_secret=secret123",
    "https://api.weather.gov/alerts/active#token=fragment123",
  ]) {
    assert.throws(
      () =>
        validateRegistryEntry({
          ...bundledRegistry.entries[0],
          endpoint_url: badUrl,
        }),
      /credentialed|Unsafe/,
    );
  }
  assert.throws(
    () =>
      validateRegistryEntry({
        ...bundledRegistry.entries[0],
        authority_evidence_url: null,
      }),
    /authority_evidence_url/,
  );

  // STD-W2-01: publicConfig and parsePublicConfig must reject hostile/malformed source_registry
  assert.throws(
    () =>
      publicConfig({
        ...defaults,
        source_registry: {
          registry_version: 1,
          entries: [{ ...bundledRegistry.entries[0], script: "alert(1)" }],
        },
      }),
    /executable/,
  );
  assert.throws(
    () =>
      parsePublicConfig(
        JSON.stringify({
          ...defaults,
          source_registry: {
            registry_version: 1,
            entries: [
              {
                ...proposedEntry,
                enabled: true,
                interval_minutes: 5,
              },
            ],
          },
        }),
      ),
    /disabled|supported/i,
  );
});

test("S1: legacy v1 sources migrate cleanly into versioned source_registry preserving gaps and unknown proposals", () => {
  const legacy = structuredClone(defaults);
  legacy.sources.push({
    id: "custom_unsupported_proposal",
    name: "Custom Proposed Feed",
    kind: "proposal",
    url: "https://example.org/alerts.json",
    enabled: true,
    interval_minutes: 10,
  });
  const migrated = migrateSourcesToRegistry(legacy, bundledRegistry);
  assert.equal(migrated.registry_version, 1);
  assert.equal(migrated.entries.find((e) => e.id === "nws").role, "originator");
  assert.equal(migrated.entries.find((e) => e.id === "bbc_world").role, "secondary");
  assert.equal(migrated.entries.find((e) => e.id === "notify_nyc").enabled, false);
  assert.equal(migrated.entries.find((e) => e.id === "alert_dc").enabled, false);
  const customProp = migrated.entries.find(
    (e) => e.id === "custom_unsupported_proposal",
  );
  assert.equal(customProp.runtime_support, "proposed");
  assert.equal(customProp.enabled, false);
  assert.equal(customProp.interval_minutes, null);

  // SPEC-W2-02: migrating without explicit bundledRegistry preserves full parity with defaults/source-registry.json
  const parityMigrated = migrateSourcesToRegistry(defaults, null);
  assert.equal(
    parityMigrated.entries.find((e) => e.id === "bbc_us_canada").channel_url,
    "https://www.bbc.com/news/us-canada",
  );
  assert.deepEqual(
    parityMigrated.entries.find((e) => e.id === "usgs").evidence_urls,
    bundledRegistry.entries.find((e) => e.id === "usgs").evidence_urls,
  );
  assert.ok(
    parityMigrated.entries.find((e) => e.id === "nws").notes.length > 0,
  );
});

test("S1: normalization records separate timestamps, clock skew, unparseable times, and refuses USGS issuance substitution", () => {
  const fetchTime = "2026-12-10T12:00:00.000Z";
  const nwsSource = defaults.sources[0];
  const usgsSource = defaults.sources[1];

  const nwsResults = normalizeJson(
    nwsSource,
    {
      features: [
        {
          id: "https://api.weather.gov/alerts/valid1",
          properties: {
            id: "https://api.weather.gov/alerts/valid1",
            sent: "2026-12-10T11:59:45.000Z",
            onset: "2026-12-10T11:58:00.000Z",
            expires: "2026-12-10T13:00:00.000Z",
            status: "Actual",
            headline: "Tornado Warning",
          },
        },
        {
          id: "https://api.weather.gov/alerts/badtime",
          properties: {
            id: "https://api.weather.gov/alerts/badtime",
            sent: "not-a-timestamp",
            status: "Actual",
            headline: "Flood Warning",
          },
        },
        {
          id: "https://api.weather.gov/alerts/skew",
          properties: {
            id: "https://api.weather.gov/alerts/skew",
            sent: "2026-12-10T12:05:00.000Z",
            status: "Actual",
            headline: "Future Clock Warning",
          },
        },
      ],
    },
    fetchTime,
  );
  const byId = Object.fromEntries(nwsResults.map((ev) => [ev.id, ev]));
  const nwsEv = byId["nws:https://api.weather.gov/alerts/valid1"];
  const badTimeEv = byId["nws:https://api.weather.gov/alerts/badtime"];
  const skewEv = byId["nws:https://api.weather.gov/alerts/skew"];
  assert.equal(nwsEv.issued_at, "2026-12-10T11:59:45.000Z");
  assert.equal(nwsEv.event_origin_at, "2026-12-10T11:58:00.000Z");
  assert.equal(nwsEv.fetched_at, fetchTime);
  assert.equal(nwsEv.first_seen_at, fetchTime);
  assert.equal(nwsEv.issuance_to_first_seen_ms, 15_000);
  assert.equal(nwsEv.timestamp_flags.issuance_delay_unknown, false);

  assert.equal(badTimeEv.issued_at, null);
  assert.equal(badTimeEv.timestamp_flags.unparseable_source_time, true);
  assert.equal(badTimeEv.timestamp_flags.issuance_delay_unknown, true);
  assert.equal(badTimeEv.issuance_to_first_seen_ms, null);

  assert.equal(skewEv.timestamp_flags.clock_skew, true);
  assert.equal(skewEv.issuance_delay_unknown, undefined);
  assert.equal(skewEv.timestamp_flags.issuance_delay_unknown, true);
  assert.equal(skewEv.issuance_to_first_seen_ms, null);

  const [quakeEv] = normalizeJson(
    usgsSource,
    {
      features: [
        {
          id: "us7000test",
          geometry: { type: "Point", coordinates: [-74.0, 40.7, 10] },
          properties: {
            title: "M 4.5 - Near NYC",
            place: "Near NYC",
            time: Date.parse("2026-12-10T11:55:00.000Z"),
            updated: Date.parse("2026-12-10T11:58:00.000Z"),
            mag: 4.5,
          },
        },
      ],
    },
    fetchTime,
  );
  assert.equal(quakeEv.event_origin_at, "2026-12-10T11:55:00.000Z");
  assert.equal(quakeEv.source_updated_at, "2026-12-10T11:58:00.000Z");
  assert.equal(quakeEv.issued_at, null);
  assert.equal(quakeEv.issuance_to_first_seen_ms, null);
  assert.equal(quakeEv.timestamp_flags.issuance_delay_unknown, true);

  // Subsequent poll preserves earlier first_seen_at rather than resetting delay.
  const poll2 = "2026-12-10T12:02:00.000Z";
  const [nwsRepoll] = normalizeJson(
    nwsSource,
    {
      features: [
        {
          id: "https://api.weather.gov/alerts/valid1",
          properties: {
            id: "https://api.weather.gov/alerts/valid1",
            sent: "2026-12-10T11:59:45.000Z",
            status: "Actual",
            headline: "Tornado Warning",
          },
        },
      ],
    },
    poll2,
  );
  const retained = retainEvents([nwsEv], [{ source: { id: "nws" }, source_kind: "nws", events: [nwsRepoll] }], new Date(poll2));
  assert.equal(retained.events[0].first_seen_at, fetchTime);
  assert.equal(retained.events[0].issuance_to_first_seen_ms, 15_000);
});

test("S1: collector records HTTP cache metadata, collection duration, partial truncation, and stale retention", async () => {
  const ticks = [
    new Date("2026-12-10T12:00:00.000Z"),
    new Date("2026-12-10T12:00:00.240Z"),
  ];
  const res = await collectSource(defaults.sources[0], null, {
    now: () => ticks.shift() || new Date("2026-12-10T12:00:00.240Z"),
    locations: defaults.locations,
    fetcher: async () =>
      new Response(JSON.stringify({ features: [], pagination: { next: "https://api.weather.gov/next" } }), {
        status: 200,
        headers: {
          date: "Thu, 10 Dec 2026 12:05:00 GMT",
          age: "300",
          "cache-control": "max-age=60",
          etag: '"abc123"',
        },
      }),
  });
  assert.equal(res.source.collection_duration_ms, 240);
  assert.equal(res.source.truncated, true);
  assert.equal(res.source.http_meta.age_seconds, 300);
  assert.equal(res.source.http_meta.clock_skew, true);
  assert.equal(sourceFreshness(res.source, Date.parse("2026-12-10T12:00:30.000Z")), "stale");
  assert.equal(
    describeSourceState(res.source, Date.parse("2026-12-10T12:00:30.000Z")).code,
    "authentic_but_stale",
  );

  // Healthy with 0 current items and normal Age
  const healthyEmpty = {
    ...res.source,
    http_meta: { ...res.source.http_meta, age_seconds: 5, clock_skew: false },
  };
  assert.equal(
    describeSourceState(healthyEmpty, Date.parse("2026-12-10T12:00:30.000Z")).code,
    "healthy_no_items",
  );

  // Proposed gap
  assert.equal(
    describeSourceState(
      bundledRegistry.entries.find((e) => e.runtime_support === "proposed"),
    ).code,
    "unsupported_proposed",
  );

  // Later failed fetch preserves previous success and cached metadata
  const failed = await collectSource(defaults.sources[0], healthyEmpty, {
    now: () => new Date("2026-12-10T12:01:00.000Z"),
    fetcher: async () => {
      throw new Error("network down");
    },
  });
  assert.equal(failed.source.status, "error");
  assert.equal(failed.source.last_success_at, "2026-12-10T12:00:00.240Z");
  assert.equal(describeSourceState(failed.source).code, "failed");
});

test("S2: explicit identifier namespaces, NWS SAME/UGC matching, locality switch invalidation, filters, and MV3 optional permissions", async () => {
  const cfg = structuredClone(defaults);
  cfg.locations[0] = structuredClone(PUBLIC_LOCALITIES.nyc_sample);
  cfg.locations[0].official_alert_enrollment = null;
  cfg.locations[0].verified_event_ingestion = null;
  cfg.locations[0].household_exposure = null;
  cfg.locations[0].google_speaker_targets = [];
  cfg.locations[0].horn_targets = [];
  cfg.locations.push({
    id: "custom_other_place",
    name: "Albany, NY",
    watch_enabled: true,
    timezone: "America/New_York",
    awareness_area: {
      state: "NY",
      county_fips: ["36001"],
      same_codes: ["036001"],
      nws_zones: ["NYZ052"],
      local_evacuation_zones: ["albany:zone-1"],
    },
    household_exposure: null,
    official_alert_enrollment: null,
    verified_event_ingestion: null,
    google_speaker_targets: [],
    horn_targets: [],
  });

  // Invalid UGC zone format rejected
  const badZoneCfg = structuredClone(cfg);
  badZoneCfg.locations[0].awareness_area.nws_zones = ["INVALID"];
  assert.throws(() => validateConfig(badZoneCfg), /awareness area/);

  // Coordinates rejected
  const coordCfg = structuredClone(cfg);
  coordCfg.locations[0].latitude = 40.7;
  assert.throws(() => validateConfig(coordCfg), /Private location/);

  // NWS matching respects explicit nws_zones and same_codes
  const [zoneEv] = normalizeJson(
    cfg.sources[0],
    {
      features: [
        {
          id: "https://api.weather.gov/alerts/ugc-only",
          properties: {
            id: "https://api.weather.gov/alerts/ugc-only",
            headline: "Coastal Flood Warning",
            status: "Actual",
            geocode: { UGC: ["NYZ072"], SAME: [] },
          },
        },
      ],
    },
    "2026-12-10T12:00:00.000Z",
    cfg.locations,
  );
  assert.deepEqual(zoneEv.location_ids, ["nyc_sample"]);

  // Replacing NYC with Chicago preserves custom_other_place and clears notify_nyc association
  const migrated = migrateSourcesToRegistry(cfg, bundledRegistry);
  assert.deepEqual(
    migrated.entries.find((e) => e.id === "notify_nyc").location_ids,
    ["nyc_sample"],
  );
  const switchedCfg = structuredClone({ ...cfg, source_registry: migrated });
  switchedCfg.locations[0] = {
    ...structuredClone(PUBLIC_LOCALITIES.chicago_sample),
    household_exposure: null,
    official_alert_enrollment: null,
    verified_event_ingestion: null,
    google_speaker_targets: [],
    horn_targets: [],
  };
  const reconciled = reconcileLocationChange(switchedCfg, cfg.locations);
  assert.ok(reconciled.locations.some((l) => l.id === "custom_other_place"));
  assert.deepEqual(
    reconciled.source_registry.entries.find((e) => e.id === "notify_nyc")
      .location_ids,
    [],
  );
  const coverage = computeCoverageSummary(reconciled, []);
  const chiCov = coverage.find((c) => c.location_id === "chicago_sample");
  assert.equal(chiCov.hazards.local_emergency, "uncovered");
  // Same-state Albany, NY must not inherit NYC municipal coverage (jurisdiction ambiguity)
  const albanyCov = coverage.find((c) => c.location_id === "custom_other_place");
  assert.equal(albanyCov.hazards.local_emergency, "uncovered");

  // Changed geographic codes on an existing loc.id (nyc_sample) must clear notify_nyc association
  const inPlaceEdited = structuredClone({ ...cfg, source_registry: migrated });
  inPlaceEdited.locations[0] = {
    ...inPlaceEdited.locations[0],
    awareness_area: structuredClone(PUBLIC_LOCALITIES.chicago_sample.awareness_area),
  };
  const inPlaceReconciled = reconcileLocationChange(inPlaceEdited, cfg.locations);
  assert.deepEqual(
    inPlaceReconciled.source_registry.entries.find((e) => e.id === "notify_nyc")
      .location_ids,
    [],
  );

  // County/state mismatch is rejected cleanly
  const mismatchCfg = structuredClone(cfg);
  mismatchCfg.locations[0].awareness_area = {
    state: "NY",
    county_fips: ["17031"],
  };
  assert.throws(() => validateConfig(mismatchCfg), /awareness area/);

  // Removing a supported source removes it from registry and marks hazard uncovered
  const removedUsgsCfg = structuredClone(cfg);
  removedUsgsCfg.sources = removedUsgsCfg.sources.filter((s) => s.id !== "usgs");
  removedUsgsCfg.source_registry = migrateSourcesToRegistry(
    removedUsgsCfg,
    bundledRegistry,
  );
  const removedCov = computeCoverageSummary(removedUsgsCfg, []).find(
    (c) => c.location_id === "nyc_sample",
  );
  assert.equal(removedCov.hazards.earthquakes, "uncovered");

  // SPEC-W2-05: sourceFreshness aligns with describeSourceState on HTTP clock skew
  const skewedSource = {
    ...defaults.sources[0],
    status: "ok",
    last_success_at: "2026-12-10T12:00:00.000Z",
    http_meta: { clock_skew: true, age_seconds: 1 },
  };
  assert.equal(
    sourceFreshness(skewedSource, Date.parse("2026-12-10T12:00:10.000Z")),
    "stale",
  );
  assert.equal(
    describeSourceState({ ...defaults.sources[0], status: "permission_required" }).code,
    "permission_required",
  );

  // Skill prompt omits private info and lists gaps
  const prompt = buildCompanionSkillPrompt(reconciled, coverage);
  assert.match(prompt, /Chicago, IL/);
  assert.match(prompt, /local_emergency/);
  assert.match(prompt, /v0\.1\.0/);

  // Awareness magnitude + coarse proximity filter separates distant quakes without altering raw view
  const distantQuake = {
    id: "usgs:far1",
    category: "earthquake",
    magnitude: 5.1,
    official: true,
    geometry: { type: "Point", coordinates: [140.0, 35.0, 10] }, // Japan
  };
  const nearQuake = {
    id: "usgs:near1",
    category: "earthquake",
    magnitude: 4.3,
    official: true,
    geometry: { type: "Point", coordinates: [-87.6, 41.9, 5] }, // Near Chicago
  };
  const opts = {
    minEarthquakeMagnitude: 4.0,
    maxEarthquakeDistanceKm: 500,
    referenceCenters: [COARSE_LOCALITY_CENTERS.chicago_sample],
  };
  assert.equal(isSignificantAlert(distantQuake, opts), false);
  assert.equal(isSignificantAlert(nearQuake, opts), true);
  assert.equal(matchesEvent(distantQuake, { ...opts, view: "alerts" }), false);
  assert.equal(matchesEvent(distantQuake, { ...opts, view: "context" }), true);
  assert.equal(matchesEvent(distantQuake, { ...opts, view: "all" }), true);

  // Optional MV3 permissions helper handles grant, denial, and revoke cleanly
  assert.equal(
    originPatternForUrl("https://services.swpc.noaa.gov/products/alerts.json"),
    "https://services.swpc.noaa.gov/*",
  );
  assert.equal(
    originPatternForUrl("http://services.swpc.noaa.gov/products/alerts.json"),
    null,
  );
  const deniedApi = {
    contains: async () => false,
    request: async () => false,
    remove: async () => false,
  };
  assert.equal(
    await hasOriginPermission("https://services.swpc.noaa.gov/products/alerts.json", deniedApi),
    false,
  );
  const denied = await requestOriginPermission(
    "https://services.swpc.noaa.gov/products/alerts.json",
    deniedApi,
  );
  assert.equal(denied.granted, false);
  assert.match(denied.error, /denied/);
  const grantedApi = {
    contains: async () => true,
    request: async () => true,
    remove: async () => true,
  };
  const granted = await requestOriginPermission(
    "https://services.swpc.noaa.gov/products/alerts.json",
    grantedApi,
  );
  assert.equal(granted.granted, true);
  assert.equal(
    await removeOriginPermission("https://services.swpc.noaa.gov/products/alerts.json", grantedApi),
    true,
  );

  // publicConfig round-trips awareness_filters and explicit namespaces without private leakage
  const cfgWithFilters = {
    ...cfg,
    room: {
      ...cfg.room,
      awareness_filters: { usgs_min_magnitude: 4.5, usgs_max_distance_km: 500 },
    },
  };
  const sanitized = publicConfig(cfgWithFilters);
  assert.deepEqual(sanitized.room.awareness_filters, {
    usgs_min_magnitude: 4.5,
    usgs_max_distance_km: 500,
  });
  assert.deepEqual(
    sanitized.locations[0].awareness_area.nws_zones,
    PUBLIC_LOCALITIES.nyc_sample.awareness_area.nws_zones,
  );
});

test("STD-W3-04: enabling notify_nyc scopes location_ids strictly to NYC without marking Washington, DC as monitored", () => {
  const cfg = structuredClone(defaults);
  const notifyEntry = bundledRegistry.entries.find((e) => e.id === "notify_nyc");
  cfg.sources.push({
    id: notifyEntry.id,
    name: notifyEntry.name,
    kind: notifyEntry.kind,
    url: notifyEntry.endpoint_url,
    enabled: true,
    interval_minutes: notifyEntry.interval_minutes,
  });

  const migrated = migrateSourcesToRegistry(cfg, bundledRegistry);
  const nycRegistryEntry = migrated.entries.find((e) => e.id === "notify_nyc");
  assert.equal(nycRegistryEntry.enabled, true);
  assert.deepEqual(nycRegistryEntry.location_ids, ["nyc_sample"]);

  const coverage = computeCoverageSummary({ ...cfg, source_registry: migrated }, []);
  const nycCov = coverage.find((c) => c.location_id === "nyc_sample");
  const dcCov = coverage.find((c) => c.location_id === "washington_dc_sample");
  assert.equal(nycCov.hazards.local_emergency, "monitored");
  assert.equal(dcCov.hazards.local_emergency, "researched_gap");
  assert.notEqual(dcCov.hazards.local_emergency, "monitored");
  assert.ok(dcCov.uncovered_hazards.includes("local_emergency"));

  const reconciled = reconcileLocationChange(
    { ...cfg, source_registry: migrated },
    cfg.locations,
  );
  assert.deepEqual(
    reconciled.source_registry.entries.find((e) => e.id === "notify_nyc")
      .location_ids,
    ["nyc_sample"],
  );
});
