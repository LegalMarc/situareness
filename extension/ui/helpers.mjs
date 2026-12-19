import { sourceFreshness } from "../lib/freshness.js";
export { sourceFreshness } from "../lib/freshness.js";

const SECRET_KEY = /(?:token|secret|password|credential|api[_-]?key)/i;
const PRIVATE_KEYS = new Set([
  "household_exposure",
  "enrolled_iphones",
  "google_speaker_targets",
  "horn_targets",
]);

/** Return only HTTP(S) URLs without embedded credentials. */
export function safeHttpUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value);
    if (
      !["http:", "https:"].includes(url.protocol) ||
      url.username ||
      url.password
    )
      return null;
    return url.href;
  } catch {
    return null;
  }
}

/** Remove private enrollment/footprint fields and secret-like fields recursively. */
export function publicConfig(config) {
  if (!config || typeof config !== "object" || Array.isArray(config))
    throw new TypeError("Configuration must be an object.");
  const clean = (value, key = "") => {
    if (PRIVATE_KEYS.has(key) || SECRET_KEY.test(key)) return undefined;
    if (Array.isArray(value))
      return value
        .map((item) => clean(item))
        .filter((item) => item !== undefined);
    if (value && typeof value === "object") {
      const result = {};
      for (const [childKey, childValue] of Object.entries(value)) {
        const child = clean(childValue, childKey);
        if (child !== undefined) result[childKey] = child;
      }
      return result;
    }
    return value;
  };
  const input = clean(config);
  const pick = (value, keys) =>
    Object.fromEntries(
      keys
        .filter((key) => Object.hasOwn(value || {}, key))
        .map((key) => [key, value[key]]),
    );
  return {
    schema_version: input.schema_version,
    artifact_status: input.artifact_status,
    live_actions_enabled: false,
    room: {
      ...pick(input.room, ["browser", "closing_room_stops_monitoring"]),
      ...(Object.hasOwn(input.room || {}, "context_dashboard") ||
      Object.hasOwn(input.room || {}, "primary_dashboard")
        ? {
            context_dashboard: safeHttpUrl(
              Object.hasOwn(input.room, "context_dashboard")
                ? input.room.context_dashboard
                : input.room.primary_dashboard,
            ),
          }
        : {}),
    },
    alarm_policy: pick(input.alarm_policy, [
      "required_gates",
      "qualifying_events_allowed_overnight",
      "first_phone_delivery",
      "speaker_and_horn_delivery",
      "acknowledgement_scope",
      "repeat_and_test_cadence",
    ]),
    enrolled_iphones: [],
    locations: Array.isArray(input.locations)
      ? input.locations.map((location) => ({
          ...pick(location, [
            "id",
            "name",
            "watch_enabled",
            "timezone",
            "input_normalization_note",
          ]),
          ...(Object.hasOwn(location, "official_alert_enrollment")
            ? {
                official_alert_enrollment: safeHttpUrl(
                  location.official_alert_enrollment,
                ),
              }
            : {}),
          ...(Object.hasOwn(location, "verified_event_ingestion")
            ? {
                verified_event_ingestion: safeHttpUrl(
                  location.verified_event_ingestion,
                ),
              }
            : {}),
          ...(location.awareness_area &&
          typeof location.awareness_area === "object"
            ? {
                awareness_area: pick(location.awareness_area, [
                  "state",
                  "county_fips",
                ]),
              }
            : {}),
          household_exposure: null,
          google_speaker_targets: [],
          horn_targets: [],
        }))
      : input.locations,
    sources: Array.isArray(input.sources)
      ? input.sources.map((source) => ({
          ...pick(source, [
            "id",
            "name",
            "kind",
            "enabled",
            "interval_minutes",
          ]),
          ...(Object.hasOwn(source, "url")
            ? { url: safeHttpUrl(source.url) }
            : {}),
        }))
      : input.sources,
  };
}

export function parsePublicConfig(jsonText) {
  let input;
  try {
    input = JSON.parse(jsonText);
  } catch {
    throw new TypeError("Enter valid JSON.");
  }
  if (!input || typeof input !== "object" || Array.isArray(input))
    throw new TypeError("Configuration must be a JSON object.");
  const cleaned = publicConfig(input);
  if (cleaned.schema_version !== 1)
    throw new TypeError("Only schema version 1 is supported.");
  for (const key of ["room", "alarm_policy"]) {
    if (
      !cleaned[key] ||
      typeof cleaned[key] !== "object" ||
      Array.isArray(cleaned[key])
    )
      throw new TypeError(`Configuration must include a ${key} object.`);
  }
  if (!Array.isArray(cleaned.locations))
    throw new TypeError("Configuration must include a locations list.");
  if (!Array.isArray(cleaned.enrolled_iphones)) cleaned.enrolled_iphones = [];
  return cleaned;
}

export function relativeAge(value, now = Date.now()) {
  const time = Date.parse(value || "");
  if (!Number.isFinite(time)) return "No successful fetch";
  const minutes = Math.max(0, Math.floor((now - time) / 60_000));
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes}m ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours}h ago`;
  return `${Math.floor(hours / 24)}d ago`;
}

export function eventTimestamp(event) {
  const published = Date.parse(event?.published_at || "");
  const updated = Date.parse(event?.updated_at || "");
  if (Number.isFinite(published) && Number.isFinite(updated)) {
    return updated >= published
      ? {
          timestamp: updated,
          value: new Date(updated).toISOString(),
          label: "Updated",
        }
      : {
          timestamp: published,
          value: new Date(published).toISOString(),
          label: "Published",
        };
  }
  if (Number.isFinite(updated))
    return {
      timestamp: updated,
      value: new Date(updated).toISOString(),
      label: "Updated",
    };
  if (Number.isFinite(published))
    return {
      timestamp: published,
      value: new Date(published).toISOString(),
      label: "Published",
    };
  const collected = Date.parse(event?.collected_at || "");
  return Number.isFinite(collected)
    ? {
        timestamp: collected,
        value: new Date(collected).toISOString(),
        label: "Collected",
      }
    : { timestamp: 0, value: null, label: "Time unknown" };
}

/** Return true when source state is available for inspection and the event's source is disabled, failed, overdue, or missing. */
export function isEventSourceUnavailable(
  event,
  now = Date.now(),
  sources = [],
  sourceStates = null,
) {
  if (!sourceStates) return false;
  const state = (Array.isArray(sourceStates) ? sourceStates : []).find(
    (source) => source?.id === event?.source_id,
  );
  const config = Array.isArray(sources)
    ? sources.find((source) => source?.id === event?.source_id)
    : undefined;
  return (
    !state ||
    sourceFreshness(
      {
        ...state,
        interval_minutes: config?.interval_minutes ?? state.interval_minutes,
      },
      now,
    ) !== "ok"
  );
}

export function nwsAwarenessLifecycle(
  event,
  now = Date.now(),
  sources = [],
  sourceStates = null,
) {
  const sourceIsWeather =
    Array.isArray(sources) &&
    sources.some(
      (source) => source?.id === event?.source_id && source?.kind === "nws",
    );
  const carriesWeatherLifecycle =
    ["current", "expired", "not_in_latest_fetch"].includes(
      event?.awareness_lifecycle,
    ) &&
    event?.category === "weather" &&
    event?.official === true;
  if (!sourceIsWeather && !carriesWeatherLifecycle)
    return isEventSourceUnavailable(event, now, sources, sourceStates)
      ? "cached"
      : null;
  const expiry = Date.parse(event?.expires_at || "");
  if (Number.isFinite(expiry) && expiry <= now) return "expired";
  if (event.awareness_lifecycle === "expired") return "expired";
  if (event.awareness_lifecycle === "not_in_latest_fetch")
    return "not_in_latest_fetch";
  if (event.awareness_lifecycle === "current") {
    if (isEventSourceUnavailable(event, now, sources, sourceStates))
      return "cached";
    return "current";
  }
  return isEventSourceUnavailable(event, now, sources, sourceStates)
    ? "cached"
    : "unknown";
}

export const DEFAULT_MIN_EARTHQUAKE_MAGNITUDE = 4.0;

export function eventMagnitude(event) {
  if (typeof event?.magnitude === "number" && Number.isFinite(event.magnitude)) {
    return event.magnitude;
  }
  const title = typeof event?.title === "string" ? event.title.trim() : "";
  const match = title.match(/^(?:M|Magnitude)\s*(-?\d+(?:\.\d+)?)\b/i);
  if (!match) return null;
  const parsed = Number(match[1]);
  return Number.isFinite(parsed) ? parsed : null;
}

export function isSignificantAlert(
  event,
  { minEarthquakeMagnitude = DEFAULT_MIN_EARTHQUAKE_MAGNITUDE } = {},
) {
  const category =
    typeof event?.category === "string"
      ? event.category.toLocaleLowerCase()
      : "other";
  if (category === "weather") return true;
  if (category === "earthquake") {
    const magnitude = eventMagnitude(event);
    return magnitude === null || magnitude >= minEarthquakeMagnitude;
  }
  if (category === "news") return false;
  return event?.official === true;
}

function canonicalNewsKey(event) {
  const safe = safeHttpUrl(event?.url);
  if (safe) {
    const parsed = new URL(safe);
    parsed.hostname = parsed.hostname.toLocaleLowerCase();
    parsed.hash = "";
    if (parsed.pathname.length > 1) {
      parsed.pathname = parsed.pathname.replace(/\/+$/, "") || "/";
    }
    return `url:${parsed.href}`;
  }
  const title =
    typeof event?.title === "string"
      ? event.title.trim().toLocaleLowerCase()
      : "";
  return title ? `title:${title}` : null;
}

export function deduplicateNewsEvents(
  events,
  { now = Date.now(), sources = null, sourceStates = null } = {},
) {
  if (!Array.isArray(events)) return [];
  const result = [];
  const seen = new Map();
  for (const item of events) {
    if (!item || item.category !== "news") {
      result.push(item);
      continue;
    }
    const key = canonicalNewsKey(item);
    if (!key) {
      result.push(item);
      continue;
    }
    const itemSource = item.source_name || item.source_id || null;
    if (!seen.has(key)) {
      const cloned = {
        ...item,
        source_names: itemSource ? [itemSource] : [],
        duplicate_count: 1,
      };
      seen.set(key, result.length);
      result.push(cloned);
      continue;
    }
    const index = seen.get(key);
    const existing = result[index];
    let preferItem;
    if (sourceStates) {
      const existingUnavailable = isEventSourceUnavailable(
        existing,
        now,
        sources,
        sourceStates,
      );
      const itemUnavailable = isEventSourceUnavailable(
        item,
        now,
        sources,
        sourceStates,
      );
      if (existingUnavailable !== itemUnavailable) {
        preferItem = !itemUnavailable;
      }
    }
    if (preferItem === undefined) {
      const itemTs = eventTimestamp(item).timestamp;
      const existingTs = eventTimestamp(existing).timestamp;
      if (itemTs !== existingTs) {
        preferItem = itemTs > existingTs;
      } else {
        const itemCollected = Date.parse(item.collected_at || "");
        const existingCollected = Date.parse(existing.collected_at || "");
        preferItem =
          Number.isFinite(itemCollected) &&
          (!Number.isFinite(existingCollected) ||
            itemCollected > existingCollected);
      }
    }
    const primary = preferItem ? item : existing;
    const primarySource = primary.source_name || primary.source_id || null;
    const sourceNames = [];
    for (const name of [
      primarySource,
      ...(Array.isArray(existing.source_names) ? existing.source_names : []),
      itemSource,
    ]) {
      if (name && !sourceNames.includes(name)) sourceNames.push(name);
    }
    result[index] = {
      ...primary,
      source_names: sourceNames,
      duplicate_count: (existing.duplicate_count || 1) + 1,
    };
  }
  return result;
}

export function matchesEvent(
  event,
  {
    query = "",
    category = "all",
    status = "all",
    locationId = null,
    view = "all",
    minEarthquakeMagnitude = DEFAULT_MIN_EARTHQUAKE_MAGNITUDE,
  } = {},
  locations = [],
) {
  if (
    view === "alerts" &&
    !isSignificantAlert(event, { minEarthquakeMagnitude })
  )
    return false;
  if (
    view === "context" &&
    isSignificantAlert(event, { minEarthquakeMagnitude })
  )
    return false;
  const normalizedQuery = query.trim().toLocaleLowerCase();
  if (
    category !== "all" &&
    (event.category || "other") !== category &&
    !(
      category === "other" &&
      !["news", "weather", "earthquake"].includes(event.category)
    )
  )
    return false;
  if (status !== "all" && event.status !== status) return false;
  if (
    locationId &&
    !(
      Array.isArray(event.location_ids) &&
      event.location_ids.includes(locationId)
    )
  )
    return false;
  if (!normalizedQuery) return true;
  const placeNames = (
    Array.isArray(event.location_ids) ? event.location_ids : []
  )
    .map((id) => locations.find((place) => place.id === id)?.name || "")
    .join(" ");
  const haystack = [
    event.title,
    event.summary,
    event.source_name,
    ...(Array.isArray(event.source_names) ? event.source_names : []),
    event.category,
    placeNames,
  ]
    .filter(Boolean)
    .join(" ")
    .toLocaleLowerCase();
  return haystack.includes(normalizedQuery);
}

// ---------------------------------------------------------------------------
// Direct Full-Tab Situation Room v2 helpers (UX-001..UX-006, TAX-005).
// Pure functions: no DOM, no network.
// ---------------------------------------------------------------------------

export const LEVEL_ACTION_LABELS = Object.freeze({
  1: "LEVEL 1: IMMEDIATE PROTECTIVE ACTION",
  2: "LEVEL 2: ELEVATED PRECURSOR / SYSTEMIC",
  3: "LEVEL 3: PASSIVE LIVE MONITORING",
});

export const PROVENANCE_PILLS = Object.freeze({
  originator: { text: "ORIGINATOR", className: "prov-originator" },
  authorized_distributor: { text: "AUTH_DIST", className: "prov-auth-dist" },
  secondary_aggregator: { text: "SECONDARY", className: "prov-secondary" },
  osint_estimate: { text: "OSINT_EST", className: "prov-osint" },
  auto_stt: { text: "[AUTO STT · UNVERIFIED]", className: "prov-stt" },
});

export function provenancePill(role) {
  return PROVENANCE_PILLS[role] || { text: "SECONDARY", className: "prov-secondary" };
}

export function eventLevel(event) {
  const level = event?.severity_level;
  return level === 1 || level === 2 ? level : 3;
}

const PRIMARY_ROLES = new Set(["originator", "authorized_distributor"]);

/** LEVEL 1 banner eligibility: primary-role, actual, not downgraded/stale. */
export function isPrimaryLevel1(event) {
  return (
    eventLevel(event) === 1 &&
    PRIMARY_ROLES.has(event?.provenance_role) &&
    (event.status === undefined || event.status === "actual") &&
    event.downgraded !== true &&
    event.stale !== true &&
    event.awareness_lifecycle !== "stale"
  );
}

export function triageBuckets(events) {
  const buckets = { 1: [], 2: [], 3: [], banner: [] };
  for (const event of Array.isArray(events) ? events : []) {
    if (!event || typeof event !== "object") continue;
    buckets[eventLevel(event)].push(event);
    if (isPrimaryLevel1(event)) buckets.banner.push(event);
  }
  return buckets;
}

export function formatDuration(ms) {
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 90) return `${s < 10 ? s.toFixed(1) : Math.round(s)} s`;
  const m = s / 60;
  if (m < 90) return `${Math.round(m)} min`;
  const h = m / 60;
  return h < 48 ? `${h.toFixed(1)} h` : `${Math.round(h / 24)} d`;
}

/**
 * Multi-stage lag: origin → issued → source updated → first seen → fetched, plus
 * HTTP Age and collection duration. Returns segments (ms between known stages).
 */
export function lagStages(event) {
  const f = event?.freshness || {};
  const ts = (v) => {
    const t = Date.parse(v || "");
    return Number.isFinite(t) ? t : null;
  };
  const chain = [
    ["Origin", ts(f.event_origin_at) ?? ts(event?.published_at)],
    ["Issued", ts(f.issued_at)],
    ["Source updated", ts(f.source_updated_at) ?? ts(event?.updated_at)],
    ["First seen", ts(f.first_seen_at)],
    ["Fetched", ts(f.fetched_at) ?? ts(event?.collected_at)],
  ].filter(([, t]) => t !== null);
  const segments = [];
  for (let i = 1; i < chain.length; i += 1)
    segments.push({
      from: chain[i - 1][0],
      to: chain[i][0],
      ms: Math.max(0, chain[i][1] - chain[i - 1][1]),
    });
  const total = chain.length > 1 ? Math.max(0, chain.at(-1)[1] - chain[0][1]) : null;
  return {
    stages: chain.map(([label, t]) => ({ label, at: new Date(t).toISOString() })),
    segments,
    total_ms: total,
    http_age_ms: Number.isFinite(f.http_age_seconds) ? f.http_age_seconds * 1000 : null,
    collection_ms: Number.isFinite(f.collection_duration_ms) ? f.collection_duration_ms : null,
  };
}

export function lagSummary(event) {
  const lag = lagStages(event);
  if (lag.total_ms === null) return "Lag unknown";
  const parts = lag.segments.map((s) => `${s.from}→${s.to} ${formatDuration(s.ms)}`);
  if (lag.http_age_ms !== null) parts.push(`HTTP age ${formatDuration(lag.http_age_ms)}`);
  if (lag.collection_ms !== null) parts.push(`fetch ${formatDuration(lag.collection_ms)}`);
  return `Lag ${formatDuration(lag.total_ms)} · ${parts.join(" · ")}`;
}

/** Normalize Polygon/MultiPolygon geometries from events into rings of [lon, lat]. */
export function extractPolygons(events) {
  const out = [];
  const validRing = (ring) =>
    Array.isArray(ring) &&
    ring.length >= 3 &&
    ring.every(
      (p) =>
        Array.isArray(p) &&
        Number.isFinite(p[0]) &&
        Number.isFinite(p[1]) &&
        Math.abs(p[0]) <= 180 &&
        Math.abs(p[1]) <= 90,
    );
  for (const event of Array.isArray(events) ? events : []) {
    const g = event?.geometry;
    if (!g || typeof g !== "object") continue;
    const polys =
      g.type === "Polygon"
        ? [g.coordinates]
        : g.type === "MultiPolygon"
          ? g.coordinates
          : [];
    const rings = (Array.isArray(polys) ? polys : [])
      .map((p) => (Array.isArray(p) ? p[0] : null))
      .filter(validRing);
    if (rings.length)
      out.push({
        id: String(event.id),
        title: String(event.title || event.id),
        level: eventLevel(event),
        source_id: event.source_id || null,
        rings,
      });
  }
  return out;
}

export function polygonBounds(polygons) {
  let minLon = Infinity, minLat = Infinity, maxLon = -Infinity, maxLat = -Infinity;
  for (const poly of polygons)
    for (const ring of poly.rings)
      for (const [lon, lat] of ring) {
        minLon = Math.min(minLon, lon);
        maxLon = Math.max(maxLon, lon);
        minLat = Math.min(minLat, lat);
        maxLat = Math.max(maxLat, lat);
      }
  return Number.isFinite(minLon) ? { minLon, minLat, maxLon, maxLat } : null;
}

const toRad = (d) => (d * Math.PI) / 180;
export function haversineKm(a, b) {
  const dLat = toRad(b.lat - a.lat);
  const dLon = toRad(b.lon - a.lon);
  const h =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(a.lat)) * Math.cos(toRad(b.lat)) * Math.sin(dLon / 2) ** 2;
  return 6371 * 2 * Math.asin(Math.min(1, Math.sqrt(h)));
}

export function nearestCameras(cameras, center, limit = 4) {
  if (!Array.isArray(cameras) || !center) return [];
  return cameras
    .filter((c) => c && Number.isFinite(c.lat) && Number.isFinite(c.lon))
    .map((c) => ({ ...c, distance_km: haversineKm(center, c) }))
    .sort((a, b) => a.distance_km - b.distance_km)
    .slice(0, limit);
}

// ---- Source Health / Inspector ---------------------------------------------

export const SOURCE_FILTERS = Object.freeze([
  ["all", "All"],
  ["errors", "Errors & Drift"],
  ["rf", "RF & STT"],
  ["plane2", "Plane 2 Eligible"],
]);

export function isParserBroken(source) {
  return (
    source?.status === "PARSER_BROKEN" ||
    source?.quarantined === true ||
    (Number.isInteger(source?.consecutive_canary_failures) &&
      source.consecutive_canary_failures >= 2)
  );
}

/** Merge core + Part B source state with registry coverage into table rows. */
export function sourceRows(inspector) {
  const coverage = new Map((inspector?.coverage || []).map((c) => [c.id, c]));
  const rows = [];
  const seen = new Set();
  const add = (source, kind) => {
    if (!source?.id || seen.has(source.id)) return;
    seen.add(source.id);
    const cov = coverage.get(source.id) || {};
    const broken = isParserBroken(source);
    const role = cov.provenance_role || source.provenance_role || (kind === "core" ? "originator" : "secondary_aggregator");
    const rf =
      role === "auto_stt" ||
      /(^|[_-])(rf|sdr|stt|same|wr|noaa_wr|ais|adsb)([_-]|$)/i.test(source.id) ||
      /rf|sdr|speech|radio/i.test(cov.domain_name || source.domain_name || "");
    rows.push({
      id: source.id,
      name: source.name || source.id,
      kind,
      role,
      status: broken ? "PARSER_BROKEN" : source.status || "unknown",
      broken,
      drift: broken || (source.consecutive_canary_failures || 0) > 0,
      error: source.status === "error" || broken,
      rf,
      plane2:
        source.ha_plane2_eligible === true ||
        (kind === "core" && PRIMARY_ROLES.has(role) && source.status !== "error" && source.enabled !== false),
      gap: source.coverage_gap || cov.gap || null,
      last_success_at: source.last_success_at || null,
      last_error: source.last_error || null,
      broken_selector: source.broken_selector || null,
      stale_snapshot_count: Array.isArray(source.stale_snapshot) ? source.stale_snapshot.length : 0,
      push_lag_ms: Number.isFinite(source.push_lag_ms) ? source.push_lag_ms : null,
      pull_lag_ms: Number.isFinite(source.pull_lag_ms) ? source.pull_lag_ms : null,
      fetch_ms: Number.isFinite(source.collection_duration_ms) ? source.collection_duration_ms : null,
    });
  };
  for (const s of inspector?.sources || []) add(s, "core");
  for (const s of inspector?.part_b_sources || []) add(s, "part_b");
  return rows;
}

export function filterSourceRows(rows, filter) {
  switch (filter) {
    case "errors":
      return rows.filter((r) => r.error || r.drift);
    case "rf":
      return rows.filter((r) => r.rf);
    case "plane2":
      return rows.filter((r) => r.plane2);
    default:
      return rows;
  }
}

export function parserBrokenBanners(inspector) {
  return sourceRows(inspector)
    .filter((r) => r.broken)
    .map((r) => ({
      id: r.id,
      name: r.name,
      selector: r.broken_selector || "unknown",
      stale_snapshot_count: r.stale_snapshot_count,
    }));
}

const median = (values) => {
  const v = values.filter(Number.isFinite).sort((a, b) => a - b);
  if (!v.length) return null;
  const mid = v.length >> 1;
  return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
};

/** Four KPI cards: sources, push-vs-pull lag, dual-SDR, storage/RAUC. */
export function inspectorKpis(inspector, rf) {
  const rows = sourceRows(inspector);
  const enabled = rows.filter((r) => r.status !== "gated" && r.status !== "disabled");
  const broken = rows.filter((r) => r.error).length;
  const health = inspector?.appliance?.last_health || null;
  const sdrs = Array.isArray(rf?.sdr) ? rf.sdr : Array.isArray(rf?.sdrs) ? rf.sdrs : [];
  const locked = sdrs.filter((s) => s.lock === true || s.locked === true).length;
  return {
    sources: { active: enabled.length - broken, broken, total: rows.length },
    lag: {
      push_ms: median(rows.map((r) => r.push_lag_ms)),
      pull_ms: median(rows.map((r) => r.pull_lag_ms ?? r.fetch_ms)),
    },
    sdr: {
      count: sdrs.length,
      locked,
      drops: sdrs.reduce((n, s) => n + (Number.isFinite(s.drops) ? s.drops : 0), 0),
      ppm: sdrs.map((s) => (Number.isFinite(s.ppm) ? s.ppm : null)),
    },
    storage: {
      emmc_wear_pct: Number.isFinite(health?.emmc_wear_pct) ? health.emmc_wear_pct : null,
      rauc_slot: health?.rauc_slot || health?.rauc?.booted || null,
      rauc_status: health?.rauc_status || health?.rauc?.status || null,
    },
  };
}

/** Telemetry bar view of the optional paired appliance (standalone when unpaired). */
export function telemetryView(inspector) {
  const a = inspector?.appliance;
  if (!a || !a.paired || !a.enabled) return { mode: "standalone" };
  const h = a.last_health || {};
  const pick = (...keys) => {
    for (const k of keys) if (Number.isFinite(h[k])) return h[k];
    return null;
  };
  return {
    mode: "connected",
    ram_pct: pick("ram_used_pct", "ram_percent", "mem_used_pct"),
    temp_c: pick("cpu_temp_c", "temp_c", "soc_temp_c"),
    uptime_s: pick("uptime_s", "uptime_seconds"),
  };
}

export function formatUptime(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "—";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

// ---- Location-oriented setup (TAX-005 / S2) --------------------------------

export const LOCATION_NAMESPACES = Object.freeze([
  { key: "census_county", label: "Census county FIPS", pattern: /^\d{5}$/, hint: "5 digits, e.g. 36061 (New York County) or 11001 (District of Columbia)" },
  { key: "nws_zone", label: "NWS zone", pattern: /^[A-Z]{2}[CZ]\d{3}$/, hint: "e.g. NYZ072 or DCZ001" },
  { key: "same", label: "SAME code", pattern: /^\d{6}$/, hint: "6 digits, e.g. 036061 or 011001" },
  { key: "evac_zone", label: "Evacuation zone", pattern: /^[A-Za-z0-9 _.-]{1,24}$/, hint: "Local label, e.g. Zone 1 (free text; not an NWS identifier)" },
]);

export function validateNamespaceValue(key, value) {
  const ns = LOCATION_NAMESPACES.find((n) => n.key === key);
  const text = typeof value === "string" ? value.trim() : "";
  if (!ns) return { ok: false, error: "Unknown namespace." };
  if (!text) return { ok: true, value: "" };
  const normalized = key === "nws_zone" ? text.toUpperCase() : text;
  return ns.pattern.test(normalized)
    ? { ok: true, value: normalized }
    : { ok: false, error: `${ns.label}: ${ns.hint}` };
}

/**
 * Stale-association invalidation: when the place identity (county, or the place
 * itself) changes, zone/SAME/evacuation associations derived from the old place
 * are dropped and reported rather than silently kept.
 */
export function invalidateStaleAssociations(previous, next) {
  const prev = previous || {};
  const cur = { ...(next || {}) };
  const changedCounty = (prev.census_county || "") !== (cur.census_county || "");
  const changedPlace = (prev.place_id || "") !== (cur.place_id || "");
  const dropped = [];
  if (changedCounty || changedPlace) {
    for (const key of ["nws_zone", "same", "evac_zone"]) {
      if (prev[key] && cur[key] === prev[key]) {
        dropped.push(key);
        cur[key] = "";
      }
    }
  }
  return { associations: cur, dropped };
}

export function companionPrompt(place, assoc = {}) {
  const name = place?.name || "New York City, NY";
  const lines = [
    `You are helping configure Situareness for the watched place "${name}".`,
    "Find and verify, citing official sources (Census Bureau, api.weather.gov, FEMA/state evacuation maps):",
    `- Census county FIPS (current: ${assoc.census_county || "unset"})`,
    `- NWS public forecast/county zone IDs (current: ${assoc.nws_zone || "unset"})`,
    `- SAME location code(s) (current: ${assoc.same || "unset"})`,
    `- Local evacuation zone label, if any (current: ${assoc.evac_zone || "unset"})`,
    "Return one namespace per line as key: value. Do not guess; write 'unknown' when unverified.",
    "Do not include street addresses, household details, device identifiers or credentials.",
  ];
  return lines.join("\n");
}

export function validateAppliancePairing(baseUrl, pin) {
  const errors = [];
  let url = null;
  try {
    const parsed = new URL(String(baseUrl || "").trim());
    const lan =
      parsed.protocol === "https:" ||
      (parsed.protocol === "http:" &&
        (parsed.hostname.endsWith(".local") || /^(127\.0\.0\.1|10\.|192\.168\.)/.test(parsed.hostname) || parsed.hostname === "localhost"));
    if (!lan || parsed.username || parsed.password) errors.push("Appliance URL must be HTTPS or a LAN http address without credentials.");
    else url = parsed.origin;
  } catch {
    errors.push("Enter a valid appliance URL, e.g. http://situareness.local:8443.");
  }
  if (!/^\d{6}$/.test(String(pin || "").trim())) errors.push("Pairing PIN must be exactly 6 digits.");
  return { ok: errors.length === 0, errors, base_url: url, pin: String(pin || "").trim() };
}

export function permissionOriginPattern(baseUrl) {
  try {
    const u = new URL(baseUrl);
    return `${u.protocol}//${u.hostname}/*`;
  } catch {
    return null;
  }
}
