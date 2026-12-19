import test from "node:test";
import assert from "node:assert/strict";
import {
  AntiFatigue,
  classify,
  DEDUP_WINDOW_MS,
  enforceGoldenRule,
  L2_COOLDOWN_MS,
  LEVELS,
  levelLabel,
  mapCap,
  PROVENANCE_ROLES,
} from "../../extension/lib/taxonomy.js";
import {
  coverageGap,
  coverageReport,
  freshnessStamps,
  getRegistry,
  getSource,
  migrateLegacySources,
  observedLagMs,
  partBSources,
  REGISTRY_VERSION,
} from "../../extension/lib/registry.js";

test("taxonomy levels include mandatory explicit action labels", () => {
  assert.equal(LEVELS[1].label, "LEVEL 1: IMMEDIATE PROTECTIVE ACTION");
  assert.equal(LEVELS[2].label, "LEVEL 2: ELEVATED PRECURSOR / SYSTEMIC");
  assert.equal(LEVELS[3].label, "LEVEL 3: PASSIVE LIVE MONITORING");
  assert.equal(levelLabel(99), LEVELS[3].label);
  assert.deepEqual(PROVENANCE_ROLES, [
    "originator",
    "authorized_distributor",
    "secondary_aggregator",
    "osint_estimate",
    "auto_stt",
  ]);
});

test("Golden Rule bars osint_estimate, auto_stt, and uncorroborated secondary_aggregator from LEVEL 1", () => {
  const osint = enforceGoldenRule({ level: 1, role: "osint_estimate" });
  assert.equal(osint.level, 2);
  assert.equal(osint.downgraded, true);
  assert.equal(osint.reason, "osint_estimate_barred");

  const stt1 = enforceGoldenRule({ level: 1, role: "auto_stt" });
  const stt2 = enforceGoldenRule({ level: 2, role: "auto_stt" });
  assert.equal(stt1.level, 3);
  assert.equal(stt2.level, 3);
  assert.equal(stt1.reason, "auto_stt_barred");

  const uncorrob = enforceGoldenRule({ level: 1, role: "secondary_aggregator", corroborated: false });
  assert.equal(uncorrob.level, 2);
  assert.equal(uncorrob.reason, "uncorroborated_secondary_aggregator");

  const corrob = enforceGoldenRule({ level: 1, role: "secondary_aggregator", corroborated: true });
  assert.equal(corrob.level, 1);
  assert.equal(corrob.downgraded, false);

  const ceiling = enforceGoldenRule({ level: 2, role: "osint_estimate", maxSeverityLevel: 3 });
  assert.equal(ceiling.level, 3);
  assert.equal(ceiling.reason, "source_ceiling");
});

test("external framework mappers map CAP, NIMS, NTAS, NCISS, NYSE 7.12, NERC EEA, WHO, MARSEC", () => {
  assert.equal(mapCap({ severity: "Extreme", urgency: "Immediate", certainty: "Observed" }), 1);
  assert.equal(mapCap({ severity: "Moderate", event: "Tornado Emergency" }), 2);
  assert.equal(mapCap({ severity: "Severe", event: "Flash Flood Emergency" }), 1);

  assert.equal(classify({ framework: "nims", value: "Type 1", role: "originator" }).level, 1);
  assert.equal(classify({ framework: "ntas", value: "Imminent Threat", role: "originator" }).level, 1);
  assert.equal(classify({ framework: "nciss", value: 5, role: "originator" }).level, 1);
  assert.equal(classify({ framework: "nyse_7_12", value: 20, role: "originator" }).level, 1);
  assert.equal(classify({ framework: "nyse_7_12", value: 7, role: "originator" }).level, 2);
  assert.equal(classify({ framework: "nerc_eea", value: "EEA 3", role: "originator" }).level, 1);
  assert.equal(classify({ framework: "who", value: "PHEIC declared", role: "originator" }).level, 2);
  assert.equal(classify({ framework: "marsec", value: "MARSEC 3", role: "originator" }).level, 1);
});

test("AntiFatigue enforces 30s dedup, escalation-only L2, 4h domain cooldown, and passive L3", () => {
  const af = new AntiFatigue();
  const t0 = 1_700_000_000_000;

  assert.deepEqual(af.evaluate({ id: "p1", domain: "power", level: 3 }, t0), {
    deliver: false,
    reason: "passive",
  });

  assert.deepEqual(af.evaluate({ id: "a1", domain: "cyber", level: 2, score: 1 }, t0), {
    deliver: true,
    reason: "new",
  });

  // 30s dedup window
  assert.deepEqual(af.evaluate({ id: "a1", domain: "cyber", level: 2, score: 1 }, t0 + DEDUP_WINDOW_MS - 1), {
    deliver: false,
    reason: "duplicate_window",
  });

  // Same ID without escalation (outside 30s dedup window)
  assert.deepEqual(af.evaluate({ id: "a1", domain: "cyber", level: 2, score: 1 }, t0 + DEDUP_WINDOW_MS * 2 + 1000), {
    deliver: false,
    reason: "no_escalation",
  });

  // Different ID in same domain within 4h cooldown
  assert.deepEqual(af.evaluate({ id: "a2", domain: "cyber", level: 2, score: 1 }, t0 + 60_000), {
    deliver: false,
    reason: "l2_domain_cooldown",
  });

  // Escalation to L1 bypasses L2 cooldown (outside 30s dedup window)
  assert.deepEqual(af.evaluate({ id: "a1", domain: "cyber", level: 1, score: 2 }, t0 + 120_000), {
    deliver: true,
    reason: "escalation",
  });

  // After 4h cooldown, new L2 delivers
  assert.deepEqual(af.evaluate({ id: "a3", domain: "cyber", level: 2, score: 1 }, t0 + L2_COOLDOWN_MS + 1), {
    deliver: true,
    reason: "new",
  });
});

test("registry v2 holds all 50 Part B sources, coverage gaps, legacy migration, and 6-stage freshness", () => {
  const reg = getRegistry();
  assert.equal(reg.version, REGISTRY_VERSION);
  assert.equal(partBSources().length, 50);

  const src08 = getSource("SRC-08");
  assert.equal(coverageGap(src08, {}), "license_required");
  assert.equal(coverageGap(src08, { licenses: ["SRC-08"] }), "api_key_required");
  assert.equal(
    coverageGap(src08, { licenses: ["SRC-08"], keys: ["SRC-08"], endpoints: { "SRC-08": "https://example.com/cams" } }),
    null,
  );

  assert.equal(coverageGap(getSource("SRC-48"), {}), "unsupported_transport_tcp");
  assert.equal(coverageReport().length, reg.sources.length);

  const migrated = migrateLegacySources([
    { id: "nws", name: "NWS", kind: "nws", url: "https://api.weather.gov/alerts/active?area=NY,DC", interval_minutes: 1, enabled: true },
  ]);
  assert.equal(migrated[0].provenance_role, "originator");
  assert.equal(migrated[0].cadence_minutes, 1);

  const stamps = freshnessStamps({
    event: { event_origin_at: "2026-12-19T04:00:00Z", issued_at: "2026-12-19T04:00:05Z", source_updated_at: "2026-12-19T04:00:10Z" },
    headers: new Headers({ Date: "Sat, 19 Dec 2026 04:00:20 GMT", Age: "5", "Cache-Control": "max-age=60" }),
    fetchedAt: "2026-12-19T04:00:20Z",
    startedAtMs: 1000,
    finishedAtMs: 1125,
  });
  assert.equal(stamps.http_age_seconds, 5);
  assert.equal(stamps.collection_duration_ms, 125);
  assert.equal(observedLagMs(stamps), 20_000);
});
