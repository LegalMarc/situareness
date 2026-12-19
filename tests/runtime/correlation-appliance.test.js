import test from "node:test";
import assert from "node:assert/strict";
import { evaluateCorrelations } from "../../extension/lib/correlation.js";
import {
  ApplianceClient,
  parseSseChunk,
  validateApplianceUrl,
  validatePin,
} from "../../extension/lib/appliance-client.js";

test("correlation engine triggers all 5 deterministic rules when conditions are met", () => {
  const nowMs = Date.parse("2026-12-19T04:52:00Z");
  const events = [
    // Rule 1
    { id: "k1", source_id: "kubra", signal: "kubra_outage", meta: { outage_pct: 22 }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "cf1", source_id: "SRC-16", signal: "internet_drop", meta: { drop_pct: 40 }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "c1", source_id: "SRC-06", signal: "camera", meta: { http_status: 404 }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "c2", source_id: "SRC-06", signal: "camera", meta: { timeout: true }, collected_at: "2026-12-19T04:50:00Z" },
    // Rule 2
    { id: "hs1", source_id: "firms", signal: "fire_hotspot", meta: { distance_miles: 8 }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "vf1", source_id: "SRC-39", signal: "vegetation_fire", title: "Vegetation Fire", meta: { vegetation_fire: true }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "ac1", source_id: "SRC-01", signal: "camera", meta: { camera_id: "ac-cam-1", distance_miles: 10 }, collected_at: "2026-12-19T04:50:00Z" },
    // Rule 3
    { id: "ed1", source_id: "SRC-09", signal: "cyber_oob_patch", meta: { oob_patch: true }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "ep1", source_id: "SRC-11", signal: "epss", meta: { epss: 0.88 }, collected_at: "2026-12-19T04:50:00Z" },
    // Rule 4
    { id: "ffw1", source_id: "nws", signal: "nws", title: "Flash Flood Warning", collected_at: "2026-12-19T04:50:00Z" },
    { id: "sg1", source_id: "usgs_rtfi", signal: "usgs_streamgage", meta: { flood_stage_reached: true }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "wz1", source_id: "SRC-41", signal: "road_flooded", meta: { road_flooded: true, count: 4, distance_miles: 3 }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "hv1", source_id: "SRC-04", signal: "camera", meta: { camera_id: "hivis-potomac" }, collected_at: "2026-12-19T04:50:00Z" },
    // Rule 5
    { id: "fw1", source_id: "SRC-25", signal: "fedwire_degraded", meta: { degraded: true, duration_minutes: 45 }, collected_at: "2026-12-19T04:50:00Z" },
    { id: "fdic1", source_id: "SRC-26", signal: "fdic_failure", collected_at: "2026-12-19T04:50:00Z" },
  ];

  const res = evaluateCorrelations({ events, nowMs });
  assert.equal(res.rules_checked, 5);
  assert.deepEqual(
    res.matches.map((m) => m.rule_id),
    [
      "RULE_1_REGIONAL_BLACKOUT",
      "RULE_2_UNWARNED_WILDFIRE_PROXIMITY",
      "RULE_3_SEVERE_CYBER_PRECURSOR",
      "RULE_4_CONFIRMED_FLASH_FLOOD",
      "RULE_5_SYSTEMIC_FINANCIAL_STRESS",
    ],
  );
  const rule4 = res.matches.find((m) => m.rule_id === "RULE_4_CONFIRMED_FLASH_FLOOD");
  assert.equal(rule4.bypass_cooldown, true);
  assert.equal(rule4.level, 1);
  assert.deepEqual(rule4.pin_camera_ids, ["hivis-potomac"]);
});

test("correlation engine does not trigger on partial signals", () => {
  const res = evaluateCorrelations({
    events: [
      { id: "k1", source_id: "kubra", signal: "kubra_outage", meta: { outage_pct: 10 } },
      { id: "ed1", source_id: "SRC-09", signal: "cyber_oob_patch" },
    ],
  });
  assert.equal(res.matches.length, 0);
});

test("appliance-client validates LAN URLs, PINs, endpoints, and SSE stream", async () => {
  assert.equal(validateApplianceUrl("http://192.168.1.50:8080/"), "http://192.168.1.50:8080");
  assert.equal(validateApplianceUrl("http://situareness.local:8080"), "http://situareness.local:8080");
  assert.throws(() => validateApplianceUrl("https://public.example.com"), /LAN origin/);
  assert.throws(() => validateApplianceUrl("http://user:pass@192.168.1.50:8080"), /LAN origin/);
  assert.equal(validatePin("123456"), "123456");
  assert.throws(() => validatePin("12345"), /6 digits/);

  const calls = [];
  const fetcher = async (url, init) => {
    calls.push({ url, method: init.method, auth: init.headers?.Authorization });
    if (url.endsWith("/api/v1/pair")) {
      return new Response(JSON.stringify({ token: "example-bearer-token-256bit", appliance_id: "app-1" }));
    }
    if (url.endsWith("/api/v1/rf/clips/clip1.opus")) {
      return new Response(new Uint8Array([1, 2, 3, 4]));
    }
    if (url.endsWith("/api/v1/stream")) {
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode('event: alert\nid: 1\ndata: {"id":"ev-1"}\n\n'));
          controller.close();
        },
      });
      return new Response(stream, { status: 200 });
    }
    return new Response(JSON.stringify({ ok: true }));
  };

  const client = new ApplianceClient({ baseUrl: "http://127.0.0.1:8080", fetcher });
  const paired = await client.pair("654321");
  assert.equal(paired.appliance_id, "app-1");
  await client.health();
  await client.events({ limit: 10 });
  await client.cameras();
  await client.rfStatus();
  await client.haHealth();
  const clip = await client.rfClip("clip1");
  assert.equal(clip.byteLength, 4);

  const streamed = [];
  await client.connectStream({ onEvent: (ev) => streamed.push(ev) });
  assert.equal(streamed.length, 1);
  assert.equal(streamed[0].data.id, "ev-1");
  assert.equal(calls[1].auth, "Bearer example-bearer-token-256bit");

  const chunked = parseSseChunk("data: {\"a\":", "1}\n\n");
  assert.equal(chunked.events[0].data.a, 1);
});
