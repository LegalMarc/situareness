import { safeUrl } from "./config.js";

const str = (v, max = 4000) =>
  typeof v === "string" ? v.trim().slice(0, max) : null;

export function parseTimestamp(value) {
  if (value === undefined || value === null || value === "") {
    return { iso: null, ms: null, invalid: false };
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return { iso: null, ms: null, invalid: true };
    const parsed = new Date(value);
    const ms = parsed.getTime();
    return Number.isFinite(ms)
      ? { iso: parsed.toISOString(), ms, invalid: false }
      : { iso: null, ms: null, invalid: true };
  }
  if (typeof value !== "string") {
    return { iso: null, ms: null, invalid: true };
  }
  const trimmed = value.trim();
  if (!trimmed) return { iso: null, ms: null, invalid: false };
  const ms = Date.parse(trimmed);
  if (!Number.isFinite(ms)) return { iso: null, ms: null, invalid: true };
  return { iso: new Date(ms).toISOString(), ms, invalid: false };
}

const date = (v) => parseTimestamp(v).iso;
const cleanText = (v) =>
  str(v)
    ?.replace(/<[^>]*>/g, " ")
    .replace(/\s+/g, " ")
    .trim() || null;
const statusValues = Object.freeze({
    Actual: "actual",
    Test: "test",
    Exercise: "exercise",
    Cancel: "cancelled",
    Cancelled: "cancelled",
  });
const status = (v) =>
  Object.hasOwn(statusValues, v) ? statusValues[v] : "unknown";
const geometry = (value) => {
  if (!value || typeof value !== "object") return null;
  try {
    return JSON.stringify(value).length <= 5000 ? value : null;
  } catch {
    return null;
  }
};
const CLOCK_SKEW_LEEWAY_MS = 5_000;

function event(source, raw, now) {
  const fetchedMs = Date.parse(now);
  const originParsed = parseTimestamp(raw.event_origin_at);
  const issuedParsed = parseTimestamp(raw.issued_at);
  const updatedParsed = parseTimestamp(raw.source_updated_at);
  const unparseableSourceTime =
    Boolean(raw.unparseable_source_time) ||
    originParsed.invalid ||
    issuedParsed.invalid ||
    updatedParsed.invalid;
  const skewCandidates =
    source.kind === "nws"
      ? [issuedParsed.ms, updatedParsed.ms]
      : [originParsed.ms, issuedParsed.ms, updatedParsed.ms];
  const clockSkew = skewCandidates.some(
    (ms) =>
      Number.isFinite(ms) &&
      Number.isFinite(fetchedMs) &&
      ms > fetchedMs + CLOCK_SKEW_LEEWAY_MS,
  );
  const canMeasureIssuanceDelay =
    source.kind === "nws" &&
    issuedParsed.ms !== null &&
    Number.isFinite(fetchedMs) &&
    !clockSkew &&
    fetchedMs >= issuedParsed.ms;

  return {
    id: `${source.id}:${raw.id}`,
    source_id: source.id,
    source_name: source.name,
    title: str(raw.title, 500) || "Untitled",
    summary: cleanText(raw.summary),
    url: safeUrl(raw.url),
    published_at: date(raw.published_at),
    updated_at: date(raw.updated_at),
    collected_at: now,
    fetched_at: date(now) || now,
    first_seen_at: date(now) || now,
    event_origin_at: originParsed.iso,
    issued_at: issuedParsed.iso,
    source_updated_at: updatedParsed.iso,
    issuance_to_first_seen_ms: canMeasureIssuanceDelay
      ? Math.round(fetchedMs - issuedParsed.ms)
      : null,
    timestamp_flags: {
      unparseable_source_time: unparseableSourceTime,
      clock_skew: clockSkew,
      issuance_delay_unknown: !canMeasureIssuanceDelay,
    },
    expires_at: date(raw.expires_at),
    status: raw.status || "unknown",
    category: raw.category,
    severity: str(raw.severity, 80),
    urgency: str(raw.urgency, 80),
    certainty: str(raw.certainty, 80),
    location_ids: raw.location_ids || [],
    geometry: geometry(raw.geometry),
    instructions: cleanText(raw.instructions),
    official: raw.official,
    ...(typeof raw.magnitude === "number" && Number.isFinite(raw.magnitude)
      ? { magnitude: raw.magnitude }
      : {}),
    ...(source.kind === "nws" || source.kind === "local_rss"
      ? { awareness_lifecycle: "current" }
      : {}),
  };
}
export const MAX_SOURCE_ITEMS = 200;
export function normalizeJson(source, data, now, locations = []) {
  if (!data || !Array.isArray(data.features))
    throw new Error("Invalid provider response.");
  const result = [];
  const features = [...data.features]
    .sort((a, b) => {
      const time = (feature) => {
        const v =
          source.kind === "nws"
            ? feature?.properties?.sent
            : feature?.properties?.time;
        const parsed = typeof v === "number" ? v : Date.parse(v);
        return Number.isFinite(parsed) ? parsed : -Infinity;
      };
      return time(b) - time(a);
    })
    .slice(0, MAX_SOURCE_ITEMS);
  for (const feature of features) {
    const p = feature?.properties;
    if (!p || typeof p !== "object") continue;
    if (source.kind === "nws") {
      const id = str(p.id || feature.id, 1000);
      if (!id) continue;
      const sourceUrl =
        [feature.id, p.id].map(safeUrl).find((url) => {
          if (!url) return false;
          const parsed = new URL(url);
          return (
            parsed.protocol === "https:" && parsed.host === "api.weather.gov"
          );
        }) || null;
      const sameRaw = Array.isArray(p.geocode?.SAME)
        ? p.geocode.SAME.filter(
            (code) => typeof code === "string" && /^[0-9]{6}$/.test(code),
          )
        : [];
      const sameCounties = sameRaw.map((code) => code.slice(1));
      const ugcZones = Array.isArray(p.geocode?.UGC)
        ? p.geocode.UGC.filter(
            (code) => typeof code === "string" && /^[A-Z]{2}[ZCM][0-9]{3}$/.test(code),
          )
        : [];
      const location_ids = locations
        .filter((location) => {
          if (!location.watch_enabled || !location.awareness_area) return false;
          const area = location.awareness_area;
          const counties = Array.isArray(area.county_fips)
            ? area.county_fips
            : [area.county_fips];
          const sameMatch = counties.some((county) =>
            sameCounties.includes(county),
          );
          const explicitSameMatch =
            Array.isArray(area.same_codes) &&
            area.same_codes.some((code) => sameRaw.includes(code));
          const zoneMatch =
            Array.isArray(area.nws_zones) &&
            area.nws_zones.some((zone) => ugcZones.includes(zone));
          return sameMatch || explicitSameMatch || zoneMatch;
        })
        .map((l) => l.id);
      const sentParsed = parseTimestamp(p.sent);
      const onsetParsed = parseTimestamp(p.onset ?? p.effective);
      const expiresParsed = parseTimestamp(p.expires);
      result.push(
        event(
          source,
          {
            id,
            location_ids,
            title: p.headline || p.event,
            summary: p.description,
            url: sourceUrl,
            published_at: sentParsed.iso,
            updated_at: null,
            event_origin_at: p.onset ?? p.effective ?? null,
            issued_at: p.sent ?? null,
            source_updated_at: null,
            unparseable_source_time:
              sentParsed.invalid || onsetParsed.invalid || expiresParsed.invalid,
            expires_at: p.expires,
            status: status(
              p.status === "Actual" && p.messageType === "Cancel"
                ? "Cancel"
                : p.status,
            ),
            category: "weather",
            severity: p.severity,
            urgency: p.urgency,
            certainty: p.certainty,
            geometry: feature.geometry,
            instructions: p.instruction,
            official: true,
          },
          now,
        ),
      );
    } else if (source.kind === "usgs") {
      const id = str(feature.id, 1000);
      if (!id) continue;
      const timeParsed = parseTimestamp(p.time);
      const updatedParsed = parseTimestamp(p.updated);
      result.push(
        event(
          source,
          {
            id,
            title: p.title,
            summary: p.place,
            url: p.url,
            published_at: p.time,
            updated_at: p.updated,
            // Never treat USGS occurrence time as publication issuance time.
            event_origin_at: p.time ?? null,
            issued_at: null,
            source_updated_at: p.updated ?? null,
            unparseable_source_time:
              timeParsed.invalid || updatedParsed.invalid,
            status: "actual",
            category: "earthquake",
            magnitude:
              typeof p.mag === "number" && Number.isFinite(p.mag)
                ? p.mag
                : null,
            geometry: feature.geometry,
            official: true,
          },
          now,
        ),
      );
    }
  }
  return result;
}
export function normalizeRss(source, items, now) {
  if (!Array.isArray(items)) throw new Error("Invalid feed response.");
  return items.slice(0, MAX_SOURCE_ITEMS).flatMap((item) => {
    const id = str(item.id || item.url, 1000);
    if (!id) return [];
    const pubParsed = parseTimestamp(item.published_at);
    const updParsed = parseTimestamp(item.updated_at);
    return [
      event(
        source,
        {
          id,
          title: item.title,
          summary: item.summary,
          url: item.url,
          published_at: item.published_at,
          updated_at: item.updated_at,
          event_origin_at: null,
          issued_at: item.published_at ?? null,
          source_updated_at: item.updated_at ?? null,
          unparseable_source_time: pubParsed.invalid || updParsed.invalid,
          status: "actual",
          category: "news",
          official: false,
        },
        now,
      ),
    ];
  });
}

const NYC_COUNTIES = new Set(["36005", "36047", "36061", "36081", "36085"]);
const NYC_BOROUGH_FIPS = Object.freeze({
  bronx: "36005",
  brooklyn: "36047",
  "kings county": "36047",
  manhattan: "36061",
  "new york county": "36061",
  queens: "36081",
  "staten island": "36085",
  "richmond county": "36085",
});

function locationCounties(loc) {
  const raw = loc?.awareness_area?.county_fips;
  return Array.isArray(raw) ? raw : raw ? [raw] : [];
}

function isWatchedNycLocation(loc) {
  if (loc?.watch_enabled === false) return false;
  if (!loc?.awareness_area) return loc?.id === "nyc_sample";
  return (
    loc.awareness_area.state === "NY" &&
    locationCounties(loc).some((c) => NYC_COUNTIES.has(c))
  );
}

function mentionedNycBoroughFips(text) {
  const lower = (text || "").toLowerCase();
  const matched = new Set();
  for (const [name, fips] of Object.entries(NYC_BOROUGH_FIPS)) {
    const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    if (new RegExp(`\\b${escaped}\\b`, "i").test(lower)) {
      matched.add(fips);
    }
  }
  return matched;
}

function matchNycLocationIds(nycLocations, text) {
  if (nycLocations.length === 0) return [];
  const mentioned = mentionedNycBoroughFips(text);
  if (mentioned.size === 0) return nycLocations.map((loc) => loc.id);
  return nycLocations
    .filter((loc) => {
      if (!loc.awareness_area) return true;
      return locationCounties(loc).some((c) => mentioned.has(c));
    })
    .map((loc) => loc.id);
}

function parseSwpcUtc(raw) {
  if (typeof raw !== "string" || !raw.trim()) return null;
  const isoLike = raw.trim().replace(" ", "T");
  return /Z|[+-]\d{2}:?\d{2}$/i.test(isoLike) ? isoLike : `${isoLike}Z`;
}

export function normalizeSwpc(source, data, now) {
  if (!Array.isArray(data)) throw new Error("Invalid provider response.");
  return data.slice(0, MAX_SOURCE_ITEMS).flatMap((item) => {
    if (!item || typeof item !== "object") return [];
    const productId = str(item.product_id, 40) || "SWPC";
    const msg = str(item.message, 4000) || "";
    const serial = msg.match(/Serial Number:\s*(\S+)/i)?.[1] || item.issue_datetime;
    const id = str(`${productId}:${serial || "item"}`, 300);
    if (!id) return [];
    const issuedRaw = parseSwpcUtc(item.issue_datetime);
    const issuedParsed = parseTimestamp(issuedRaw);
    const upper = msg.toUpperCase();
    const isExercise = /\b(?:TEST|EXERCISE|DRILL)\b/.test(upper);
    const scaleMatch = msg.match(/\b([GSR][1-5])\b/);
    const isWarning = /\b(?:EXTENDED\s+)?WARNING:/.test(upper);
    const isWatch = /\bWATCH:/.test(upper);
    const productClass = isWarning
      ? "warning"
      : isWatch
        ? "watch"
        : /\bALERT:/.test(upper)
          ? "alert"
          : "summary";
    const firstSubjectLine = msg
      .split(/\r?\n/)
      .map((l) => l.trim())
      .find((l) => /^(?:WARNING|WATCH|ALERT|SUMMARY|CONTINUED ALERT):/i.test(l));
    return [
      {
        ...event(
          source,
          {
            id,
            title: firstSubjectLine || `NOAA SWPC ${productId}`,
            summary: msg,
            url: "https://www.spaceweather.gov/products/alerts-watches-and-warnings",
            published_at: issuedParsed.iso,
            updated_at: null,
            event_origin_at: null,
            issued_at: issuedRaw,
            source_updated_at: null,
            unparseable_source_time: issuedParsed.invalid,
            status: isExercise ? "exercise" : "actual",
            category: "space_weather",
            severity: scaleMatch ? scaleMatch[1] : null,
            official: true,
          },
          now,
        ),
        product_class: productClass,
      },
    ];
  });
}

const NO_ALARM_RE =
  /\bno watches or warnings\b|\bno watches are valid\b|\bhurricane season runs from\b|\binformation statement\b|\bcategory:\s*information\b/;
const OUTLOOK_RE = /\b(?:tropical weather |convective )?outlooks?\b/;
const DISCUSSION_RE =
  /\b(?:mesoscale|tropical weather|special weather)?\s*(?:discussion|public advisory|weather story|prognostic discussion)\b|\bmesoscale discussion\b/;
const LOCAL_ROUTINE_RE =
  /\b(?:subway|bus|train|traffic|missing person|missing child|silver alert|amber alert|maintenance|street closure|scheduled drill|travel advisory|air quality advisory|heat|freeze|cold weather|utility|fraud|scam|cyber|water quality|boil water|mosquito|spraying|water main)\b/;
const LOCAL_PROTECTIVE_RE =
  /\b(?:evacuat\w*|shelter[- ]in[- ]place|shelter order|civil emergency|hazmat|hazardous release|stay indoors)\b/;

/** Classify official RSS/Atom items into product_class and awareness_only flags. */
function classifyOfficialProduct(title, summary, feedTitle, kind) {
  const titleLower = (title || "").toLowerCase();
  const summaryLower = (summary || "").toLowerCase();
  const feedLower = (feedTitle || "").toLowerCase();
  const text = `${titleLower} ${summaryLower} ${feedLower}`;

  if (kind === "nhc" || kind === "spc") {
    if (
      OUTLOOK_RE.test(`${titleLower} ${feedLower}`) ||
      (OUTLOOK_RE.test(text) && !/\b(?:warning|watch|advisory)\b/.test(titleLower))
    ) {
      return { productClass: "outlook", awarenessOnly: true };
    }
    if (
      DISCUSSION_RE.test(`${titleLower} ${feedLower}`) &&
      !/\b(?:warning|watch)\b/.test(titleLower)
    ) {
      return { productClass: "statement", awarenessOnly: true };
    }
    if (NO_ALARM_RE.test(text)) {
      return { productClass: "routine", awarenessOnly: true };
    }
    for (const candidate of [titleLower, summaryLower]) {
      if (/\bwarning\b/.test(candidate))
        return { productClass: "warning", awarenessOnly: false };
      if (/\bwatch\b/.test(candidate))
        return { productClass: "watch", awarenessOnly: false };
      if (/\badvisory\b/.test(candidate))
        return { productClass: "advisory", awarenessOnly: false };
    }
    return { productClass: "statement", awarenessOnly: true };
  }

  if (kind === "tsunami") {
    if (/\binformation statement\b|\bcategory:\s*information\b/.test(text)) {
      return { productClass: "statement", awarenessOnly: true };
    }
    if (NO_ALARM_RE.test(text)) {
      return { productClass: "routine", awarenessOnly: true };
    }
    for (const candidate of [titleLower, text]) {
      if (/\bwarning\b/.test(candidate))
        return { productClass: "warning", awarenessOnly: false };
      if (/\bwatch\b/.test(candidate))
        return { productClass: "watch", awarenessOnly: false };
      if (/\badvisory\b/.test(candidate))
        return { productClass: "advisory", awarenessOnly: false };
    }
    return { productClass: "statement", awarenessOnly: true };
  }

  if (kind === "local_rss") {
    if (NO_ALARM_RE.test(text)) {
      return { productClass: "routine", awarenessOnly: true };
    }
    const isProtective = LOCAL_PROTECTIVE_RE.test(text);
    if (LOCAL_ROUTINE_RE.test(text) && !isProtective) {
      return { productClass: "routine", awarenessOnly: true };
    }
    if (isProtective && /\bwarning\b/.test(text)) {
      return { productClass: "warning", awarenessOnly: false };
    }
    if (isProtective && /\bwatch\b/.test(text)) {
      return { productClass: "watch", awarenessOnly: false };
    }
    if (!isProtective && /\b(?:warning|watch|advisory)\b/.test(text)) {
      return { productClass: "routine", awarenessOnly: true };
    }
    if (/\badvisory\b/.test(text)) {
      return { productClass: "advisory", awarenessOnly: true };
    }
    return { productClass: "statement", awarenessOnly: true };
  }

  if (NO_ALARM_RE.test(text)) {
    return { productClass: "routine", awarenessOnly: true };
  }
  for (const candidate of [titleLower, text]) {
    if (/\bwarning\b/.test(candidate))
      return { productClass: "warning", awarenessOnly: false };
    if (/\bwatch\b/.test(candidate))
      return { productClass: "watch", awarenessOnly: false };
    if (/\badvisory\b/.test(candidate))
      return { productClass: "advisory", awarenessOnly: false };
  }
  if (OUTLOOK_RE.test(text)) {
    return { productClass: "outlook", awarenessOnly: true };
  }
  return { productClass: "statement", awarenessOnly: true };
}

export function normalizeOfficialFeed(source, items, now, locations = []) {
  if (!Array.isArray(items)) throw new Error("Invalid feed response.");
  const nycLocations = (Array.isArray(locations) ? locations : []).filter(
    isWatchedNycLocation,
  );

  return items.slice(0, MAX_SOURCE_ITEMS).flatMap((item) => {
    const id = str(item.id || item.url, 1000);
    if (!id) return [];
    const pubParsed = parseTimestamp(item.published_at);
    const updParsed = parseTimestamp(item.updated_at);
    const expParsed = parseTimestamp(item.expires_at);
    const combined = `${item.title || ""} ${item.summary || ""}`;
    const capStatus = (item.cap_status || "").trim().toLowerCase();
    const capMsgType = (item.cap_msg_type || "").trim().toLowerCase();
    const isExercise =
      capStatus === "exercise" || /\b(?:exercise|drill)\b/i.test(combined);
    const isTest =
      capStatus === "test" ||
      /\btest\s+(?:message|alert|warning)\b/i.test(combined);
    const isCancel =
      capMsgType === "cancel" ||
      capMsgType === "cancelled" ||
      /\b(?:all clear|cancelled|canceled)\b/i.test(combined);
    const statusVal = isExercise
      ? "exercise"
      : isTest
        ? "test"
        : capStatus && capStatus !== "actual"
          ? "unknown"
          : isCancel
            ? "cancelled"
            : "actual";
    const category =
      source.kind === "tsunami"
        ? "tsunami"
        : source.kind === "local_rss"
          ? "local_emergency"
          : "weather";
    const { productClass, awarenessOnly } = classifyOfficialProduct(
      item.title,
      item.summary,
      item.feed_title,
      source.kind,
    );
    const locationIds =
      source.kind === "local_rss"
        ? matchNycLocationIds(nycLocations, combined)
        : [];
    const unmatchedJurisdiction =
      source.kind === "local_rss" &&
      mentionedNycBoroughFips(combined).size > 0 &&
      locationIds.length === 0;
    return [
      {
        ...event(
          source,
          {
            id,
            title: item.title,
            summary: item.summary,
            url: item.url,
            published_at: item.published_at,
            updated_at: item.updated_at,
            expires_at: item.expires_at ?? null,
            event_origin_at: null,
            issued_at: item.published_at ?? null,
            source_updated_at: item.updated_at ?? null,
            unparseable_source_time:
              pubParsed.invalid || updParsed.invalid || expParsed.invalid,
            status: statusVal,
            category,
            location_ids: locationIds,
            geometry: item.geometry || null,
            official: true,
          },
          now,
        ),
        product_class: productClass,
        awareness_only: awarenessOnly,
        ...(unmatchedJurisdiction ? { unmatched_jurisdiction: true } : {}),
      },
    ];
  });
}
