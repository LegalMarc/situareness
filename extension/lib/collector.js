import {
  MAX_SOURCE_ITEMS,
  normalizeJson,
  normalizeOfficialFeed,
  normalizeRss,
  normalizeSwpc,
} from "./normalize.js";

const XML_KINDS = new Set(["rss", "nhc", "spc", "tsunami", "local_rss"]);
import { sourceFreshness } from "./freshness.js";

export const MAX_BYTES = 8_000_000;
export const MAX_EVENTS = 500;
const TIMEOUT_MS = 12000;
export const RETAIN_MS = 7 * 24 * 60 * 60 * 1000;

export async function readBounded(response) {
  if (!response.ok)
    throw new Error(`Provider returned HTTP ${response.status}.`);
  const length = Number(response.headers.get("content-length"));
  if (length > MAX_BYTES)
    throw new Error("Provider response exceeded size limit.");
  if (!response.body) throw new Error("Provider response has no body.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let size = 0,
    result = "";
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > MAX_BYTES) {
        await reader.cancel();
        throw new Error("Provider response exceeded size limit.");
      }
      result += decoder.decode(value, { stream: true });
    }
    return result + decoder.decode();
  } finally {
    reader.releaseLock();
  }
}
const CLOCK_SKEW_HEADER_SEC = 60;

export function extractHttpMeta(response, receivedMs) {
  const headers = response?.headers;
  const get = (name) =>
    typeof headers?.get === "function" ? headers.get(name) : null;
  const parseHeaderIso = (raw) => {
    if (typeof raw !== "string" || !raw.trim()) return null;
    const ms = Date.parse(raw.trim());
    return Number.isFinite(ms) ? new Date(ms).toISOString() : null;
  };
  const dateIso = parseHeaderIso(get("date"));
  const ageRaw = get("age");
  const ageSeconds =
    typeof ageRaw === "string" && /^\s*\d+\s*$/.test(ageRaw)
      ? Number(ageRaw.trim())
      : null;
  const cacheControlRaw = get("cache-control");
  const etagRaw = get("etag");
  const lastModifiedIso = parseHeaderIso(get("last-modified"));
  const clockSkewSeconds =
    dateIso !== null && Number.isFinite(receivedMs)
      ? Math.round((Date.parse(dateIso) - receivedMs) / 1000)
      : null;
  return {
    status: Number.isInteger(response?.status) ? response.status : null,
    date: dateIso,
    age_seconds: ageSeconds,
    cache_control:
      typeof cacheControlRaw === "string" && cacheControlRaw.trim()
        ? cacheControlRaw.trim().slice(0, 200)
        : null,
    etag:
      typeof etagRaw === "string" && etagRaw.trim()
        ? etagRaw.trim().slice(0, 200)
        : null,
    last_modified: lastModifiedIso,
    clock_skew_seconds: clockSkewSeconds,
    clock_skew:
      typeof clockSkewSeconds === "number" &&
      Math.abs(clockSkewSeconds) > CLOCK_SKEW_HEADER_SEC,
  };
}

export function sourceState(source, previous) {
  return {
    id: source.id,
    name: source.name,
    url: source.url,
    enabled: source.enabled,
    interval_minutes: source.interval_minutes,
    role: source.role ?? previous?.role ?? null,
    issuer: source.issuer ?? previous?.issuer ?? null,
    runtime_support:
      source.runtime_support ?? previous?.runtime_support ?? "supported",
    access_status:
      source.access_status ?? previous?.access_status ?? "public_api/feed",
    status: previous?.status || "idle",
    last_attempt_at: previous?.last_attempt_at || null,
    last_alarm_tick: Number.isSafeInteger(previous?.last_alarm_tick)
      ? previous.last_alarm_tick
      : null,
    last_success_at: previous?.last_success_at || null,
    last_error: previous?.last_error || null,
    event_count: previous?.event_count || 0,
    items_available: previous?.items_available ?? null,
    truncated: previous?.truncated ?? false,
    collection_duration_ms:
      typeof previous?.collection_duration_ms === "number"
        ? previous.collection_duration_ms
        : null,
    http_meta: previous?.http_meta ?? null,
  };
}
export async function collectSource(
  source,
  previous,
  {
    fetcher = fetch,
    parseRss,
    locations = [],
    now = () => new Date(),
    timeoutMs = TIMEOUT_MS,
  } = {},
) {
  const attemptDate = now();
  const attempt = attemptDate.toISOString();
  const attemptMs = attemptDate.getTime();
  const current = {
    ...sourceState(source, previous),
    last_attempt_at: attempt,
  };
  const controller = new AbortController();
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      const error = new Error("Timed out");
      error.name = "AbortError";
      reject(error);
    }, timeoutMs);
  });
  try {
    const work = (async () => {
      const isXml = XML_KINDS.has(source.kind);
      const response = await fetcher(source.url, {
        signal: controller.signal,
        redirect: "error",
        credentials: "omit",
        cache: "no-store",
        headers: {
          Accept: isXml
            ? "application/atom+xml, application/rss+xml, application/xml, text/xml"
            : "application/geo+json, application/json",
        },
      });
      const body = await readBounded(response);
      const receivedDate = now();
      const received = receivedDate.toISOString();
      const receivedMs = receivedDate.getTime();
      const durationMs = Math.max(0, Math.round(receivedMs - attemptMs));
      const httpMeta = extractHttpMeta(response, receivedMs);
      const parsed = isXml ? await parseRss(body) : JSON.parse(body);
      const available = isXml
        ? parsed.items_available
        : source.kind === "swpc"
          ? Array.isArray(parsed)
            ? parsed.length
            : -1
          : parsed.features?.length;
      if (!Number.isInteger(available) || available < 0)
        throw new Error("Invalid provider response.");
      const events =
        source.kind === "rss"
          ? normalizeRss(source, parsed.items, received)
          : isXml
            ? normalizeOfficialFeed(source, parsed.items, received, locations)
            : source.kind === "swpc"
              ? normalizeSwpc(source, parsed, received)
              : normalizeJson(source, parsed, received, locations);
      return {
        source: {
          ...current,
          status: "ok",
          last_success_at: received,
          last_error: null,
          event_count: events.length,
          items_available: available,
          truncated:
            available > MAX_SOURCE_ITEMS || Boolean(parsed?.pagination?.next),
          collection_duration_ms: durationMs,
          http_meta: httpMeta,
        },
        events,
        source_kind: source.kind,
      };
    })();
    return await Promise.race([work, deadline]);
  } catch (error) {
    const message =
      error?.name === "AbortError"
        ? "Provider request timed out."
        : /^Provider (returned HTTP \d+|response exceeded size limit|response has no body)\.$/.test(
              error?.message || "",
            )
          ? error.message
          : "Provider request or response failed.";
    return {
      source: {
        ...current,
        status: "error",
        last_error: message,
        collection_duration_ms: Math.max(
          0,
          Math.round(now().getTime() - attemptMs),
        ),
      },
      events: null,
    };
  } finally {
    clearTimeout(timer);
  }
}
export function retainEvents(existing, results, now, sources = null) {
  const cutoff = now.getTime() - RETAIN_MS;
  const byId = new Map();
  for (const item of existing) {
    if (
      item &&
      typeof item.id === "string" &&
      Date.parse(item.collected_at) >= cutoff
    )
      byId.set(item.id, item);
  }
  for (const result of results) {
    if (
      (result.source_kind === "nws" ||
        result.source_kind === "local_rss" ||
        result.source?.id === "notify_nyc") &&
      result.events
    ) {
      const seen = new Set(result.events.map((item) => item.id));
      for (const [id, item] of byId) {
        if (
          item.source_id === result.source.id &&
          !seen.has(id) &&
          item.awareness_lifecycle !== "expired"
        ) {
          byId.set(id, { ...item, awareness_lifecycle: "not_in_latest_fetch" });
        }
      }
    }
    for (const item of result.events || []) {
      const prior = byId.get(item.id);
      if (!prior) {
        byId.set(item.id, item);
        continue;
      }
      const priorFirstRaw = prior.first_seen_at || prior.collected_at;
      const priorFirstMs = Date.parse(priorFirstRaw || "");
      const itemFirstMs = Date.parse(item.first_seen_at || item.collected_at || "");
      const preservedFirstMs =
        Number.isFinite(priorFirstMs) &&
        (!Number.isFinite(itemFirstMs) || priorFirstMs <= itemFirstMs)
          ? priorFirstMs
          : itemFirstMs;
      const firstSeenIso = Number.isFinite(preservedFirstMs)
        ? new Date(preservedFirstMs).toISOString()
        : item.first_seen_at;
      const issuedMs = Date.parse(item.issued_at || "");
      const isNws = result.source_kind === "nws";
      const validDelay =
        isNws &&
        item.issued_at !== null &&
        Number.isFinite(issuedMs) &&
        Number.isFinite(preservedFirstMs) &&
        preservedFirstMs >= issuedMs;
      const delayMs = validDelay ? Math.round(preservedFirstMs - issuedMs) : null;
      const skewFlag =
        Boolean(item.timestamp_flags?.clock_skew) ||
        (Number.isFinite(issuedMs) &&
          Number.isFinite(preservedFirstMs) &&
          preservedFirstMs + 5000 < issuedMs);
      byId.set(item.id, {
        ...item,
        first_seen_at: firstSeenIso,
        issuance_to_first_seen_ms: delayMs,
        timestamp_flags: {
          unparseable_source_time: Boolean(
            item.timestamp_flags?.unparseable_source_time,
          ),
          clock_skew: skewFlag,
          issuance_delay_unknown: !validDelay || skewFlag,
        },
      });
    }
  }
  const ordered = [...byId.values()].sort((a, b) => {
    const priority = (item) =>
      item.awareness_lifecycle === "current" &&
      (sources === null ||
        sources.some(
          (source) =>
            source.id === item.source_id &&
            source.enabled !== false &&
            source.status === "ok" &&
            sourceFreshness(source, now.getTime()) === "ok",
        )) &&
      (!Number.isFinite(Date.parse(item.expires_at)) ||
        Date.parse(item.expires_at) > now.getTime())
        ? 1
        : 0;
    return (
      priority(b) - priority(a) ||
      (Date.parse(b.updated_at || b.published_at || b.collected_at) || 0) -
        (Date.parse(a.updated_at || a.published_at || a.collected_at) || 0)
    );
  });
  return {
    events: ordered.slice(0, MAX_EVENTS),
    dropped: Math.max(0, ordered.length - MAX_EVENTS),
  };
}

export function mergeEvents(existing, results, now) {
  return retainEvents(existing, results, now).events;
}

// Expiry is local clock-based information, independent of source availability.
export function markExpired(events, now) {
  return events.map((item) => {
    const expiry = Date.parse(item.expires_at);
    if (
      item.awareness_lifecycle &&
      item.awareness_lifecycle !== "expired" &&
      Number.isFinite(expiry) &&
      expiry <= now.getTime()
    ) {
      return { ...item, awareness_lifecycle: "expired" };
    }
    return item;
  });
}
