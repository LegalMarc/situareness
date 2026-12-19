import { createTacticalMap } from "./ui/map-canvas.mjs";
import { createInspector } from "./ui/inspector.mjs";
import {
  DEFAULT_MIN_EARTHQUAKE_MAGNITUDE,
  LEVEL_ACTION_LABELS,
  LOCATION_NAMESPACES,
  companionPrompt,
  eventLevel,
  extractPolygons,
  formatUptime,
  invalidateStaleAssociations,
  lagSummary,
  permissionOriginPattern,
  provenancePill,
  telemetryView,
  triageBuckets,
  validateAppliancePairing,
  validateNamespaceValue,
  deduplicateNewsEvents,
  eventTimestamp,
  isEventSourceUnavailable,
  matchesEvent,
  nwsAwarenessLifecycle,
  parsePublicConfig,
  publicConfig,
  relativeAge,
  safeHttpUrl,
  sourceFreshness,
} from "./ui/helpers.mjs";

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
  sourceDefaults = Object.fromEntries(
    bundledConfig.sources.map((source) => [source.id, source]),
  );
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
  places: byId("place-list"),
  placeCount: byId("place-count"),
  sources: byId("source-list"),
  sourceCount: byId("source-count"),
  sourceEmpty: byId("source-empty"),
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
  telemetryMode: byId("telemetry-mode"),
  telemetryRam: byId("telemetry-ram"),
  telemetryTemp: byId("telemetry-temp"),
  telemetryUptime: byId("telemetry-uptime"),
  sdrPill: byId("sdr-pill"),
  haPill: byId("ha-pill"),
  locationSwitcher: byId("location-switcher"),
  l1Banner: byId("l1-banner"),
  triage: byId("triage-strip"),
  roomTabs: document.querySelector(".room-tabs"),
  workspace: document.querySelector(".workspace"),
  mapPanel: byId("map-panel"),
  inspectorPanel: byId("inspector-panel"),
  capDialog: byId("cap-dialog"),
  capBody: byId("cap-body"),
  capNote: byId("cap-note"),
  closeCap: byId("close-cap"),
  setupRows: byId("location-setup-rows"),
  companionButton: byId("companion-prompt-button"),
  companionPrompt: byId("companion-prompt"),
  applianceState: byId("appliance-state"),
  applianceUrl: byId("appliance-url"),
  appliancePin: byId("appliance-pin"),
  applianceMessage: byId("appliance-message"),
  pairButton: byId("pair-button"),
  grantButton: byId("grant-permission-button"),
};
const SETUP_STORAGE_KEY = "situareness-location-setup";
const COUNTY_CENTERS = {
  "36061": { lat: 40.78, lon: -73.97 },
  "36005": { lat: 40.85, lon: -73.87 },
  "36047": { lat: 40.65, lon: -73.95 },
  "36081": { lat: 40.72, lon: -73.82 },
  "36085": { lat: 40.58, lon: -74.15 },
  "11001": { lat: 38.9, lon: -77.03 },
};
let selectedLevel = null;
let roomView = "feed";
let inspectorData = null;
let mapController = null;
let inspectorController = null;
let probing = false;
let countyEdits = new Set();
let pendingSetupStore = null;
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
  window.requestAnimationFrame?.(() => mapController?.redraw());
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

async function send(message) {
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
  return response.state;
}

async function call(message) {
  if (!globalThis.chrome?.runtime?.sendMessage)
    throw new Error("Extension runtime is unavailable.");
  const response = await chrome.runtime.sendMessage(message);
  if (!response || response.ok !== true)
    throw new Error(
      typeof response?.error === "string"
        ? response.error
        : "The local collector returned an unexpected response.",
    );
  return response;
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
  const haStatus = state?.ha?.status || "not_connected";
  els.ha.textContent =
    haStatus === "not_connected"
      ? "Home Assistant is not connected. This room cannot activate household alerts."
      : `Home Assistant status: ${String(haStatus).replaceAll("_", " ")}. Room actions remain read-only.`;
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
    if (freshness === "error" && source.last_error)
      els.sources.append(element("span", "source-detail", source.last_error));
    else if (freshness === "stale")
      els.sources.append(
        element(
          "span",
          "source-detail",
          `Last good data · ${relativeAge(source.last_success_at)}`,
        ),
      );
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
  if (event.severity_level !== undefined || event.provenance_role) {
    const level = eventLevel(event);
    const levelPill = element(
      "span",
      `level-pill level-${level}`,
      LEVEL_ACTION_LABELS[level],
    );
    if (event.downgraded === true && event.downgrade_reason)
      levelPill.title = `Downgraded: ${event.downgrade_reason}`;
    const prov = provenancePill(event.provenance_role);
    top.append(levelPill, element("span", `prov-pill ${prov.className}`, prov.text));
  }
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
  if (event.freshness && typeof event.freshness === "object")
    body.append(element("p", "lag-readout", lagSummary(event)));
  const actions = element("div", "event-actions");
  if (event.cap_xml || /^(nws|ipaws)/.test(String(event.source_id || ""))) {
    const capButton = element("button", "text-button v2", "[View CAP XML]");
    capButton.type = "button";
    capButton.addEventListener("click", () => openCap(event));
    actions.append(capButton);
  }
  if (extractPolygons([event]).length) {
    const zoomButton = element("button", "text-button v2", "[Zoom Polygon]");
    zoomButton.type = "button";
    zoomButton.addEventListener("click", () => zoomPolygon(event));
    actions.append(zoomButton);
  }
  if (actions.childNodes.length) body.append(actions);
  item.append(timeBlock, body);
  return item;
}

function updateViewTabs(counts) {
  if (!els.viewTabs) return;
  for (const tab of els.viewTabs.querySelectorAll("[data-view]")) {
    const view = tab.dataset.view;
    tab.setAttribute("aria-pressed", String(view === selectedView));
    const badge = tab.querySelector(`[data-view-count="${view}"]`);
    if (badge) badge.textContent = String(counts[view] ?? 0);
  }
  if (els.feedSubtitle) {
    const minMag = DEFAULT_MIN_EARTHQUAKE_MAGNITUDE.toFixed(1);
    els.feedSubtitle.textContent =
      selectedView === "alerts"
        ? `Official weather alerts and M ${minMag}+ earthquakes. Minor tremors and general news are in News & context or All (raw).`
        : selectedView === "context"
          ? `Deduplicated secondary news and minor earthquakes (below M ${minMag}).`
          : "Unfiltered raw stream from your configured sources.";
  }
}

function renderFeed(state) {
  const events = Array.isArray(state?.events) ? state.events : [];
  const locations = Array.isArray(state?.config?.locations)
    ? state.config.locations
    : [];
  const baseFilter = {
    query: els.search.value,
    category: els.category.value,
    status: els.status.value,
    locationId: selectedLocation,
  };
  const levelOk = (event) =>
    selectedLevel === null || eventLevel(event || {}) === selectedLevel;
  const alertsEvents = events.filter(
    (event) =>
      levelOk(event) &&
      matchesEvent(event || {}, { ...baseFilter, view: "alerts" }, locations),
  );
  const contextEvents = deduplicateNewsEvents(
    events.filter(
      (event) =>
        levelOk(event) &&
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
  updateViewTabs({
    alerts: alertsEvents.length,
    context: contextEvents.length,
    all: allEvents.length,
  });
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
        const minMag = DEFAULT_MIN_EARTHQUAKE_MAGNITUDE.toFixed(1);
        const totalContext = deduplicateNewsEvents(
          events.filter((event) =>
            matchesEvent(event || {}, { view: "context" }, locations),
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

// ---- v2: telemetry, triage, banner, map, inspector -------------------------

async function loadInspector() {
  try {
    inspectorData = await call({ type: "GET_INSPECTOR_STATE" });
  } catch {
    inspectorData = null;
  }
  renderTelemetry();
  renderApplianceState();
  if (roomView === "inspector") renderInspector();
}

function renderInspector() {
  if (!inspectorController)
    inspectorController = createInspector(byId("inspector-root"), {
      onProbe: runProbe,
    });
  inspectorController.render({
    inspector: inspectorData,
    rf: inspectorData?.appliance?.last_health?.rf || null,
    probing,
  });
}

async function runProbe() {
  if (probing) return;
  probing = true;
  let error = null;
  renderInspector();
  try {
    await call({ type: "PROBE_SOURCES" });
    await loadInspector();
  } catch (e) {
    error = e.message;
  }
  probing = false;
  inspectorController?.render({ inspector: inspectorData, probing, error });
}

function renderTelemetry() {
  const view = telemetryView(inspectorData);
  const connected = view.mode === "connected";
  els.telemetryMode.textContent = connected ? "LAN APPLIANCE" : "STANDALONE";
  const show = (node, text) => {
    node.hidden = !connected;
    node.textContent = text;
  };
  show(els.telemetryRam, `RAM ${view.ram_pct == null ? "—" : `${view.ram_pct}%`}`);
  show(els.telemetryTemp, `Temp ${view.temp_c == null ? "—" : `${view.temp_c}°C`}`);
  show(els.telemetryUptime, `Uptime ${formatUptime(view.uptime_s)}`);
  const sdrs = inspectorData?.appliance?.last_health?.rf?.sdr;
  if (connected && Array.isArray(sdrs) && sdrs.length) {
    const locked = sdrs.filter((s) => s.lock === true || s.locked === true).length;
    els.sdrPill.textContent = `SDR ${locked}/${sdrs.length} LOCK`;
    els.sdrPill.className = `sdr-pill ${locked === sdrs.length ? "locked" : "unlocked"}`;
  } else {
    els.sdrPill.textContent = connected ? "SDR: no telemetry" : "SDR: no appliance";
    els.sdrPill.className = "sdr-pill";
  }
  const ha = currentState?.ha?.status || "not_connected";
  els.haPill.hidden = !connected || ha === "not_connected";
  els.haPill.textContent = `HA: ${String(ha).replaceAll("_", " ")} · read-only`;
}

function renderV2(state) {
  const events = Array.isArray(state?.events) ? state.events : [];
  const buckets = triageBuckets(events);
  for (const level of [1, 2, 3]) {
    const count = els.triage.querySelector(`[data-level-count="${level}"]`);
    if (count) count.textContent = String(buckets[level].length);
    els.triage
      .querySelector(`[data-level="${level}"]`)
      ?.setAttribute("aria-pressed", String(selectedLevel === level));
  }
  els.l1Banner.replaceChildren();
  els.l1Banner.hidden = buckets.banner.length === 0;
  if (buckets.banner.length) {
    els.l1Banner.append(element("span", "l1-title", LEVEL_ACTION_LABELS[1]));
    for (const event of buckets.banner.slice(0, 3)) {
      const prov = provenancePill(event.provenance_role);
      els.l1Banner.append(
        element("span", "l1-item", `${prov.text} · ${event.title || "Untitled"}`),
      );
    }
  }
  const places = Array.isArray(state?.config?.locations) ? state.config.locations : [];
  const wanted = ["", ...places.map((p) => p.id)];
  const existing = [...els.locationSwitcher.options].map((o) => o.value);
  if (wanted.join("|") !== existing.join("|")) {
    els.locationSwitcher.replaceChildren();
    for (const id of wanted) {
      const option = element("option", "", id ? places.find((p) => p.id === id)?.name || id : "All watched places");
      option.value = id;
      els.locationSwitcher.append(option);
    }
  }
  els.locationSwitcher.value = selectedLocation || "";
  renderTelemetry();
  if (roomView === "map") updateMap();
}

function updateMap() {
  if (!mapController)
    mapController = createTacticalMap(byId("map-root"), {});
  const places = (currentState?.config?.locations || [])
    .map((place) => {
      const area = place.awareness_area || {};
      const counties = Array.isArray(area.county_fips) ? area.county_fips : [area.county_fips];
      const center = counties.map((c) => COUNTY_CENTERS[c]).find(Boolean);
      return center ? { id: place.id, name: place.name || place.id, ...center } : null;
    })
    .filter(Boolean);
  const map = inspectorData?.map_layers || {};
  mapController.setData({
    polygons: extractPolygons(currentState?.events),
    places,
    outages: map.outages || [],
    aircraft: map.aircraft || [],
    vessels: map.vessels || [],
    cameras: map.cameras || [],
    radar: map.radar || null,
    goes: map.goes || null,
  });
}

function setRoomView(view) {
  roomView = view;
  for (const tab of els.roomTabs.querySelectorAll("[data-room-view]"))
    tab.setAttribute("aria-pressed", String(tab.dataset.roomView === view));
  els.workspace.hidden = view !== "feed";
  els.mapPanel.hidden = view !== "map";
  els.inspectorPanel.hidden = view !== "inspector";
  if (view === "map") updateMap();
  if (view === "inspector") {
    renderInspector();
    void loadInspector();
  }
}

function openCap(event) {
  els.capBody.textContent =
    typeof event.cap_xml === "string"
      ? event.cap_xml
      : JSON.stringify({ ...event, geometry: event.geometry ? "(see Zoom Polygon)" : null }, null, 2);
  els.capNote.textContent =
    typeof event.cap_xml === "string"
      ? "Raw CAP XML as retained from the source."
      : "Raw CAP XML is not retained in browser storage; showing the normalized source record.";
  if (typeof els.capDialog.showModal === "function") els.capDialog.showModal();
  else els.capDialog.setAttribute("open", "");
}

function zoomPolygon(event) {
  setRoomView("map");
  mapController?.focusPolygon(String(event.id));
}

els.roomTabs.addEventListener("click", (event) => {
  const tab = event.target.closest?.("[data-room-view]");
  if (tab) setRoomView(tab.dataset.roomView);
});
els.triage.addEventListener("click", (event) => {
  const chip = event.target.closest?.("[data-level]");
  if (!chip) return;
  const level = Number(chip.dataset.level);
  selectedLevel = selectedLevel === level ? null : level;
  if (selectedLevel !== null && selectedView === "all") selectedView = "alerts";
  render(currentState);
});
els.locationSwitcher.addEventListener("change", () => {
  selectedLocation = els.locationSwitcher.value || null;
  render(currentState);
});
els.closeCap.addEventListener("click", () => els.capDialog.close());

// ---- v2: location-oriented setup & appliance pairing ------------------------

function readSetupStore() {
  try {
    const parsed = JSON.parse(localStorage.getItem(SETUP_STORAGE_KEY) || "{}");
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function writeSetupStore(store) {
  try {
    localStorage.setItem(SETUP_STORAGE_KEY, JSON.stringify(store));
  } catch {
    // Storage unavailable: associations remain session-only.
  }
}

function countyList(place) {
  const county = place?.awareness_area?.county_fips;
  return (Array.isArray(county) ? county : county ? [county] : []).join(", ");
}

function renderLocationSetup(locations) {
  const store = readSetupStore();
  countyEdits = new Set();
  els.setupRows.replaceChildren();
  els.companionPrompt.hidden = true;
  for (const place of locations) {
    const saved = store[place.id] || {};
    const group = element("div", "setup-place");
    group.dataset.setupPlace = place.id;
    group.append(element("strong", "", place.name || place.id));
    const grid = element("div", "namespace-grid");
    for (const ns of LOCATION_NAMESPACES) {
      const label = element("label", "", ns.label);
      const input = document.createElement("input");
      input.type = "text";
      input.dataset.ns = ns.key;
      input.dataset.place = place.id;
      input.placeholder = ns.hint;
      input.value = ns.key === "census_county" ? countyList(place) : saved[ns.key] || "";
      input.setAttribute("aria-label", `${ns.label} for ${place.name || place.id}`);
      label.append(input);
      label.append(element("span", "ns-error small", ""));
      grid.append(label);
    }
    const note = element("p", "stale-note", "");
    note.hidden = true;
    note.dataset.staleNote = place.id;
    group.append(grid, note);
    els.setupRows.append(group);
    const baseline = { place_id: place.id, census_county: countyList(place), nws_zone: saved.nws_zone || "", same: saved.same || "", evac_zone: saved.evac_zone || "" };
    group.addEventListener("input", (event) => {
      const input = event.target;
      if (!input?.dataset?.ns) return;
      const key = input.dataset.ns;
      const check = key === "census_county"
        ? { ok: input.value.split(",").map((v) => v.trim()).filter(Boolean).every((v) => validateNamespaceValue(key, v).ok), error: "Census county FIPS: 5 digits each, comma-separated." }
        : validateNamespaceValue(key, input.value);
      input.parentElement.querySelector(".ns-error").textContent = check.ok ? "" : check.error;
      if (key !== "census_county") return;
      countyEdits.add(place.id);
      const current = { ...baseline };
      for (const field of group.querySelectorAll("[data-ns]")) current[field.dataset.ns] = field.value.trim();
      const { associations, dropped } = invalidateStaleAssociations(baseline, current);
      for (const dropKey of dropped) group.querySelector(`[data-ns="${dropKey}"]`).value = "";
      note.hidden = dropped.length === 0 && note.hidden;
      if (dropped.length) {
        note.hidden = false;
        note.textContent = `County changed: cleared ${dropped.join(", ")} so stale associations are not reused. Re-verify them for this place.`;
      }
      void associations;
    });
  }
}

/** Validate setup inputs, persist local namespaces, return county edits for the config. */
function collectLocationSetup() {
  const store = readSetupStore();
  const counties = {};
  for (const group of els.setupRows.querySelectorAll("[data-setup-place]")) {
    const id = group.dataset.setupPlace;
    const record = { ...(store[id] || {}) };
    for (const input of group.querySelectorAll("[data-ns]")) {
      const key = input.dataset.ns;
      if (key === "census_county") {
        const parts = input.value.split(",").map((v) => v.trim()).filter(Boolean);
        for (const part of parts) {
          const check = validateNamespaceValue(key, part);
          if (!check.ok) throw new Error(check.error);
        }
        if (countyEdits.has(id)) counties[id] = parts;
        record.census_county = parts.join(", ");
      } else {
        const check = validateNamespaceValue(key, input.value);
        if (!check.ok) throw new Error(check.error);
        record[key] = check.value;
      }
    }
    store[id] = record;
  }
  return { store, counties };
}

function renderApplianceState() {
  const a = inspectorData?.appliance;
  els.applianceState.textContent = a?.paired
    ? `Paired with ${a.base_url || "appliance"}${a.paired_at ? ` · ${relativeAge(a.paired_at)}` : ""}. Standalone features keep working if it goes offline.`
    : "Not paired. The room is running standalone.";
  if (a?.base_url && !els.applianceUrl.value) els.applianceUrl.value = a.base_url;
}

function applianceMessage(text, kind) {
  els.applianceMessage.textContent = text;
  els.applianceMessage.className = `small ${kind}`;
  els.applianceMessage.hidden = false;
}

els.pairButton.addEventListener("click", async () => {
  const check = validateAppliancePairing(els.applianceUrl.value, els.appliancePin.value);
  if (!check.ok) return applianceMessage(check.errors.join(" "), "error");
  els.pairButton.disabled = true;
  try {
    await call({ type: "PAIR_APPLIANCE", base_url: check.base_url, pin: check.pin });
    els.appliancePin.value = "";
    applianceMessage("Paired. Read-only telemetry will appear in the top bar.", "ok");
    await loadInspector();
  } catch (error) {
    applianceMessage(error.message, "error");
  } finally {
    els.pairButton.disabled = false;
  }
});
els.grantButton.addEventListener("click", async () => {
  const pattern = permissionOriginPattern(
    validateAppliancePairing(els.applianceUrl.value, "000000").base_url || "",
  );
  if (!pattern) return applianceMessage("Enter a valid appliance URL first.", "error");
  try {
    const result = await call({ type: "REQUEST_HOST_PERMISSIONS", origins: [pattern] });
    applianceMessage(
      result.granted ? `Access granted for ${pattern}.` : "Access was not granted.",
      result.granted ? "ok" : "error",
    );
  } catch (error) {
    applianceMessage(error.message, "error");
  }
});
els.companionButton.addEventListener("click", () => {
  const first = els.setupRows.querySelector("[data-setup-place]");
  const place = (currentState?.config?.locations || []).find((p) => p.id === first?.dataset.setupPlace);
  const assoc = {};
  for (const input of first?.querySelectorAll("[data-ns]") || []) assoc[input.dataset.ns] = input.value.trim();
  els.companionPrompt.value = companionPrompt(place, assoc);
  els.companionPrompt.hidden = false;
  els.companionPrompt.select();
});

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
  renderV2(currentState);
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
    void loadInspector();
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
      !/^(Configuration|Invalid|Private|Source URL|Paused|Unknown request)/.test(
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

function openSettings() {
  if (!currentState) return;
  const config = publicConfig(currentState.config);
  els.json.value = JSON.stringify(config, null, 2);
  els.error.hidden = true;
  els.editor.replaceChildren();
  const locations = Array.isArray(config.locations) ? config.locations : [];
  for (const place of locations) {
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
    els.editor.append(row);
  }
  els.sourceEditor.replaceChildren();
  const allowedProviders = [
    ["nws", "National Weather Service alerts"],
    ["usgs", "USGS earthquakes (post-event only)"],
    ["bbc_world", "BBC News World"],
    ["bbc_us_canada", "BBC News US & Canada"],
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
  settingsEdits = { names: new Set(), watch: new Set(), sources: new Set() };
  renderLocationSetup(locations);
  renderApplianceState();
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
  const setup = collectLocationSetup();
  for (const [id, counties] of Object.entries(setup.counties)) {
    const place = config.locations.find((item) => item.id === id);
    if (!place || !counties.length) continue;
    place.awareness_area = { ...(place.awareness_area || {}), county_fips: counties };
  }
  pendingSetupStore = setup.store;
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
  settingsEdits = { names: new Set(), watch: new Set(), sources: new Set() };
});
els.exportButton.addEventListener("click", () => {
  if (!currentState?.config) return;
  const json = JSON.stringify(publicConfig(currentState.config), null, 2);
  els.json.value = json;
  settingsEdits = { names: new Set(), watch: new Set(), sources: new Set() };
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
    settingsEdits = { names: new Set(), watch: new Set(), sources: new Set() };
    for (const place of config.locations) {
      const name = els.editor.querySelector(
        `[data-location-name="${CSS.escape(place.id)}"]`,
      );
      const watch = els.editor.querySelector(
        `[data-location-watch="${CSS.escape(place.id)}"]`,
      );
      if (name) name.value = place.name || place.id;
      if (watch) watch.checked = place.watch_enabled !== false;
    }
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
    if (pendingSetupStore) writeSetupStore(pendingSetupStore);
    renderConnected(state);
    els.dialog.close();
    announce("Settings saved.");
  } catch (error) {
    els.error.textContent = error.message;
    els.error.hidden = false;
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
