import { describeSourceState, sourceFreshness } from "../lib/freshness.js";
import {
  BUNDLED_REGISTRY_DEFAULTS,
  COARSE_LOCALITY_CENTERS,
  computeCoverageSummary,
  PUBLIC_LOCALITIES,
  reconcileLocationChange,
  validateSourceRegistry,
} from "../lib/registry.js";
export {
  BUNDLED_REGISTRY_DEFAULTS,
  COARSE_LOCALITY_CENTERS,
  computeCoverageSummary,
  describeSourceState,
  PUBLIC_LOCALITIES,
  reconcileLocationChange,
  sourceFreshness,
};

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
      ...(input.room?.awareness_filters &&
      typeof input.room.awareness_filters === "object"
        ? {
            awareness_filters: {
              usgs_min_magnitude:
                typeof input.room.awareness_filters.usgs_min_magnitude ===
                  "number" &&
                Number.isFinite(input.room.awareness_filters.usgs_min_magnitude)
                  ? input.room.awareness_filters.usgs_min_magnitude
                  : DEFAULT_MIN_EARTHQUAKE_MAGNITUDE,
              usgs_max_distance_km:
                typeof input.room.awareness_filters.usgs_max_distance_km ===
                  "number" &&
                Number.isFinite(
                  input.room.awareness_filters.usgs_max_distance_km,
                )
                  ? input.room.awareness_filters.usgs_max_distance_km
                  : null,
            },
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
                  "same_codes",
                  "nws_zones",
                  "local_evacuation_zones",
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
    ...(input.source_registry !== undefined
      ? { source_registry: validateSourceRegistry(input.source_registry) }
      : {}),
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
  const sourceIsLifecycleAware =
    Array.isArray(sources) &&
    sources.some(
      (source) =>
        source?.id === event?.source_id &&
        (source?.kind === "nws" || source?.kind === "local_rss"),
    );
  const carriesLifecycle =
    ["current", "expired", "not_in_latest_fetch"].includes(
      event?.awareness_lifecycle,
    ) &&
    (event?.category === "weather" || event?.category === "local_emergency") &&
    event?.official === true;
  if (!sourceIsLifecycleAware && !carriesLifecycle)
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
export const SKILL_DOC_VERSION = "0.1.0";
export const SKILL_PUBLIC_URL =
  "https://github.com/LegalMarc/situareness/blob/main/skills/situareness-sources/SKILL.md";

export function distanceKm(latA, lonA, latB, lonB) {
  if (![latA, lonA, latB, lonB].every(Number.isFinite)) return null;
  const toRad = (deg) => (deg * Math.PI) / 180;
  const R = 6371;
  const dLat = toRad(latB - latA);
  const dLon = toRad(lonB - lonA);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(latA)) * Math.cos(toRad(latB)) * Math.sin(dLon / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
}

export function eventCoordinates(event) {
  const geom = event?.geometry;
  if (!geom || geom.type !== "Point" || !Array.isArray(geom.coordinates))
    return null;
  const [lon, lat] = geom.coordinates;
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
  return { lat, lon };
}

export function minDistanceToCentersKm(event, centers = []) {
  const coords = eventCoordinates(event);
  if (!coords || !Array.isArray(centers) || centers.length === 0) return null;
  let best = null;
  for (const center of centers) {
    const km = distanceKm(coords.lat, coords.lon, center?.lat, center?.lon);
    if (km !== null && (best === null || km < best)) best = km;
  }
  return best;
}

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
  {
    minEarthquakeMagnitude = DEFAULT_MIN_EARTHQUAKE_MAGNITUDE,
    maxEarthquakeDistanceKm = null,
    referenceCenters = null,
    now = Date.now(),
  } = {},
) {
  if (
    ["exercise", "test", "cancelled", "unknown"].includes(event?.status) ||
    event?.awareness_only === true ||
    event?.unmatched_jurisdiction === true ||
    event?.product_class === "routine"
  ) {
    return false;
  }
  const category =
    typeof event?.category === "string"
      ? event.category.toLocaleLowerCase()
      : "other";
  if (category === "weather") return true;
  if (category === "space_weather") {
    return (
      event?.product_class === "warning" ||
      /^[GSR][45]$/.test(String(event?.severity || ""))
    );
  }
  if (category === "tsunami") {
    return ["warning", "advisory", "watch"].includes(event?.product_class);
  }
  if (category === "local_emergency") {
    const expiry = Date.parse(event?.expires_at || "");
    if (Number.isFinite(expiry) && expiry <= now) return false;
    const isProtectiveEmergency =
      event?.product_class === "warning" ||
      event?.product_class === "watch" ||
      (event?.awareness_only !== true &&
        event?.product_class !== "routine" &&
        event?.product_class !== "advisory" &&
        event?.product_class !== "statement");
    return (
      event?.official === true &&
      (event?.status === undefined || event.status === "actual") &&
      event?.awareness_only !== true &&
      event?.unmatched_jurisdiction !== true &&
      isProtectiveEmergency
    );
  }
  if (category === "earthquake") {
    const magnitude = eventMagnitude(event);
    if (magnitude !== null && magnitude < minEarthquakeMagnitude) return false;
    if (
      typeof maxEarthquakeDistanceKm === "number" &&
      Number.isFinite(maxEarthquakeDistanceKm) &&
      Array.isArray(referenceCenters) &&
      referenceCenters.length > 0
    ) {
      const dist = minDistanceToCentersKm(event, referenceCenters);
      if (dist !== null && dist > maxEarthquakeDistanceKm) return false;
    }
    return true;
  }
  if (category === "news") return false;
  return event?.official === true;
}

export function buildCompanionSkillPrompt(config, coverage = []) {
  const clean = publicConfig(config || {});
  const places = (Array.isArray(clean.locations) ? clean.locations : [])
    .filter((l) => l.watch_enabled !== false)
    .map((loc) => {
      const area = loc.awareness_area || {};
      const parts = [loc.name || loc.id];
      if (area.state) parts.push(`state=${area.state}`);
      if (Array.isArray(area.county_fips) && area.county_fips.length)
        parts.push(`county_fips=${area.county_fips.join(",")}`);
      if (Array.isArray(area.same_codes) && area.same_codes.length)
        parts.push(`same_codes=${area.same_codes.join(",")}`);
      if (Array.isArray(area.nws_zones) && area.nws_zones.length)
        parts.push(`nws_zones=${area.nws_zones.join(",")}`);
      return `- ${parts.join(" | ")}`;
    });
  const gaps = (Array.isArray(coverage) ? coverage : [])
    .filter((item) => item.uncovered_hazards?.length)
    .map(
      (item) =>
        `- ${item.name || item.location_id}: ${item.uncovered_hazards.join(", ")}`,
    );
  return [
    `Use skills/situareness-sources/SKILL.md (v${SKILL_DOC_VERSION}, ${SKILL_PUBLIC_URL})`,
    `to research official primary warning sources for schema_version 1 / registry_version 1.`,
    `Do NOT request credentials or personal household footprints.`,
    ``,
    `Watched public localities:`,
    ...(places.length ? places : ["- (none selected)"]),
    ``,
    `Current uncovered or proposed-only hazards:`,
    ...(gaps.length ? gaps : ["- Check local emergency management and national feeds."]),
  ].join("\n");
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
    maxEarthquakeDistanceKm = null,
    referenceCenters = null,
  } = {},
  locations = [],
) {
  const filterOpts = {
    minEarthquakeMagnitude,
    maxEarthquakeDistanceKm,
    referenceCenters,
  };
  if (view === "alerts" && !isSignificantAlert(event, filterOpts)) return false;
  if (view === "context" && isSignificantAlert(event, filterOpts)) return false;
  const normalizedQuery = query.trim().toLocaleLowerCase();
  if (
    category !== "all" &&
    (event.category || "other") !== category &&
    !(
      category === "other" &&
      ![
        "news",
        "weather",
        "earthquake",
        "local_emergency",
        "tsunami",
        "space_weather",
      ].includes(event.category)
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

const HA_PILL_TEXT = Object.freeze({
  not_connected: "HA not connected",
  healthy: "HA healthy",
  degraded: "HA degraded",
  unreachable: "HA unreachable",
  auth_error: "HA auth error",
  permission_required: "HA permission needed",
});

/** Return the non-color text label for the HA status pill. */
export function haStatusPillText(ha) {
  const status = typeof ha?.status === "string" ? ha.status : "not_connected";
  return Object.hasOwn(HA_PILL_TEXT, status)
    ? HA_PILL_TEXT[status]
    : HA_PILL_TEXT.not_connected;
}

/** Format a read-only summary string for #ha-status from sanitized HA health fields. */
export function formatHaStatusText(ha, now = Date.now()) {
  const status = typeof ha?.status === "string" ? ha.status : "not_connected";
  if (status === "not_connected") {
    return "Home Assistant is not connected. This room cannot activate household alerts.";
  }
  if (status === "permission_required") {
    return "Home Assistant host permission is needed in Filters & permissions. Room actions remain read-only.";
  }
  if (status === "auth_error") {
    return "Home Assistant authentication failed. Check the local bridge token. Room actions remain read-only.";
  }
  if (status === "unreachable") {
    const detail =
      ha?.error === "entity_not_found"
        ? " (entity not found)"
        : ha?.error
          ? ` (${String(ha.error)})`
          : "";
    return `Home Assistant is unreachable${detail}. Room actions remain read-only.`;
  }
  const parts = [ha?.ha_live === true ? "HA live" : "HA shadow"];
  if (typeof ha?.active_count === "number" && Number.isFinite(ha.active_count)) {
    parts.push(`${ha.active_count} active`);
  }
  if (
    typeof ha?.acknowledged_count === "number" &&
    Number.isFinite(ha.acknowledged_count)
  ) {
    parts.push(`${ha.acknowledged_count} ack`);
  }
  if (
    typeof ha?.active_silences_count === "number" &&
    Number.isFinite(ha.active_silences_count)
  ) {
    parts.push(`${ha.active_silences_count} silences`);
  }
  if (
    typeof ha?.expired_unsent === "number" &&
    Number.isFinite(ha.expired_unsent) &&
    ha.expired_unsent > 0
  ) {
    parts.push(`${ha.expired_unsent} expired unsent`);
  }
  if (status === "degraded") {
    if (ha?.degraded_reason) parts.push(String(ha.degraded_reason));
    if (ha?.maintenance_status) parts.push(`maintenance: ${ha.maintenance_status}`);
  }
  if (ha?.last_success) {
    parts.push(`last success ${relativeAge(ha.last_success, now)}`);
  }
  const lead =
    status === "degraded"
      ? "Home Assistant degraded"
      : "Home Assistant healthy";
  return `${lead} (${parts.join(" · ")}). Room actions remain read-only.`;
}
