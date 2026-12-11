import { safeUrl, validateConfig } from "./lib/config.js";
import { hasOriginPermission } from "./lib/permissions.js";
import {
  fetchHaHealth,
  HA_BRIDGE_STORAGE_KEY,
  hasHaOriginPermission,
  redactHaBridgeConfig,
  sanitizeStoredHaHealth,
  validateHaBridgeConfig,
} from "./lib/ha-bridge.js";
import {
  computeCoverageSummary,
  migrateSourcesToRegistry,
  reconcileLocationChange,
  validateSourceRegistry,
} from "./lib/registry.js";
import {
  collectSource,
  markExpired,
  retainEvents,
  RETAIN_MS,
  sourceState,
} from "./lib/collector.js";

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
let haBridgeConfig = validateHaBridgeConfig({});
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
async function checkHaHealthNow() {
  if (!haBridgeConfig?.enabled) return { status: "not_connected" };
  return fetchHaHealth(haBridgeConfig, {
    hasPermission: () => hasHaOriginPermission(haBridgeConfig.base_url),
  });
}
async function initialize() {
  if (state) return;
  const stored = (await chrome.storage.local.get(STORAGE_KEY))[STORAGE_KEY];
  let config;
  let bundledRegistry = null;
  try {
    config = validateConfig(stored?.config);
  } catch {
    try {
      const response = await fetch(
        chrome.runtime.getURL("defaults/config.json"),
      );
      if (!response.ok) throw new Error("Bundled defaults unavailable");
      config = validateConfig(await response.json());
      try {
        const regRes = await fetch(
          chrome.runtime.getURL("defaults/source-registry.json"),
        );
        if (regRes.ok) {
          const regJson = await regRes.json();
          if (regJson?.registry_version === 1) {
            bundledRegistry = validateSourceRegistry(regJson);
          }
        }
      } catch {
        bundledRegistry = null;
      }
    } catch {
      throw new Error("Bundled configuration is unavailable or invalid.");
    }
  }
  config.source_registry = migrateSourcesToRegistry(config, bundledRegistry);
  const registryById = new Map(
    config.source_registry.entries.map((entry) => [entry.id, entry]),
  );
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
  const restoredSources = config.sources.map((s) => {
    const meta = registryById.get(s.id);
    return sourceState(
      meta ? { ...s, role: meta.role, issuer: meta.issuer, runtime_support: meta.runtime_support, access_status: meta.access_status } : s,
      legacyNwsIds.has(s.id)
        ? null
        : storedSources.find((p) => p && p.id === s.id && p.url === s.url),
    );
  });
  const retained = retainEvents(
    markExpired(validEvents, new Date()),
    [],
    new Date(),
    restoredSources,
  );
  const storedBridge = (await chrome.storage.local.get(HA_BRIDGE_STORAGE_KEY))[
    HA_BRIDGE_STORAGE_KEY
  ];
  try {
    haBridgeConfig = validateHaBridgeConfig(storedBridge ?? {});
  } catch {
    haBridgeConfig = validateHaBridgeConfig({});
  }
  const priorLoss = stored?.collector?.last_storage_loss_at || null;
  const priorLossMs = Date.parse(priorLoss || "");
  state = {
    schema_version: 1,
    config,
    events: retained.events,
    sources: restoredSources,
    coverage: computeCoverageSummary(config, restoredSources),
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
    ha: haBridgeConfig.enabled
      ? sanitizeStoredHaHealth(stored?.ha)
      : { status: "not_connected" },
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
    state.ha = haBridgeConfig.enabled
      ? await checkHaHealthNow()
      : { status: "not_connected" };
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
          due.slice(i, i + 4).map(async (s) => {
            const prev = state.sources.find((p) => p.id === s.id);
            const permitted = await hasOriginPermission(s.url);
            if (!permitted) {
              return {
                source: {
                  ...sourceState(s, prev),
                  last_attempt_at: new Date().toISOString(),
                  status: "permission_required",
                  last_error: "Host permission required for this source origin.",
                },
                events: null,
              };
            }
            return collectSource(s, prev, {
              parseRss,
              locations: state.config.locations,
            });
          }),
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
    state.coverage = computeCoverageSummary(state.config, state.sources);
    state.ha = haBridgeConfig.enabled
      ? await checkHaHealthNow()
      : { status: "not_connected" };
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
      state.coverage = computeCoverageSummary(state.config, state.sources);
      return { ok: true, state };
    case "REFRESH":
      return { ok: true, state: await refresh(true) };
    case "SET_PAUSED":
      if (typeof message.paused !== "boolean")
        throw new Error("Paused must be a boolean.");
      state.collector.paused = message.paused;
      await persist();
      return { ok: true, state };
    case "UPDATE_CONFIG": {
      const validated = validateConfig(message.config);
      const config = reconcileLocationChange(
        {
          ...validated,
          source_registry: migrateSourcesToRegistry(
            validated,
            state.config.source_registry || null,
          ),
        },
        state.config.locations,
      );
      const registryById = new Map(
        config.source_registry.entries.map((entry) => [entry.id, entry]),
      );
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
              !((s.kind === "nws" || s.kind === "local_rss") && oldAreas !== newAreas) &&
              state.config.sources.some(
                (old) =>
                  old.id === s.id && old.kind === s.kind && old.url === s.url,
              ),
          )
          .map((s) => s.id),
      );
      state.events = state.events.filter((e) => keep.has(e.source_id));
      state.sources = config.sources.map((s) => {
        const meta = registryById.get(s.id);
        return sourceState(
          meta ? { ...s, role: meta.role, issuer: meta.issuer, runtime_support: meta.runtime_support, access_status: meta.access_status } : s,
          keep.has(s.id) ? state.sources.find((p) => p.id === s.id) : null,
        );
      });
      if (keep.size === 0) state.collector.last_storage_loss_at = null;
      state.config = config;
      state.coverage = computeCoverageSummary(state.config, state.sources);
      await persist();
      return { ok: true, state };
    }
    case "OPEN_SOURCE": {
      const url = safeUrl(message.url);
      if (!url) throw new Error("Invalid source URL.");
      await chrome.tabs.create({ url });
      return { ok: true };
    }
    case "GET_HA_BRIDGE": {
      const permission_granted = haBridgeConfig.base_url
        ? await hasHaOriginPermission(haBridgeConfig.base_url)
        : false;
      return {
        ok: true,
        bridge: redactHaBridgeConfig(haBridgeConfig),
        ha: state.ha,
        permission_granted,
      };
    }
    case "SAVE_HA_BRIDGE": {
      const raw = message?.bridge;
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
        throw new Error("Invalid Home Assistant bridge configuration.");
      }
      const clearToken = raw.clear_token === true;
      const keepStoredToken =
        !clearToken &&
        (raw.token === undefined ||
          raw.token === null ||
          (typeof raw.token === "string" && raw.token.trim() === ""));
      const effectiveToken = clearToken
        ? ""
        : keepStoredToken
          ? haBridgeConfig.token
          : raw.token;
      const validated = validateHaBridgeConfig({
        enabled: raw.enabled,
        base_url: raw.base_url,
        entity_id: raw.entity_id,
        token: effectiveToken,
      });
      const targetChanged =
        validated.base_url !== haBridgeConfig.base_url ||
        validated.entity_id !== haBridgeConfig.entity_id;
      haBridgeConfig = validated;
      await chrome.storage.local.set({
        [HA_BRIDGE_STORAGE_KEY]: haBridgeConfig,
      });
      if (!haBridgeConfig.enabled || targetChanged) {
        state.ha = { status: "not_connected" };
        await persist();
      }
      const permission_granted = haBridgeConfig.base_url
        ? await hasHaOriginPermission(haBridgeConfig.base_url)
        : false;
      return {
        ok: true,
        bridge: redactHaBridgeConfig(haBridgeConfig),
        ha: state.ha,
        permission_granted,
        state,
      };
    }
    case "CLEAR_HA_BRIDGE": {
      haBridgeConfig = validateHaBridgeConfig({});
      if (typeof chrome.storage.local.remove === "function") {
        await chrome.storage.local.remove(HA_BRIDGE_STORAGE_KEY);
      } else {
        await chrome.storage.local.set({
          [HA_BRIDGE_STORAGE_KEY]: haBridgeConfig,
        });
      }
      state.ha = { status: "not_connected" };
      await persist();
      return {
        ok: true,
        bridge: redactHaBridgeConfig(haBridgeConfig),
        ha: state.ha,
        permission_granted: false,
        state,
      };
    }
    case "CHECK_HA_HEALTH": {
      state.ha = haBridgeConfig.enabled
        ? await checkHaHealthNow()
        : { status: "not_connected" };
      await persist();
      const permission_granted = haBridgeConfig.base_url
        ? await hasHaOriginPermission(haBridgeConfig.base_url)
        : false;
      return {
        ok: true,
        bridge: redactHaBridgeConfig(haBridgeConfig),
        ha: state.ha,
        permission_granted,
        state,
      };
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
        /^(Configuration|Invalid|Private|Source URL|Source registry|Paused|Unknown request|Bundled configuration|Registry|Proposed|Duplicate registry|Unsafe)/.test(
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
