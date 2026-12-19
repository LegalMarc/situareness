import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import {
  DEFAULT_MIN_EARTHQUAKE_MAGNITUDE,
  LEVEL_ACTION_LABELS,
  LOCATION_NAMESPACES,
  companionPrompt,
  deduplicateNewsEvents,
  eventLevel,
  eventMagnitude,
  eventTimestamp,
  extractPolygons,
  filterSourceRows,
  formatDuration,
  formatUptime,
  inspectorKpis,
  invalidateStaleAssociations,
  isEventSourceUnavailable,
  isParserBroken,
  isPrimaryLevel1,
  isSignificantAlert,
  lagStages,
  lagSummary,
  matchesEvent,
  nearestCameras,
  nwsAwarenessLifecycle,
  parsePublicConfig,
  parserBrokenBanners,
  permissionOriginPattern,
  polygonBounds,
  provenancePill,
  publicConfig,
  relativeAge,
  safeHttpUrl,
  sourceFreshness,
  sourceRows,
  telemetryView,
  triageBuckets,
  validateAppliancePairing,
  validateNamespaceValue,
} from "../../extension/ui/helpers.mjs";
import {
  PRIVACY_PILL_TEXT,
  RADAR_FRAMES,
  clampZoom,
  fitView,
  project,
  radarState,
  unproject,
} from "../../extension/ui/map-canvas.mjs";
import { validateConfig } from "../../extension/lib/config.js";

const defaults = JSON.parse(
  await readFile(
    new URL("../../extension/defaults/config.json", import.meta.url),
  ),
);

test("safeHttpUrl accepts public HTTP URLs and rejects unsafe schemes and credentials", () => {
  assert.equal(
    safeHttpUrl("https://example.org/story?id=2"),
    "https://example.org/story?id=2",
  );
  assert.equal(safeHttpUrl("javascript:alert(1)"), null);
  assert.equal(safeHttpUrl("file:///etc/passwd"), null);
  assert.equal(safeHttpUrl("https://user:pass@example.org"), null);
  assert.equal(safeHttpUrl(undefined), null);
});

test("publicConfig strips private location/device material and secrets, and forces actions off", () => {
  const cleaned = publicConfig({
    schema_version: 1,
    live_actions_enabled: true,
    api_token: "private",
    enrolled_iphones: [{ id: "secret-device" }],
    locations: [
      {
        id: "nyc_sample",
        household_exposure: { lat: 40.7 },
        google_speaker_targets: ["speaker"],
        horn_targets: ["horn"],
        latitude: 40.71,
        longitude: -73.95,
        awareness_area: {
          state: "NY",
          county_fips: ["36005", "36047", "36061", "36081", "36085"],
          coordinates: [40.7, -73.9],
        },
        name: "New York City, NY",
      },
    ],
  });
  assert.equal(cleaned.live_actions_enabled, false);
  assert.deepEqual(cleaned.enrolled_iphones, []);
  assert.equal("api_token" in cleaned, false);
  assert.deepEqual(cleaned.locations[0], {
    id: "nyc_sample",
    name: "New York City, NY",
    awareness_area: {
      state: "NY",
      county_fips: ["36005", "36047", "36061", "36081", "36085"],
    },
    household_exposure: null,
    google_speaker_targets: [],
    horn_targets: [],
  });
  assert.equal("latitude" in cleaned.locations[0], false);
  assert.equal("longitude" in cleaned.locations[0], false);
  assert.equal("coordinates" in cleaned.locations[0].awareness_area, false);
});

test("default browser settings round-trip through export and runtime validation", () => {
  const exported = publicConfig(defaults);
  assert.doesNotThrow(() =>
    validateConfig(parsePublicConfig(JSON.stringify(exported))),
  );
  assert.deepEqual(
    exported.locations.map((place) => place.awareness_area),
    defaults.locations.map((place) => place.awareness_area),
  );
  assert.equal(
    exported.sources.find((source) => source.id === "nws").interval_minutes,
    1,
  );
  assert.equal(
    exported.sources.find((source) => source.id === "usgs").interval_minutes,
    1,
  );
  assert.match(
    exported.sources.find((source) => source.id === "usgs").url,
    /all_hour\.geojson$/,
  );
});

test("configuration import requires supported public schema", () => {
  assert.throws(() => parsePublicConfig("{"), /valid JSON/);
  assert.throws(
    () => parsePublicConfig('{"schema_version":2}'),
    /schema version 1/,
  );
  const input = {
    schema_version: 1,
    room: {},
    alarm_policy: {},
    locations: [{ id: "x", household_exposure: "private" }],
  };
  assert.deepEqual(parsePublicConfig(JSON.stringify(input)).locations, [
    {
      id: "x",
      household_exposure: null,
      google_speaker_targets: [],
      horn_targets: [],
    },
  ]);
});

test("source health goes stale after twice its polling interval, but failures remain errors", () => {
  const now = Date.parse("2026-11-15T12:00:00Z");
  assert.equal(
    sourceFreshness(
      {
        status: "ok",
        interval_minutes: 2,
        last_success_at: "2026-11-15T11:57:00Z",
      },
      now,
    ),
    "ok",
  );
  assert.equal(
    sourceFreshness(
      {
        status: "ok",
        interval_minutes: 2,
        last_success_at: "2026-11-15T11:55:00Z",
      },
      now,
    ),
    "stale",
  );
  assert.equal(
    sourceFreshness(
      {
        status: "ok",
        interval_minutes: 10,
        last_success_at: "2026-11-15T11:41:00Z",
      },
      now,
    ),
    "ok",
  );
  assert.equal(
    sourceFreshness(
      {
        status: "ok",
        interval_minutes: 10,
        last_success_at: "2026-11-15T11:41:00Z",
      },
      now + 2 * 60_000,
    ),
    "stale",
  );
  assert.equal(
    sourceFreshness(
      { status: "error", last_success_at: "2026-11-15T11:59:00Z" },
      now,
    ),
    "error",
  );
});

test("event filtering handles optional fields and place associations without assuming exposure", () => {
  const places = [{ id: "nyc_sample", name: "New York City, NY" }];
  assert.equal(
    matchesEvent(
      {
        title: "Wind warning",
        category: "weather",
        location_ids: ["nyc_sample"],
      },
      { query: "new york", category: "weather", locationId: "nyc_sample" },
      places,
    ),
    true,
  );
  assert.equal(
    matchesEvent(
      { title: "Wind warning", category: "weather" },
      { query: "wind", locationId: "nyc_sample" },
      places,
    ),
    false,
  );
  assert.equal(matchesEvent({}, { category: "other" }, places), true);
});

test("relativeAge gives safe labels for unknown and old timestamps", () => {
  assert.equal(relativeAge(null), "No successful fetch");
  assert.equal(
    relativeAge("2026-11-15T11:00:00Z", Date.parse("2026-11-15T12:05:00Z")),
    "1h ago",
  );
});

test("event ordering uses the later publication or update time and labels collection fallback", () => {
  assert.deepEqual(
    eventTimestamp({
      published_at: "2026-11-15T11:00:00Z",
      updated_at: "2026-11-15T11:30:00Z",
    }),
    {
      timestamp: Date.parse("2026-11-15T11:30:00Z"),
      value: "2026-11-15T11:30:00.000Z",
      label: "Updated",
    },
  );
  assert.equal(
    eventTimestamp({
      published_at: "2026-11-15T11:30:00Z",
      updated_at: "2026-11-15T11:00:00Z",
    }).label,
    "Published",
  );
  assert.equal(
    eventTimestamp({ collected_at: "2026-11-15T10:00:00Z" }).label,
    "Collected",
  );
  assert.equal(eventTimestamp({}).label, "Time unknown");
});

test("NWS lifecycle remains distinct from actual/test status and expiry wins over cache presence", () => {
  const now = Date.parse("2026-11-15T12:00:00Z");
  assert.equal(
    nwsAwarenessLifecycle(
      {
        source_id: "weather_alerts",
        category: "weather",
        official: true,
        status: "actual",
        awareness_lifecycle: "current",
      },
      now,
    ),
    "current",
  );
  assert.equal(
    nwsAwarenessLifecycle(
      {
        source_id: "weather_alerts",
        category: "weather",
        official: true,
        status: "test",
        awareness_lifecycle: "not_in_latest_fetch",
      },
      now,
    ),
    "not_in_latest_fetch",
  );
  assert.equal(
    nwsAwarenessLifecycle(
      {
        source_id: "nws",
        awareness_lifecycle: "current",
        expires_at: "2026-11-15T11:59:00Z",
      },
      now,
      [{ id: "nws", kind: "nws" }],
    ),
    "expired",
  );
  assert.equal(
    nwsAwarenessLifecycle({ source_id: "nws", status: "actual" }, now, [
      { id: "nws", kind: "nws" },
    ]),
    "unknown",
  );
  assert.equal(
    nwsAwarenessLifecycle(
      { source_id: "usgs", awareness_lifecycle: "current" },
      now,
    ),
    null,
  );
  assert.equal(
    nwsAwarenessLifecycle(
      {
        source_id: "nws",
        awareness_lifecycle: "current",
        category: "news",
        official: true,
      },
      now,
    ),
    null,
  );
});

test("disabled source health is neutral even when old or failed", () => {
  assert.equal(
    sourceFreshness({
      enabled: false,
      status: "error",
      last_success_at: "2020-01-01T00:00:00Z",
    }),
    "disabled",
  );
  assert.equal(
    sourceFreshness({
      enabled: false,
      status: "ok",
      last_success_at: "2020-01-01T00:00:00Z",
    }),
    "disabled",
  );
});

test("legacy dashboard imports normalize to the optional context dashboard", () => {
  const legacy = structuredClone(defaults);
  legacy.room.primary_dashboard = legacy.room.context_dashboard;
  delete legacy.room.context_dashboard;
  const cleaned = parsePublicConfig(JSON.stringify(legacy));
  assert.equal(
    cleaned.room.context_dashboard,
    "https://www.worldmonitor.app/dashboard",
  );
  assert.equal(Object.hasOwn(cleaned.room, "primary_dashboard"), false);
  const direct = validateConfig(legacy);
  assert.equal(direct.room.context_dashboard, cleaned.room.context_dashboard);
  assert.equal(Object.hasOwn(direct.room, "primary_dashboard"), false);
  const normalized = validateConfig(cleaned);
  assert.equal(
    normalized.room.context_dashboard,
    cleaned.room.context_dashboard,
  );
  assert.equal(Object.hasOwn(normalized.room, "primary_dashboard"), false);
});

test("explicit null context dashboard overrides a legacy URL", () => {
  const config = structuredClone(defaults);
  config.room.context_dashboard = null;
  config.room.primary_dashboard = "https://example.com/legacy";
  assert.equal(publicConfig(config).room.context_dashboard, null);
  assert.equal(validateConfig(config).room.context_dashboard, null);
});

test("weather presence is marked cached when its source is unavailable or overdue", () => {
  const now = Date.now();
  const event = {
    source_id: "nws",
    awareness_lifecycle: "current",
    category: "weather",
    official: true,
  };
  const sources = [{ id: "nws", kind: "nws", interval_minutes: 1 }];
  for (const source of [
    {
      id: "nws",
      enabled: false,
      status: "ok",
      last_success_at: new Date(now).toISOString(),
    },
    {
      id: "nws",
      enabled: true,
      status: "error",
      last_success_at: new Date(now).toISOString(),
    },
    {
      id: "nws",
      enabled: true,
      status: "ok",
      last_success_at: new Date(now - 180_000).toISOString(),
    },
  ])
    assert.equal(
      nwsAwarenessLifecycle(event, now, sources, [source]),
      "cached",
    );
  assert.equal(
    nwsAwarenessLifecycle(event, now, sources, [
      {
        id: "nws",
        enabled: true,
        status: "ok",
        last_success_at: new Date(now).toISOString(),
      },
    ]),
    "current",
  );
});

test("weather lifecycle tolerates absent source configuration", () => {
  const event = {
    source_id: "nws",
    awareness_lifecycle: "current",
    category: "weather",
    official: true,
  };
  assert.equal(
    nwsAwarenessLifecycle(event, Date.now(), null, [
      { id: "nws", status: "error" },
    ]),
    "cached",
  );
});

test("a source timestamp in the future is not presented as fresh", () => {
  const now = Date.now();
  assert.equal(
    sourceFreshness(
      { status: "ok", interval_minutes: 1, last_success_at: new Date(now + 60_000).toISOString() },
      now,
    ),
    "stale",
  );
});

test("USGS and BBC items are marked cached when their source is unavailable or overdue", () => {
  const now = Date.now();
  const sources = [
    { id: "usgs", kind: "usgs", interval_minutes: 1 },
    { id: "bbc_world", kind: "rss", interval_minutes: 5 },
  ];
  const usgsEvent = { source_id: "usgs", category: "earthquake" };
  const bbcEvent = { source_id: "bbc_world", category: "news" };

  assert.equal(nwsAwarenessLifecycle(usgsEvent, now, sources), null);
  assert.equal(nwsAwarenessLifecycle(bbcEvent, now, sources), null);

  assert.equal(
    nwsAwarenessLifecycle(usgsEvent, now, sources, [
      {
        id: "usgs",
        enabled: true,
        status: "ok",
        last_success_at: new Date(now).toISOString(),
      },
    ]),
    null,
  );
  assert.equal(
    nwsAwarenessLifecycle(bbcEvent, now, sources, [
      {
        id: "bbc_world",
        enabled: true,
        status: "ok",
        last_success_at: new Date(now).toISOString(),
      },
    ]),
    null,
  );

  for (const [event, id, staleAgeMs] of [
    [usgsEvent, "usgs", 180_000],
    [bbcEvent, "bbc_world", 660_000],
  ]) {
    for (const source of [
      {
        id,
        enabled: false,
        status: "ok",
        last_success_at: new Date(now).toISOString(),
      },
      {
        id,
        enabled: true,
        status: "error",
        last_success_at: new Date(now).toISOString(),
      },
      {
        id,
        enabled: true,
        status: "ok",
        last_success_at: new Date(now - staleAgeMs).toISOString(),
      },
    ]) {
      assert.equal(
        nwsAwarenessLifecycle(event, now, sources, [source]),
        "cached",
      );
    }
    assert.equal(nwsAwarenessLifecycle(event, now, sources, []), "cached");
  }
});

test("non-expired NWS items with missing/unknown lifecycle become cached when unavailable, while not_in_latest_fetch and expired preserve lifecycle", () => {
  const now = Date.now();
  const sources = [{ id: "nws", kind: "nws", interval_minutes: 1 }];
  const failedState = [
    {
      id: "nws",
      enabled: true,
      status: "error",
      last_success_at: new Date(now).toISOString(),
    },
  ];
  const freshState = [
    {
      id: "nws",
      enabled: true,
      status: "ok",
      last_success_at: new Date(now).toISOString(),
    },
  ];
  const notLatest = {
    source_id: "nws",
    category: "weather",
    official: true,
    awareness_lifecycle: "not_in_latest_fetch",
    expires_at: new Date(now + 60 * 60_000).toISOString(),
  };
  const missingLifecycle = {
    source_id: "nws",
    category: "weather",
    official: true,
    expires_at: new Date(now + 60 * 60_000).toISOString(),
  };
  const unknownLifecycle = {
    ...missingLifecycle,
    awareness_lifecycle: "unrecognized",
  };
  const expired = {
    source_id: "nws",
    category: "weather",
    official: true,
    awareness_lifecycle: "current",
    expires_at: new Date(now - 60_000).toISOString(),
  };

  assert.equal(isEventSourceUnavailable(notLatest, now, sources), false);
  assert.equal(
    isEventSourceUnavailable(notLatest, now, sources, freshState),
    false,
  );
  assert.equal(
    isEventSourceUnavailable(notLatest, now, sources, failedState),
    true,
  );

  assert.equal(
    nwsAwarenessLifecycle(notLatest, now, sources, failedState),
    "not_in_latest_fetch",
  );
  assert.equal(
    nwsAwarenessLifecycle(missingLifecycle, now, sources, failedState),
    "cached",
  );
  assert.equal(
    nwsAwarenessLifecycle(unknownLifecycle, now, sources, failedState),
    "cached",
  );
  assert.equal(
    nwsAwarenessLifecycle(missingLifecycle, now, sources, freshState),
    "unknown",
  );
  assert.equal(
    nwsAwarenessLifecycle(expired, now, sources, failedState),
    "expired",
  );
});

test("isEventSourceUnavailable and nwsAwarenessLifecycle fall back to state.interval_minutes when sources config is empty or null", () => {
  const now = Date.now();
  const threeMinutesAgo = new Date(now - 3 * 60_000).toISOString();
  const stateWithInterval = [
    {
      id: "nws",
      enabled: true,
      status: "ok",
      interval_minutes: 1,
      last_success_at: threeMinutesAgo,
    },
    {
      id: "usgs",
      enabled: true,
      status: "ok",
      interval_minutes: 1,
      last_success_at: threeMinutesAgo,
    },
  ];
  const weatherEvent = {
    source_id: "nws",
    category: "weather",
    official: true,
    awareness_lifecycle: "current",
  };
  const usgsEvent = { source_id: "usgs", category: "earthquake" };

  for (const omittedSources of [[], null]) {
    assert.equal(
      isEventSourceUnavailable(
        weatherEvent,
        now,
        omittedSources,
        stateWithInterval,
      ),
      true,
    );
    assert.equal(
      isEventSourceUnavailable(
        usgsEvent,
        now,
        omittedSources,
        stateWithInterval,
      ),
      true,
    );
    assert.equal(
      nwsAwarenessLifecycle(
        weatherEvent,
        now,
        omittedSources,
        stateWithInterval,
      ),
      "cached",
    );
    assert.equal(
      nwsAwarenessLifecycle(usgsEvent, now, omittedSources, stateWithInterval),
      "cached",
    );
  }

  // Also verify when sources lists other providers (no matching config) or omits interval_minutes.
  const partialSources = [{ id: "nws" }, { id: "bbc_world", interval_minutes: 5 }];
  assert.equal(
    isEventSourceUnavailable(weatherEvent, now, partialSources, stateWithInterval),
    true,
  );
  assert.equal(
    isEventSourceUnavailable(usgsEvent, now, partialSources, stateWithInterval),
    true,
  );

  // A longer state.interval_minutes (5m) remains ok at 3 minutes old when unconfigured,
  // while an explicit config.interval_minutes overrides state.interval_minutes.
  const fiveMinuteState = [
    {
      id: "usgs",
      enabled: true,
      status: "ok",
      interval_minutes: 5,
      last_success_at: threeMinutesAgo,
    },
  ];
  const unconfigured = [].find((source) => source.id === "usgs");
  assert.equal(
    sourceFreshness(
      {
        ...fiveMinuteState[0],
        interval_minutes:
          unconfigured?.interval_minutes ?? fiveMinuteState[0].interval_minutes,
      },
      now,
    ),
    "ok",
  );
  assert.equal(
    isEventSourceUnavailable(usgsEvent, now, [], fiveMinuteState),
    false,
  );
  assert.equal(
    isEventSourceUnavailable(
      usgsEvent,
      now,
      [{ id: "usgs", interval_minutes: 1 }],
      fiveMinuteState,
    ),
    true,
  );
});

test("eventMagnitude prefers numeric magnitude and falls back to title parsing", () => {
  assert.equal(DEFAULT_MIN_EARTHQUAKE_MAGNITUDE, 4.0);
  assert.equal(eventMagnitude({ magnitude: 4.5, title: "M 1.0 - Ignored" }), 4.5);
  assert.equal(eventMagnitude({ magnitude: 0 }), 0);
  assert.equal(eventMagnitude({ magnitude: -0.6 }), -0.6);
  assert.equal(eventMagnitude({ title: "M 4.2 - 10 km W of Sample" }), 4.2);
  assert.equal(eventMagnitude({ title: "Magnitude 3.9 earthquake" }), 3.9);
  assert.equal(eventMagnitude({ title: "M -0.2 - Micro tremor" }), -0.2);
  assert.equal(eventMagnitude({ title: "Earthquake report" }), null);
  assert.equal(eventMagnitude({}), null);
});

test("isSignificantAlert classifies weather, earthquakes by magnitude, news, and official other events", () => {
  assert.equal(isSignificantAlert({ category: "weather" }), true);
  assert.equal(
    isSignificantAlert({ category: "earthquake", magnitude: 4.0 }),
    true,
  );
  assert.equal(
    isSignificantAlert({ category: "earthquake", title: "Magnitude 4.1 earthquake" }),
    true,
  );
  assert.equal(
    isSignificantAlert({ category: "earthquake", magnitude: 3.9 }),
    false,
  );
  assert.equal(
    isSignificantAlert({ category: "earthquake", magnitude: -0.5 }),
    false,
  );
  assert.equal(
    isSignificantAlert({ category: "earthquake", title: "Unknown magnitude quake" }),
    true,
  );
  assert.equal(
    isSignificantAlert(
      { category: "earthquake", magnitude: 3.5 },
      { minEarthquakeMagnitude: 3.0 },
    ),
    true,
  );
  assert.equal(isSignificantAlert({ category: "news", official: false }), false);
  assert.equal(isSignificantAlert({ category: "other", official: true }), true);
  assert.equal(isSignificantAlert({ category: "other", official: false }), false);
});

test("deduplicateNewsEvents merges duplicate BBC stories without mutating inputs or touching non-news events", () => {
  const worldItem = Object.freeze({
    id: "bbc_world:story-1",
    source_id: "bbc_world",
    source_name: "BBC News World",
    category: "news",
    title: "Shared headline",
    url: "https://WWW.BBC.COM/news/story-1/#top",
    published_at: "2026-11-15T12:00:00Z",
  });
  const usCanadaItem = Object.freeze({
    id: "bbc_us_canada:story-1",
    source_id: "bbc_us_canada",
    source_name: "BBC News US & Canada",
    category: "news",
    title: "Shared headline",
    url: "https://www.bbc.com/news/story-1",
    published_at: "2026-11-15T12:05:00Z",
  });
  const titleOnlyA = Object.freeze({
    id: "bbc_world:no-url",
    source_id: "bbc_world",
    source_name: "BBC News World",
    category: "news",
    title: "  Breaking Brief  ",
    published_at: "2026-11-15T11:00:00Z",
  });
  const titleOnlyB = Object.freeze({
    id: "bbc_us_canada:no-url",
    source_id: "bbc_us_canada",
    source_name: "BBC News US & Canada",
    category: "news",
    title: "breaking brief",
    published_at: "2026-11-15T10:00:00Z",
  });
  const weatherA = Object.freeze({
    id: "nws:1",
    source_id: "nws",
    source_name: "NWS",
    category: "weather",
    title: "Storm warning",
    url: "https://api.weather.gov/alerts/1",
  });
  const weatherB = Object.freeze({
    id: "nws:2",
    source_id: "nws",
    source_name: "NWS",
    category: "weather",
    title: "Storm warning",
    url: "https://api.weather.gov/alerts/1",
  });

  const merged = deduplicateNewsEvents([
    worldItem,
    usCanadaItem,
    titleOnlyA,
    titleOnlyB,
    weatherA,
    weatherB,
  ]);
  assert.equal(merged.length, 4);
  assert.equal(merged[0].id, "bbc_us_canada:story-1");
  assert.equal(merged[0].published_at, "2026-11-15T12:05:00Z");
  assert.deepEqual(merged[0].source_names, [
    "BBC News US & Canada",
    "BBC News World",
  ]);
  assert.equal(merged[0].duplicate_count, 2);

  assert.equal(merged[1].id, "bbc_world:no-url");
  assert.deepEqual(merged[1].source_names, [
    "BBC News World",
    "BBC News US & Canada",
  ]);
  assert.equal(merged[1].duplicate_count, 2);

  assert.equal(merged[2], weatherA);
  assert.equal(merged[3], weatherB);
});

test("deduplicateNewsEvents prefers healthy source copy and fresher collected_at on equal published_at", () => {
  const now = Date.parse("2026-11-15T12:10:00Z");
  const sources = [
    { id: "bbc_world", kind: "rss", interval_minutes: 5 },
    { id: "bbc_us_canada", kind: "rss", interval_minutes: 5 },
  ];
  const worldFailed = {
    id: "bbc_world",
    enabled: true,
    status: "error",
    last_success_at: "2026-11-15T12:00:00Z",
  };
  const usCanadaHealthy = {
    id: "bbc_us_canada",
    enabled: true,
    status: "ok",
    last_success_at: "2026-11-15T12:09:00Z",
  };
  const usCanadaFailed = {
    id: "bbc_us_canada",
    enabled: false,
    status: "ok",
    last_success_at: "2026-11-15T12:09:00Z",
  };

  const worldItem = Object.freeze({
    id: "bbc_world:story-health",
    source_id: "bbc_world",
    source_name: "BBC News World",
    category: "news",
    title: "Shared headline",
    url: "https://www.bbc.com/news/story-health",
    published_at: "2026-11-15T12:00:00Z",
    collected_at: "2026-11-15T12:01:00Z",
  });
  const usCanadaItem = Object.freeze({
    id: "bbc_us_canada:story-health",
    source_id: "bbc_us_canada",
    source_name: "BBC News US & Canada",
    category: "news",
    title: "Shared headline",
    url: "https://www.bbc.com/news/story-health/",
    published_at: "2026-11-15T12:00:00Z",
    collected_at: "2026-11-15T12:08:00Z",
  });

  // Unavailable world copy first, healthy US & Canada copy second -> picks healthy copy.
  const partialStates = [worldFailed, usCanadaHealthy];
  const merged = deduplicateNewsEvents([worldItem, usCanadaItem], {
    now,
    sources,
    sourceStates: partialStates,
  });
  assert.equal(merged.length, 1);
  assert.equal(merged[0].id, "bbc_us_canada:story-health");
  assert.deepEqual(merged[0].source_names, [
    "BBC News US & Canada",
    "BBC News World",
  ]);
  assert.equal(
    nwsAwarenessLifecycle(merged[0], now, sources, partialStates),
    null,
  );

  // Reverse order (healthy first, unavailable second) still keeps healthy copy even if unavailable has newer published_at.
  const newerFailedWorld = Object.freeze({
    ...worldItem,
    published_at: "2026-11-15T12:05:00Z",
  });
  const mergedReverse = deduplicateNewsEvents([usCanadaItem, newerFailedWorld], {
    now,
    sources,
    sourceStates: partialStates,
  });
  assert.equal(mergedReverse.length, 1);
  assert.equal(mergedReverse[0].id, "bbc_us_canada:story-health");
  assert.deepEqual(mergedReverse[0].source_names, [
    "BBC News US & Canada",
    "BBC News World",
  ]);
  assert.equal(
    nwsAwarenessLifecycle(mergedReverse[0], now, sources, partialStates),
    null,
  );

  // Equal availability and equal published_at tie-breaks by fresher collected_at.
  const bothHealthy = [
    { ...worldFailed, status: "ok", last_success_at: "2026-11-15T12:09:00Z" },
    usCanadaHealthy,
  ];
  const mergedTieBreak = deduplicateNewsEvents([worldItem, usCanadaItem], {
    now,
    sources,
    sourceStates: bothHealthy,
  });
  assert.equal(mergedTieBreak.length, 1);
  assert.equal(mergedTieBreak[0].id, "bbc_us_canada:story-health");
  assert.equal(
    nwsAwarenessLifecycle(mergedTieBreak[0], now, sources, bothHealthy),
    null,
  );

  // When both BBC feeds are unavailable, lifecycle still reports "cached".
  const bothUnavailable = [worldFailed, usCanadaFailed];
  const mergedBothDown = deduplicateNewsEvents([worldItem, usCanadaItem], {
    now,
    sources,
    sourceStates: bothUnavailable,
  });
  assert.equal(mergedBothDown.length, 1);
  assert.equal(
    nwsAwarenessLifecycle(mergedBothDown[0], now, sources, bothUnavailable),
    "cached",
  );
});

test("matchesEvent supports view modes while preserving default all behavior", () => {
  const weather = { category: "weather", title: "Wind advisory" };
  const bigQuake = { category: "earthquake", title: "M 4.5 quake", magnitude: 4.5 };
  const smallQuake = { category: "earthquake", title: "M 1.2 tremor", magnitude: 1.2 };
  const news = { category: "news", title: "World story" };

  assert.equal(matchesEvent(news, {}), true);
  assert.equal(matchesEvent(weather, { view: "alerts" }), true);
  assert.equal(matchesEvent(bigQuake, { view: "alerts" }), true);
  assert.equal(matchesEvent(smallQuake, { view: "alerts" }), false);
  assert.equal(matchesEvent(news, { view: "alerts" }), false);

  assert.equal(matchesEvent(weather, { view: "context" }), false);
  assert.equal(matchesEvent(bigQuake, { view: "context" }), false);
  assert.equal(matchesEvent(smallQuake, { view: "context" }), true);
  assert.equal(matchesEvent(news, { view: "context" }), true);

  assert.equal(matchesEvent(news, { view: "all" }), true);
  assert.equal(matchesEvent(smallQuake, { view: "all" }), true);
});

test("triageBuckets and isPrimaryLevel1 gate LEVEL 1 banner to primary actual non-stale events", () => {
  assert.equal(LEVEL_ACTION_LABELS[1], "LEVEL 1: IMMEDIATE PROTECTIVE ACTION");
  assert.equal(provenancePill("originator").text, "ORIGINATOR");
  assert.equal(provenancePill("authorized_distributor").text, "AUTH_DIST");
  assert.equal(provenancePill("secondary_aggregator").text, "SECONDARY");
  assert.equal(provenancePill("osint_estimate").text, "OSINT_EST");
  assert.equal(provenancePill("auto_stt").text, "[AUTO STT · UNVERIFIED]");
  assert.equal(eventLevel({ severity_level: 1 }), 1);
  assert.equal(eventLevel({ severity_level: 99 }), 3);

  const primaryL1 = { id: "a", severity_level: 1, provenance_role: "originator", status: "actual" };
  const authL1 = { id: "b", severity_level: 1, provenance_role: "authorized_distributor", status: "actual" };
  const osintL1 = { id: "c", severity_level: 1, provenance_role: "osint_estimate", status: "actual" };
  const sttL1 = { id: "d", severity_level: 1, provenance_role: "auto_stt", status: "actual" };
  const downgradedL1 = { id: "e", severity_level: 1, provenance_role: "originator", downgraded: true };
  const staleL1 = { id: "f", severity_level: 1, provenance_role: "originator", stale: true };
  const testL1 = { id: "g", severity_level: 1, provenance_role: "originator", status: "test" };
  const l2 = { id: "h", severity_level: 2, provenance_role: "originator" };
  const l3 = { id: "i", severity_level: 3, provenance_role: "secondary_aggregator" };

  assert.equal(isPrimaryLevel1(primaryL1), true);
  assert.equal(isPrimaryLevel1(authL1), true);
  assert.equal(isPrimaryLevel1(osintL1), false);
  assert.equal(isPrimaryLevel1(sttL1), false);
  assert.equal(isPrimaryLevel1(downgradedL1), false);
  assert.equal(isPrimaryLevel1(staleL1), false);
  assert.equal(isPrimaryLevel1(testL1), false);

  const buckets = triageBuckets([primaryL1, authL1, osintL1, l2, l3]);
  assert.equal(buckets[1].length, 3);
  assert.equal(buckets[2].length, 1);
  assert.equal(buckets[3].length, 1);
  assert.deepEqual(
    buckets.banner.map((e) => e.id),
    ["a", "b"],
  );
});

test("lagStages and lagSummary compute multi-stage lag with HTTP age and collection duration", () => {
  assert.equal(formatDuration(450), "450 ms");
  assert.equal(formatDuration(2500), "2.5 s");
  assert.equal(formatDuration(180_000), "3 min");
  assert.equal(formatDuration(null), "—");

  const event = {
    freshness: {
      event_origin_at: "2026-12-18T12:00:00Z",
      issued_at: "2026-12-18T12:00:10Z",
      fetched_at: "2026-12-18T12:00:25Z",
      http_age_seconds: 5,
      collection_duration_ms: 320,
    },
  };
  const lag = lagStages(event);
  assert.equal(lag.total_ms, 25_000);
  assert.equal(lag.segments.length, 2);
  assert.equal(lag.segments[0].ms, 10_000);
  assert.equal(lag.segments[1].ms, 15_000);
  const summary = lagSummary(event);
  assert.match(summary, /Lag 25 s/);
  assert.match(summary, /Origin→Issued 10 s/);
  assert.match(summary, /HTTP age 5\.0 s/);
  assert.match(summary, /fetch 320 ms/);
  assert.equal(lagSummary({}), "Lag unknown");
});

test("tactical map helpers extract polygons, project/unproject coordinates, and detect stale radar", () => {
  assert.equal(PRIVACY_PILL_TEXT, "Local PMTiles Basemap · Outbound Capped z9, 3×3 Ring");
  assert.equal(RADAR_FRAMES, 12);
  assert.equal(clampZoom(15), 9);
  assert.equal(clampZoom(1), 3);

  const polys = extractPolygons([
    {
      id: "nws:1",
      title: "Tornado Warning",
      severity_level: 1,
      geometry: {
        type: "Polygon",
        coordinates: [
          [
            [-74.05, 40.7],
            [-73.95, 40.7],
            [-73.95, 40.8],
            [-74.05, 40.7],
          ],
        ],
      },
    },
    { id: "nws:2", geometry: { type: "Point", coordinates: [-74, 40.7] } },
  ]);
  assert.equal(polys.length, 1);
  const bounds = polygonBounds(polys);
  assert.deepEqual(bounds, { minLon: -74.05, minLat: 40.7, maxLon: -73.95, maxLat: 40.8 });

  const size = { width: 800, height: 420 };
  const view = fitView(bounds, size);
  const pt = project(view, size, -74.0, 40.75);
  const roundTrip = unproject(view, size, pt.x, pt.y);
  assert.ok(Math.abs(roundTrip.lon - -74.0) < 1e-6);
  assert.ok(Math.abs(roundTrip.lat - 40.75) < 1e-6);

  const now = Date.parse("2026-12-18T12:00:00Z");
  assert.equal(radarState(null, now).stale, true);
  assert.equal(
    radarState({ observed_at: "2026-12-18T11:55:00Z", frames: [{}] }, now).stale,
    false,
  );
  assert.equal(
    radarState({ observed_at: "2026-12-18T11:30:00Z", frames: [{}] }, now).stale,
    true,
  );

  const near = nearestCameras(
    [
      { id: "dc", lat: 38.9, lon: -77.03 },
      { id: "nyc", lat: 40.75, lon: -73.98 },
    ],
    { lat: 40.72, lon: -74.0 },
    1,
  );
  assert.equal(near.length, 1);
  assert.equal(near[0].id, "nyc");
});

test("inspector helpers flag PARSER_BROKEN, filter rows, compute KPIs and telemetry view", () => {
  const inspector = {
    sources: [
      { id: "nws", name: "NWS", status: "ok", enabled: true, pull_lag_ms: 4000 },
    ],
    part_b_sources: [
      {
        id: "fedwire",
        name: "Fedwire Status",
        status: "PARSER_BROKEN",
        quarantined: true,
        consecutive_canary_failures: 2,
        broken_selector: "serviceStatus / Fedwire",
        stale_snapshot: [{ id: "old-1" }],
      },
      {
        id: "noaa_wr_rf",
        name: "NOAA Weather Radio STT",
        status: "ok",
        provenance_role: "auto_stt",
        push_lag_ms: 1200,
      },
    ],
    coverage: [
      { id: "nws", provenance_role: "originator" },
      { id: "fedwire", provenance_role: "originator" },
      { id: "noaa_wr_rf", provenance_role: "auto_stt" },
    ],
    appliance: {
      enabled: true,
      paired: true,
      last_health: {
        ram_used_pct: 42,
        cpu_temp_c: 51,
        uptime_s: 90_000,
        emmc_wear_pct: 10,
        rauc_slot: "A",
        rauc_status: "good",
      },
    },
  };

  assert.equal(isParserBroken(inspector.part_b_sources[0]), true);
  assert.equal(isParserBroken(inspector.sources[0]), false);

  const banners = parserBrokenBanners(inspector);
  assert.equal(banners.length, 1);
  assert.equal(banners[0].selector, "serviceStatus / Fedwire");
  assert.equal(banners[0].stale_snapshot_count, 1);

  const rows = sourceRows(inspector);
  assert.equal(filterSourceRows(rows, "all").length, 3);
  assert.equal(filterSourceRows(rows, "errors").length, 1);
  assert.equal(filterSourceRows(rows, "rf").length, 1);
  assert.equal(filterSourceRows(rows, "plane2").length, 1);

  const kpis = inspectorKpis(inspector, {
    sdr: [
      { id: "sdr0", lock: true, drops: 0, ppm: 0.4 },
      { id: "sdr1", lock: false, drops: 3, ppm: -0.2 },
    ],
  });
  assert.equal(kpis.sources.active, 2);
  assert.equal(kpis.sources.broken, 1);
  assert.equal(kpis.sdr.locked, 1);
  assert.equal(kpis.sdr.drops, 3);
  assert.equal(kpis.storage.emmc_wear_pct, 10);
  assert.equal(kpis.storage.rauc_slot, "A");

  const tel = telemetryView(inspector);
  assert.equal(tel.mode, "connected");
  assert.equal(tel.ram_pct, 42);
  assert.equal(formatUptime(tel.uptime_s), "1d 1h");
  assert.equal(telemetryView({ appliance: { paired: false, enabled: false } }).mode, "standalone");
});

test("location setup validates namespaces, invalidates stale associations, and validates appliance pairing", () => {
  assert.equal(LOCATION_NAMESPACES.length, 4);
  assert.equal(validateNamespaceValue("census_county", "36061").ok, true);
  assert.equal(validateNamespaceValue("census_county", "3606").ok, false);
  assert.equal(validateNamespaceValue("nws_zone", "nyz072").value, "NYZ072");
  assert.equal(validateNamespaceValue("same", "036061").ok, true);
  assert.equal(validateNamespaceValue("evac_zone", "Zone 1").ok, true);

  const { associations, dropped } = invalidateStaleAssociations(
    { place_id: "nyc_sample", census_county: "36061", nws_zone: "NYZ072", same: "036061", evac_zone: "Zone 1" },
    { place_id: "nyc_sample", census_county: "11001", nws_zone: "NYZ072", same: "036061", evac_zone: "Zone 1" },
  );
  assert.deepEqual(dropped, ["nws_zone", "same", "evac_zone"]);
  assert.equal(associations.nws_zone, "");
  assert.equal(associations.same, "");
  assert.equal(associations.evac_zone, "");

  const prompt = companionPrompt({ name: "Washington, DC" }, { census_county: "11001" });
  assert.match(prompt, /Washington, DC/);
  assert.match(prompt, /11001/);

  assert.equal(validateAppliancePairing("http://situareness.local:8443", "123456").ok, true);
  assert.equal(validateAppliancePairing("http://example.com", "123456").ok, false);
  assert.equal(validateAppliancePairing("http://situareness.local:8443", "12ab56").ok, false);
  assert.equal(permissionOriginPattern("http://situareness.local:8443"), "http://situareness.local/*");
});

test("v2 room UI files contain zero unsafe DOM sinks", async () => {
  const files = [
    "../../extension/room.html",
    "../../extension/room.js",
    "../../extension/ui/helpers.mjs",
    "../../extension/ui/map-canvas.mjs",
    "../../extension/ui/inspector.mjs",
  ];
  const sinkPattern = /\.(?:innerHTML|outerHTML|insertAdjacentHTML)\b|\beval\s*\(|\bnew\s+Function\s*\(|document\.write\s*\(/;
  for (const rel of files) {
    const text = await readFile(new URL(rel, import.meta.url), "utf8");
    assert.equal(sinkPattern.test(text), false, `Unsafe sink detected in ${rel}`);
  }
});
