import {
  buildCompanionSkillPrompt,
  BUNDLED_REGISTRY_DEFAULTS,
  COARSE_LOCALITY_CENTERS,
  computeCoverageSummary,
  DEFAULT_MIN_EARTHQUAKE_MAGNITUDE,
  deduplicateNewsEvents,
  describeSourceState,
  eventTimestamp,
  formatHaStatusText,
  haStatusPillText,
  isEventSourceUnavailable,
  matchesEvent,
  nwsAwarenessLifecycle,
  parsePublicConfig,
  PUBLIC_LOCALITIES,
  publicConfig,
  reconcileLocationChange,
  relativeAge,
  safeHttpUrl,
  sourceFreshness,
} from "./ui/helpers.mjs";
import {
  hasOriginPermission,
  originPatternForUrl,
  removeOriginPermission,
  requestOriginPermission,
} from "./lib/permissions.js";
import {
  haOriginPattern,
  hasHaOriginPermission,
  requestHaOriginPermission,
  validateHaBridgeConfig,
} from "./lib/ha-bridge.js";

let sourceDefaults = {};
let bootstrapError = null;
try {
  if (!globalThis.chrome?.runtime?.getURL)
    throw new Error(
      "Extension runtime is unavailable. Open this page from the installed Situareness extension.",
    );
  const response = await fetch(chrome.runtime.getURL("defaults/config.json"));
  if (!response.ok)
    throw new Error("Bundled source defaults could not be loaded.");
  const bundledConfig = await response.json();
  if (
    !bundledConfig ||
    typeof bundledConfig !== "object" ||
    !Array.isArray(bundledConfig.sources)
  )
    throw new Error("Bundled source defaults are invalid.");
  try {
    parsePublicConfig(JSON.stringify(bundledConfig));
  } catch {
    throw new Error("Bundled source defaults are invalid.");
  }
  sourceDefaults = {
    ...Object.fromEntries(
      BUNDLED_REGISTRY_DEFAULTS.entries
        .filter((e) => e.runtime_support === "supported")
        .map((e) => [
          e.id,
          {
            id: e.id,
            name: e.name,
            kind: e.kind,
            url: e.endpoint_url,
            enabled: e.enabled,
            interval_minutes: e.interval_minutes,
          },
        ]),
    ),
    ...Object.fromEntries(
      bundledConfig.sources.map((source) => [source.id, source]),
    ),
  };
  if (
    !["nws", "usgs", "bbc_world", "bbc_us_canada"].every(
      (id) =>
        sourceDefaults[id] &&
        Number.isInteger(sourceDefaults[id].interval_minutes) &&
        sourceDefaults[id].interval_minutes > 0,
    )
  )
    throw new Error("Bundled source defaults are incomplete.");
} catch (error) {
  bootstrapError =
    error?.message || "Bundled source defaults could not be loaded.";
}

const byId = (id) => document.getElementById(id);
const els = {
  collectorDot: byId("collector-dot"),
  collectorLabel: byId("collector-label"),
  pause: byId("pause-button"),
  refresh: byId("refresh-button"),
  themeToggle: byId("theme-toggle"),
  settings: byId("settings-button"),
  ha: byId("ha-status"),
  haPill: byId("ha-pill"),
  places: byId("place-list"),
  placeCount: byId("place-count"),
  sources: byId("source-list"),
  sourceCount: byId("source-count"),
  sourceEmpty: byId("source-empty"),
  gapList: byId("gap-list"),
  feedSubtitle: byId("feed-subtitle"),
  viewTabs: byId("view-tabs"),
  eventCount: byId("event-count"),
  lastUpdated: byId("last-updated"),
  state: byId("feed-state"),
  list: byId("event-list"),
  filteredEmpty: byId("filtered-empty"),
  filteredEmptyTitle: byId("filtered-empty-title"),
  filteredEmptyCopy: byId("filtered-empty-copy"),
  showAllView: byId("show-all-view"),
  notice: byId("notice"),
  freshness: byId("freshness-note"),
  retention: byId("retention-note"),
  dashboardDivider: byId("dashboard-divider"),
  dashboard: byId("dashboard-link"),
  search: byId("search-input"),
  category: byId("category-filter"),
  status: byId("status-filter"),
  clearFilters: byId("clear-filters"),
  dialog: byId("settings-dialog"),
  editor: byId("location-editor"),
  sourceEditor: byId("source-editor"),
  json: byId("config-json"),
  error: byId("settings-error"),
  saveSettings: byId("save-settings"),
  cancelSettings: byId("cancel-settings"),
  closeSettings: byId("close-settings"),
  exportButton: byId("export-button"),
  importFile: byId("import-file"),
  localityPreset: byId("locality-preset"),
  replaceSampleLocality: byId("replace-sample-locality"),
  addSampleLocality: byId("add-sample-locality"),
  coverageMatrix: byId("coverage-matrix"),
  skillPromptOutput: byId("skill-prompt-output"),
  copySkillPrompt: byId("copy-skill-prompt"),
  copySkillStatus: byId("copy-skill-status"),
  filterUsgsMinMag: byId("filter-usgs-min-mag"),
  filterUsgsMaxKm: byId("filter-usgs-max-km"),
  permissionList: byId("permission-list"),
  permissionFeedback: byId("permission-feedback"),
  haBridgeFieldset: byId("ha-bridge-fieldset"),
  haEnabled: byId("ha-enabled"),
  haBaseUrl: byId("ha-base-url"),
  haEntityId: byId("ha-entity-id"),
  haToken: byId("ha-token"),
  haBridgeSummary: byId("ha-bridge-summary"),
  haBridgeFeedback: byId("ha-bridge-feedback"),
  haGrantPermission: byId("ha-grant-permission"),
  haSaveBridge: byId("ha-save-bridge"),
  haCheckHealth: byId("ha-check-health"),
  haClearBridge: byId("ha-clear-bridge"),
  settingsTabs: [...document.querySelectorAll('[role="tab"]')],
  settingsPanels: [...document.querySelectorAll('[role="tabpanel"]')],
};
const THEME_STORAGE_KEY = "situareness-color-scheme";
const colorSchemeMedia =
  globalThis.matchMedia?.("(prefers-color-scheme: dark)") || null;
let inMemoryScheme = null;
let themeStorageFailed = false;
let currentState = null;
let selectedLocation = null;
let selectedView = "alerts";
let busy = false;
let settingsEdits;
let haBridgeRequestSeq = 0;
let haBridgeDirty = false;
let connectionError = null;

function readStoredScheme() {
  if (themeStorageFailed) return inMemoryScheme;
  try {
    const stored = localStorage.getItem(THEME_STORAGE_KEY);
    return stored === "light" || stored === "dark" ? stored : null;
  } catch {
    return inMemoryScheme;
  }
}

function systemScheme() {
  return colorSchemeMedia?.matches ? "dark" : "light";
}

function renderedScheme() {
  return readStoredScheme() || systemScheme();
}

function syncThemeUI() {
  const override = readStoredScheme();
  document
    .querySelector('meta[name="color-scheme"]')
    ?.setAttribute("content", override || "light dark");
  const active = override || systemScheme();
  if (els.themeToggle) {
    els.themeToggle.title =
      active === "dark" ? "Switch to light theme" : "Switch to dark theme";
  }
}

function toggleTheme() {
  const target = renderedScheme() === "dark" ? "light" : "dark";
  const matchesSystem = target === systemScheme();
  inMemoryScheme = matchesSystem ? null : target;
  try {
    if (matchesSystem) localStorage.removeItem(THEME_STORAGE_KEY);
    else localStorage.setItem(THEME_STORAGE_KEY, target);
    themeStorageFailed = false;
  } catch {
    themeStorageFailed = true;
    // Keep the in-memory meta override when storage is unavailable.
  }
  document
    .querySelector('meta[name="color-scheme"]')
    ?.setAttribute("content", matchesSystem ? "light dark" : target);
  if (els.themeToggle) {
    els.themeToggle.title =
      target === "dark" ? "Switch to light theme" : "Switch to dark theme";
  }
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

function announce(message, kind = "") {
  els.notice.textContent = message;
  els.notice.className = `notice${kind ? ` ${kind}` : ""}`;
  els.notice.hidden = false;
}

function clearNotice() {
  els.notice.hidden = true;
  els.notice.textContent = "";
}

async function sendRaw(message) {
  if (!globalThis.chrome?.runtime?.sendMessage)
    throw new Error(
      "Extension runtime is unavailable. Open this page from the installed Situareness extension.",
    );
  let response;
  try {
    response = await chrome.runtime.sendMessage(message);
  } catch (error) {
    throw new Error(error?.message || "Could not reach the local collector.");
  }
  if (!response || response.ok !== true)
    throw new Error(
      typeof response?.error === "string"
        ? response.error
        : "The local collector returned an unexpected response.",
    );
  return response;
}

async function send(message) {
  return (await sendRaw(message)).state;
}

function updateControls() {
  const unavailable = !currentState || Boolean(connectionError);
  for (const button of [els.pause, els.refresh, els.settings])
    button.disabled = unavailable || busy;
  els.refresh.disabled =
    unavailable || busy || currentState?.collector?.paused === true;
  els.refresh.title = currentState?.collector?.paused
    ? "Resume collection before refreshing."
    : "Run a bounded collection cycle.";
  els.refresh.textContent = busy ? "Refreshing…" : "↻ Refresh";
  els.pause.textContent = currentState?.collector?.paused
    ? "Resume collection"
    : "Pause collection";
  els.pause.setAttribute(
    "aria-label",
    currentState?.collector?.paused ? "Resume collection" : "Pause collection",
  );
}

function renderStatus(state) {
  const collector = state?.collector || {};
  const paused = collector.paused === true;
  const running = collector.running === true;
  const enabled = (state?.sources || []).filter(
    (source) => source.enabled !== false,
  );
  els.collectorDot.className = `status-dot ${!enabled.length ? "neutral" : paused ? "paused" : enabled.some((source) => source.status === "error") ? "error" : "ok"}`;
  if (!enabled.length) els.collectorLabel.textContent = "No sources enabled";
  else if (paused) els.collectorLabel.textContent = "Collection paused";
  else if (running) els.collectorLabel.textContent = "Collecting updates…";
  else if (collector.last_run_at)
    els.collectorLabel.textContent = `Collector active · last run ${relativeAge(collector.last_run_at)}`;
  else els.collectorLabel.textContent = "Collector ready · awaiting first run";
  const ha = state?.ha || { status: "not_connected" };
  els.ha.textContent = formatHaStatusText(ha);
  if (els.haPill) {
    const safeStatus = [
      "not_connected",
      "healthy",
      "degraded",
      "unreachable",
      "auth_error",
      "permission_required",
    ].includes(ha?.status)
      ? ha.status
      : "not_connected";
    els.haPill.textContent = haStatusPillText(ha);
    els.haPill.className = `ha-pill ${safeStatus}`;
  }
  const dashboardUrl = safeHttpUrl(state?.config?.room?.context_dashboard);
  els.dashboard.hidden = !dashboardUrl;
  if (els.dashboardDivider) els.dashboardDivider.hidden = !dashboardUrl;
  if (dashboardUrl) els.dashboard.href = dashboardUrl;
  else els.dashboard.removeAttribute("href");
}

function renderPlaces(state) {
  const places = Array.isArray(state?.config?.locations)
    ? state.config.locations
    : [];
  const events = Array.isArray(state?.events) ? state.events : [];
  els.placeCount.textContent = String(places.length);
  els.places.replaceChildren();
  const allButton = element("button", "place-button");
  allButton.type = "button";
  allButton.setAttribute("aria-pressed", String(selectedLocation === null));
  allButton.append(
    element("span", "place-indicator"),
    element("span", "", "All places"),
  );
  allButton.addEventListener("click", () => {
    selectedLocation = null;
    render(currentState);
  });
  els.places.append(allButton);
  for (const place of places) {
    if (!place || typeof place.id !== "string") continue;
    const button = element("button", "place-button");
    button.type = "button";
    button.setAttribute("aria-pressed", String(selectedLocation === place.id));
    button.append(
      element("span", "place-indicator"),
      element("span", "", place.name || place.id),
    );
    const count = events.filter(
      (event) =>
        Array.isArray(event.location_ids) &&
        event.location_ids.includes(place.id),
    ).length;
    if (count) button.append(element("span", "place-event-count", count));
    button.addEventListener("click", () => {
      selectedLocation = selectedLocation === place.id ? null : place.id;
      render(currentState);
    });
    els.places.append(button);
  }
}

function renderSources(state) {
  const sources = Array.isArray(state?.sources) ? state.sources : [];
  const configuredSources = Array.isArray(state?.config?.sources)
    ? state.config.sources
    : [];
  els.sourceCount.textContent = String(sources.length);
  els.sources.replaceChildren();
  els.sourceEmpty.hidden = sources.length !== 0;
  const freshnessFor = (source) => {
    const configured = configuredSources.find((item) => item.id === source.id);
    return sourceFreshness({
      ...source,
      interval_minutes:
        configured?.interval_minutes ?? source.interval_minutes,
    });
  };
  for (const source of sources) {
    const freshness = freshnessFor(source);
    const row = element("div", "source-row");
    row.append(
      element("span", `source-status ${freshness}`),
      element(
        "span",
        "source-name",
        source.name || source.id || "Unnamed source",
      ),
    );
    row.append(
      element(
        "span",
        "source-age",
        freshness === "disabled"
          ? "Disabled"
          : freshness === "error"
            ? "Failed"
            : relativeAge(source.last_success_at),
      ),
    );
    els.sources.append(row);
    if (freshness === "error" && source.last_error) {
      els.sources.append(element("span", "source-detail", source.last_error));
    } else if (freshness === "stale") {
      const stateInfo = describeSourceState(source);
      const staleDetail =
        source.http_meta?.age_seconds != null || source.http_meta?.clock_skew
          ? `${stateInfo.label} · Last good data · ${relativeAge(source.last_success_at)} · ${stateInfo.detail}`
          : `${stateInfo.label} · Last good data · ${relativeAge(source.last_success_at)}`;
      els.sources.append(element("span", "source-detail", staleDetail));
    } else if (freshness === "ok" && source.enabled !== false) {
      const parts = [];
      if (source.event_count === 0) parts.push("Healthy · no current items");
      if (typeof source.collection_duration_ms === "number")
        parts.push(`${source.collection_duration_ms}ms`);
      if (typeof source.http_meta?.age_seconds === "number")
        parts.push(`HTTP Age ${source.http_meta.age_seconds}s`);
      if (source.http_meta?.clock_skew) parts.push("Clock skew detected");
      if (parts.length) {
        els.sources.append(
          element("span", "source-detail", parts.join(" · ")),
        );
      }
    }
    if (source.enabled !== false && source.truncated === true) {
      const available = Number.isInteger(source.items_available)
        ? ` · ${source.items_available} available`
        : "";
      els.sources.append(
        element(
          "span",
          "source-detail source-truncation",
          `Limited to 200 recent items${available}`,
        ),
      );
    }
  }
  const gapEntries = (
    state?.config?.source_registry?.entries || []
  ).filter((entry) => {
    if (!Array.isArray(entry.location_ids) || entry.location_ids.length === 0)
      return false;
    if (entry.runtime_support === "proposed") return true;
    return (
      entry.kind === "local_rss" &&
      !(state?.config?.sources || []).some((s) => s.id === entry.id && s.enabled)
    );
  });
  if (els.gapList) {
    els.gapList.replaceChildren();
    els.gapList.hidden = gapEntries.length === 0;
    if (gapEntries.length) {
      els.gapList.append(
        element("span", "source-detail", "Researched coverage & opt-in channels"),
      );
      for (const gap of gapEntries) {
        const row = element("div", "gap-row");
        row.append(
          element("span", "", gap.name || gap.id),
          element(
            "span",
            "",
            gap.runtime_support === "proposed"
              ? "Unsupported · proposed"
              : "Optional · disabled",
          ),
        );
        els.gapList.append(row);
      }
    }
  }
  const stale = sources.filter(
    (source) =>
      source.enabled !== false && freshnessFor(source) === "stale",
  );
  const errors = sources.filter(
    (source) => source.enabled !== false && source.status === "error",
  );
  els.freshness.hidden = stale.length === 0 && errors.length === 0;
  const freshnessMessages = [];
  if (errors.length)
    freshnessMessages.push(
      `${errors.length} source${errors.length === 1 ? "" : "s"} failed. Cached items may be old; see source status.`,
    );
  if (stale.length)
    freshnessMessages.push(
      `${stale.length} source${stale.length === 1 ? " is" : "s are"} overdue. Items are shown with their collection times and may be stale.`,
    );
  els.retention.hidden = !state?.collector?.last_storage_loss_at;
  els.retention.textContent = state?.collector?.last_storage_loss_at
    ? "The 500-item storage limit omitted some items; the displayed collection may be incomplete."
    : "";
  els.freshness.textContent = freshnessMessages.join(" ");
}

function displayTime(event) {
  const eventTime = eventTimestamp(event);
  if (!eventTime.value)
    return { date: "Time unknown", time: "", label: eventTime.label };
  const date = new Date(eventTime.timestamp);
  return {
    date: new Intl.DateTimeFormat(undefined, {
      month: "short",
      day: "numeric",
    }).format(date),
    time: new Intl.DateTimeFormat(undefined, {
      hour: "numeric",
      minute: "2-digit",
    }).format(date),
    label: eventTime.label,
  };
}

function renderEvent(event, locations) {
  const item = element("li", "event-card");
  const time = displayTime(event);
  const timeBlock = element("time", "event-time");
  timeBlock.append(element("span", "event-time-label", time.label));
  const date = element("strong", "", time.date);
  timeBlock.append(date);
  if (time.time) timeBlock.append(document.createTextNode(time.time));
  const body = element("div", "event-body");
  const top = element("div", "event-topline");
  const category =
    typeof event.category === "string"
      ? event.category.toLocaleLowerCase()
      : "other";
  top.append(
    element(
      "span",
      `category-pill ${["weather", "earthquake"].includes(category) ? category : category === "news" ? "" : "other"}`,
      category || "Other",
    ),
  );
  if (event.severity && event.severity !== "unknown")
    top.append(element("span", "severity-pill", event.severity));
  if (event.status && event.status !== "actual")
    top.append(element("span", "status-pill", event.status));
  const now = Date.now();
  const lifecycle = nwsAwarenessLifecycle(
    event,
    now,
    currentState?.config?.sources,
    currentState?.sources,
  );
  if (lifecycle) {
    const labels = {
      current: [
        "In latest results",
        "Present in the latest processed weather alert results.",
      ],
      cached: [
        "Cached · source unavailable",
        "Previously collected from this source; the source is disabled, failed, or overdue.",
      ],
      expired: [
        "Source expiry passed",
        "The recorded source expiry has passed. This does not establish that the hazard ended.",
      ],
      not_in_latest_fetch: [
        "Not in latest results",
        "Absent from latest processed results. This is not an official cancellation or proof that the hazard ended.",
      ],
      unknown: [
        "Presence unknown",
        "Current presence in the latest processed weather alert results is unknown.",
      ],
    };
    const badges = [lifecycle];
    if (
      lifecycle === "not_in_latest_fetch" &&
      isEventSourceUnavailable(
        event,
        now,
        currentState?.config?.sources,
        currentState?.sources,
      )
    )
      badges.push("cached");
    for (const pill of badges) {
      const [label, description] = labels[pill];
      const badge = element("span", `presence-pill ${pill}`, label);
      badge.title = description;
      badge.setAttribute("aria-label", `${label}. ${description}`);
      top.append(badge);
    }
  }
  const sourceLabel =
    Array.isArray(event.source_names) && event.source_names.length > 1
      ? event.source_names.join(" · ")
      : event.source_name || event.source_id || "Unknown source";
  top.append(element("span", "event-source", sourceLabel));
  if (event.official === true)
    top.append(element("span", "official-mark", "Official"));
  body.append(
    top,
    element("h3", "event-title", event.title || "Untitled event"),
  );
  if (event.summary) body.append(element("p", "event-summary", event.summary));
  const footer = element("div", "event-footer");
  const locationsText = (
    Array.isArray(event.location_ids) ? event.location_ids : []
  )
    .map((id) => locations.find((place) => place.id === id)?.name)
    .filter(Boolean);
  if (locationsText.length)
    footer.append(
      element(
        "span",
        "event-location",
        `Regional coverage: ${locationsText.join(" · ")}`,
      ),
    );
  if (event.collected_at)
    footer.append(
      element("span", "", `Collected ${relativeAge(event.collected_at)}`),
    );
  if (
    event.category === "weather" &&
    typeof event.issuance_to_first_seen_ms === "number" &&
    !event.timestamp_flags?.issuance_delay_unknown
  ) {
    const delayLabel =
      event.issuance_to_first_seen_ms < 1000
        ? `${event.issuance_to_first_seen_ms}ms`
        : `${Math.round(event.issuance_to_first_seen_ms / 1000)}s`;
    footer.append(element("span", "", `Issued → first seen ${delayLabel}`));
  }
  if (event.timestamp_flags?.unparseable_source_time)
    footer.append(element("span", "", "Unparseable source time"));
  if (event.timestamp_flags?.clock_skew)
    footer.append(element("span", "", "Clock skew detected"));
  const url = safeHttpUrl(event.url);
  if (url) {
    const link = element("a", "source-link", "Open source ↗");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.addEventListener("click", (click) => {
      if (!globalThis.chrome?.runtime?.sendMessage) return;
      click.preventDefault();
      send({ type: "OPEN_SOURCE", url }).catch((error) =>
        announce(error.message, "error"),
      );
    });
    footer.append(link);
  }
  if (footer.childNodes.length) body.append(footer);
  item.append(timeBlock, body);
  return item;
}

function activeAwarenessFilters(state) {
  const filters = state?.config?.room?.awareness_filters || {};
  const minEarthquakeMagnitude =
    typeof filters.usgs_min_magnitude === "number" &&
    Number.isFinite(filters.usgs_min_magnitude)
      ? filters.usgs_min_magnitude
      : DEFAULT_MIN_EARTHQUAKE_MAGNITUDE;
  const maxEarthquakeDistanceKm =
    typeof filters.usgs_max_distance_km === "number" &&
    Number.isFinite(filters.usgs_max_distance_km)
      ? filters.usgs_max_distance_km
      : null;
  const referenceCenters = (state?.config?.locations || [])
    .filter(
      (loc) =>
        loc?.watch_enabled !== false &&
        Object.hasOwn(COARSE_LOCALITY_CENTERS, loc.id),
    )
    .map((loc) => COARSE_LOCALITY_CENTERS[loc.id]);
  return {
    minEarthquakeMagnitude,
    maxEarthquakeDistanceKm,
    referenceCenters,
  };
}

function updateViewTabs(counts, filters = {}) {
  if (!els.viewTabs) return;
  for (const tab of els.viewTabs.querySelectorAll("[data-view]")) {
    const view = tab.dataset.view;
    tab.setAttribute("aria-pressed", String(view === selectedView));
    const badge = tab.querySelector(`[data-view-count="${view}"]`);
    if (badge) badge.textContent = String(counts[view] ?? 0);
  }
  if (els.feedSubtitle) {
    const minMag = (
      filters.minEarthquakeMagnitude ?? DEFAULT_MIN_EARTHQUAKE_MAGNITUDE
    ).toFixed(1);
    const proxText =
      filters.maxEarthquakeDistanceKm != null
        ? ` within ${filters.maxEarthquakeDistanceKm} km of watched sample regions`
        : "";
    els.feedSubtitle.textContent =
      selectedView === "alerts"
        ? `Official weather alerts and M ${minMag}+ earthquakes${proxText}. Minor or distant tremors and general news are in News & context or All (raw).`
        : selectedView === "context"
          ? `Deduplicated secondary news and minor/distant earthquakes (below M ${minMag}${proxText}).`
          : "Unfiltered raw stream from your configured sources.";
  }
}

function renderFeed(state) {
  const events = Array.isArray(state?.events) ? state.events : [];
  const locations = Array.isArray(state?.config?.locations)
    ? state.config.locations
    : [];
  const awarenessFilters = activeAwarenessFilters(state);
  const baseFilter = {
    query: els.search.value,
    category: els.category.value,
    status: els.status.value,
    locationId: selectedLocation,
    ...awarenessFilters,
  };
  const alertsEvents = events.filter((event) =>
    matchesEvent(event || {}, { ...baseFilter, view: "alerts" }, locations),
  );
  const contextEvents = deduplicateNewsEvents(
    events.filter((event) =>
      matchesEvent(event || {}, { ...baseFilter, view: "context" }, locations),
    ),
    {
      now: Date.now(),
      sources: state?.config?.sources,
      sourceStates: state?.sources,
    },
  );
  const allEvents = events.filter((event) =>
    matchesEvent(event || {}, { ...baseFilter, view: "all" }, locations),
  );
  updateViewTabs(
    {
      alerts: alertsEvents.length,
      context: contextEvents.length,
      all: allEvents.length,
    },
    awarenessFilters,
  );
  const filtered =
    selectedView === "alerts"
      ? [...alertsEvents]
      : selectedView === "context"
        ? [...contextEvents]
        : [...allEvents];
  filtered.sort(
    (a, b) => eventTimestamp(b).timestamp - eventTimestamp(a).timestamp,
  );
  els.eventCount.textContent = `${filtered.length} ${filtered.length === 1 ? "item" : "items"}`;
  els.list.replaceChildren(
    ...filtered.map((event) => renderEvent(event || {}, locations)),
  );
  const failedSources = (state?.sources || []).filter(
    (source) => source.enabled !== false && source.status === "error",
  );
  const paused = state?.collector?.paused === true;
  const noEnabledSources = !(state?.sources || []).some(
    (source) => source.enabled !== false,
  );
  if (events.length === 0) {
    els.list.hidden = true;
    els.filteredEmpty.hidden = true;
    els.state.hidden = false;
    els.state.replaceChildren();
    const heading = element(
      "strong",
      "",
      noEnabledSources
        ? "No sources enabled"
        : paused
          ? "Collection is paused"
          : failedSources.length
            ? "No events available"
            : "No events collected yet",
    );
    els.state.append(
      heading,
      element(
        "span",
        "",
        noEnabledSources
          ? "Enable a source in settings to collect events."
          : failedSources.length
            ? "One or more providers failed. Check source status for details."
            : paused
              ? "Resume collection to check your configured feeds."
              : "Your configured sources have not returned any events yet.",
      ),
    );
    if (!noEnabledSources && !paused && failedSources.length === 0) {
      const spinner = element("span", "spinner");
      spinner.setAttribute("aria-hidden", "true");
      els.state.prepend(spinner);
    }
  } else {
    els.state.hidden = true;
    els.list.hidden = filtered.length === 0;
    els.filteredEmpty.hidden = filtered.length !== 0;
    if (filtered.length === 0) {
      if (selectedView === "alerts") {
        const minMag = (
          awarenessFilters.minEarthquakeMagnitude ??
          DEFAULT_MIN_EARTHQUAKE_MAGNITUDE
        ).toFixed(1);
        const totalContext = deduplicateNewsEvents(
          events.filter((event) =>
            matchesEvent(
              event || {},
              { ...awarenessFilters, view: "context" },
              locations,
            ),
          ),
          {
            now: Date.now(),
            sources: state?.config?.sources,
            sourceStates: state?.sources,
          },
        ).length;
        els.filteredEmptyTitle.textContent = `No matching alerts or M ${minMag}+ earthquakes`;
        els.filteredEmptyCopy.textContent =
          totalContext > 0
            ? `${totalContext} secondary news or minor earthquake ${totalContext === 1 ? "item is" : "items are"} available in News & context or All (raw).`
            : "Try another search or clear a filter.";
        els.showAllView.hidden = false;
      } else {
        els.filteredEmptyTitle.textContent = "No matching events";
        els.filteredEmptyCopy.textContent =
          "Try another search or clear a filter.";
        els.showAllView.hidden = selectedView === "all";
      }
    }
  }
  const latest = state?.collector?.last_run_at;
  els.lastUpdated.textContent = latest
    ? `Updated ${relativeAge(latest)}`
    : "Waiting for first collection";
}

function isBundledConfigError(error) {
  return /^Bundled (?:configuration|source defaults)/.test(
    error?.message || "",
  );
}

function render(state) {
  currentState = state && typeof state === "object" ? state : null;
  updateControls();
  if (!currentState) return;
  renderStatus(currentState);
  renderPlaces(currentState);
  renderSources(currentState);
  renderFeed(currentState);
  if (connectionError) {
    els.collectorDot.className = "status-dot error";
    els.collectorLabel.textContent = isBundledConfigError({
      message: connectionError,
    })
      ? "Room could not start"
      : "Collector disconnected";
  }
}

function renderConnected(state) {
  connectionError = null;
  clearNotice();
  render(state);
}

function showDisconnected(error) {
  connectionError = error.message;
  if (isBundledConfigError(error)) {
    els.collectorDot.className = "status-dot error";
    els.collectorLabel.textContent = "Room could not start";
    if (!currentState) {
      els.state.hidden = false;
      els.state.replaceChildren(
        element("strong", "", "Unable to start room"),
        element("span", "", error.message),
      );
    }
    announce(error.message, "error");
    updateControls();
    return;
  }
  if (currentState) render(currentState);
  else {
    els.state.hidden = false;
    els.state.replaceChildren(
      element("strong", "", "Unable to connect"),
      element("span", "", error.message),
    );
  }
  els.collectorDot.className = "status-dot error";
  els.collectorLabel.textContent = "Collector disconnected";
  announce(
    `Local collector unavailable. Showing cached data; timestamps are unchanged. ${error.message}`,
    "error",
  );
  updateControls();
}

async function refreshState() {
  if (busy) return;
  busy = true;
  updateControls();
  try {
    renderConnected(await send({ type: "GET_STATE" }));
  } catch (error) {
    showDisconnected(error);
  } finally {
    busy = false;
    updateControls();
  }
}

async function runAction(message, success) {
  if (busy) return;
  busy = true;
  updateControls();
  clearNotice();
  try {
    renderConnected(await send(message));
    if (success) announce(success);
  } catch (error) {
    if (
      !/^(Configuration|Invalid|Private|Source URL|Source registry|Paused|Unknown request|Registry|Proposed|Duplicate registry|Unsafe)/.test(
        error.message,
      )
    ) {
      showDisconnected(error);
    } else announce(error.message, "error");
  } finally {
    busy = false;
    updateControls();
  }
}

const OPTIONAL_SOURCE_ORIGINS = [
  {
    id: "noaa_swpc_alerts",
    name: "NOAA Space Weather Prediction Center",
    url: "https://services.swpc.noaa.gov/products/alerts.json",
  },
  {
    id: "nhc",
    name: "National Hurricane Center",
    url: "https://www.nhc.noaa.gov/aboutrss.shtml",
  },
  {
    id: "spc",
    name: "NOAA Storm Prediction Center",
    url: "https://www.spc.noaa.gov/",
  },
  {
    id: "tsunami",
    name: "NOAA / NWS Tsunami Warning Centers",
    url: "https://www.tsunami.gov/",
  },
  {
    id: "notify_nyc",
    name: "Notify NYC CAP RSS (Everbridge)",
    url: "https://feeds.everbridge.net/feeds/453003085617722/rss/rss.xml",
  },
  {
    id: "notify_nyc_site",
    name: "Notify NYC Website",
    url: "https://a858-nycnotify.nyc.gov/Home/FAQ",
  },
  {
    id: "alert_dc",
    name: "Alert DC (DC HSEMA)",
    url: "https://hsema.dc.gov/alerts",
  },
];

function resetSettingsEdits() {
  return { names: new Set(), watch: new Set(), sources: new Set(), filters: false };
}

function selectSettingsTab(targetTab) {
  if (!targetTab) return;
  for (const tab of els.settingsTabs) {
    const selected = tab === targetTab;
    tab.setAttribute("aria-selected", String(selected));
    tab.tabIndex = selected ? 0 : -1;
  }
  for (const panel of els.settingsPanels) {
    const active = panel.getAttribute("aria-labelledby") === targetTab.id;
    panel.hidden = !active;
  }
}

function renderLocationEditor(config) {
  els.editor.replaceChildren();
  const locations = Array.isArray(config.locations) ? config.locations : [];
  for (const place of locations) {
    const block = element("div", "location-edit-block");
    const row = element("div", "location-edit-row");
    const name = document.createElement("input");
    name.type = "text";
    name.value = place.name || place.id || "";
    name.maxLength = 80;
    name.setAttribute("aria-label", `Place name for ${place.id || "location"}`);
    name.dataset.locationName = place.id || "";
    const label = element("label", "location-watch");
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.checked = place.watch_enabled !== false;
    toggle.setAttribute(
      "aria-label",
      `Watch ${place.name || place.id || "location"}`,
    );
    toggle.dataset.locationWatch = place.id || "";
    label.append(toggle, document.createTextNode("Watching"));
    row.append(name, label);
    block.append(row);

    const area = place.awareness_area;
    if (area) {
      const tags = element("div", "location-namespaces");
      const counties = Array.isArray(area.county_fips)
        ? area.county_fips
        : area.county_fips
          ? [area.county_fips]
          : [];
      if (area.state)
        tags.append(element("span", "namespace-tag", `State: ${area.state}`));
      if (counties.length)
        tags.append(
          element("span", "namespace-tag", `FIPS: ${counties.join(", ")}`),
        );
      if (Array.isArray(area.same_codes) && area.same_codes.length)
        tags.append(
          element(
            "span",
            "namespace-tag",
            `SAME: ${area.same_codes.join(", ")}`,
          ),
        );
      if (Array.isArray(area.nws_zones) && area.nws_zones.length)
        tags.append(
          element(
            "span",
            "namespace-tag",
            `NWS Zones: ${area.nws_zones.join(", ")}`,
          ),
        );
      if (
        Array.isArray(area.local_evacuation_zones) &&
        area.local_evacuation_zones.length
      )
        tags.append(
          element(
            "span",
            "namespace-tag",
            `Evac: ${area.local_evacuation_zones.join(", ")}`,
          ),
        );
      block.append(tags);
    }
    els.editor.append(block);
  }
}

function renderCoverageAndSkill(config) {
  if (!els.coverageMatrix || !els.skillPromptOutput) return;
  const coverage = computeCoverageSummary(config, currentState?.sources || []);
  els.coverageMatrix.replaceChildren();
  for (const item of coverage) {
    const card = element("div", "coverage-card");
    const heading = element(
      "strong",
      "",
      `${item.name || item.location_id}${item.state ? ` (${item.state})` : ""}`,
    );
    const badges = element("div", "coverage-badges");
    for (const [hazard, status] of Object.entries(item.hazards)) {
      const label = status.replaceAll("_", " ");
      badges.append(
        element("span", `coverage-pill`, `${hazard}: ${label}`),
      );
    }
    card.append(heading, badges);
    els.coverageMatrix.append(card);
  }
  const proposals = (config.source_registry?.entries || []).filter(
    (entry) =>
      entry.runtime_support === "proposed" &&
      Array.isArray(entry.location_ids) &&
      entry.location_ids.length > 0,
  );
  for (const entry of proposals) {
    const card = element("div", "coverage-card");
    card.append(
      element(
        "div",
        "",
        `${entry.name} — ${entry.issuer} (${entry.access_status.replaceAll("_", " ")}, checked ${entry.checked_at || "unknown"})`,
      ),
    );
    const safeEvidence = safeHttpUrl(entry.authority_evidence_url);
    if (safeEvidence) {
      const link = element("a", "source-link", "Authority evidence ↗");
      link.href = safeEvidence;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      card.append(link);
    }
    els.coverageMatrix.append(card);
  }
  els.skillPromptOutput.value = buildCompanionSkillPrompt(config, coverage);
}

let permissionRenderSeq = 0;

async function renderPermissionRows(preserveFeedback = false) {
  if (!els.permissionList) return;
  const seq = ++permissionRenderSeq;
  if (!preserveFeedback && els.permissionFeedback) {
    els.permissionFeedback.textContent = "";
  }
  const states = await Promise.all(
    OPTIONAL_SOURCE_ORIGINS.map(async (item) => ({
      item,
      granted: await hasOriginPermission(item.url),
      pattern: originPatternForUrl(item.url) || item.url,
    })),
  );
  if (seq !== permissionRenderSeq) return;
  const rows = states.map(({ item, granted, pattern }) => {
    const row = element("div", "permission-row");
    const info = element("div", "");
    info.append(
      element("strong", "", item.name),
      element(
        "div",
        "muted small",
        `${pattern} · ${granted ? "Granted" : "Not granted"}`,
      ),
    );
    const button = element(
      "button",
      "button button-quiet",
      granted ? "Revoke" : "Grant access",
    );
    button.type = "button";
    button.dataset.originUrl = item.url;
    button.addEventListener("click", async () => {
      if (granted) {
        const removed = await removeOriginPermission(item.url);
        if (els.permissionFeedback) {
          els.permissionFeedback.textContent = removed
            ? `Revoked access for ${pattern}.`
            : `Could not revoke access for ${pattern}.`;
        }
      } else {
        const res = await requestOriginPermission(item.url);
        if (els.permissionFeedback) {
          els.permissionFeedback.textContent = res.granted
            ? `Granted optional access for ${pattern}.`
            : res.error || `Permission denied for ${pattern}.`;
        }
      }
      await renderPermissionRows(true);
    });
    row.append(info, button);
    return row;
  });
  els.permissionList.replaceChildren(...rows);
}

function renderHaBridgeSummary(bridge, ha, permissionGranted) {
  if (!els.haBridgeSummary) return;
  const parts = [
    `Bridge: ${bridge?.enabled ? "enabled" : "disabled"}`,
    `Token: ${bridge?.token_configured ? "configured (local, redacted)" : "not configured"}`,
  ];
  if (bridge?.base_url) {
    parts.push(
      `Host permission: ${permissionGranted ? "granted" : "not granted"}`,
    );
  }
  if (ha?.status) {
    parts.push(`Status: ${haStatusPillText(ha)}`);
  }
  els.haBridgeSummary.textContent = parts.join(" · ");
}

function populateHaBridgeFields(bridge) {
  if (els.haEnabled) els.haEnabled.checked = bridge?.enabled === true;
  if (els.haBaseUrl) els.haBaseUrl.value = bridge?.base_url || "";
  if (els.haEntityId) {
    els.haEntityId.value =
      bridge?.entity_id || "sensor.situareness_monitoring";
  }
  if (els.haToken) els.haToken.value = "";
}

async function loadHaBridgeSettings() {
  if (!els.haBridgeSummary) return;
  const seq = ++haBridgeRequestSeq;
  if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = "";
  try {
    const res = await sendRaw({ type: "GET_HA_BRIDGE" });
    if (seq !== haBridgeRequestSeq) return;
    if (!haBridgeDirty) {
      populateHaBridgeFields(res.bridge);
    }
    renderHaBridgeSummary(res.bridge, res.ha, res.permission_granted);
  } catch {
    if (seq !== haBridgeRequestSeq) return;
    els.haBridgeSummary.textContent =
      "Unable to load local Home Assistant bridge state.";
  }
}

function syncFiltersFromConfig(config) {
  const filters = config?.room?.awareness_filters || {};
  if (els.filterUsgsMinMag) {
    els.filterUsgsMinMag.value = String(
      filters.usgs_min_magnitude ?? DEFAULT_MIN_EARTHQUAKE_MAGNITUDE,
    );
  }
  if (els.filterUsgsMaxKm) {
    els.filterUsgsMaxKm.value =
      filters.usgs_max_distance_km != null
        ? String(filters.usgs_max_distance_km)
        : "";
  }
}

function openSettings() {
  if (!currentState) return;
  const config = publicConfig(currentState.config);
  els.json.value = JSON.stringify(config, null, 2);
  els.error.hidden = true;
  selectSettingsTab(els.settingsTabs[0]);
  renderLocationEditor(config);
  els.sourceEditor.replaceChildren();
  const allowedProviders = [
    ["nws", "National Weather Service alerts"],
    ["usgs", "USGS earthquakes (post-event only)"],
    ["bbc_world", "BBC News World"],
    ["bbc_us_canada", "BBC News US & Canada"],
    ["notify_nyc", "Notify NYC CAP RSS (opt-in · permission needed)"],
    ["noaa_swpc_alerts", "NOAA space weather alerts (opt-in · permission needed)"],
    ["nhc_atlantic", "NOAA NHC Atlantic cyclones (opt-in · permission needed)"],
    ["spc_watches", "NOAA SPC severe watches (opt-in · permission needed)"],
    ["tsunami_ntwc", "NWS Tsunami Warning Center (opt-in · permission needed)"],
  ];
  const sources = Array.isArray(config.sources) ? config.sources : [];
  for (const [id, labelText] of allowedProviders) {
    const source = sources.find((item) => item.id === id);
    const row = element("div", "location-edit-row");
    const label = element("label", "location-watch");
    const toggle = document.createElement("input");
    toggle.type = "checkbox";
    toggle.checked = source?.enabled === true;
    toggle.dataset.sourceEnabled = id;
    toggle.setAttribute("aria-label", `Enable ${labelText}`);
    label.append(toggle, document.createTextNode(labelText));
    const intervalLabel = element("label", "location-watch");
    intervalLabel.append(document.createTextNode("Every "));
    const interval = document.createElement("select");
    interval.dataset.sourceInterval = id;
    interval.setAttribute("aria-label", `${labelText} collection interval`);
    for (const minutes of [1, 2, 5, 10, 15, 30, 60]) {
      const option = element("option", "", `${minutes} min`);
      option.value = String(minutes);
      interval.append(option);
    }
    const configuredInterval =
      source?.interval_minutes ?? sourceDefaults[id].interval_minutes;
    if (
      Number.isInteger(configuredInterval) &&
      configuredInterval >= 1 &&
      configuredInterval <= 10080 &&
      ![1, 2, 5, 10, 15, 30, 60].includes(configuredInterval)
    ) {
      const current = element(
        "option",
        "",
        `${configuredInterval} min (current)`,
      );
      current.value = String(configuredInterval);
      interval.append(current);
    }
    interval.value = String(
      Number.isInteger(configuredInterval) && configuredInterval > 0
        ? configuredInterval
        : sourceDefaults[id].interval_minutes,
    );
    intervalLabel.append(interval);
    row.append(label, intervalLabel);
    els.sourceEditor.append(row);
  }
  syncFiltersFromConfig(config);
  renderCoverageAndSkill(config);
  void renderPermissionRows();
  haBridgeDirty = false;
  void loadHaBridgeSettings();
  settingsEdits = resetSettingsEdits();
  if (typeof els.dialog.showModal === "function") els.dialog.showModal();
  else els.dialog.setAttribute("open", "");
}

function getEditedConfig() {
  const config = parsePublicConfig(els.json.value);
  for (const input of els.editor.querySelectorAll("[data-location-name]")) {
    if (!settingsEdits.names.has(input.dataset.locationName)) continue;
    const place = config.locations.find(
      (item) => item.id === input.dataset.locationName,
    );
    if (place) place.name = input.value.trim() || place.id;
  }
  for (const input of els.editor.querySelectorAll("[data-location-watch]")) {
    if (!settingsEdits.watch.has(input.dataset.locationWatch)) continue;
    const place = config.locations.find(
      (item) => item.id === input.dataset.locationWatch,
    );
    if (place) place.watch_enabled = input.checked;
  }
  if (!Array.isArray(config.sources)) config.sources = [];
  for (const [id, defaults] of Object.entries(sourceDefaults)) {
    if (!settingsEdits.sources.has(id)) continue;
    let source = config.sources.find((item) => item.id === id);
    const enabled = Boolean(
      els.sourceEditor.querySelector(`[data-source-enabled="${id}"]`)?.checked,
    );
    if (!source && enabled) {
      source = { ...defaults };
      config.sources.push(source);
    }
    if (source) {
      source.enabled = enabled;
      source.interval_minutes = Number(
        els.sourceEditor.querySelector(`[data-source-interval="${id}"]`)
          ?.value || defaults.interval_minutes,
      );
    }
  }
  if (settingsEdits.filters && els.filterUsgsMinMag && els.filterUsgsMaxKm) {
    const rawMin = els.filterUsgsMinMag.value.trim();
    const rawMax = els.filterUsgsMaxKm.value.trim();
    const minMag = rawMin === "" ? DEFAULT_MIN_EARTHQUAKE_MAGNITUDE : Number(rawMin);
    const maxKm = rawMax === "" ? null : Number(rawMax);
    config.room = {
      ...config.room,
      awareness_filters: {
        usgs_min_magnitude: minMag,
        usgs_max_distance_km: maxKm,
      },
    };
  }
  config.live_actions_enabled = false;
  return config;
}

els.themeToggle?.addEventListener("click", toggleTheme);
window.addEventListener("storage", (event) => {
  if (event.key === null || event.key === THEME_STORAGE_KEY) {
    themeStorageFailed = false;
    inMemoryScheme = null;
    syncThemeUI();
  }
});
colorSchemeMedia?.addEventListener?.("change", () => {
  syncThemeUI();
});
syncThemeUI();

els.pause.addEventListener("click", () =>
  runAction(
    { type: "SET_PAUSED", paused: !currentState?.collector?.paused },
    currentState?.collector?.paused
      ? "Collection resumed."
      : "Collection paused.",
  ),
);
els.refresh.addEventListener("click", () => runAction({ type: "REFRESH" }));
els.settings.addEventListener("click", openSettings);
els.closeSettings.addEventListener("click", () => els.dialog.close());
byId("filter-form").addEventListener("submit", (event) =>
  event.preventDefault(),
);
els.dashboard.addEventListener("click", (event) => {
  const url = safeHttpUrl(els.dashboard.href);
  if (!url || !globalThis.chrome?.runtime?.sendMessage) return;
  event.preventDefault();
  send({ type: "OPEN_SOURCE", url }).catch((error) =>
    announce(error.message, "error"),
  );
});
for (const input of [els.search, els.category, els.status])
  input.addEventListener(input === els.search ? "input" : "change", () => {
    if (
      input === els.category &&
      els.category.value === "news" &&
      selectedView === "alerts"
    ) {
      selectedView = "context";
    }
    if (currentState) renderFeed(currentState);
  });
for (const tab of els.viewTabs?.querySelectorAll("[data-view]") || []) {
  tab.addEventListener("click", () => {
    selectedView = tab.dataset.view;
    if (currentState) renderFeed(currentState);
  });
}
els.showAllView?.addEventListener("click", () => {
  selectedView = "all";
  if (currentState) renderFeed(currentState);
});
els.clearFilters.addEventListener("click", () => {
  els.search.value = "";
  els.category.value = "all";
  els.status.value = "all";
  selectedLocation = null;
  render(currentState);
});
els.cancelSettings.addEventListener("click", () => els.dialog.close());
byId("settings-form").addEventListener("submit", (event) =>
  event.preventDefault(),
);
els.editor.addEventListener("input", (event) => {
  const target = event.target;
  if (target.matches("[data-location-name]"))
    settingsEdits.names.add(target.dataset.locationName);
  if (target.matches("[data-location-watch]"))
    settingsEdits.watch.add(target.dataset.locationWatch);
});
els.sourceEditor.addEventListener("input", (event) => {
  const target = event.target;
  if (target.matches("[data-source-enabled], [data-source-interval]"))
    settingsEdits.sources.add(
      target.dataset.sourceEnabled || target.dataset.sourceInterval,
    );
});
els.json.addEventListener("input", () => {
  settingsEdits = resetSettingsEdits();
});
for (const tab of els.settingsTabs) {
  tab.addEventListener("click", () => selectSettingsTab(tab));
  tab.addEventListener("keydown", (event) => {
    const idx = els.settingsTabs.indexOf(tab);
    let next = -1;
    if (event.key === "ArrowRight") next = (idx + 1) % els.settingsTabs.length;
    else if (event.key === "ArrowLeft")
      next = (idx - 1 + els.settingsTabs.length) % els.settingsTabs.length;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = els.settingsTabs.length - 1;
    if (next >= 0) {
      event.preventDefault();
      selectSettingsTab(els.settingsTabs[next]);
      els.settingsTabs[next].focus();
    }
  });
}
for (const input of [els.filterUsgsMinMag, els.filterUsgsMaxKm]) {
  input?.addEventListener("input", () => {
    settingsEdits.filters = true;
  });
}
function applyLocalityPreset(mode) {
  try {
    let config = getEditedConfig();
    const prevLocations = structuredClone(config.locations || []);
    const presetId = els.localityPreset?.value;
    const preset = Object.hasOwn(PUBLIC_LOCALITIES, presetId)
      ? PUBLIC_LOCALITIES[presetId]
      : null;
    if (!preset) return;
    const nextPlace = {
      id: preset.id,
      name: preset.name,
      watch_enabled: true,
      timezone: preset.timezone,
      awareness_area: {
        state: preset.awareness_area.state,
        county_fips: Array.isArray(preset.awareness_area.county_fips)
          ? [...preset.awareness_area.county_fips]
          : preset.awareness_area.county_fips,
        same_codes: [...preset.awareness_area.same_codes],
        nws_zones: [...preset.awareness_area.nws_zones],
        local_evacuation_zones: [...preset.awareness_area.local_evacuation_zones],
      },
      household_exposure: null,
      official_alert_enrollment: null,
      verified_event_ingestion: null,
      google_speaker_targets: [],
      horn_targets: [],
    };
    if (mode === "replace") {
      const replaceIdx = config.locations.findIndex(
        (loc) => loc.id === "nyc_sample" || Object.hasOwn(PUBLIC_LOCALITIES, loc.id),
      );
      if (replaceIdx >= 0) {
        const filtered = config.locations.filter(
          (loc, idx) => idx === replaceIdx || loc.id !== nextPlace.id,
        );
        const mappedIdx = filtered.indexOf(config.locations[replaceIdx]);
        filtered[mappedIdx >= 0 ? mappedIdx : 0] = nextPlace;
        config.locations = filtered;
      } else {
        config.locations.push(nextPlace);
      }
    } else if (!config.locations.some((loc) => loc.id === nextPlace.id)) {
      config.locations.push(nextPlace);
    }
    const states = [
      ...new Set(
        config.locations
          .filter((l) => l.watch_enabled !== false && l.awareness_area?.state)
          .map((l) => l.awareness_area.state),
      ),
    ];
    for (const source of config.sources || []) {
      if (source.kind === "nws" && states.length) {
        source.url = `https://api.weather.gov/alerts/active?area=${states.join(",")}`;
      }
    }
    config = reconcileLocationChange(config, prevLocations);
    els.json.value = JSON.stringify(config, null, 2);
    settingsEdits = resetSettingsEdits();
    renderLocationEditor(config);
    renderCoverageAndSkill(config);
    els.error.hidden = true;
  } catch (error) {
    els.error.textContent = error.message;
    els.error.hidden = false;
  }
}
els.replaceSampleLocality?.addEventListener("click", () =>
  applyLocalityPreset("replace"),
);
els.addSampleLocality?.addEventListener("click", () =>
  applyLocalityPreset("add"),
);
els.copySkillPrompt?.addEventListener("click", async () => {
  if (!els.skillPromptOutput) return;
  try {
    await navigator.clipboard?.writeText(els.skillPromptOutput.value);
    if (els.copySkillStatus) els.copySkillStatus.textContent = "Prompt copied.";
  } catch {
    els.skillPromptOutput.select();
    if (els.copySkillStatus)
      els.copySkillStatus.textContent = "Prompt selected; copy manually.";
  }
});
els.exportButton.addEventListener("click", () => {
  if (!currentState?.config) return;
  const json = JSON.stringify(publicConfig(currentState.config), null, 2);
  els.json.value = json;
  settingsEdits = resetSettingsEdits();
  const blobUrl = URL.createObjectURL(
    new Blob([json], { type: "application/json" }),
  );
  const download = document.createElement("a");
  download.href = blobUrl;
  download.download = "situareness-browser-settings.json";
  download.click();
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
});
els.importFile.addEventListener("change", async () => {
  const file = els.importFile.files?.[0];
  if (!file) return;
  try {
    const text = await file.text();
    const config = parsePublicConfig(text);
    els.json.value = JSON.stringify(config, null, 2);
    settingsEdits = resetSettingsEdits();
    renderLocationEditor(config);
    syncFiltersFromConfig(config);
    renderCoverageAndSkill(config);
    for (const source of config.sources || []) {
      const enabled = els.sourceEditor.querySelector(
        `[data-source-enabled="${CSS.escape(source.id)}"]`,
      );
      const interval = els.sourceEditor.querySelector(
        `[data-source-interval="${CSS.escape(source.id)}"]`,
      );
      if (enabled) enabled.checked = source.enabled === true;
      if (
        interval &&
        Number.isInteger(source.interval_minutes) &&
        source.interval_minutes >= 1 &&
        source.interval_minutes <= 10080
      ) {
        if (
          ![...interval.options].some(
            (option) => option.value === String(source.interval_minutes),
          )
        ) {
          const option = element(
            "option",
            "",
            `${source.interval_minutes} min (imported)`,
          );
          option.value = String(source.interval_minutes);
          interval.append(option);
        }
        interval.value = String(source.interval_minutes);
      }
    }
    for (const toggle of els.sourceEditor.querySelectorAll(
      "[data-source-enabled]",
    )) {
      const source = (config.sources || []).find(
        (item) => item.id === toggle.dataset.sourceEnabled,
      );
      toggle.checked = source?.enabled === true;
      if (!source) {
        const interval = els.sourceEditor.querySelector(
          `[data-source-interval="${CSS.escape(toggle.dataset.sourceEnabled)}"]`,
        );
        if (interval)
          interval.value = String(
            sourceDefaults[toggle.dataset.sourceEnabled].interval_minutes,
          );
      }
    }
    els.error.hidden = true;
  } catch (error) {
    els.error.textContent = error.message;
    els.error.hidden = false;
  } finally {
    els.importFile.value = "";
  }
});
els.saveSettings.addEventListener("click", async () => {
  els.error.hidden = true;
  try {
    const config = getEditedConfig();
    const state = await send({ type: "UPDATE_CONFIG", config });
    renderConnected(state);
    els.dialog.close();
    announce("Settings saved.");
  } catch (error) {
    els.error.textContent = error.message;
    els.error.hidden = false;
  }
});

for (const eventName of ["input", "change"]) {
  els.haBridgeFieldset?.addEventListener(eventName, () => {
    haBridgeDirty = true;
  });
}

els.haGrantPermission?.addEventListener("click", async () => {
  if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = "";
  let cfg;
  try {
    cfg = validateHaBridgeConfig({
      enabled: false,
      base_url: els.haBaseUrl?.value || "",
      entity_id: els.haEntityId?.value || "",
      token: "",
    });
  } catch (error) {
    if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = error.message;
    return;
  }
  const pattern = haOriginPattern(cfg.base_url);
  if (!pattern) {
    if (els.haBridgeFeedback) {
      els.haBridgeFeedback.textContent =
        "Enter a valid Home Assistant base URL first.";
    }
    return;
  }
  const res = await requestHaOriginPermission(cfg.base_url);
  if (els.haBridgeFeedback) {
    els.haBridgeFeedback.textContent = res.granted
      ? `Granted HA host permission for ${pattern}.`
      : res.error || `Host permission denied for ${pattern}.`;
  }
  try {
    const bridgeState = await sendRaw({ type: "GET_HA_BRIDGE" });
    const granted = await hasHaOriginPermission(cfg.base_url);
    renderHaBridgeSummary(
      { ...bridgeState.bridge, base_url: cfg.base_url },
      bridgeState.ha,
      granted,
    );
  } catch {
    // Ignore secondary summary refresh error after permission request.
  }
});

els.haSaveBridge?.addEventListener("click", async () => {
  if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = "";
  try {
    const res = await sendRaw({
      type: "SAVE_HA_BRIDGE",
      bridge: {
        enabled: Boolean(els.haEnabled?.checked),
        base_url: els.haBaseUrl?.value || "",
        entity_id: els.haEntityId?.value || "",
        token: els.haToken?.value || "",
      },
    });
    haBridgeRequestSeq += 1;
    haBridgeDirty = false;
    populateHaBridgeFields(res.bridge);
    renderHaBridgeSummary(res.bridge, res.ha, res.permission_granted);
    if (res.state) renderConnected(res.state);
    if (els.haBridgeFeedback) {
      els.haBridgeFeedback.textContent = res.bridge?.enabled
        ? "Home Assistant bridge saved locally (credentials redacted)."
        : "Home Assistant bridge saved (disabled).";
    }
  } catch (error) {
    if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = error.message;
  }
});

els.haCheckHealth?.addEventListener("click", async () => {
  if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = "";
  try {
    const res = await sendRaw({ type: "CHECK_HA_HEALTH" });
    renderHaBridgeSummary(res.bridge, res.ha, res.permission_granted);
    if (res.state) renderConnected(res.state);
    if (els.haBridgeFeedback) {
      els.haBridgeFeedback.textContent = `Checked HA health: ${haStatusPillText(res.ha)}.`;
    }
  } catch (error) {
    if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = error.message;
  }
});

els.haClearBridge?.addEventListener("click", async () => {
  if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = "";
  try {
    const res = await sendRaw({ type: "CLEAR_HA_BRIDGE" });
    haBridgeRequestSeq += 1;
    haBridgeDirty = false;
    populateHaBridgeFields(res.bridge);
    renderHaBridgeSummary(res.bridge, res.ha, res.permission_granted);
    if (res.state) renderConnected(res.state);
    if (els.haBridgeFeedback) {
      els.haBridgeFeedback.textContent =
        "Local Home Assistant credentials cleared.";
    }
  } catch (error) {
    if (els.haBridgeFeedback) els.haBridgeFeedback.textContent = error.message;
  }
});

if (bootstrapError) {
  els.collectorDot.className = "status-dot error";
  els.collectorLabel.textContent = "Room could not start";
  els.state.replaceChildren(
    element("strong", "", "Unable to start room"),
    element("span", "", bootstrapError),
  );
} else {
  refreshState();
  window.setInterval(() => {
    void refreshState();
  }, 15_000);
}
