// Severity taxonomy, zero-trust provenance and anti-fatigue engine (TAX-001..TAX-003).
// Pure functions; no DOM, no network.

export const LEVELS = Object.freeze({
  1: Object.freeze({
    level: 1,
    id: "LEVEL 1",
    label: "LEVEL 1: IMMEDIATE PROTECTIVE ACTION",
  }),
  2: Object.freeze({
    level: 2,
    id: "LEVEL 2",
    label: "LEVEL 2: ELEVATED PRECURSOR / SYSTEMIC",
  }),
  3: Object.freeze({
    level: 3,
    id: "LEVEL 3",
    label: "LEVEL 3: PASSIVE LIVE MONITORING",
  }),
});

export function levelLabel(level) {
  return (LEVELS[level] || LEVELS[3]).label;
}

export const PROVENANCE_ROLES = Object.freeze([
  "originator",
  "authorized_distributor",
  "secondary_aggregator",
  "osint_estimate",
  "auto_stt",
]);

// Lowest level number (most severe) each role may ever reach.
const ROLE_FLOOR = Object.freeze({
  originator: 1,
  authorized_distributor: 1,
  secondary_aggregator: 1, // only when corroborated; see enforceGoldenRule
  osint_estimate: 2,
  auto_stt: 3,
});

const clampLevel = (n) => (n === 1 || n === 2 ? n : 3);

/**
 * Golden Rule: osint_estimate and auto_stt never reach LEVEL 1; uncorroborated
 * secondary_aggregator never reaches LEVEL 1; auto_stt never reaches LEVEL 1 or 2.
 * `maxSeverityLevel` (optional) is a per-source ceiling, e.g. 3 for private DEFCON estimators.
 */
export function enforceGoldenRule({
  level,
  role,
  corroborated = false,
  maxSeverityLevel = 1,
}) {
  const requested = clampLevel(level);
  let floor = PROVENANCE_ROLES.includes(role) ? ROLE_FLOOR[role] : 3; // unknown role: zero trust
  let reason = null;
  if (role === "secondary_aggregator" && !corroborated) floor = 2;
  floor = Math.max(floor, clampLevel(maxSeverityLevel));
  const effective = Math.max(requested, floor);
  if (effective !== requested) {
    reason = !PROVENANCE_ROLES.includes(role)
      ? "unknown_provenance"
      : floor === clampLevel(maxSeverityLevel) && maxSeverityLevel > ROLE_FLOOR[role]
        ? "source_ceiling"
        : role === "secondary_aggregator"
          ? "uncorroborated_secondary_aggregator"
          : `${role}_barred`;
  }
  return {
    level: effective,
    label: levelLabel(effective),
    requested_level: requested,
    downgraded: effective !== requested,
    reason,
  };
}

// ---- External framework mappings ------------------------------------------------

const ci = (v) => (typeof v === "string" ? v.trim().toLowerCase() : "");
const IBW_L1 = [
  "tornado emergency",
  "flash flood emergency",
  "particularly dangerous situation",
  "catastrophic",
  "destructive",
  "considerable",
];

/** CAP v1.2 severity/urgency/certainty plus NWS Impact-Based Warning tags. */
export function mapCap({ severity, urgency, certainty, event, ibw } = {}) {
  const sev = ci(severity);
  const urg = ci(urgency);
  const cer = ci(certainty);
  const tags = [...(Array.isArray(ibw) ? ibw : [ibw]), event]
    .map(ci)
    .filter(Boolean);
  const ibwHit = tags.some((t) => IBW_L1.some((k) => t.includes(k)));
  if (ibwHit && (sev === "extreme" || sev === "severe" || sev === ""))
    return 1;
  if (
    (sev === "extreme" || sev === "severe") &&
    (urg === "immediate" || urg === "expected") &&
    (cer === "observed" || cer === "likely")
  )
    return 1;
  if (sev === "extreme" || sev === "severe" || sev === "moderate") return 2;
  return 3;
}

export const mapNims = (type) => {
  const n = Number(String(type).replace(/[^0-9]/g, ""));
  if (n === 1) return 1;
  if (n === 2 || n === 3) return 2;
  return 3;
};
export function mapNtas(value) {
  const v = ci(value);
  if (v.includes("imminent")) return 1;
  if (v.includes("elevated")) return 2;
  return 3;
}
/** CISA NCISS 0..5 (5 = Emergency/Black). */
export function mapNciss(value) {
  const n = Number(value);
  if (n >= 5) return 1;
  if (n >= 3) return 2;
  return 3;
}
/** NYSE Rule 7.12 market-wide decline percent vs prior close (7/13/20). */
export function mapNyse712(declinePct) {
  const p = Math.abs(Number(declinePct));
  if (p >= 20) return 1;
  if (p >= 7) return 2;
  return 3;
}
/** NERC Energy Emergency Alert 1..3. */
export function mapNercEea(value) {
  const n = Number(String(value).replace(/[^0-9]/g, ""));
  if (n >= 3) return 1;
  if (n === 2) return 2;
  return 3;
}
export function mapWho(value) {
  const v = ci(value);
  if (v.includes("pheic") || v.includes("public health emergency of international"))
    return 2;
  return 3;
}
/** USCG MARSEC 1..3. */
export function mapMarsec(value) {
  const n = Number(String(value).replace(/[^0-9]/g, ""));
  if (n >= 3) return 1;
  if (n === 2) return 2;
  return 3;
}

export const FRAMEWORK_MAPPERS = Object.freeze({
  cap: mapCap,
  nims: mapNims,
  ntas: mapNtas,
  nciss: mapNciss,
  nyse_7_12: mapNyse712,
  nerc_eea: mapNercEea,
  who: mapWho,
  marsec: mapMarsec,
});

export function classify({ framework, value, role, corroborated, maxSeverityLevel }) {
  const mapper = FRAMEWORK_MAPPERS[framework];
  const raw = mapper ? mapper(value) : 3;
  return {
    framework,
    ...enforceGoldenRule({ level: raw, role, corroborated, maxSeverityLevel }),
  };
}

// ---- Anti-fatigue engine ----------------------------------------------------------

export const DEDUP_WINDOW_MS = 30_000;
export const L2_COOLDOWN_MS = 4 * 60 * 60 * 1000;

const coord = (n) => (Number.isFinite(n) ? n.toFixed(2) : "x");
export function alertHash(alert) {
  if (alert.id) return `id:${alert.source_id || ""}:${alert.id}`;
  return `geo:${alert.domain || ""}:${alert.level}:${coord(alert.lat)}:${coord(alert.lon)}`;
}

export class AntiFatigue {
  constructor(snapshot = null) {
    this.recent = new Map(); // hash -> ms
    this.alerted = new Map(); // id key -> {score, level}
    this.l2Domain = new Map(); // domain -> ms
    if (snapshot) {
      for (const [k, v] of snapshot.recent || []) this.recent.set(k, v);
      for (const [k, v] of snapshot.alerted || []) this.alerted.set(k, v);
      for (const [k, v] of snapshot.l2Domain || []) this.l2Domain.set(k, v);
    }
  }
  toJSON() {
    return {
      recent: [...this.recent],
      alerted: [...this.alerted],
      l2Domain: [...this.l2Domain],
    };
  }
  /**
   * alert: { id?, source_id?, domain, level, score?, lat?, lon?, at? (ms) }
   * Returns { deliver, reason }. LEVEL 3 is passive and never interrupts.
   */
  evaluate(alert, nowMs = alert.at ?? Date.now()) {
    for (const [k, t] of this.recent)
      if (nowMs - t > DEDUP_WINDOW_MS) this.recent.delete(k);
    const level = clampLevel(alert.level);
    const score = Number.isFinite(alert.score) ? alert.score : 0;
    const hash = alertHash({ ...alert, level });
    const duplicate = this.recent.has(hash);
    this.recent.set(hash, nowMs);
    if (duplicate) return { deliver: false, reason: "duplicate_window" };
    if (level === 3) return { deliver: false, reason: "passive" };
    const idKey = alert.id ? `${alert.source_id || ""}:${alert.id}` : hash;
    const prior = this.alerted.get(idKey);
    const escalated =
      prior && (level < prior.level || (level === prior.level && score > prior.score));
    if (prior && !escalated && level === 2)
      return { deliver: false, reason: "no_escalation" };
    if (level === 2 && !escalated) {
      const last = this.l2Domain.get(alert.domain);
      if (last !== undefined && nowMs - last < L2_COOLDOWN_MS)
        return { deliver: false, reason: "l2_domain_cooldown" };
    }
    if (prior && !escalated && level === 1)
      return { deliver: false, reason: "no_escalation" };
    this.alerted.set(idKey, { score, level });
    if (level === 2) this.l2Domain.set(alert.domain, nowMs);
    return { deliver: true, reason: escalated ? "escalation" : "new" };
  }
}
