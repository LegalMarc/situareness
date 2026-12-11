import { sourceFreshness } from "./freshness.js";

export const REGISTRY_VERSION = 1;

export const SUPPORTED_HOSTS = Object.freeze({
  nws: "api.weather.gov",
  usgs: "earthquake.usgs.gov",
  rss: "feeds.bbci.co.uk",
  swpc: "services.swpc.noaa.gov",
  nhc: "www.nhc.noaa.gov",
  spc: "www.spc.noaa.gov",
  tsunami: "www.tsunami.gov",
  local_rss: "feeds.everbridge.net",
});

export const OPTIONAL_KINDS = new Set([
  "swpc",
  "nhc",
  "spc",
  "tsunami",
  "local_rss",
]);

export const VALID_ROLES = new Set([
  "originator",
  "authorized_distributor",
  "secondary",
]);

export const VALID_ACCESS_STATUS = new Set([
  "public_api/feed",
  "enrollment_only",
  "account_or_agreement_required",
  "manual_only",
  "unverified",
]);

export const VALID_RUNTIME_SUPPORT = new Set(["supported", "proposed"]);

const FORBIDDEN_KEYS = new Set([
  "script",
  "code",
  "handler",
  "plugin",
  "eval",
  "js",
  "module",
]);

const CREDENTIAL_PARAM_RE =
  /(?:token|secret|password|credential|api[_-]?key|auth|sig|(?:^|_)key$)/i;
const CREDENTIAL_HASH_RE =
  /(?:^|[#&?])[^=]*(?:token|secret|password|credential|api[_-]?key|auth|sig|key)=/i;

const ID_RE = /^[a-z0-9_-]+$/i;
const DATE_RE = /^\d{4}-\d{2}-\d{2}(?:T.+)?$/;

// Coarse metropolitan reference coordinates (public city-hall/center awareness use only; never household exposure).
export const COARSE_LOCALITY_CENTERS = Object.freeze({
  nyc_sample: Object.freeze({ lat: 40.7128, lon: -74.006 }),
  washington_dc_sample: Object.freeze({ lat: 38.9072, lon: -77.0369 }),
  chicago_sample: Object.freeze({ lat: 41.8781, lon: -87.6298 }),
  los_angeles_sample: Object.freeze({ lat: 34.0522, lon: -118.2437 }),
});

export const PUBLIC_LOCALITIES = Object.freeze({
  nyc_sample: Object.freeze({
    id: "nyc_sample",
    name: "New York City, NY",
    watch_enabled: true,
    timezone: "America/New_York",
    awareness_area: Object.freeze({
      state: "NY",
      county_fips: Object.freeze([
        "36005",
        "36047",
        "36061",
        "36081",
        "36085",
      ]),
      same_codes: Object.freeze([
        "036005",
        "036047",
        "036061",
        "036081",
        "036085",
      ]),
      nws_zones: Object.freeze([
        "NYZ072",
        "NYZ073",
        "NYZ074",
        "NYZ075",
        "NYZ176",
        "NYZ178",
      ]),
      local_evacuation_zones: Object.freeze(["nycem:zone-reference-unassigned"]),
    }),
  }),
  washington_dc_sample: Object.freeze({
    id: "washington_dc_sample",
    name: "Washington, DC",
    watch_enabled: true,
    timezone: "America/New_York",
    awareness_area: Object.freeze({
      state: "DC",
      county_fips: "11001",
      same_codes: Object.freeze(["011001"]),
      nws_zones: Object.freeze(["DCZ001"]),
      local_evacuation_zones: Object.freeze(["hsema:zone-reference-unassigned"]),
    }),
  }),
  chicago_sample: Object.freeze({
    id: "chicago_sample",
    name: "Chicago, IL",
    watch_enabled: true,
    timezone: "America/Chicago",
    awareness_area: Object.freeze({
      state: "IL",
      county_fips: Object.freeze(["17031"]),
      same_codes: Object.freeze(["017031"]),
      nws_zones: Object.freeze(["ILZ103", "ILZ104"]),
      local_evacuation_zones: Object.freeze(["chicago:zone-reference-unassigned"]),
    }),
  }),
  los_angeles_sample: Object.freeze({
    id: "los_angeles_sample",
    name: "Los Angeles, CA",
    watch_enabled: true,
    timezone: "America/Los_Angeles",
    awareness_area: Object.freeze({
      state: "CA",
      county_fips: Object.freeze(["06037"]),
      same_codes: Object.freeze(["006037"]),
      nws_zones: Object.freeze(["CAZ041", "CAZ370"]),
      local_evacuation_zones: Object.freeze(["lafd:zone-reference-unassigned"]),
    }),
  }),
});

const LOCAL_PROPOSAL_LOCATIONS = Object.freeze({
  notify_nyc: Object.freeze({
    locationId: "nyc_sample",
    counties: new Set(["36005", "36047", "36061", "36081", "36085"]),
  }),
  alert_dc: Object.freeze({
    locationId: "washington_dc_sample",
    state: "DC",
  }),
});

export const BUNDLED_PROPOSED_ENTRIES = Object.freeze([
  {
    id: "alert_dc",
    name: "Alert DC recent alerts",
    kind: "proposal",
    role: "originator",
    issuer:
      "District of Columbia Homeland Security and Emergency Management Agency",
    issuer_jurisdiction: "District of Columbia",
    hazard_coverage: ["local_emergency"],
    transport: "manual_or_html",
    format: "HTML",
    access_status: "manual_only",
    runtime_support: "proposed",
    enabled: false,
    interval_minutes: null,
    authority_evidence_url:
      "https://hsema.dc.gov/page/alertdc-stay-informed-stay-safe",
    channel_url: "https://hsema.dc.gov/alerts",
    endpoint_url: null,
    evidence_urls: [
      "https://hsema.dc.gov/page/alertdc-stay-informed-stay-safe",
      "https://hsema.dc.gov/alerts",
    ],
    location_ids: ["washington_dc_sample"],
    checked_at: "2026-12-10",
    notes:
      "Official Everbridge subscriber channel and HTML recent alerts page (re-verified 2026-12-10); no anonymous machine-readable AlertDC alert feed verified.",
  },
]);

export const BUNDLED_REGISTRY_DEFAULTS = Object.freeze({
  registry_version: REGISTRY_VERSION,
  artifact_status: "runtime_source_registry",
  entries: Object.freeze([
    {
      id: "nws",
      name: "National Weather Service alerts",
      kind: "nws",
      role: "originator",
      issuer: "National Weather Service",
      issuer_jurisdiction: "United States",
      hazard_coverage: ["weather"],
      transport: "https_poll",
      format: "CAP GeoJSON",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: true,
      interval_minutes: 1,
      authority_evidence_url:
        "https://www.weather.gov/documentation/services-web-api",
      channel_url: "https://www.weather.gov/",
      endpoint_url: "https://api.weather.gov/alerts/active?area=NY,DC",
      evidence_urls: [
        "https://www.weather.gov/documentation/services-web-api",
      ],
      location_ids: ["nyc_sample", "washington_dc_sample"],
      checked_at: "2026-12-10",
      notes:
        "Direct issuing-agency CAP GeoJSON alerts. Individual alerts require geographic filtering; absence of alerts is not proof of safety.",
    },
    {
      id: "usgs",
      name: "USGS earthquakes (post-event)",
      kind: "usgs",
      role: "originator",
      issuer: "U.S. Geological Survey",
      issuer_jurisdiction: "Global / United States",
      hazard_coverage: ["earthquakes"],
      transport: "https_poll",
      format: "GeoJSON",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: true,
      interval_minutes: 1,
      authority_evidence_url:
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php",
      channel_url:
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php",
      endpoint_url:
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_hour.geojson",
      evidence_urls: [
        "https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php",
        "https://www.usgs.gov/faqs/how-quickly-earthquake-information-posted-usgs-website-and-sent-out-earthquake-notification",
      ],
      location_ids: ["nyc_sample", "washington_dc_sample"],
      checked_at: "2026-12-10",
      notes:
        "Post-event real-time summary feed (all earthquakes past hour). Event origin time is scientific detection, not publication delay.",
    },
    {
      id: "bbc_world",
      name: "BBC News World",
      kind: "rss",
      role: "secondary",
      issuer: "BBC News",
      issuer_jurisdiction: "International",
      hazard_coverage: ["news"],
      transport: "https_poll",
      format: "RSS",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: true,
      interval_minutes: 5,
      authority_evidence_url: "https://www.bbc.com/news",
      channel_url: "https://www.bbc.com/news/world",
      endpoint_url: "https://feeds.bbci.co.uk/news/world/rss.xml",
      evidence_urls: ["https://feeds.bbci.co.uk/news/world/rss.xml"],
      location_ids: [],
      checked_at: "2026-12-10",
      notes:
        "Secondary journalism context; never an official issuing authority or household alarm source.",
    },
    {
      id: "bbc_us_canada",
      name: "BBC News US & Canada",
      kind: "rss",
      role: "secondary",
      issuer: "BBC News",
      issuer_jurisdiction: "United States & Canada",
      hazard_coverage: ["news"],
      transport: "https_poll",
      format: "RSS",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: true,
      interval_minutes: 5,
      authority_evidence_url: "https://www.bbc.com/news",
      channel_url: "https://www.bbc.com/news/us-canada",
      endpoint_url: "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml",
      evidence_urls: [
        "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml",
      ],
      location_ids: [],
      checked_at: "2026-12-10",
      notes:
        "Secondary journalism context; never an official issuing authority or household alarm source.",
    },
    {
      id: "notify_nyc",
      name: "Notify NYC CAP RSS feed",
      kind: "local_rss",
      role: "authorized_distributor",
      issuer: "New York City Emergency Management",
      issuer_jurisdiction: "New York City, NY",
      hazard_coverage: ["local_emergency"],
      transport: "https_poll",
      format: "CAP RSS",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: false,
      interval_minutes: 5,
      authority_evidence_url: "https://a858-nycnotify.nyc.gov/Home/FAQ",
      channel_url: "https://a858-nycnotify.nyc.gov/notifynyc/",
      endpoint_url:
        "https://feeds.everbridge.net/feeds/453003085617722/rss/rss.xml",
      evidence_urls: [
        "https://a858-nycnotify.nyc.gov/Home/FAQ",
        "https://feeds.everbridge.net/feeds/453003085617722/rss/rss.xml",
      ],
      location_ids: ["nyc_sample"],
      checked_at: "2026-12-10",
      notes:
        "Official Notify NYC FAQ links to this Everbridge-hosted CAP RSS feed (verified HTTP 200 XML on 2026-12-10). Requires optional host permission; routine notices stay awareness-only.",
    },
    ...BUNDLED_PROPOSED_ENTRIES,
    {
      id: "noaa_swpc_alerts",
      name: "NOAA space weather alerts",
      kind: "swpc",
      role: "originator",
      issuer: "NOAA Space Weather Prediction Center",
      issuer_jurisdiction: "United States",
      hazard_coverage: ["space_weather"],
      transport: "https_poll",
      format: "JSON",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: false,
      interval_minutes: 5,
      authority_evidence_url:
        "https://www.spaceweather.gov/products/alerts-watches-and-warnings",
      channel_url:
        "https://www.spaceweather.gov/products/alerts-watches-and-warnings",
      endpoint_url: "https://services.swpc.noaa.gov/products/alerts.json",
      evidence_urls: [
        "https://www.spaceweather.gov/products/alerts-watches-and-warnings",
        "https://services.swpc.noaa.gov/products/alerts.json",
      ],
      location_ids: ["nyc_sample", "washington_dc_sample"],
      checked_at: "2026-12-10",
      notes:
        "Direct NOAA SWPC alerts JSON (verified HTTP 200 on 2026-12-10). Opt-in awareness only; most space-weather notices never qualify household sound.",
    },
    {
      id: "nhc_atlantic",
      name: "NOAA National Hurricane Center Atlantic",
      kind: "nhc",
      role: "originator",
      issuer: "NOAA National Hurricane Center",
      issuer_jurisdiction: "United States (Atlantic)",
      hazard_coverage: ["tropical_cyclone"],
      transport: "https_poll",
      format: "RSS",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: false,
      interval_minutes: 10,
      authority_evidence_url: "https://www.nhc.noaa.gov/aboutrss.shtml",
      channel_url: "https://www.nhc.noaa.gov/",
      endpoint_url: "https://www.nhc.noaa.gov/index-at.xml",
      evidence_urls: [
        "https://www.nhc.noaa.gov/aboutrss.shtml",
        "https://www.nhc.noaa.gov/index-at.xml",
      ],
      location_ids: ["nyc_sample", "washington_dc_sample"],
      checked_at: "2026-12-10",
      notes:
        "Official NHC Atlantic tropical cyclone RSS feed (verified HTTP 200 XML on 2026-12-10). Separates outlooks/watches/warnings from off-season notices.",
    },
    {
      id: "spc_watches",
      name: "NOAA Storm Prediction Center watches",
      kind: "spc",
      role: "originator",
      issuer: "NOAA Storm Prediction Center",
      issuer_jurisdiction: "United States",
      hazard_coverage: ["severe_weather"],
      transport: "https_poll",
      format: "RSS",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: false,
      interval_minutes: 5,
      authority_evidence_url: "https://www.spc.noaa.gov/products/",
      channel_url: "https://www.spc.noaa.gov/",
      endpoint_url: "https://www.spc.noaa.gov/products/spcwwrss.xml",
      evidence_urls: [
        "https://www.spc.noaa.gov/products/",
        "https://www.spc.noaa.gov/products/spcwwrss.xml",
      ],
      location_ids: ["nyc_sample", "washington_dc_sample"],
      checked_at: "2026-12-10",
      notes:
        "Official SPC Tornado/Severe Thunderstorm Watch RSS feed (verified HTTP 200 XML on 2026-12-10). Preparations/watches only; HA alarms still require qualifying CAP alerts.",
    },
    {
      id: "tsunami_ntwc",
      name: "NWS National Tsunami Warning Center",
      kind: "tsunami",
      role: "originator",
      issuer: "NWS National Tsunami Warning Center",
      issuer_jurisdiction: "United States",
      hazard_coverage: ["tsunami"],
      transport: "https_poll",
      format: "Atom",
      access_status: "public_api/feed",
      runtime_support: "supported",
      enabled: false,
      interval_minutes: 5,
      authority_evidence_url: "https://www.tsunami.gov/",
      channel_url: "https://www.tsunami.gov/",
      endpoint_url: "https://www.tsunami.gov/events/xml/PAAQAtom.xml",
      evidence_urls: [
        "https://www.tsunami.gov/",
        "https://www.tsunami.gov/events/xml/PAAQAtom.xml",
      ],
      location_ids: ["nyc_sample", "washington_dc_sample"],
      checked_at: "2026-12-10",
      notes:
        "Official NTWC Atom feed (verified HTTP 200 Atom XML on 2026-12-10). Distinguishes informational statements from active tsunami advisories/watches/warnings.",
    },
  ]),
});

const DEFAULT_FALLBACK_METADATA = Object.freeze({
  nws: {
    role: "originator",
    issuer: "National Weather Service",
    issuer_jurisdiction: "United States",
    hazard_coverage: ["weather"],
    transport: "https_poll",
    format: "CAP GeoJSON",
    access_status: "public_api/feed",
    authority_evidence_url:
      "https://www.weather.gov/documentation/services-web-api",
    channel_url: "https://www.weather.gov/",
    evidence_urls: ["https://www.weather.gov/documentation/services-web-api"],
    checked_at: "2026-12-10",
  },
  usgs: {
    role: "originator",
    issuer: "U.S. Geological Survey",
    issuer_jurisdiction: "Global / United States",
    hazard_coverage: ["earthquakes"],
    transport: "https_poll",
    format: "GeoJSON",
    access_status: "public_api/feed",
    authority_evidence_url:
      "https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php",
    channel_url:
      "https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php",
    evidence_urls: [
      "https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php",
    ],
    checked_at: "2026-12-10",
  },
  rss: {
    role: "secondary",
    issuer: "BBC News",
    issuer_jurisdiction: "International",
    hazard_coverage: ["news"],
    transport: "https_poll",
    format: "RSS",
    access_status: "public_api/feed",
    authority_evidence_url: "https://www.bbc.com/news",
    channel_url: "https://www.bbc.com/news",
    evidence_urls: ["https://feeds.bbci.co.uk/news/world/rss.xml"],
    checked_at: "2026-12-10",
  },
});

const isObject = (value) =>
  value !== null && typeof value === "object" && !Array.isArray(value);

const nonempty = (value, max = 300) =>
  typeof value === "string" && value.trim().length > 0 && value.length <= max;

export function isArchivedIpawsUrl(value) {
  if (typeof value !== "string") return false;
  try {
    const parsed = new URL(value);
    const host = parsed.hostname.toLowerCase();
    const path = parsed.pathname.toLowerCase();
    return host === "gis.fema.gov" || /ipaws[_-]?archive/.test(path);
  } catch {
    return /ipaws[_-]?archive|gis\.fema\.gov/i.test(value);
  }
}

export function safeRegistryHttpsUrl(value) {
  if (value == null) return null;
  if (typeof value !== "string" || value.length > 4096) return undefined;
  try {
    const parsed = new URL(value);
    if (parsed.protocol !== "https:" || parsed.username || parsed.password)
      return undefined;
    for (const key of parsed.searchParams.keys()) {
      if (CREDENTIAL_PARAM_RE.test(key)) return undefined;
    }
    if (CREDENTIAL_HASH_RE.test(parsed.hash)) return undefined;
    return parsed.href;
  } catch {
    return undefined;
  }
}

function validCheckedAt(value) {
  if (value == null) return true;
  if (typeof value !== "string" || !DATE_RE.test(value)) return false;
  return Number.isFinite(Date.parse(value));
}

export function validateRegistryEntry(entry) {
  if (!isObject(entry)) throw new Error("Registry entry must be an object.");
  for (const key of Object.keys(entry)) {
    if (FORBIDDEN_KEYS.has(key))
      throw new Error(`Registry entries cannot contain executable field ${key}.`);
  }
  if (
    !nonempty(entry.id, 100) ||
    !ID_RE.test(entry.id) ||
    !nonempty(entry.name, 200) ||
    !nonempty(entry.issuer, 200) ||
    !nonempty(entry.issuer_jurisdiction, 200) ||
    !VALID_ROLES.has(entry.role) ||
    !VALID_ACCESS_STATUS.has(entry.access_status) ||
    !VALID_RUNTIME_SUPPORT.has(entry.runtime_support) ||
    typeof entry.enabled !== "boolean" ||
    !Array.isArray(entry.hazard_coverage) ||
    entry.hazard_coverage.length === 0 ||
    entry.hazard_coverage.some((item) => !nonempty(item, 80)) ||
    !validCheckedAt(entry.checked_at)
  ) {
    throw new Error(`Invalid registry metadata for source ${entry.id || "unknown"}.`);
  }

  const authorityUrl = safeRegistryHttpsUrl(entry.authority_evidence_url);
  const channelUrl = safeRegistryHttpsUrl(entry.channel_url);
  const endpointUrl = safeRegistryHttpsUrl(entry.endpoint_url);
  if (isArchivedIpawsUrl(entry.endpoint_url) || isArchivedIpawsUrl(entry.channel_url)) {
    throw new Error(
      "FEMA IPAWS Archive is delayed historical data and cannot be used as a live source.",
    );
  }
  if (
    authorityUrl === undefined ||
    channelUrl === undefined ||
    endpointUrl === undefined
  ) {
    throw new Error(`Unsafe or credentialed URL in registry entry ${entry.id}.`);
  }

  if (!Array.isArray(entry.evidence_urls))
    throw new Error(`Invalid evidence_urls for registry entry ${entry.id}.`);
  const evidenceUrls = entry.evidence_urls.map((item) => {
    const clean = safeRegistryHttpsUrl(item);
    if (!clean)
      throw new Error(`Invalid evidence URL in registry entry ${entry.id}.`);
    return clean;
  });

  if (
    (entry.role === "authorized_distributor" || entry.enabled) &&
    !authorityUrl
  ) {
    throw new Error(
      `Registry entry ${entry.id} requires HTTPS authority_evidence_url.`,
    );
  }

  const locationIds = Array.isArray(entry.location_ids)
    ? entry.location_ids.filter((id) => nonempty(id, 100) && ID_RE.test(id))
    : [];
  if (
    entry.location_ids !== undefined &&
    (!Array.isArray(entry.location_ids) ||
      locationIds.length !== entry.location_ids.length)
  ) {
    throw new Error(`Invalid location_ids in registry entry ${entry.id}.`);
  }

  const kind = nonempty(entry.kind, 60) ? entry.kind : "proposal";
  const isSupportedKind = Object.hasOwn(SUPPORTED_HOSTS, kind);
  const interval = entry.interval_minutes ?? null;
  if (
    interval !== null &&
    (!Number.isInteger(interval) || interval < 1 || interval > 10080)
  ) {
    throw new Error(`Invalid interval_minutes in registry entry ${entry.id}.`);
  }

  if (entry.runtime_support === "proposed" && entry.enabled) {
    throw new Error(`Proposed registry entry ${entry.id} must remain disabled.`);
  }
  if (entry.enabled) {
    if (
      !isSupportedKind ||
      entry.access_status !== "public_api/feed" ||
      !endpointUrl ||
      new URL(endpointUrl).host !== SUPPORTED_HOSTS[kind] ||
      interval === null
    ) {
      throw new Error(
        `Registry entry ${entry.id} cannot be enabled without a verified supported adapter.`,
      );
    }
  }

  return {
    id: entry.id,
    name: entry.name,
    kind,
    role: entry.role,
    issuer: entry.issuer,
    issuer_jurisdiction: entry.issuer_jurisdiction,
    hazard_coverage: [...entry.hazard_coverage],
    transport: nonempty(entry.transport, 80) ? entry.transport : "https_poll",
    format: nonempty(entry.format, 80) ? entry.format : "JSON",
    access_status: entry.access_status,
    runtime_support: entry.runtime_support,
    enabled: entry.enabled,
    interval_minutes: interval,
    authority_evidence_url: authorityUrl,
    channel_url: channelUrl,
    endpoint_url: endpointUrl,
    evidence_urls: evidenceUrls,
    location_ids: locationIds,
    checked_at: entry.checked_at ?? null,
    notes: typeof entry.notes === "string" ? entry.notes.slice(0, 1000) : "",
  };
}

export function validateSourceRegistry(registry) {
  if (
    !isObject(registry) ||
    registry.registry_version !== REGISTRY_VERSION ||
    !Array.isArray(registry.entries) ||
    registry.entries.length > 50
  ) {
    throw new Error("Source registry must use registry_version 1.");
  }
  const seen = new Set();
  const entries = [];
  for (const raw of registry.entries) {
    const clean = validateRegistryEntry(raw);
    if (seen.has(clean.id))
      throw new Error(`Duplicate registry entry id: ${clean.id}.`);
    seen.add(clean.id);
    entries.push(clean);
  }
  return {
    registry_version: REGISTRY_VERSION,
    artifact_status: "runtime_source_registry",
    entries,
  };
}

export function filterProposalLocationIds(entryId, baseLocationIds, locations) {
  const validIds = new Set(
    (Array.isArray(locations) ? locations : [])
      .filter((loc) => loc?.watch_enabled !== false && typeof loc.id === "string")
      .map((loc) => loc.id),
  );
  const rule = LOCAL_PROPOSAL_LOCATIONS[entryId];
  if (!rule) {
    return (Array.isArray(baseLocationIds) ? baseLocationIds : []).filter(
      (id) => validIds.has(id),
    );
  }
  return (Array.isArray(locations) ? locations : [])
    .filter((loc) => {
      if (loc?.watch_enabled === false) return false;
      if (rule.counties) {
        if (!loc.awareness_area) return loc.id === rule.locationId;
        const counties = Array.isArray(loc.awareness_area.county_fips)
          ? loc.awareness_area.county_fips
          : loc.awareness_area.county_fips
            ? [loc.awareness_area.county_fips]
            : [];
        return (
          loc.awareness_area.state === "NY" &&
          counties.some((county) => rule.counties.has(county))
        );
      }
      if (rule.state) {
        if (!loc.awareness_area) return loc.id === rule.locationId;
        return loc.awareness_area.state === rule.state;
      }
      return loc.id === rule.locationId;
    })
    .map((loc) => loc.id);
}

export function migrateSourcesToRegistry(config, bundledRegistry = null) {
  const safeBundled = validateSourceRegistry(
    bundledRegistry || BUNDLED_REGISTRY_DEFAULTS,
  ).entries;
  const bundledById = new Map(safeBundled.map((entry) => [entry.id, entry]));
  const existingEntries = config?.source_registry
    ? validateSourceRegistry(config.source_registry).entries
    : [];
  const existingById = new Map(existingEntries.map((entry) => [entry.id, entry]));
  const locations = Array.isArray(config?.locations) ? config.locations : [];
  const entries = [];
  const seen = new Set();

  for (const source of Array.isArray(config?.sources) ? config.sources : []) {
    const base = bundledById.get(source.id) || existingById.get(source.id);
    const fallback = DEFAULT_FALLBACK_METADATA[source.kind] || {
      role: "originator",
      issuer: source.name || source.id,
      issuer_jurisdiction: "United States",
      hazard_coverage: [source.kind || "other"],
      transport: "https_poll",
      format: source.kind === "rss" ? "RSS" : "GeoJSON",
      access_status: "unverified",
      authority_evidence_url: null,
      channel_url: source.url || null,
      evidence_urls: source.url ? [source.url] : [],
      checked_at: null,
    };
    const isSupportedKind = Object.hasOwn(SUPPORTED_HOSTS, source.kind);
    let hostMatches = false;
    try {
      const parsed = new URL(source.url || "");
      hostMatches =
        isSupportedKind &&
        parsed.protocol === "https:" &&
        parsed.host === SUPPORTED_HOSTS[source.kind];
    } catch {
      hostMatches = false;
    }
    const isUnknownProposal =
      !isSupportedKind || !hostMatches || base?.runtime_support === "proposed";
    const entry = validateRegistryEntry({
      ...(base || fallback),
      id: source.id,
      name: source.name,
      kind: source.kind,
      endpoint_url: source.url,
      access_status: isUnknownProposal
        ? base?.access_status || "unverified"
        : base?.access_status || "public_api/feed",
      authority_evidence_url: isUnknownProposal
        ? base?.authority_evidence_url || null
        : base?.authority_evidence_url || fallback.authority_evidence_url,
      enabled: isUnknownProposal ? false : Boolean(source.enabled),
      interval_minutes: isUnknownProposal ? null : source.interval_minutes,
      runtime_support: isUnknownProposal ? "proposed" : "supported",
      location_ids:
        source.kind === "rss"
          ? []
          : isUnknownProposal ||
              OPTIONAL_KINDS.has(source.kind) ||
              Object.hasOwn(LOCAL_PROPOSAL_LOCATIONS, source.id)
            ? filterProposalLocationIds(
                source.id,
                base?.location_ids || [],
                locations,
              )
            : locations
                .filter((l) => l.watch_enabled !== false)
                .map((l) => l.id),
    });
    seen.add(entry.id);
    entries.push(entry);
  }

  for (const candidate of [...existingEntries, ...safeBundled]) {
    if (seen.has(candidate.id)) continue;
    const isOptionalAdapter =
      candidate.runtime_support === "proposed" ||
      (candidate.runtime_support === "supported" &&
        OPTIONAL_KINDS.has(candidate.kind));
    if (!isOptionalAdapter) continue;
    seen.add(candidate.id);
    entries.push(
      validateRegistryEntry({
        ...candidate,
        enabled: false,
        location_ids: filterProposalLocationIds(
          candidate.id,
          candidate.location_ids,
          locations,
        ),
      }),
    );
  }

  return validateSourceRegistry({
    registry_version: REGISTRY_VERSION,
    artifact_status: "runtime_source_registry",
    entries,
  });
}

export function reconcileLocationChange(config, previousLocations = []) {
  const nextLocations = Array.isArray(config?.locations) ? config.locations : [];
  const prevById = new Map(
    (Array.isArray(previousLocations) ? previousLocations : []).map((loc) => [
      loc.id,
      loc,
    ]),
  );
  const changedJurisdictionIds = new Set();
  for (const loc of nextLocations) {
    const prev = prevById.get(loc.id);
    if (!prev) continue;
    if (
      JSON.stringify(prev.awareness_area || null) !==
      JSON.stringify(loc.awareness_area || null)
    ) {
      changedJurisdictionIds.add(loc.id);
    }
  }
  const registry = migrateSourcesToRegistry(
    config,
    config?.source_registry || null,
  );
  const reconciledEntries = registry.entries.map((entry) => {
    if (
      entry.runtime_support !== "proposed" &&
      !OPTIONAL_KINDS.has(entry.kind)
    ) {
      return entry;
    }
    const pruned = filterProposalLocationIds(
      entry.id,
      entry.location_ids.filter((id) => !changedJurisdictionIds.has(id)),
      nextLocations,
    );
    return { ...entry, location_ids: pruned };
  });
  return {
    ...config,
    source_registry: validateSourceRegistry({
      registry_version: REGISTRY_VERSION,
      artifact_status: "runtime_source_registry",
      entries: reconciledEntries,
    }),
  };
}

export function computeCoverageSummary(
  config,
  sourceStates = [],
  now = Date.now(),
) {
  const registry = config?.source_registry
    ? validateSourceRegistry(config.source_registry)
    : migrateSourcesToRegistry(config, null);
  const statesById = new Map(
    (Array.isArray(sourceStates) ? sourceStates : []).map((item) => [
      item.id,
      item,
    ]),
  );
  const locations = Array.isArray(config?.locations) ? config.locations : [];
  const hazards = [
    "weather",
    "earthquakes",
    "local_emergency",
    "space_weather",
    "news",
  ];

  return locations.map((loc) => {
    const relevant = registry.entries.filter((entry) => {
      if (entry.kind === "rss") return true;
      if (entry.kind === "nws")
        return loc.watch_enabled !== false && Boolean(loc.awareness_area?.state);
      if (entry.kind === "usgs") return loc.watch_enabled !== false;
      return entry.location_ids.includes(loc.id);
    });
    const perHazard = {};
    for (const hazard of hazards) {
      const matching = relevant.filter((e) => e.hazard_coverage.includes(hazard));
      const monitored = matching.some((e) => {
        const runtimeState = statesById.get(e.id);
        return (
          e.runtime_support === "supported" &&
          e.enabled &&
          (!runtimeState ||
            (runtimeState.status !== "permission_required" &&
              sourceFreshness(
                { ...runtimeState, interval_minutes: e.interval_minutes },
                now,
              ) === "ok"))
        );
      });
      if (monitored) {
        perHazard[hazard] = "monitored";
      } else if (
        matching.some((e) => e.runtime_support === "supported" && !e.enabled)
      ) {
        perHazard[hazard] = "verified_disabled";
      } else if (
        matching.some((e) => e.runtime_support === "supported" && e.enabled)
      ) {
        perHazard[hazard] = "degraded";
      } else if (matching.some((e) => e.runtime_support === "proposed")) {
        perHazard[hazard] = "researched_gap";
      } else {
        perHazard[hazard] = "uncovered";
      }
    }
    return {
      location_id: loc.id,
      name: loc.name,
      watch_enabled: loc.watch_enabled !== false,
      state: loc.awareness_area?.state || null,
      hazards: perHazard,
      uncovered_hazards: hazards.filter(
        (h) => perHazard[h] === "uncovered" || perHazard[h] === "researched_gap",
      ),
    };
  });
}
