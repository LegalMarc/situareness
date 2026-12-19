// Normalized Part B adapters (SRC-01..SRC-50), canary quarantine, and gated collection.
import { safeUrl } from "./config.js";
import {
  coverageGap,
  freshnessStamps,
  getSource,
  partBSources,
} from "./registry.js";
import { classify, enforceGoldenRule, levelLabel } from "./taxonomy.js";

export const MAX_ADAPTER_ITEMS = 200;

export class CanaryError extends Error {
  constructor(selector, message) {
    super(message || `Canary check failed for selector: ${selector}`);
    this.name = "CanaryError";
    this.selector = selector;
  }
}

const str = (v, max = 2000) =>
  typeof v === "string" ? v.trim().slice(0, max) : null;

const iso = (v) => {
  if (v == null || v === "") return null;
  const d = new Date(typeof v === "number" && v < 1e11 ? v * 1000 : v);
  return Number.isFinite(d.getTime()) ? d.toISOString() : null;
};

const decodeEntities = (text) =>
  String(text || "")
    .replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, "$1")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;|&apos;/g, "'")
    .replace(/&amp;/g, "&");

const cleanText = (v) => {
  const s = str(v, 4000);
  if (!s) return null;
  return (
    decodeEntities(s)
      .replace(/<[^>]*>/g, " ")
      .replace(/\s+/g, " ")
      .trim() || null
  );
};

const num = (v) => {
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};

function normalizeSeverity(source, { framework, value, requestedLevel, corroborated = false } = {}) {
  const maxSeverityLevel = source.max_level ?? 3;
  if (framework) {
    return classify({
      framework,
      value,
      role: source.provenance_role,
      corroborated,
      maxSeverityLevel,
    });
  }
  return enforceGoldenRule({
    level: requestedLevel ?? source.default_level ?? 3,
    role: source.provenance_role,
    corroborated,
    maxSeverityLevel,
  });
}

function makeEvent(source, raw, nowIso, headers = null, startedAtMs = null, finishedAtMs = null) {
  const rawId = str(String(raw.id ?? raw.url ?? raw.title ?? ""), 500);
  if (!rawId) return null;
  const sev = normalizeSeverity(source, {
    framework: raw.framework,
    value: raw.framework_value,
    requestedLevel: raw.requested_level,
    corroborated: Boolean(raw.corroborated),
  });
  const stamps = freshnessStamps({
    event: {
      event_origin_at: raw.event_origin_at || raw.published_at,
      issued_at: raw.issued_at || raw.published_at,
      source_updated_at: raw.updated_at,
    },
    headers,
    fetchedAt: nowIso,
    firstSeenAt: raw.first_seen_at || nowIso,
    startedAtMs,
    finishedAtMs,
  });
  return {
    id: `${source.id}:${rawId}`,
    source_id: source.id,
    source_name: source.name,
    domain: source.domain,
    signal: raw.signal || source.signal,
    title: str(raw.title, 500) || source.name,
    summary: cleanText(raw.summary),
    url: safeUrl(raw.url || source.endpoint),
    published_at: iso(raw.published_at) || nowIso,
    updated_at: iso(raw.updated_at),
    collected_at: nowIso,
    expires_at: iso(raw.expires_at),
    status: raw.status || "actual",
    category: raw.category || source.domain_name || "general",
    provenance_role: source.provenance_role,
    severity_level: sev.level,
    severity_label: sev.label || levelLabel(sev.level),
    downgraded: sev.downgraded,
    downgrade_reason: sev.reason,
    official:
      source.provenance_role === "originator" ||
      source.provenance_role === "authorized_distributor",
    location_ids: Array.isArray(raw.location_ids) ? raw.location_ids : [],
    geometry: raw.geometry && typeof raw.geometry === "object" ? raw.geometry : null,
    lat: num(raw.lat),
    lon: num(raw.lon),
    freshness: stamps,
    meta: raw.meta && typeof raw.meta === "object" ? raw.meta : {},
    awareness_lifecycle: raw.awareness_lifecycle || "current",
  };
}

// ---- Pure-JS bounded RSS / Atom / CSV helpers --------------------------------

function tagText(xml, tag) {
  const re = new RegExp(`<${tag}(?:\\s[^>]*)?>([\\s\\S]*?)<\\/${tag}>`, "i");
  const m = xml.match(re);
  return m ? decodeEntities(m[1]).trim() : null;
}

function atomLink(xml) {
  const alt = xml.match(/<link[^>]*\brel=["']alternate["'][^>]*\bhref=["']([^"']+)["'][^>]*\/?>/i);
  if (alt) return alt[1];
  const any = xml.match(/<link[^>]*\bhref=["']([^"']+)["'][^>]*\/?>/i);
  if (any) return any[1];
  return tagText(xml, "link");
}

export function parseFeedXml(text) {
  const src = String(text || "");
  if (!/<(rss|feed|rdf:RDF|channel)\b/i.test(src)) {
    throw new Error("Invalid RSS/Atom XML payload.");
  }
  const items = [];
  const itemMatches = src.match(/<(item|entry)\b[\s\S]*?<\/\1>/gi) || [];
  for (const block of itemMatches.slice(0, MAX_ADAPTER_ITEMS)) {
    const title = cleanText(tagText(block, "title"));
    const link = str(atomLink(block), 2000);
    const id = str(tagText(block, "guid") || tagText(block, "id") || link || title, 1000);
    const summary = cleanText(
      tagText(block, "description") || tagText(block, "summary") || tagText(block, "content"),
    );
    const published_at =
      tagText(block, "pubDate") || tagText(block, "published") || tagText(block, "dc:date");
    const updated_at = tagText(block, "updated");
    if (id) items.push({ id, title, url: link, summary, published_at, updated_at });
  }
  return { items, items_available: itemMatches.length };
}

function parseCsvLines(text) {
  const lines = String(text || "")
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (lines.length < 2) return [];
  const splitRow = (line) => {
    const out = [];
    let cur = "";
    let inQuotes = false;
    for (let i = 0; i < line.length; i++) {
      const ch = line[i];
      if (ch === '"') {
        inQuotes = !inQuotes;
      } else if (ch === "," && !inQuotes) {
        out.push(cur.trim());
        cur = "";
      } else {
        cur += ch;
      }
    }
    out.push(cur.trim());
    return out;
  };
  const headers = splitRow(lines[0]).map((h) => h.toLowerCase());
  return lines.slice(1, MAX_ADAPTER_ITEMS + 1).map((line) => {
    const cols = splitRow(line);
    const row = {};
    headers.forEach((h, i) => {
      row[h] = cols[i] ?? "";
    });
    return row;
  });
}

const asJson = (payload) => {
  if (payload != null && typeof payload === "object") return payload;
  return JSON.parse(String(payload));
};

const pickArray = (obj, keys) => {
  if (Array.isArray(obj)) return obj;
  if (!obj || typeof obj !== "object") return [];
  for (const k of keys) {
    if (Array.isArray(obj[k])) return obj[k];
  }
  return [];
};

// ---- Parser implementations ---------------------------------------------------

const PARSERS = {
  camera_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["cameras", "features", "data", "items", "results"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((c, idx) => {
      const p = c?.properties || c;
      const coords = c?.geometry?.coordinates;
      const httpStatus = num(p.http_status ?? p.status_code);
      const timedOut = Boolean(p.timeout || p.timed_out || httpStatus === 404 || (httpStatus && httpStatus >= 500));
      return makeEvent(
        source,
        {
          id: p.id || p.camera_id || p.station_id || `cam-${idx}`,
          title: p.name || p.title || p.description || `${source.name} #${idx + 1}`,
          summary: p.status_text || (timedOut ? `Camera unreachable (${httpStatus || "timeout"})` : "Camera active"),
          url: p.image_url || p.jpeg_url || p.url || p.stream_url || source.endpoint,
          published_at: p.updated_at || p.timestamp || ctx.nowIso,
          lat: p.lat ?? p.latitude ?? coords?.[1],
          lon: p.lon ?? p.longitude ?? coords?.[0],
          geometry: c?.geometry,
          meta: {
            camera_id: p.id || p.camera_id || `cam-${idx}`,
            http_status: httpStatus,
            timeout: timedOut,
            image_url: safeUrl(p.image_url || p.jpeg_url || p.url),
          },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  image_listing(source, payload, ctx) {
    const html = String(payload || "");
    const matches = [...html.matchAll(/(?:href|src)=["']([^"']+\.(?:jpg|jpeg|png))["']/gi)];
    if (!matches.length) throw new Error("No camera images found in listing.");
    const base = safeUrl(source.endpoint);
    return matches.slice(0, MAX_ADAPTER_ITEMS).map((m, idx) => {
      const resolved = base ? new URL(m[1], base).href : m[1];
      return makeEvent(
        source,
        {
          id: `${m[1]}:${idx}`,
          title: `${source.name}: ${m[1].split("/").pop()}`,
          summary: "Live optical camera capture",
          url: resolved,
          published_at: ctx.nowIso,
          meta: { image_url: safeUrl(resolved) },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  image_static(source, payload, ctx) {
    const ok = payload != null && (typeof payload === "string" ? payload.length > 0 : true);
    if (!ok) throw new Error("Empty static image response.");
    return [
      makeEvent(
        source,
        {
          id: "latest",
          title: `${source.name} Snapshot`,
          summary: "Static buoy camera image available",
          url: source.endpoint,
          published_at: ctx.nowIso,
          meta: { image_url: safeUrl(source.endpoint) },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ].filter(Boolean);
  },

  feed(source, payload, ctx) {
    let items = [];
    if (typeof payload === "string") {
      const trimmed = payload.trim();
      if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
        const data = JSON.parse(trimmed);
        items = pickArray(data, ["items", "entries", "alerts", "results"]);
      } else if (/<(rss|feed|rdf:RDF|channel)\b/i.test(trimmed)) {
        items = parseFeedXml(trimmed).items;
      } else if (trimmed.includes(",") && trimmed.includes("\n")) {
        items = parseCsvLines(trimmed).map((r, i) => ({
          id: r.id || r.symbol || r.halt_date || `row-${i}`,
          title: r.title || r.issue_name || r.symbol || `${source.name} row ${i + 1}`,
          summary: r.reason_code || r.summary || r.description || JSON.stringify(r),
          published_at: r.halt_date || r.published_at || r.date,
          raw: r,
        }));
      } else {
        throw new Error("Unrecognized feed format.");
      }
    } else if (payload && typeof payload === "object") {
      items = pickArray(payload, ["items", "entries", "alerts", "results"]);
    }
    return items.slice(0, MAX_ADAPTER_ITEMS).map((item, idx) => {
      const title = item.title || item.headline || `${source.name} #${idx + 1}`;
      const text = `${title} ${item.summary || ""}`;
      const isRule712 = /rule\s*7\.12|market[- ]wide circuit breaker|level\s*[123]\s*halt/i.test(text);
      const isNtas = source.id === "SRC-29";
      const isOob = source.id === "SRC-09" || source.id === "SRC-14";
      return makeEvent(
        source,
        {
          id: item.id || item.url || `${idx}`,
          title,
          summary: item.summary || item.description,
          url: item.url || item.link || source.endpoint,
          published_at: item.published_at || item.pubDate || item.issued_at,
          updated_at: item.updated_at || item.updated,
          framework: isNtas ? "ntas" : isRule712 ? "nyse_7_12" : undefined,
          framework_value: isNtas ? text : isRule712 ? (text.match(/20|13|7/)?.[0] ?? 7) : undefined,
          requested_level: isOob ? 2 : source.default_level,
          meta: {
            rule_712: isRule712,
            oob_patch: isOob,
            raw: item.raw,
          },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  nvd_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["vulnerabilities", "cves"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((entry) => {
      const cve = entry.cve || entry;
      const metrics = cve.metrics || {};
      const cvss =
        num(metrics.cvssMetricV31?.[0]?.cvssData?.baseScore) ??
        num(metrics.cvssMetricV30?.[0]?.cvssData?.baseScore) ??
        num(metrics.cvssMetricV40?.[0]?.cvssData?.baseScore) ??
        num(cve.cvss);
      const desc = cve.descriptions?.find((d) => d.lang === "en")?.value || cve.description;
      return makeEvent(
        source,
        {
          id: cve.id,
          title: `${cve.id}${cvss != null ? ` (CVSS ${cvss})` : ""}`,
          summary: desc,
          url: `https://nvd.nist.gov/vuln/detail/${cve.id}`,
          published_at: cve.published,
          updated_at: cve.lastModified,
          requested_level: cvss != null && cvss >= 9.8 ? 2 : 3,
          meta: { cvss, critical_9_8: cvss != null && cvss >= 9.8 },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  epss_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["data"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((row) => {
      const epss = num(row.epss);
      return makeEvent(
        source,
        {
          id: row.cve,
          title: `EPSS ${row.cve}: ${epss != null ? (epss * 100).toFixed(1) + "%" : "n/a"}`,
          summary: `Percentile: ${row.percentile ?? "n/a"}`,
          published_at: row.date || ctx.nowIso,
          requested_level: epss != null && epss > 0.7 ? 2 : 3,
          meta: { cve: row.cve, epss, percentile: num(row.percentile) },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  infocon_json(source, payload, ctx) {
    let status = null;
    if (typeof payload === "string") {
      const t = payload.trim();
      if (t.startsWith("{")) status = asJson(t).status;
      else if (t.includes("<")) status = tagText(t, "status");
      else status = t;
    } else {
      status = asJson(payload).status;
    }
    const norm = (str(status, 40) || "").toLowerCase();
    if (!["green", "yellow", "orange", "red"].includes(norm)) {
      throw new Error("Invalid SANS InfoCon status.");
    }
    return [
      makeEvent(
        source,
        {
          id: `infocon-${norm}`,
          title: `SANS ISC InfoCon: ${norm.toUpperCase()}`,
          summary: `Current Internet Storm Center InfoCon level is ${norm}.`,
          published_at: ctx.nowIso,
          requested_level: norm === "green" ? 3 : 2,
          meta: { infocon: norm },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ].filter(Boolean);
  },

  cloudflare_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data?.result || data, ["annotations", "outages", "events"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((item, idx) => {
      const dropPct = num(item.drop_pct ?? item.outage_pct ?? item.traffic_drop_pct);
      return makeEvent(
        source,
        {
          id: item.id || `cf-${idx}`,
          title: item.description || item.title || `Cloudflare Radar Outage #${idx + 1}`,
          summary: item.outage?.outageCause || item.summary || `Drop: ${dropPct ?? "unknown"}%`,
          published_at: item.startDate || item.published_at || ctx.nowIso,
          updated_at: item.endDate,
          requested_level: dropPct != null && dropPct > 30 ? 2 : 3,
          meta: { drop_pct: dropPct, locations: item.locations, asns: item.asns },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  ioda_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["data", "alerts", "outages"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((item, idx) => {
      const dropPct = num(item.drop_pct ?? item.pct_drop ?? item.level_drop);
      return makeEvent(
        source,
        {
          id: item.id || `${item.entity?.code || "ioda"}-${idx}`,
          title: `IODA Outage: ${item.entity?.name || item.title || idx}`,
          summary: item.condition || item.summary || `Score: ${item.value ?? "n/a"}`,
          published_at: item.time || item.published_at || ctx.nowIso,
          requested_level: dropPct != null && dropPct > 30 ? 2 : 3,
          meta: { drop_pct: dropPct, entity: item.entity },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  ws_frames(source, payload, ctx) {
    let frames = [];
    if (typeof payload === "string") {
      const trimmed = payload.trim();
      if (trimmed.startsWith("[")) frames = JSON.parse(trimmed);
      else {
        frames = trimmed
          .split(/\r?\n/)
          .filter(Boolean)
          .map((line) => JSON.parse(line));
      }
    } else if (Array.isArray(payload)) {
      frames = payload;
    } else if (payload && typeof payload === "object") {
      frames = [payload];
    }
    return frames.slice(0, MAX_ADAPTER_ITEMS).map((frame, idx) => {
      const d = frame.data || frame.Message?.PositionReport || frame;
      const mmsi = frame.MetaData?.MMSI || d.UserID;
      return makeEvent(
        source,
        {
          id: frame.id || d.id || mmsi || `${source.id}-${idx}`,
          title: frame.type ? `${source.name}: ${frame.type}` : `${source.name} frame #${idx + 1}`,
          summary: d.summary || (mmsi ? `MMSI ${mmsi}` : JSON.stringify(d).slice(0, 200)),
          published_at: d.timestamp || frame.timestamp || ctx.nowIso,
          lat: d.Latitude ?? d.lat,
          lon: d.Longitude ?? d.lon,
          meta: { frame_type: frame.type || frame.MessageType, mmsi },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  hyperscaler_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["current", "archive", "incidents", "events", "issues"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((item, idx) =>
      makeEvent(
        source,
        {
          id: item.id || item.guid || `${item.service_name || "cloud"}-${idx}`,
          title: item.summary || item.title || item.service_name || `${source.name} #${idx + 1}`,
          summary: item.description || item.most_recent_update?.text || item.status,
          published_at: item.date || item.begin || item.created || ctx.nowIso,
          updated_at: item.modified || item.end,
          requested_level: 2,
          meta: { service: item.service_name, status: item.status },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ).filter(Boolean);
  },

  statuspage(source, payload, ctx) {
    const data = asJson(payload);
    const incidents = pickArray(data, ["incidents"]);
    if (incidents.length) {
      return incidents.slice(0, MAX_ADAPTER_ITEMS).map((inc) =>
        makeEvent(
          source,
          {
            id: inc.id,
            title: inc.name || `${source.name} Incident`,
            summary: inc.incident_updates?.[0]?.body || inc.status,
            url: inc.shortlink || source.endpoint,
            published_at: inc.created_at || ctx.nowIso,
            updated_at: inc.updated_at,
            requested_level: inc.impact === "critical" || inc.impact === "major" ? 2 : 3,
            meta: { indicator: inc.impact, status: inc.status },
          },
          ctx.nowIso,
          ctx.headers,
        ),
      ).filter(Boolean);
    }
    const indicator = data.status?.indicator || "none";
    return [
      makeEvent(
        source,
        {
          id: `status-${indicator}`,
          title: `${data.page?.name || source.name}: ${data.status?.description || indicator}`,
          summary: `Indicator: ${indicator}`,
          url: data.page?.url || source.endpoint,
          published_at: data.page?.updated_at || ctx.nowIso,
          requested_level: indicator === "none" ? 3 : 2,
          meta: { indicator },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ].filter(Boolean);
  },

  html_scrape(source, payload, ctx) {
    const raw = String(payload || "");
    if (source.id === "SRC-25") {
      // Fedwire / ACH service status canary: must match expected service status markers.
      if (!/(serviceStatus|Fedwire|FedACH|National Settlement Service)/i.test(raw)) {
        throw new CanaryError("serviceStatus / Fedwire", "Fedwire HTML canary selector missing.");
      }
      const degraded = /(disruption|degraded|outage|intermittent|delayed)/i.test(raw);
      const durMatch = raw.match(/(\d+)\s*(?:min|minute|minutes|m)\b/i);
      const durationMinutes = durMatch ? Number(durMatch[1]) : degraded ? 35 : 0;
      return [
        makeEvent(
          source,
          {
            id: degraded ? "fedwire-disruption" : "fedwire-normal",
            title: degraded ? "Fedwire / ACH Service Disruption" : "Fedwire / ACH Normal",
            summary: cleanText(raw).slice(0, 300),
            published_at: ctx.nowIso,
            requested_level: degraded ? 2 : 3,
            meta: { degraded, duration_minutes: durationMinutes },
          },
          ctx.nowIso,
          ctx.headers,
        ),
      ].filter(Boolean);
    }
    if (source.id === "SRC-31") {
      // USCG MARSEC canary
      const m = raw.match(/MARSEC\s*(?:Level\s*)?([123])/i);
      if (!m && !/marsec-level/i.test(raw)) {
        throw new CanaryError("marsec-level / MARSEC", "USCG MARSEC HTML canary selector missing.");
      }
      const levelNum = m ? Number(m[1]) : Number(raw.match(/marsec-level[^>]*>([123])/i)?.[1] || 1);
      return [
        makeEvent(
          source,
          {
            id: `marsec-${levelNum}`,
            title: `USCG MARSEC Level ${levelNum}`,
            summary: `Maritime Security Level ${levelNum}`,
            published_at: ctx.nowIso,
            framework: "marsec",
            framework_value: levelNum,
            meta: { marsec_level: levelNum },
          },
          ctx.nowIso,
          ctx.headers,
        ),
      ].filter(Boolean);
    }
    if (source.id === "SRC-36") {
      // Private DEFCON estimator canary (strictly osint_estimate, L3 max)
      const m = raw.match(/DEFCON\s*([1-5])/i);
      if (!m && !/defcon-level/i.test(raw)) {
        throw new CanaryError("defcon-level / DEFCON", "DEFCON HTML canary selector missing.");
      }
      const defcon = m ? Number(m[1]) : 5;
      return [
        makeEvent(
          source,
          {
            id: `defcon-${defcon}`,
            title: `OSINT DEFCON Estimator: ${defcon}`,
            summary: "Unverified open-source estimate; barred from L1/L2.",
            published_at: ctx.nowIso,
            requested_level: 3,
            meta: { defcon },
          },
          ctx.nowIso,
          ctx.headers,
        ),
      ].filter(Boolean);
    }
    throw new CanaryError("unknown_html_source", `No HTML scraper configured for ${source.id}`);
  },

  fdic_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["data", "failures"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((row, idx) => {
      const d = row.data || row;
      return makeEvent(
        source,
        {
          id: d.CERT || d.ID || `fdic-${idx}`,
          title: `FDIC Bank Failure: ${d.INSTNAME || d.NAME || "Institution"}`,
          summary: `${d.CITY || ""}, ${d.ST || ""} (Fail date: ${d.FAILDATE || "unknown"})`,
          published_at: d.FAILDATE || ctx.nowIso,
          requested_level: 2,
          meta: { cert: d.CERT, state: d.ST, fail_date: d.FAILDATE },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  eia_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data?.response || data, ["data", "series"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((row, idx) =>
      makeEvent(
        source,
        {
          id: row.id || `${row.period || "eia"}-${idx}`,
          title: row.seriesDescription || row.title || `EIA Energy Update (${row.period || idx})`,
          summary: `Value: ${row.value ?? "n/a"} ${row.units || ""}`.trim(),
          published_at: row.period || ctx.nowIso,
          meta: { value: num(row.value), period: row.period },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ).filter(Boolean);
  },

  notam_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["items", "notamList", "features"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((item, idx) => {
      const p = item.properties?.coreNOTAMData?.notam || item.properties || item;
      return makeEvent(
        source,
        {
          id: p.id || p.number || `notam-${idx}`,
          title: `FAA NOTAM ${p.number || ""} (${p.location || p.affectedFIR || ""})`.trim(),
          summary: p.text || p.traditionalMessageFrom4thWord || p.summary,
          published_at: p.issued || p.effectiveStart || ctx.nowIso,
          expires_at: p.effectiveEnd,
          requested_level: 2,
          meta: { location: p.location, classification: p.classification },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  adsb_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["ac", "aircraft", "states"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((ac, idx) =>
      makeEvent(
        source,
        {
          id: ac.hex || ac.icao24 || `ac-${idx}`,
          title: `ADS-B Squawk ${ac.squawk || "unknown"}: ${(ac.flight || ac.hex || "").trim()}`,
          summary: `Alt: ${ac.alt_baro ?? "n/a"} ft, GS: ${ac.gs ?? "n/a"} kt`,
          published_at: ctx.nowIso,
          lat: ac.lat,
          lon: ac.lon,
          meta: { hex: ac.hex, squawk: ac.squawk, emergency: ["7700", "7600", "7500"].includes(String(ac.squawk)) },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ).filter(Boolean);
  },

  polymarket_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["data", "markets"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((m, idx) =>
      makeEvent(
        source,
        {
          id: m.condition_id || m.id || `poly-${idx}`,
          title: m.question || m.title || `Polymarket Tail-Risk #${idx + 1}`,
          summary: `Volume: ${m.volume ?? "n/a"}`,
          published_at: m.end_date_iso || ctx.nowIso,
          requested_level: 3,
          meta: { outcomePrices: m.outcomePrices, volume: num(m.volume) },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ).filter(Boolean);
  },

  socrata(source, payload, ctx) {
    const list = pickArray(asJson(payload), ["data", "rows", "results"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((row, idx) => {
      const desc = row.incident_type || row.call_type || row.description || row.key_plot_id || "";
      const isVegFire = /vegetation\s*fire|brush\s*fire|wildfire/i.test(String(desc));
      return makeEvent(
        source,
        {
          id: row.id || row.incident_id || row.cad_number || row.key_plot_id || `soc-${idx}`,
          title: desc ? `${source.name}: ${desc}` : `${source.name} #${idx + 1}`,
          summary: row.address || row.location || row.jurisdiction || JSON.stringify(row).slice(0, 200),
          published_at: row.call_datetime || row.date_start || row.timestamp || ctx.nowIso,
          lat: row.latitude ?? row.lat,
          lon: row.longitude ?? row.lon,
          meta: { vegetation_fire: isVegFire, incident_type: desc },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  openfda(source, payload, ctx) {
    const list = pickArray(asJson(payload), ["results"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((r, idx) =>
      makeEvent(
        source,
        {
          id: r.recall_number || r.event_id || `fda-${idx}`,
          title: `openFDA ${r.classification || ""} Recall: ${(r.product_description || "").slice(0, 80)}`.trim(),
          summary: r.reason_for_recall,
          published_at: r.recall_initiation_date || r.report_date || ctx.nowIso,
          requested_level: /class\s*i\b/i.test(String(r.classification)) ? 2 : 3,
          meta: { classification: r.classification, state: r.state },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ).filter(Boolean);
  },

  who_json(source, payload, ctx) {
    if (typeof payload === "string" && payload.trim().startsWith("<")) {
      return PARSERS.feed(source, payload, ctx);
    }
    const list = pickArray(asJson(payload), ["value", "items", "results"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((item, idx) =>
      makeEvent(
        source,
        {
          id: item.Id || item.UrlName || `who-${idx}`,
          title: item.Title || item.title || `WHO DON #${idx + 1}`,
          summary: item.Summary || item.Overview,
          url: item.UrlName ? `https://www.who.int/emergencies/disease-outbreak-news/item/${item.UrlName}` : source.endpoint,
          published_at: item.PublicationDate || ctx.nowIso,
          framework: "who",
          framework_value: `${item.Title || ""} ${item.Summary || ""}`,
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ).filter(Boolean);
  },

  arcgis(source, payload, ctx) {
    const list = pickArray(asJson(payload), ["features"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((f, idx) => {
      const p = f.attributes || f.properties || {};
      return makeEvent(
        source,
        {
          id: f.id || p.OBJECTID || p.GlobalID || `arc-${idx}`,
          title: p.title || p.ADVISORY || p.NAME || `${source.name} #${idx + 1}`,
          summary: p.description || p.STATUS || p.COMMENTS,
          published_at: p.issued_at || p.START_DATE || ctx.nowIso,
          expires_at: p.END_DATE,
          geometry: f.geometry,
          requested_level: 2,
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  aprs_lines(source, payload, ctx) {
    const lines = String(payload || "")
      .split(/\r?\n/)
      .map((l) => l.trim())
      .filter((l) => l && !l.startsWith("#"));
    return lines.slice(0, MAX_ADAPTER_ITEMS).map((line, idx) => {
      const callsign = line.split(">")[0] || `aprs-${idx}`;
      return makeEvent(
        source,
        {
          id: `${callsign}-${idx}`,
          title: `CWOP/APRS ${callsign}`,
          summary: line.slice(0, 200),
          published_at: ctx.nowIso,
          meta: { callsign },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  safecast_json(source, payload, ctx) {
    const list = pickArray(asJson(payload), ["measurements", "data"]);
    return list.slice(0, MAX_ADAPTER_ITEMS).map((m, idx) =>
      makeEvent(
        source,
        {
          id: m.id || `safe-${idx}`,
          title: `Safecast: ${m.value ?? "n/a"} ${m.unit || "cpm"}`,
          summary: `Location: ${m.location_name || `${m.latitude}, ${m.longitude}`}`,
          published_at: m.captured_at || ctx.nowIso,
          lat: m.latitude,
          lon: m.longitude,
          requested_level: 3,
          meta: { value: num(m.value), unit: m.unit },
        },
        ctx.nowIso,
        ctx.headers,
      ),
    ).filter(Boolean);
  },

  emsc_ws(source, payload, ctx) {
    const data = asJson(payload);
    const list = data.features
      ? data.features
      : data.data
        ? [data.data]
        : Array.isArray(data)
          ? data
          : [data];
    return list.slice(0, MAX_ADAPTER_ITEMS).map((f, idx) => {
      const p = f.properties || f;
      const coords = f.geometry?.coordinates;
      const mag = num(p.mag ?? p.magnitude);
      return makeEvent(
        source,
        {
          id: f.id || p.unid || p.source_id || `emsc-${idx}`,
          title: p.flynn_region ? `M${mag ?? "?"} ${p.flynn_region}` : p.title || `${source.name} #${idx + 1}`,
          summary: `Depth: ${p.depth ?? coords?.[2] ?? "n/a"} km`,
          published_at: p.time || ctx.nowIso,
          updated_at: p.lastupdate,
          lat: p.lat ?? coords?.[1],
          lon: p.lon ?? coords?.[0],
          geometry: f.geometry,
          requested_level: mag != null && mag >= 5.5 ? 2 : 3,
          meta: { magnitude: mag },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },

  generic_json(source, payload, ctx) {
    const data = asJson(payload);
    const list = pickArray(data, ["events", "items", "features", "incidents", "data", "alerts", "results"]);
    const rows = list.length ? list : [data];
    return rows.slice(0, MAX_ADAPTER_ITEMS).map((item, idx) => {
      const p = item?.properties || item;
      const desc = `${p.title || ""} ${p.type || ""} ${p.description || ""} ${p.summary || ""}`;
      const isVegFire = /vegetation\s*fire|wildfire/i.test(desc);
      const isRoadFlooded = /road\s*flooded|flooded\s*road/i.test(desc);
      return makeEvent(
        source,
        {
          id: p.id || item.id || `${source.id}-${idx}`,
          title: p.title || p.name || p.headline || `${source.name} #${idx + 1}`,
          summary: p.summary || p.description || p.message,
          url: p.url || source.endpoint,
          published_at: p.published_at || p.timestamp || p.created_at || ctx.nowIso,
          updated_at: p.updated_at,
          lat: p.lat ?? p.latitude ?? item?.geometry?.coordinates?.[1],
          lon: p.lon ?? p.longitude ?? item?.geometry?.coordinates?.[0],
          geometry: item?.geometry,
          meta: {
            vegetation_fire: isVegFire,
            road_flooded: isRoadFlooded,
            count: num(p.count ?? p.reports),
            distance_miles: num(p.distance_miles),
          },
        },
        ctx.nowIso,
        ctx.headers,
      );
    }).filter(Boolean);
  },
};

export function getAdapter(sourceOrId) {
  const source = typeof sourceOrId === "string" ? getSource(sourceOrId) : sourceOrId;
  if (!source) return null;
  const parserFn = PARSERS[source.parser];
  if (!parserFn) return null;
  return {
    source,
    parser: source.parser,
    parse: (payload, opts = {}) =>
      parserFn(source, payload, {
        nowIso: opts.nowIso || new Date().toISOString(),
        headers: opts.headers || null,
      }),
  };
}

export function listPartBAdapters() {
  return partBSources().map((s) => ({
    id: s.id,
    parser: s.parser,
    supported: Boolean(PARSERS[s.parser]),
  }));
}

export function parseSourcePayload(sourceOrId, payload, opts = {}) {
  const adapter = getAdapter(sourceOrId);
  if (!adapter) {
    throw new Error(`No adapter registered for ${typeof sourceOrId === "string" ? sourceOrId : sourceOrId?.id}`);
  }
  return adapter.parse(payload, opts);
}

// ---- Canary quarantine state machine -----------------------------------------

export function evaluateCanaryResult({ previous = {}, events = null, canaryError = null, nowIso = new Date().toISOString() }) {
  const priorSnapshot = Array.isArray(previous.stale_snapshot) ? previous.stale_snapshot : [];
  if (!canaryError) {
    return {
      consecutive_canary_failures: 0,
      quarantined: false,
      broken_selector: null,
      bar_zero_alerts_comfort: false,
      ha_plane2_eligible: true,
      stale_snapshot: Array.isArray(events) ? events : priorSnapshot,
      last_canary_ok_at: nowIso,
    };
  }
  const failures = (Number.isInteger(previous.consecutive_canary_failures) ? previous.consecutive_canary_failures : 0) + 1;
  const quarantined = failures >= 2;
  const staleSnapshot = priorSnapshot.map((e) => ({
    ...e,
    awareness_lifecycle: "stale",
    stale: true,
  }));
  return {
    consecutive_canary_failures: failures,
    quarantined,
    broken_selector: canaryError.selector || "unknown",
    bar_zero_alerts_comfort: quarantined,
    ha_plane2_eligible: !quarantined,
    stale_snapshot: staleSnapshot,
    last_canary_error_at: nowIso,
  };
}

// ---- Gated Part B collector --------------------------------------------------

export async function collectPartBSource(
  sourceOrId,
  previous = null,
  {
    fetcher = fetch,
    access = {},
    now = () => new Date(),
    timeoutMs = 12_000,
  } = {},
) {
  const source = typeof sourceOrId === "string" ? getSource(sourceOrId) : sourceOrId;
  if (!source) throw new Error("Unknown Part B source.");
  const nowDate = now();
  const nowIso = nowDate.toISOString();
  const gap = coverageGap(source, access);
  if (gap) {
    return {
      source: {
        id: source.id,
        name: source.name,
        status: "gated",
        coverage_gap: gap,
        last_attempt_at: nowIso,
        last_error: null,
        quarantined: Boolean(previous?.quarantined),
        consecutive_canary_failures: previous?.consecutive_canary_failures || 0,
        broken_selector: previous?.broken_selector || null,
        stale_snapshot: previous?.stale_snapshot || [],
      },
      events: null,
      gated: true,
      gap,
    };
  }

  const endpoint = access.endpoints?.[source.id] || source.endpoint;
  const controller = new AbortController();
  let timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      const err = new Error("Timed out");
      err.name = "AbortError";
      reject(err);
    }, timeoutMs);
  });

  try {
    const startedAtMs = Date.now();
    const response = await Promise.race([
      fetcher(endpoint, {
        signal: controller.signal,
        redirect: "error",
        credentials: "omit",
        cache: "no-store",
      }),
      deadline,
    ]);
    if (!response.ok) {
      throw new Error(`Provider returned HTTP ${response.status}.`);
    }
    const body = await response.text();
    const finishedAtMs = Date.now();
    const events = parseSourcePayload(source, body, {
      nowIso,
      headers: response.headers,
      startedAtMs,
      finishedAtMs,
    });
    const canary = source.requires_canary
      ? evaluateCanaryResult({ previous: previous || {}, events, nowIso })
      : {
          consecutive_canary_failures: 0,
          quarantined: false,
          broken_selector: null,
          bar_zero_alerts_comfort: false,
          ha_plane2_eligible: true,
          stale_snapshot: events,
        };
    return {
      source: {
        id: source.id,
        name: source.name,
        status: "ok",
        coverage_gap: null,
        last_attempt_at: nowIso,
        last_success_at: nowIso,
        last_error: null,
        event_count: events.length,
        ...canary,
      },
      events,
      gated: false,
      gap: null,
    };
  } catch (error) {
    if (error instanceof CanaryError) {
      const canary = evaluateCanaryResult({
        previous: previous || {},
        canaryError: error,
        nowIso,
      });
      return {
        source: {
          id: source.id,
          name: source.name,
          status: canary.quarantined ? "PARSER_BROKEN" : "canary_warn",
          coverage_gap: null,
          last_attempt_at: nowIso,
          last_error: error.message,
          ...canary,
        },
        events: canary.stale_snapshot,
        gated: false,
        gap: null,
      };
    }
    return {
      source: {
        id: source.id,
        name: source.name,
        status: "error",
        coverage_gap: null,
        last_attempt_at: nowIso,
        last_error: error?.name === "AbortError" ? "Provider request timed out." : error?.message || "Collection failed.",
        quarantined: Boolean(previous?.quarantined),
        consecutive_canary_failures: previous?.consecutive_canary_failures || 0,
        broken_selector: previous?.broken_selector || null,
        stale_snapshot: previous?.stale_snapshot || [],
      },
      events: null,
      gated: false,
      gap: null,
    };
  } finally {
    clearTimeout(timer);
  }
}
