import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { publicConfig } from "../../extension/ui/helpers.mjs";

const defaults = JSON.parse(
  await readFile(
    new URL("../../extension/defaults/config.json", import.meta.url),
  ),
);
const room = "chrome-extension://test/room.html";
const persisted = {};
const listeners = {};
let created = [];
let currentTabs = [];
let tabContexts = [];
let failure = false;
let alarm = null;
const emitter = (name) => ({
  addListener(fn) {
    listeners[name] = fn;
  },
});
globalThis.chrome = {
  runtime: {
    id: "test",
    getURL: (path) => `chrome-extension://test/${path}`,
    onMessage: emitter("message"),
    onInstalled: emitter("installed"),
    onStartup: emitter("startup"),
    getContexts: async (filter) =>
      filter?.contextTypes?.includes("TAB")
        ? tabContexts
        : [{ contextType: "OFFSCREEN_DOCUMENT" }],
    sendMessage: async () => ({
      ok: true,
      items: [
        {
          id: "bbc-one",
          url: "https://www.bbc.com/news/one",
          title: "Headline",
        },
      ],
      items_available: 1,
    }),
  },
  storage: {
    local: {
      get: async (key) => ({ [key]: structuredClone(persisted[key]) }),
      set: async (value) => Object.assign(persisted, structuredClone(value)),
    },
  },
  alarms: {
    get: async () => alarm,
    create: async (name, options) => {
      alarm = { name, ...options };
    },
    onAlarm: emitter("alarm"),
  },
  offscreen: { createDocument: async () => {} },
  action: { onClicked: emitter("action") },
  tabs: {
    query: async () => currentTabs,
    create: async (tab) => {
      created.push(tab);
    },
    update: async (id, tab) => {
      created.push({ id, ...tab });
    },
  },
  windows: {
    update: async (id, props) => {
      created.push({ windowId: id, ...props });
    },
  },
};
const originalFetch = globalThis.fetch;
globalThis.fetch = async (url) => {
  if (url.startsWith("chrome-extension:"))
    return new Response(JSON.stringify(defaults));
  if (failure && url.includes("weather.gov")) throw new Error("network secret");
  return new Response(
    url.includes("bbci.co.uk")
      ? "<rss></rss>"
      : JSON.stringify({
          features: [
            {
              id: "id1",
              properties: {
                id: "https://api.weather.gov/alerts/id1",
                title: "Quake",
                headline: "Weather",
                status: "Actual",
              },
            },
          ],
        }),
  );
};
await import("../../extension/background.js?first");
const send = (message, sender = { id: "test", url: room }) =>
  new Promise((resolve) => {
    const keep = listeners.message(message, sender, resolve);
    if (!keep && message.type === "PARSE_RSS_INTERNAL") resolve(undefined);
  });

test("worker initializes, collects, isolates failures and restores state after restart", async () => {
  const initial = await send({ type: "GET_STATE" });
  assert.equal(initial.ok, true);
  assert.equal(initial.state.collector.running, false);
  assert.equal(alarm.periodInMinutes, 1);
  const first = await send({ type: "REFRESH" });
  assert.equal(first.ok, true);
  assert.equal(first.state.sources.filter((s) => s.status === "ok").length, 4);
  assert.equal(first.state.events.length, 4);
  failure = true;
  const second = await send({ type: "REFRESH" });
  assert.equal(second.state.sources[0].status, "error");
  assert.ok(second.state.sources[0].last_success_at);
  assert.equal(second.state.events.length, 4);
  assert.doesNotMatch(second.state.sources[0].last_error, /secret/);
  assert.equal(
    (await send({ type: "SET_PAUSED", paused: true })).state.collector.paused,
    true,
  );
  const before = structuredClone(persisted);
  await import("../../extension/background.js?restart");
  const restored = await send({ type: "GET_STATE" });
  assert.equal(restored.state.collector.paused, true);
  assert.equal(restored.state.collector.running, false);
  assert.deepEqual(restored.state.events, before.situareness_state_v1.events);
  assert.deepEqual(
    (await send({ type: "REFRESH" })).state.events,
    restored.state.events,
  );
});

test("worker validates trust, configuration, source URLs and reuses room tab", async () => {
  assert.equal(
    (await send({ type: "GET_STATE" }, { id: "test", url: `${room}#main` })).ok,
    true,
  );
  assert.equal(
    (await send({ type: "GET_STATE" }, { id: "other", url: room })).ok,
    false,
  );
  assert.equal(
    (await send({ type: "OPEN_SOURCE", url: "javascript:alert(1)" })).ok,
    false,
  );
  assert.equal(
    (
      await send({
        type: "OPEN_SOURCE",
        url: "https://user:password@example.com",
      })
    ).ok,
    false,
  );
  assert.equal((await send({ type: "SET_PAUSED", paused: "false" })).ok, false);
  const config = structuredClone(defaults);
  config.live_actions_enabled = true;
  assert.equal((await send({ type: "UPDATE_CONFIG", config })).ok, false);
  const changed = structuredClone(defaults);
  changed.locations[0].awareness_area = { state: "NY", county_fips: "36047" };
  const updated = await send({ type: "UPDATE_CONFIG", config: changed });
  assert.equal(updated.ok, true);
  assert.equal(
    updated.state.config.locations[0].awareness_area.county_fips,
    "36047",
  );
  assert.equal(
    updated.state.sources.find((s) => s.id === "nws").status,
    "idle",
  );
  assert.ok(!updated.state.events.some((e) => e.source_id === "nws"));
  created = [];
  tabContexts = [{ tabId: 9, windowId: 7, documentUrl: room }];
  assert.equal((await send({ type: "OPEN_ROOM" })).ok, true);
  assert.deepEqual(created, [
    { id: 9, active: true },
    { windowId: 7, focused: true },
  ]);
  created = [];
  tabContexts = [];
  await send({ type: "OPEN_ROOM" });
  assert.deepEqual(created, [{ url: room }]);
  globalThis.fetch = originalFetch;
});

test("restart ignores corrupt storage entries and derives expiry from the clock", async () => {
  persisted.situareness_state_v1 = {
    config: structuredClone(defaults),
    sources: { not: "an array" },
    events: [
      null,
      "broken",
      {
        id: "nws:expired",
        source_id: "nws",
        collected_at: new Date().toISOString(),
        expires_at: "2020-01-01T00:00:00Z",
        awareness_lifecycle: "current",
      },
      { id: 42 },
    ],
    collector: { paused: true },
  };
  await import("../../extension/background.js?corrupt");
  const restored = await send({ type: "GET_STATE" });
  assert.equal(restored.ok, true);
  assert.equal(restored.state.events.length, 1);
  assert.equal(restored.state.events[0].awareness_lifecycle, "expired");
  assert.equal(restored.state.sources[0].status, "idle");
});

test("alarm slots preserve one-minute cadence despite early ticks and delayed persistence", async () => {
  persisted.situareness_state_v1 = {
    config: structuredClone(defaults),
    sources: [],
    events: [],
    collector: { paused: false },
  };
  const requests = [];
  globalThis.fetch = async (url) => {
    if (url.startsWith("chrome-extension:"))
      return new Response(JSON.stringify(defaults));
    requests.push(url);
    return new Response(
      url.includes("bbci.co.uk")
        ? "<rss></rss>"
        : JSON.stringify({ features: [] }),
    );
  };
  const storageSet = chrome.storage.local.set;
  const originalNow = Date.now;
  chrome.storage.local.set = async (value) => {
    await new Promise((resolve) => setTimeout(resolve, 20));
    await storageSet(value);
  };
  try {
    await import("../../extension/background.js?cadence");
    await send({ type: "GET_STATE" });
    const tick = async (scheduledTime) => {
      listeners.alarm({ name: "situareness_collect", scheduledTime });
      await send({ type: "GET_STATE" });
    };
    const base = Date.now();
    await tick(base);
    await tick(base + 59_997);
    assert.equal(
      requests.filter((url) => url.includes("weather.gov")).length,
      2,
    );
    assert.equal(
      requests.filter((url) => url.includes("earthquake.usgs.gov")).length,
      2,
    );
    assert.equal(
      requests.filter((url) => url.includes("bbci.co.uk")).length,
      2,
    );
    await tick(base + 119_998);
    await tick(base + 179_999);
    await tick(base + 239_998);
    await tick(base + 299_997);
    assert.equal(
      requests.filter((url) => url.includes("weather.gov")).length,
      6,
    );
    assert.equal(
      requests.filter((url) => url.includes("bbci.co.uk")).length,
      4,
    );
    // Chrome may report the original scheduled time after a long sleep.
    Date.now = () => base + 30 * 60_000;
    await tick(base + 359_997);
    assert.equal(
      requests.filter((url) => url.includes("weather.gov")).length,
      7,
    );
    assert.equal(
      requests.filter((url) => url.includes("bbci.co.uk")).length,
      6,
    );
    // An immediate subsequent tick must not repeat the five-minute fetch.
    await tick(base + 419_997);
    assert.equal(
      requests.filter((url) => url.includes("weather.gov")).length,
      8,
    );
    assert.equal(
      requests.filter((url) => url.includes("bbci.co.uk")).length,
      6,
    );
    // Repeated callbacks while a cycle is in progress are coalesced.
    for (const offset of [479_997, 539_997, 599_997]) {
      listeners.alarm({
        name: "situareness_collect",
        scheduledTime: base + offset,
      });
    }
    await send({ type: "GET_STATE" });
    assert.equal(
      requests.filter((url) => url.includes("weather.gov")).length,
      9,
    );
    assert.equal(
      requests.filter((url) => url.includes("bbci.co.uk")).length,
      6,
    );
  } finally {
    chrome.storage.local.set = storageSet;
    Date.now = originalNow;
    globalThis.fetch = originalFetch;
  }
});

test("startup collects overdue sources, manual refresh resets cadence, and retention disclosure expires or resets", async () => {
  const now = Date.now();
  const requests = [];
  const originalNow = Date.now;
  Date.now = () => now;
  globalThis.fetch = async (url) => {
    if (url.startsWith("chrome-extension:"))
      return new Response(JSON.stringify(defaults));
    requests.push(url);
    return new Response(
      url.includes("bbci.co.uk")
        ? "<rss></rss>"
        : JSON.stringify({ features: [] }),
    );
  };
  const states = defaults.sources.map((source) => ({
    ...source,
    status: "ok",
    last_attempt_at: new Date(
      now - (source.id === "nws" ? 120_000 : 10_000),
    ).toISOString(),
    last_alarm_tick: 10,
  }));
  persisted.situareness_state_v1 = {
    config: structuredClone(defaults),
    sources: states,
    events: [],
    collector: {
      paused: false,
      alarm_tick: 10,
      last_alarm_clock_at: now - 10_000,
      last_storage_loss_at: new Date(now - 8 * 86400_000).toISOString(),
    },
  };
  try {
    await import("../../extension/background.js?overdue");
    listeners.startup();
    let state = (await send({ type: "GET_STATE" })).state;
    assert.equal(requests.length, 1);
    assert.ok(requests[0].includes("weather.gov"));
    assert.equal(state.collector.last_storage_loss_at, null);
    await send({ type: "REFRESH" });
    assert.equal(requests.length, 5);
    assert.equal(alarm.delayInMinutes, 1);
    listeners.alarm({ name: "situareness_collect", scheduledTime: now - 1 });
    await send({ type: "GET_STATE" });
    assert.equal(requests.length, 5);
    listeners.alarm({
      name: "situareness_collect",
      scheduledTime: now + 60_000,
    });
    await send({ type: "GET_STATE" });
    assert.equal(
      requests.filter((url) => url.includes("bbci.co.uk")).length,
      2,
    );
    // A full source reset removes the retained collection and its loss disclosure.
    persisted.situareness_state_v1.collector.last_storage_loss_at = new Date(
      now,
    ).toISOString();
    await import("../../extension/background.js?loss-reset");
    state = (await send({ type: "GET_STATE" })).state;
    assert.ok(state.collector.last_storage_loss_at);
    const config = structuredClone(state.config);
    config.sources = [];
    state = (await send({ type: "UPDATE_CONFIG", config })).state;
    assert.equal(state.collector.last_storage_loss_at, null);
  } finally {
    Date.now = originalNow;
    globalThis.fetch = originalFetch;
  }
});

test("disabled cached events age out even without any collection", async () => {
  const now = Date.now();
  const originalNow = Date.now;
  const config = structuredClone(defaults);
  config.sources.forEach((source) => {
    source.enabled = false;
  });
  persisted.situareness_state_v1 = {
    config,
    sources: [],
    events: [
      {
        id: "nws:old",
        source_id: "nws",
        collected_at: new Date(now - 6 * 86400_000).toISOString(),
        awareness_lifecycle: "current",
      },
    ],
    collector: { paused: false },
  };
  try {
    await import("../../extension/background.js?age-without-collection");
    assert.equal((await send({ type: "GET_STATE" })).state.events.length, 1);
    Date.now = () => now + 2 * 86400_000;
    assert.equal((await send({ type: "GET_STATE" })).state.events.length, 0);
    assert.equal(persisted.situareness_state_v1.events.length, 0);
  } finally {
    Date.now = originalNow;
  }
});

test("clock rollback does not suppress recurring alarms", async () => {
  const now = Date.now();
  const originalNow = Date.now;
  const requests = [];
  Date.now = () => now;
  globalThis.fetch = async (url) => {
    if (url.startsWith("chrome-extension:"))
      return new Response(JSON.stringify(defaults));
    requests.push(url);
    return new Response(
      url.includes("bbci.co.uk")
        ? "<rss></rss>"
        : JSON.stringify({ features: [] }),
    );
  };
  persisted.situareness_state_v1 = {
    config: structuredClone(defaults),
    events: [],
    sources: defaults.sources.map((source) => ({
      ...source,
      status: "ok",
      last_alarm_tick: 10,
    })),
    collector: {
      alarm_tick: 10,
      last_alarm_clock_at: now + 3600_000,
      last_non_alarm_clock_at: now + 3600_000,
    },
  };
  try {
    await import("../../extension/background.js?rollback");
    listeners.alarm({ name: "situareness_collect", scheduledTime: now - 100 });
    await send({ type: "GET_STATE" });
    assert.equal(
      requests.filter((url) => url.includes("weather.gov")).length,
      1,
    );
    assert.equal(
      persisted.situareness_state_v1.collector.last_non_alarm_clock_at,
      null,
    );
    Date.now = () => now + 60_000;
    listeners.alarm({
      name: "situareness_collect",
      scheduledTime: now + 60_000,
    });
    await send({ type: "GET_STATE" });
    assert.equal(
      requests.filter((url) => url.includes("weather.gov")).length,
      2,
    );
  } finally {
    Date.now = originalNow;
    globalThis.fetch = originalFetch;
  }
});

test("startup recollects when the last attempt is in the future after clock rollback", async () => {
  const now = Date.now();
  const originalNow = Date.now;
  const requests = [];
  Date.now = () => now;
  globalThis.fetch = async (url) => {
    requests.push(url);
    return new Response(
      url.includes("bbci.co.uk")
        ? "<rss></rss>"
        : JSON.stringify({ features: [] }),
    );
  };
  persisted.situareness_state_v1 = {
    config: structuredClone(defaults),
    events: [],
    sources: defaults.sources.map((source) => ({
      ...source,
      status: "ok",
      last_attempt_at: new Date(now + 3600_000).toISOString(),
      last_success_at: new Date(now + 3600_000).toISOString(),
      last_alarm_tick: 10,
    })),
    collector: { alarm_tick: 10, last_alarm_clock_at: now + 3600_000 },
  };
  try {
    await import("../../extension/background.js?rollback-startup");
    listeners.startup();
    const state = await send({ type: "GET_STATE" });
    assert.equal(requests.length, defaults.sources.length);
    assert.equal(state.state.collector.last_alarm_clock_at, now);
  } finally {
    Date.now = originalNow;
    globalThis.fetch = originalFetch;
  }
});

test("worker identifies invalid bundled defaults explicitly", async () => {
  persisted.situareness_state_v1 = { config: { schema_version: 99 } };
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ schema_version: 99 }));
  try {
    await import("../../extension/background.js?invalid-bundled");
    const response = await send({ type: "GET_STATE" });
    assert.equal(response.ok, false);
    assert.equal(
      response.error,
      "Bundled configuration is unavailable or invalid.",
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("toolbar click opens room even when bundled defaults fail on a fresh profile", async () => {
  delete persisted.situareness_state_v1;
  created = [];
  tabContexts = [];
  globalThis.fetch = async () =>
    new Response("Bundled defaults missing", { status: 500 });
  try {
    await import("../../extension/background.js?toolbar-bundled-fail");
    listeners.action();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepEqual(created, [{ url: room }]);
    const response = await send({ type: "GET_STATE" });
    assert.equal(response.ok, false);
    assert.equal(
      response.error,
      "Bundled configuration is unavailable or invalid.",
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("legacy storage_truncated flag without last_storage_loss_at does not fabricate a loss timestamp on startup", async () => {
  const now = Date.now();
  const originalNow = Date.now;
  Date.now = () => now;
  globalThis.fetch = async (url) => {
    if (url.startsWith("chrome-extension:"))
      return new Response(JSON.stringify(defaults));
    return new Response(
      url.includes("bbci.co.uk")
        ? "<rss></rss>"
        : JSON.stringify({ features: [] }),
    );
  };
  persisted.situareness_state_v1 = {
    config: structuredClone(defaults),
    sources: defaults.sources.map((source) => ({
      ...source,
      status: "ok",
      last_attempt_at: new Date(now).toISOString(),
      last_success_at: new Date(now).toISOString(),
      last_alarm_tick: 10,
    })),
    events: [],
    collector: {
      paused: false,
      last_run_at: new Date(now - 60_000).toISOString(),
      storage_truncated: true,
      alarm_tick: 10,
      last_alarm_clock_at: now,
    },
  };
  try {
    alarm = null;
    await import("../../extension/background.js?legacy-storage-truncated");
    listeners.startup();
    const response = await send({ type: "GET_STATE" });
    assert.equal(response.ok, true);
    assert.equal(alarm?.delayInMinutes, 1);
    assert.equal(alarm?.periodInMinutes, 1);
    assert.equal(response.state.collector.last_storage_loss_at, null);
    assert.equal(
      persisted.situareness_state_v1.collector.last_storage_loss_at,
      null,
    );
  } finally {
    Date.now = originalNow;
    globalThis.fetch = originalFetch;
  }
});

test("worker enforces permission_required without fetching when chrome.permissions.contains returns false", async () => {
  const fetchedUrls = [];
  const origPerms = globalThis.chrome.permissions;
  globalThis.chrome.permissions = {
    contains: async ({ origins }) => !origins[0].includes("earthquake.usgs.gov"),
  };
  globalThis.fetch = async (url) => {
    fetchedUrls.push(url);
    return new Response(
      url.includes("bbci.co.uk")
        ? "<rss></rss>"
        : JSON.stringify({ features: [] }),
    );
  };
  persisted.situareness_state_v1 = {
    config: structuredClone(defaults),
    events: [],
    sources: [],
    collector: { paused: false },
  };
  try {
    await import("../../extension/background.js?permission-required");
    const response = await send({ type: "REFRESH" });
    assert.equal(response.ok, true);
    const usgsState = response.state.sources.find((s) => s.id === "usgs");
    assert.equal(usgsState.status, "permission_required");
    assert.match(usgsState.last_error, /Host permission required/);
    assert.equal(
      fetchedUrls.some((u) => u.includes("earthquake.usgs.gov")),
      false,
    );
    const nwsState = response.state.sources.find((s) => s.id === "nws");
    assert.equal(nwsState.status, "ok");
  } finally {
    globalThis.chrome.permissions = origPerms;
    globalThis.fetch = originalFetch;
  }
});

test("UPDATE_CONFIG changing watched areas prunes stale local_rss events identically to NWS", async () => {
  const cfg = structuredClone(defaults);
  cfg.sources.push({
    id: "notify_nyc",
    name: "Notify NYC CAP RSS feed",
    kind: "local_rss",
    url: "https://feeds.everbridge.net/feeds/453003085617722/rss/rss.xml",
    enabled: true,
    interval_minutes: 5,
  });
  persisted.situareness_state_v1 = {
    config: cfg,
    sources: cfg.sources.map((s) => ({
      ...s,
      status: "ok",
      last_attempt_at: new Date().toISOString(),
      last_success_at: new Date().toISOString(),
    })),
    events: [
      {
        id: "notify_nyc:ev-1",
        source_id: "notify_nyc",
        title: "Evacuation Warning: Staten Island",
        category: "local_emergency",
        collected_at: new Date().toISOString(),
        location_ids: ["nyc_sample"],
        awareness_lifecycle: "current",
      },
      {
        id: "usgs:eq-1",
        source_id: "usgs",
        title: "M 5.0 - Pacific",
        category: "earthquake",
        collected_at: new Date().toISOString(),
      },
    ],
    collector: { paused: true },
  };
  await import("../../extension/background.js?local-rss-area-prune");
  const changed = structuredClone(cfg);
  changed.locations[0].awareness_area = {
    state: "NY",
    county_fips: ["36061"],
    same_codes: ["036061"],
    nws_zones: ["NYZ072"],
  };
  const updated = await send({ type: "UPDATE_CONFIG", config: changed });
  assert.equal(updated.ok, true);
  assert.equal(
    updated.state.events.some((e) => e.source_id === "notify_nyc"),
    false,
  );
  assert.equal(
    updated.state.events.some((e) => e.source_id === "usgs"),
    true,
  );
  assert.equal(
    updated.state.sources.find((s) => s.id === "notify_nyc").status,
    "idle",
  );
});

test("HA bridge disabled performs zero extra fetches and keeps state.ha not_connected", async () => {
  delete persisted.situareness_ha_bridge_v1;
  persisted.situareness_state_v1 = {
    config: structuredClone(defaults),
    sources: [],
    events: [],
    collector: { paused: false },
  };
  const fetchedUrls = [];
  globalThis.fetch = async (url) => {
    if (url.startsWith("chrome-extension:"))
      return new Response(JSON.stringify(defaults));
    fetchedUrls.push(url);
    return new Response(
      url.includes("bbci.co.uk")
        ? "<rss></rss>"
        : JSON.stringify({ features: [] }),
    );
  };
  try {
    await import("../../extension/background.js?ha-disabled");
    const stateRes = await send({ type: "REFRESH" });
    assert.equal(stateRes.ok, true);
    assert.equal(stateRes.state.ha.status, "not_connected");
    assert.equal(fetchedUrls.length, 4);
    assert.equal(
      fetchedUrls.some((u) => u.includes("/api/states/")),
      false,
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("HA bridge enabled and granted fetches /api/states once, preserves omitted token, and keeps token out of state and exports", async () => {
  const token = "placeholder-worker-ha-token-123456789";
  delete persisted.situareness_ha_bridge_v1;
  const pausedCfg = structuredClone(defaults);
  pausedCfg.sources.forEach((s) => {
    s.enabled = false;
  });
  persisted.situareness_state_v1 = {
    config: pausedCfg,
    sources: [],
    events: [],
    collector: { paused: false },
  };
  const haCalls = [];
  const origPerms = globalThis.chrome.permissions;
  globalThis.chrome.permissions = {
    contains: async ({ origins }) => origins[0] === "https://ha.example.com/*",
  };
  globalThis.fetch = async (url, init) => {
    if (url.startsWith("chrome-extension:"))
      return new Response(JSON.stringify(pausedCfg));
    haCalls.push({ url, init });
    return new Response(
      JSON.stringify({
        entity_id: "sensor.situareness_monitoring",
        state: "1",
        attributes: {
          shadow: true,
          active_count: 1,
          evidence_degraded: false,
          output_blocked: false,
          maintenance_status: "ok",
          last_success: new Date().toISOString(),
          acknowledged_count: 2,
          active_silences_count: 1,
          events: [{ id: "private-event" }],
        },
      }),
      { status: 200 },
    );
  };
  try {
    await import("../../extension/background.js?ha-enabled");
    const saved = await send({
      type: "SAVE_HA_BRIDGE",
      bridge: {
        enabled: true,
        base_url: "https://ha.example.com:8123/",
        entity_id: "sensor.situareness_monitoring",
        token,
      },
    });
    assert.equal(saved.ok, true);
    assert.equal(saved.bridge.token_configured, true);
    assert.equal(Object.hasOwn(saved.bridge, "token"), false);
    assert.equal(haCalls.length, 0);

    // Omitting token keeps the stored token intact.
    const savedWithoutToken = await send({
      type: "SAVE_HA_BRIDGE",
      bridge: {
        enabled: true,
        base_url: "https://ha.example.com:8123",
        entity_id: "sensor.situareness_monitoring",
      },
    });
    assert.equal(savedWithoutToken.ok, true);
    assert.equal(savedWithoutToken.bridge.token_configured, true);
    assert.equal(
      persisted.situareness_ha_bridge_v1.token,
      token,
    );

    const refreshed = await send({ type: "REFRESH" });
    assert.equal(refreshed.ok, true);
    assert.equal(haCalls.length, 1);
    assert.equal(
      haCalls[0].url,
      "https://ha.example.com:8123/api/states/sensor.situareness_monitoring",
    );
    assert.equal(haCalls[0].init.method, "GET");
    assert.equal(
      haCalls[0].init.headers.Authorization,
      `Bearer ${token}`,
    );
    assert.equal(refreshed.state.ha.status, "healthy");
    assert.equal(refreshed.state.ha.active_count, 1);
    assert.equal(refreshed.state.ha.ha_live, false);

    const gotState = await send({ type: "GET_STATE" });
    const exported = publicConfig(gotState.state.config);
    assert.equal(JSON.stringify(gotState.state).includes(token), false);
    assert.equal(JSON.stringify(exported).includes(token), false);
    assert.equal(
      JSON.stringify(persisted.situareness_state_v1).includes(token),
      false,
    );

    const cleared = await send({ type: "CLEAR_HA_BRIDGE" });
    assert.equal(cleared.ok, true);
    assert.equal(cleared.bridge.enabled, false);
    assert.equal(cleared.bridge.token_configured, false);
    assert.equal(cleared.state.ha.status, "not_connected");
  } finally {
    delete persisted.situareness_ha_bridge_v1;
    globalThis.chrome.permissions = origPerms;
    globalThis.fetch = originalFetch;
  }
});
