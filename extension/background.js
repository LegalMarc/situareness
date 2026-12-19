import { safeUrl, validateConfig } from "./lib/config.js";
import {
  collectSource,
  markExpired,
  retainEvents,
  RETAIN_MS,
  sourceState,
} from "./lib/collector.js";
import { collectPartBSource } from "./lib/adapters.js";
import {
  ApplianceClient,
  validateApplianceUrl,
} from "./lib/appliance-client.js";
import { evaluateCorrelations } from "./lib/correlation.js";
import {
  coverageReport,
  getRegistry,
  partBSources,
} from "./lib/registry.js";
import { LEVELS, PROVENANCE_ROLES } from "./lib/taxonomy.js";

const STORAGE_KEY = "situareness_state_v1";
const ALARM = "situareness_collect";
const ROOM = chrome.runtime.getURL("room.html");
function isRoomUrl(value) {
  try {
    const expectedRoom = new URL(ROOM);
    const candidate = new URL(value);
    return (
      candidate.protocol === expectedRoom.protocol &&
      candidate.host === expectedRoom.host &&
      candidate.pathname === expectedRoom.pathname
    );
  } catch {
    return false;
  }
}
let state;
let queue = Promise.resolve();
let offscreenCreating;
let alarmPending = false;

function exclusive(task) {
  const result = queue.then(task);
  queue = result.catch(() => {});
  return result;
}
async function persist() {
  await chrome.storage.local.set({ [STORAGE_KEY]: state });
}
async function initialize() {
  if (state) return;
  const stored = (await chrome.storage.local.get(STORAGE_KEY))[STORAGE_KEY];
  let config;
  try {
    config = validateConfig(stored?.config);
  } catch {
    try {
      const response = await fetch(
        chrome.runtime.getURL("defaults/config.json"),
      );
      if (!response.ok) throw new Error("Bundled defaults unavailable");
      config = validateConfig(await response.json());
    } catch {
      throw new Error("Bundled configuration is unavailable or invalid.");
    }
  }
  const storedSources = Array.isArray(stored?.sources) ? stored.sources : [];
  const nwsIds = new Set(
    config.sources.filter((s) => s.kind === "nws").map((s) => s.id),
  );
  const storedEvents = Array.isArray(stored?.events) ? stored.events : [];
  const legacyNwsIds = new Set(
    storedEvents
      .filter(
        (e) =>
          e &&
          nwsIds.has(e.source_id) &&
          !["current", "expired", "not_in_latest_fetch"].includes(
            e.awareness_lifecycle,
          ),
      )
      .map((e) => e.source_id),
  );
  const validEvents = storedEvents.filter(
    (e) =>
      e &&
      typeof e === "object" &&
      !Array.isArray(e) &&
      typeof e.id === "string" &&
      typeof e.source_id === "string" &&
      typeof e.collected_at === "string" &&
      (!nwsIds.has(e.source_id) || !legacyNwsIds.has(e.source_id)),
  );
  const restoredSources = config.sources.map((s) =>
    sourceState(
      s,
      legacyNwsIds.has(s.id)
        ? null
        : storedSources.find((p) => p && p.id === s.id && p.url === s.url),
    ),
  );
  const retained = retainEvents(
    markExpired(validEvents, new Date()),
    [],
    new Date(),
    restoredSources,
  );
  const priorLoss = stored?.collector?.last_storage_loss_at || null;
  const priorLossMs = Date.parse(priorLoss || "");
  state = {
    schema_version: 1,
    config,
    events: retained.events,
    sources: restoredSources,
    collector: {
      paused: stored?.collector?.paused === true,
      running: false,
      last_run_at: stored?.collector?.last_run_at || null,
      alarm_tick: Number.isSafeInteger(stored?.collector?.alarm_tick)
        ? stored.collector.alarm_tick
        : 0,
      last_alarm_clock_at: Number.isFinite(
        stored?.collector?.last_alarm_clock_at,
      )
        ? stored.collector.last_alarm_clock_at
        : null,
      last_non_alarm_clock_at: Number.isFinite(
        stored?.collector?.last_non_alarm_clock_at,
      )
        ? stored.collector.last_non_alarm_clock_at
        : null,
      last_storage_loss_at:
        retained.dropped > 0
          ? new Date().toISOString()
          : Number.isFinite(priorLossMs) && Date.now() - priorLossMs < RETAIN_MS
            ? new Date(Math.min(priorLossMs, Date.now())).toISOString()
            : null,
    },
    ha: { status: "not_connected" },
    part_b_sources: Array.isArray(stored?.part_b_sources)
      ? stored.part_b_sources
      : [],
    access:
      stored?.access && typeof stored.access === "object"
        ? stored.access
        : { licenses: [], keys: [], endpoints: {} },
    appliance:
      stored?.appliance && typeof stored.appliance === "object"
        ? stored.appliance
        : { enabled: false, base_url: null, token: null, paired_at: null, appliance_id: null, last_health: null },
    correlations:
      stored?.correlations && typeof stored.correlations === "object"
        ? stored.correlations
        : evaluateCorrelations({ events: retained.events }),
  };
  await persist();
  // Alarms may be cleared by Chrome between sessions; re-establish when the worker starts.
  if (!(await chrome.alarms.get(ALARM)))
    await chrome.alarms.create(ALARM, { periodInMinutes: 1 });
}
async function parseRss(text) {
  if (!offscreenCreating)
    offscreenCreating = (async () => {
      const contexts = await chrome.runtime.getContexts({
        contextTypes: ["OFFSCREEN_DOCUMENT"],
        documentUrls: [chrome.runtime.getURL("offscreen.html")],
      });
      if (!contexts.length)
        await chrome.offscreen.createDocument({
          url: "offscreen.html",
          reasons: ["DOM_PARSER"],
          justification:
            "Parse read-only RSS feeds without executing feed content.",
        });
    })().finally(() => {
      offscreenCreating = null;
    });
  await offscreenCreating;
  const response = await chrome.runtime.sendMessage({
    type: "PARSE_RSS_INTERNAL",
    text,
  });
  if (
    !response?.ok ||
    !Array.isArray(response.items) ||
    !Number.isInteger(response.items_available) ||
    response.items_available < response.items.length
  )
    throw new Error("Feed parsing failed.");
  return { items: response.items, items_available: response.items_available };
}
async function refresh(force, alarmClockAt = null, scheduledTime = null) {
  await initialize();
  if (state.collector.paused) return state;
  const nowMs = Date.now();
  if (state.collector.last_non_alarm_clock_at > nowMs)
    state.collector.last_non_alarm_clock_at = null;
  if (
    Number.isFinite(scheduledTime) &&
    state.collector.last_non_alarm_clock_at !== null &&
    scheduledTime <= state.collector.last_non_alarm_clock_at
  )
    return state;
  // Count periodic alarm slots independently of request and storage latency. Chrome
  // may deliver early or late; the observed delivery clock catches up after sleep.
  if (Number.isFinite(alarmClockAt)) {
    const previous = state.collector.last_alarm_clock_at;
    const slots =
      previous === null
        ? 1
        : Math.max(1, Math.round((alarmClockAt - previous) / 60000));
    state.collector.alarm_tick += slots;
    state.collector.last_alarm_clock_at = alarmClockAt;
  } else {
    const previous = state.collector.last_alarm_clock_at;
    if (previous !== null)
      state.collector.alarm_tick += Math.max(
        0,
        Math.round((nowMs - previous) / 60000),
      );
    state.collector.last_alarm_clock_at = nowMs;
  }
  const due = state.config.sources.filter((s) => {
    const previous = state.sources.find((p) => p.id === s.id);
    return (
      s.enabled &&
      (force ||
        previous?.last_alarm_tick == null ||
        (!Number.isFinite(alarmClockAt) &&
          (!Number.isFinite(Date.parse(previous?.last_attempt_at || "")) ||
            nowMs < Date.parse(previous.last_attempt_at) ||
            nowMs - Date.parse(previous.last_attempt_at) >=
              s.interval_minutes * 60000)) ||
        (Number.isFinite(alarmClockAt) &&
          state.collector.alarm_tick - previous.last_alarm_tick >=
            s.interval_minutes))
    );
  });
  if (!Number.isFinite(alarmClockAt)) {
    // Rephase the repeating alarm so a manual or startup fetch (even if no
    // source is due) is followed by a full interval without double-counting slots.
    state.collector.last_non_alarm_clock_at = nowMs;
    await chrome.alarms.create(ALARM, {
      delayInMinutes: 1,
      periodInMinutes: 1,
    });
  }
  if (!due.length) {
    await persist();
    return state;
  }
  state.collector.running = true;
  await persist();
  try {
    // Batch requests to bound concurrency even with a user-edited source list.
    const results = [];
    for (let i = 0; i < due.length; i += 4) {
      results.push(
        ...(await Promise.all(
          due.slice(i, i + 4).map((s) =>
            collectSource(
              s,
              state.sources.find((p) => p.id === s.id),
              { parseRss, locations: state.config.locations },
            ),
          ),
        )),
      );
    }
    for (const result of results) {
      result.source.last_alarm_tick = state.collector.alarm_tick;
      state.sources = state.sources.map((s) =>
        s.id === result.source.id ? result.source : s,
      );
    }
    const retained = retainEvents(
      markExpired(state.events, new Date()),
      results,
      new Date(),
      state.sources,
    );
    state.events = markExpired(retained.events, new Date());
    if (retained.dropped > 0)
      state.collector.last_storage_loss_at = new Date().toISOString();
    state.collector.last_run_at = new Date().toISOString();
  } finally {
    state.collector.running = false;
    await persist();
  }
  return state;
}
async function openRoom() {
  const contexts = await chrome.runtime.getContexts({
    contextTypes: ["TAB"],
  });
  const roomContext = contexts.find(
    (context) =>
      Number.isInteger(context.tabId) && isRoomUrl(context.documentUrl),
  );
  if (roomContext) {
    await chrome.tabs.update(roomContext.tabId, { active: true });
    if (Number.isInteger(roomContext.windowId))
      await chrome.windows.update(roomContext.windowId, { focused: true });
  } else await chrome.tabs.create({ url: ROOM });
}
function publicApplianceView(appliance) {
  return {
    enabled: Boolean(appliance?.enabled),
    base_url: appliance?.base_url || null,
    paired: Boolean(appliance?.token),
    paired_at: appliance?.paired_at || null,
    appliance_id: appliance?.appliance_id || null,
    last_health: appliance?.last_health || null,
  };
}

function validatePermissionOrigins(origins) {
  if (!Array.isArray(origins) || origins.length === 0 || origins.length > 50) {
    throw new Error("Permission origins must be a non-empty array.");
  }
  return origins.map((origin) => {
    if (typeof origin !== "string" || !origin.trim()) {
      throw new Error("Invalid permission origin.");
    }
    const clean = origin.trim();
    const isHttps = /^https:\/\/[a-z0-9.*-]+(?::\d+)?\/\*$/i.test(clean);
    const isLanHttp =
      /^http:\/\/(?:localhost|127\.0\.0\.1|[a-z0-9-]+\.local|192\.168\.[0-9.*]+|10\.[0-9.*]+)(?::\d+)?\/\*$/i.test(
        clean,
      );
    if (!isHttps && !isLanHttp) {
      throw new Error("Invalid permission origin: must be HTTPS or LAN HTTP pattern.");
    }
    return clean;
  });
}

async function handle(message) {
  if (message?.type === "OPEN_ROOM") {
    await openRoom();
    return { ok: true };
  }
  await initialize();
  const lossAt = Date.parse(state.collector.last_storage_loss_at || "");
  if (Number.isFinite(lossAt) && Date.now() - lossAt >= RETAIN_MS) {
    state.collector.last_storage_loss_at = null;
    await persist();
  }
  const now = new Date(Date.now());
  const updated = retainEvents(
    markExpired(state.events, now),
    [],
    now,
    state.sources,
  ).events;
  if (
    updated.length !== state.events.length ||
    updated.some((event, index) => event !== state.events[index])
  ) {
    state.events = updated;
    await persist();
  }
  switch (message?.type) {
    case "GET_STATE":
      return { ok: true, state };
    case "REFRESH":
      return { ok: true, state: await refresh(true) };
    case "SET_PAUSED":
      if (typeof message.paused !== "boolean")
        throw new Error("Paused must be a boolean.");
      state.collector.paused = message.paused;
      await persist();
      return { ok: true, state };
    case "UPDATE_CONFIG":
    case "SAVE_CONFIG": {
      const config = validateConfig(message.config);
      const oldAreas = JSON.stringify(
        state.config.locations.map((l) => [
          l.id,
          l.watch_enabled,
          l.awareness_area,
        ]),
      );
      const newAreas = JSON.stringify(
        config.locations.map((l) => [l.id, l.watch_enabled, l.awareness_area]),
      );
      const keep = new Set(
        config.sources
          .filter(
            (s) =>
              !(s.kind === "nws" && oldAreas !== newAreas) &&
              state.config.sources.some(
                (old) =>
                  old.id === s.id && old.kind === s.kind && old.url === s.url,
              ),
          )
          .map((s) => s.id),
      );
      state.events = state.events.filter((e) => keep.has(e.source_id));
      state.sources = config.sources.map((s) =>
        sourceState(
          s,
          keep.has(s.id) ? state.sources.find((p) => p.id === s.id) : null,
        ),
      );
      if (keep.size === 0) state.collector.last_storage_loss_at = null;
      state.config = config;
      await persist();
      return { ok: true, state };
    }
    case "OPEN_SOURCE": {
      const url = safeUrl(message.url);
      if (!url) throw new Error("Invalid source URL.");
      await chrome.tabs.create({ url });
      return { ok: true };
    }
    case "GET_TAXONOMY_STATE": {
      const eventsByLevel = { 1: [], 2: [], 3: [] };
      for (const e of state.events) {
        const lvl = e.severity_level === 1 || e.severity_level === 2 ? e.severity_level : 3;
        eventsByLevel[lvl].push(e);
      }
      return {
        ok: true,
        levels: LEVELS,
        provenance_roles: PROVENANCE_ROLES,
        counts: {
          1: eventsByLevel[1].length,
          2: eventsByLevel[2].length,
          3: eventsByLevel[3].length,
        },
        events_by_level: eventsByLevel,
      };
    }
    case "GET_REGISTRY":
      return {
        ok: true,
        registry: getRegistry(),
        coverage: coverageReport(state.access),
      };
    case "GET_INSPECTOR_STATE": {
      const partB = state.part_b_sources || [];
      return {
        ok: true,
        sources: state.sources,
        part_b_sources: partB,
        canary_broken: partB.filter((s) => s.status === "PARSER_BROKEN"),
        coverage: coverageReport(state.access),
        collector: state.collector,
        correlations: state.correlations,
        appliance: publicApplianceView(state.appliance),
      };
    }
    case "PROBE_SOURCES": {
      const requestedIds = Array.isArray(message.source_ids)
        ? new Set(message.source_ids)
        : null;
      const targets = partBSources().filter((s) =>
        requestedIds ? requestedIds.has(s.id) : s.enabled_by_default,
      );
      const results = [];
      for (let i = 0; i < targets.length; i += 4) {
        results.push(
          ...(await Promise.all(
            targets.slice(i, i + 4).map((s) =>
              collectPartBSource(
                s,
                (state.part_b_sources || []).find((p) => p.id === s.id) || null,
                { access: state.access },
              ),
            ),
          )),
        );
      }
      const byId = new Map((state.part_b_sources || []).map((s) => [s.id, s]));
      for (const r of results) byId.set(r.source.id, r.source);
      state.part_b_sources = [...byId.values()];
      const retained = retainEvents(
        markExpired(state.events, new Date()),
        results.map((r) => ({
          source: { id: r.source.id },
          source_kind: "part_b",
          events: r.events,
        })),
        new Date(),
        null,
      );
      state.events = markExpired(retained.events, new Date());
      state.correlations = evaluateCorrelations({
        events: state.events,
        signals: message.signals || {},
      });
      await persist();
      return { ok: true, results, state };
    }
    case "PAIR_APPLIANCE": {
      const baseUrl = validateApplianceUrl(message.base_url);
      const client = new ApplianceClient({ baseUrl });
      const res = await client.pair(message.pin);
      state.appliance = {
        enabled: true,
        base_url: client.baseUrl,
        token: client.token,
        paired_at: new Date().toISOString(),
        appliance_id: res?.appliance_id || null,
        last_health: null,
      };
      await persist();
      return { ok: true, appliance: publicApplianceView(state.appliance) };
    }
    case "SET_APPLIANCE_CONFIG": {
      const enabled =
        typeof message.enabled === "boolean"
          ? message.enabled
          : Boolean(state.appliance?.enabled);
      const baseUrl =
        message.base_url !== undefined
          ? message.base_url
            ? validateApplianceUrl(message.base_url)
            : null
          : state.appliance?.base_url || null;
      let lastHealth = state.appliance?.last_health || null;
      if (message.check_health && enabled && baseUrl) {
        const client = new ApplianceClient({
          baseUrl,
          token: state.appliance?.token || null,
        });
        lastHealth = await client.health();
      }
      state.appliance = {
        ...state.appliance,
        enabled,
        base_url: baseUrl,
        last_health: lastHealth,
      };
      await persist();
      return { ok: true, appliance: publicApplianceView(state.appliance) };
    }
    case "GET_CORRELATIONS": {
      state.correlations = evaluateCorrelations({
        events: state.events,
        signals: message.signals || {},
      });
      await persist();
      return { ok: true, correlations: state.correlations };
    }
    case "REQUEST_HOST_PERMISSIONS": {
      const origins = validatePermissionOrigins(message.origins);
      if (typeof chrome.permissions?.request !== "function") {
        throw new Error("Permission API unavailable.");
      }
      const granted = await chrome.permissions.request({ origins });
      return { ok: true, granted: Boolean(granted), origins };
    }
    default:
      throw new Error("Unknown request.");
  }
}
chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type === "PARSE_RSS_INTERNAL") return;
  const isRoomPage = sender.id === chrome.runtime.id && isRoomUrl(sender.url);
  if (!isRoomPage) {
    sendResponse({ ok: false, error: "Untrusted sender." });
    return;
  }
  exclusive(() => handle(message)).then(sendResponse, (error) =>
    sendResponse({
      ok: false,
      error:
        error instanceof Error &&
        /^(Configuration|Invalid|Private|Source URL|Paused|Unknown request|Bundled configuration|Appliance|Permission)/.test(
          error.message,
        )
          ? error.message
          : "Request failed.",
    }),
  );
  return true;
});
chrome.action.onClicked.addListener(() => {
  void exclusive(async () => {
    try {
      await initialize();
    } finally {
      await openRoom();
    }
  }).catch(() => {});
});
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM && !alarmPending) {
    alarmPending = true;
    const alarmClockAt = Math.max(alarm.scheduledTime, Date.now());
    void exclusive(() => refresh(false, alarmClockAt, alarm.scheduledTime))
      .catch(() => {})
      .finally(() => {
        alarmPending = false;
      });
  }
});
chrome.runtime.onInstalled.addListener(() => {
  void exclusive(async () => {
    await initialize();
    await refresh(false);
  }).catch(() => {});
});
chrome.runtime.onStartup.addListener(() => {
  void exclusive(async () => {
    await initialize();
    await refresh(false);
  }).catch(() => {});
});
