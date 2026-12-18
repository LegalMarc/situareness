// Versioned v2 source registry (TAX-004 / S1). Mirrors config/source-registry.json.
import { REGISTRY_DATA } from "./registry-data.js";
import { PROVENANCE_ROLES } from "./taxonomy.js";

export const REGISTRY_VERSION = 2;

export function validateRegistry(doc) {
  if (!doc || doc.version !== REGISTRY_VERSION || !Array.isArray(doc.sources))
    throw new Error("Invalid source registry.");
  const seen = new Set();
  for (const s of doc.sources) {
    if (
      !s ||
      typeof s.id !== "string" ||
      seen.has(s.id) ||
      !PROVENANCE_ROLES.includes(s.provenance_role) ||
      !Array.isArray(s.tier) ||
      !s.tier.every((t) => [1, 2, 3].includes(t)) ||
      typeof s.parser !== "string"
    )
      throw new Error(`Invalid source registry entry: ${s?.id}`);
    seen.add(s.id);
  }
  return doc;
}

const REGISTRY = validateRegistry(REGISTRY_DATA);

export function getRegistry() {
  return REGISTRY;
}
export function getSource(id) {
  return REGISTRY.sources.find((s) => s.id === id) || null;
}
export function partBSources() {
  return REGISTRY.sources.filter((s) => /^SRC-\d{2}$/.test(s.id));
}

/**
 * Why a source cannot run right now, or null. Unsupported or unlicensed entries are kept
 * as explicit coverage gaps; they are never silently dropped or reported as "0 alerts".
 * access: { licenses: [ids acknowledged], keys: [ids with a configured key],
 *           endpoints: { id: url } for templated/unspecified endpoints }
 */
export function coverageGap(source, access = {}) {
  const licenses = new Set(access.licenses || []);
  const keys = new Set(access.keys || []);
  if (source.coverage_gap === "unsupported_transport_tcp")
    return "unsupported_transport_tcp";
  if (source.requires_license && !licenses.has(source.id))
    return "license_required";
  if (source.requires_api_key === "required" && !keys.has(source.id))
    return "api_key_required";
  const endpoint = access.endpoints?.[source.id] || source.endpoint;
  if (!endpoint) return "endpoint_not_specified";
  if (/[{}]/.test(endpoint)) return "endpoint_template_unconfigured";
  return null;
}

export function coverageReport(access = {}) {
  return REGISTRY.sources.map((s) => ({
    id: s.id,
    name: s.name,
    domain: s.domain,
    provenance_role: s.provenance_role,
    gap: coverageGap(s, access),
    requires_live_verification: s.requires_live_verification,
    requires_canary: s.requires_canary,
  }));
}

/** Backward-compatible migration of legacy config.sources[] into registry v2 entries. */
export function migrateLegacySources(sources) {
  const list = Array.isArray(sources) ? sources : [];
  return list.map((s) => {
    const known = getSource(s.id);
    if (known)
      return {
        ...known,
        endpoint: s.url || known.endpoint,
        cadence_minutes: s.interval_minutes ?? known.cadence_minutes,
        enabled_by_default: s.enabled !== false,
      };
    const kind = s.kind;
    return {
      id: s.id,
      ticket: null,
      name: s.name,
      domain: 0,
      domain_name: "Core",
      provenance_role: kind === "nws" || kind === "usgs" ? "originator" : "secondary_aggregator",
      tier: kind === "rss" ? [3] : [1, 2, 3],
      default_level: kind === "rss" ? 3 : 2,
      max_level: kind === "rss" ? 3 : 1,
      transport: "rest",
      format: kind === "rss" ? "rss" : kind === "usgs" ? "geojson" : "json",
      parser: kind === "nws" ? "core_nws" : kind === "usgs" ? "core_usgs" : "feed",
      endpoint: s.url || null,
      cadence_minutes: s.interval_minutes ?? 5,
      is_top_10: false,
      requires_live_verification: false,
      requires_license: false,
      requires_canary: false,
      requires_api_key: "none",
      signal: kind === "rss" ? "news" : kind,
      coverage_gap: null,
      enabled_by_default: s.enabled !== false,
      legacy_kind: kind,
    };
  });
}

// ---- 6-stage freshness ---------------------------------------------------------------

const iso = (v) => {
  if (v == null || v === "") return null;
  const d = new Date(typeof v === "number" && v < 1e11 ? v * 1000 : v);
  return Number.isFinite(d.getTime()) ? d.toISOString() : null;
};

/**
 * Stages: event_origin_at, issued_at, source_updated_at, first_seen_at, fetched_at,
 * plus HTTP Date/Age/cache metadata and collection duration.
 */
export function freshnessStamps({
  event = {},
  headers = null,
  fetchedAt,
  firstSeenAt = null,
  startedAtMs = null,
  finishedAtMs = null,
} = {}) {
  const h = (name) =>
    headers && typeof headers.get === "function" ? headers.get(name) : null;
  const age = Number(h("age"));
  return {
    event_origin_at: iso(event.event_origin_at),
    issued_at: iso(event.issued_at),
    source_updated_at: iso(event.source_updated_at),
    first_seen_at: iso(firstSeenAt) || iso(fetchedAt),
    fetched_at: iso(fetchedAt),
    http_date: iso(h("date")),
    http_age_seconds: Number.isFinite(age) && age >= 0 ? age : null,
    http_cache_control: h("cache-control") || null,
    collection_duration_ms:
      Number.isFinite(startedAtMs) && Number.isFinite(finishedAtMs)
        ? Math.max(0, finishedAtMs - startedAtMs)
        : null,
  };
}

/** Latency from origin to our fetch (ms), using the earliest known origin stage. */
export function observedLagMs(stamps) {
  const origin = Date.parse(
    stamps.event_origin_at || stamps.issued_at || stamps.source_updated_at || "",
  );
  const fetched = Date.parse(stamps.fetched_at || "");
  return Number.isFinite(origin) && Number.isFinite(fetched)
    ? Math.max(0, fetched - origin)
    : null;
}
