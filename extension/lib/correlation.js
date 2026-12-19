// Deterministic 5-rule signal correlation engine (APP-005 mirror).
// Pure functions; no DOM, no network.
import { levelLabel } from "./taxonomy.js";

const INFOCON_ELEVATED = new Set(["yellow", "orange", "red"]);

const isRecent = (item, nowMs, windowMs) => {
  if (!windowMs) return true;
  const ts = Date.parse(item?.published_at || item?.collected_at || "");
  return !Number.isFinite(ts) || nowMs - ts <= windowMs;
};

function normalizeInputs(input = {}) {
  const events = Array.isArray(input.events) ? input.events : [];
  const signals = input.signals && typeof input.signals === "object" ? input.signals : {};
  const nowMs = Number.isFinite(input.nowMs) ? input.nowMs : Date.now();
  const windowMs = Number.isFinite(input.windowMs) ? input.windowMs : 6 * 60 * 60 * 1000;
  const activeEvents = events.filter(
    (e) =>
      e &&
      e.awareness_lifecycle !== "expired" &&
      e.awareness_lifecycle !== "stale" &&
      e.status !== "cancelled" &&
      isRecent(e, nowMs, windowMs),
  );
  return { events: activeEvents, signals, nowMs };
}

export function evaluateRule1RegionalBlackout({ events, signals }) {
  const kubraPct = Number.isFinite(signals.kubra_outage_pct)
    ? signals.kubra_outage_pct
    : Math.max(
        0,
        ...events
          .filter((e) => e.signal === "kubra_outage" || e.source_id === "kubra")
          .map((e) => Number(e.meta?.outage_pct ?? e.outage_pct ?? 0)),
      );
  const kubraHit = kubraPct > 15;

  const netDrops = events.filter(
    (e) =>
      (e.source_id === "SRC-16" || e.source_id === "SRC-17" || e.signal === "internet_drop") &&
      Number(e.meta?.drop_pct) > 30,
  );
  const netSignalHit =
    Number(signals.cloudflare_drop_pct) > 30 || Number(signals.ioda_drop_pct) > 30;
  const internetHit = netDrops.length > 0 || netSignalHit;

  const failedCams = events.filter(
    (e) =>
      (e.source_id === "SRC-06" || e.signal === "camera") &&
      (e.meta?.http_status === 404 || e.meta?.timeout === true),
  );
  const camFailCount = Math.max(
    failedCams.length,
    Number.isInteger(signals.dot_camera_failures) ? signals.dot_camera_failures : 0,
  );
  const cameraHit = camFailCount >= 2;

  if (!(kubraHit && internetHit && cameraHit)) return null;
  return {
    rule_id: "RULE_1_REGIONAL_BLACKOUT",
    name: "Regional Blackout",
    level: 2,
    label: levelLabel(2),
    corroborated: true,
    bypass_cooldown: false,
    pin_camera_ids: [],
    evidence: [
      `Kubra county outage ${kubraPct}% (>15%)`,
      `Internet drop >30% (${netDrops.length ? netDrops.map((e) => e.source_id).join(",") : "signal"})`,
      `${camFailCount} DOT 511 cameras HTTP 404/timeout (>=2)`,
    ],
  };
}

export function evaluateRule2UnwarnedWildfire({ events, signals }) {
  const hotspots = events.filter(
    (e) =>
      (e.signal === "fire_hotspot" || e.signal === "firms_hotspot") &&
      Number(e.meta?.distance_miles) < 15,
  );
  const hotspotHit =
    hotspots.length > 0 ||
    (Number.isFinite(signals.hotspot_distance_mi) && signals.hotspot_distance_mi < 15);

  const vegFires = events.filter(
    (e) =>
      (e.source_id === "SRC-38" || e.source_id === "SRC-39" || e.signal === "vegetation_fire") &&
      (e.meta?.vegetation_fire === true || /vegetation\s*fire/i.test(`${e.title} ${e.summary || ""}`)),
  );
  const vegHit = vegFires.length > 0 || signals.vegetation_fire === true;

  const cams = events.filter(
    (e) =>
      (e.source_id === "SRC-01" || e.source_id === "SRC-02") &&
      (e.meta?.distance_miles == null || Number(e.meta.distance_miles) <= 25),
  );
  const camHit = cams.length > 0 || (Array.isArray(signals.nearby_fire_cameras) && signals.nearby_fire_cameras.length > 0);

  if (!(hotspotHit && vegHit && camHit)) return null;
  const pinIds = [
    ...cams.map((c) => c.meta?.camera_id || c.id),
    ...(signals.nearby_fire_cameras || []),
  ];
  return {
    rule_id: "RULE_2_UNWARNED_WILDFIRE_PROXIMITY",
    name: "Unwarned Wildfire Proximity",
    level: 2,
    label: levelLabel(2),
    corroborated: true,
    bypass_cooldown: false,
    pin_camera_ids: [...new Set(pinIds)],
    evidence: [
      "NASA FIRMS/GOES hotspot <15 mi",
      "PulsePoint/Open 911 Vegetation Fire",
      `Nearby fire camera (${pinIds.length || 1})`,
    ],
  };
}

export function evaluateRule3SevereCyber({ events, signals }) {
  const oobPatches = events.filter(
    (e) =>
      e.source_id === "SRC-09" ||
      e.source_id === "SRC-14" ||
      e.signal === "cyber_oob_patch" ||
      e.meta?.oob_patch === true,
  );
  const patchHit = oobPatches.length > 0 || signals.cyber_oob_patch === true;

  const highEpss = events.filter(
    (e) => (e.source_id === "SRC-11" || e.signal === "epss") && Number(e.meta?.epss) > 0.7,
  );
  const infoconHit = events.some(
    (e) =>
      (e.source_id === "SRC-12" || e.signal === "infocon") &&
      INFOCON_ELEVATED.has(String(e.meta?.infocon || "").toLowerCase()),
  );
  const signalPrecursor =
    Number(signals.epss) > 0.7 ||
    INFOCON_ELEVATED.has(String(signals.infocon || "").toLowerCase());

  if (!(patchHit && (highEpss.length > 0 || infoconHit || signalPrecursor))) return null;
  return {
    rule_id: "RULE_3_SEVERE_CYBER_PRECURSOR",
    name: "Severe Cyber Precursor",
    level: 2,
    label: levelLabel(2),
    corroborated: true,
    bypass_cooldown: false,
    pin_camera_ids: [],
    evidence: [
      "CISA ED / Vendor PSIRT OOB SOHO/OS patch",
      highEpss.length || Number(signals.epss) > 0.7 ? "EPSS >0.70" : "SANS InfoCon >= Yellow",
    ],
  };
}

export function evaluateRule4ConfirmedFlashFlood({ events, signals }) {
  const nwsFfw = events.some(
    (e) =>
      (e.source_id === "nws" || e.signal === "nws") &&
      /flash\s*flood\s*warning/i.test(`${e.title} ${e.summary || ""}`),
  );
  const ffwHit = nwsFfw || signals.nws_flash_flood_warning === true;

  const streamHit =
    events.some(
      (e) =>
        e.signal === "usgs_streamgage" &&
        (e.meta?.flood_stage_reached === true ||
          (Number.isFinite(e.meta?.gage_height) &&
            Number.isFinite(e.meta?.flood_stage) &&
            e.meta.gage_height >= e.meta.flood_stage)),
    ) || signals.usgs_flood_stage_reached === true;

  const wazeFloodEvents = events.filter(
    (e) =>
      (e.source_id === "SRC-41" || e.signal === "road_flooded") &&
      (e.meta?.road_flooded !== false) &&
      (e.meta?.distance_miles == null || Number(e.meta.distance_miles) <= 5),
  );
  const wazeCount = Math.max(
    wazeFloodEvents.reduce((sum, e) => sum + (Number.isFinite(e.meta?.count) ? e.meta.count : 1), 0),
    Number.isInteger(signals.waze_road_flooded_5mi) ? signals.waze_road_flooded_5mi : 0,
  );
  const wazeHit = wazeCount > 3;

  if (!(ffwHit && streamHit && wazeHit)) return null;
  const hivisCams = events
    .filter((e) => e.source_id === "SRC-04")
    .map((c) => c.meta?.camera_id || c.id);
  const pinIds = [...new Set([...hivisCams, ...(signals.hivis_camera_ids || [])])];

  return {
    rule_id: "RULE_4_CONFIRMED_FLASH_FLOOD",
    name: "Confirmed Flash Flood",
    level: 1,
    label: levelLabel(1),
    corroborated: true,
    bypass_cooldown: true,
    pin_camera_ids: pinIds,
    evidence: [
      "NWS Flash Flood Warning",
      "USGS RTFI streamgage >= Flood Stage",
      `Waze Road Flooded (${wazeCount} reports >3 within 5 mi)`,
    ],
  };
}

export function evaluateRule5SystemicFinancial({ events, signals }) {
  const nyse712 =
    events.some(
      (e) =>
        (e.source_id === "SRC-23" || e.signal === "trading_halt") &&
        (e.meta?.rule_712 === true ||
          /rule\s*7\.12|market[- ]wide circuit breaker/i.test(`${e.title} ${e.summary || ""}`)),
    ) || signals.nyse_rule_712_halt === true;

  const fedwire30m =
    events.some(
      (e) =>
        (e.source_id === "SRC-25" || e.signal === "fedwire_degraded") &&
        e.meta?.degraded === true &&
        Number(e.meta?.duration_minutes) > 30,
    ) ||
    (signals.fedwire_degraded === true && Number(signals.fedwire_duration_minutes) > 30);

  const fdicFailure =
    events.some((e) => e.source_id === "SRC-26" || e.signal === "fdic_failure") ||
    signals.fdic_bank_failure === true;

  const dualHit = fedwire30m && fdicFailure;
  if (!(nyse712 || dualHit)) return null;

  return {
    rule_id: "RULE_5_SYSTEMIC_FINANCIAL_STRESS",
    name: "Systemic Financial/Liquidity Stress",
    level: 2,
    label: levelLabel(2),
    corroborated: true,
    bypass_cooldown: false,
    pin_camera_ids: [],
    evidence: nyse712
      ? ["NYSE Rule 7.12 market-wide trading halt"]
      : ["Fedwire/ACH outage >30m", "FDIC bank failure notice"],
  };
}

export function evaluateCorrelations(input = {}) {
  const ctx = normalizeInputs(input);
  const evaluators = [
    evaluateRule1RegionalBlackout,
    evaluateRule2UnwarnedWildfire,
    evaluateRule3SevereCyber,
    evaluateRule4ConfirmedFlashFlood,
    evaluateRule5SystemicFinancial,
  ];
  const matches = evaluators.map((fn) => fn(ctx)).filter(Boolean);
  return {
    matches,
    rules_checked: evaluators.length,
    evaluated_at: new Date(ctx.nowMs).toISOString(),
  };
}
