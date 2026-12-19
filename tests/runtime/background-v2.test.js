import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const defaults = JSON.parse(
  await readFile(new URL("../../extension/defaults/config.json", import.meta.url)),
);
const room = "chrome-extension://test/room.html";
const persisted = {};
const listeners = {};
let permissionRequests = [];

const emitter = (name) => ({
  addListener(fn) {
    listeners[name] = fn;
  },
});

globalThis.chrome = {
  runtime: {
    id: "test",
    getURL: (path) => `chrome-extension://test/${path}`,
    onMessage: emitter("message"),
    onInstalled: emitter("installed"),
    onStartup: emitter("startup"),
    getContexts: async () => [{ contextType: "OFFSCREEN_DOCUMENT" }],
    sendMessage: async () => ({
      ok: true,
      items: [{ id: "bbc-1", url: "https://www.bbc.com/news/1", title: "Headline" }],
      items_available: 1,
    }),
  },
  storage: {
    local: {
      get: async (key) => ({ [key]: structuredClone(persisted[key]) }),
      set: async (value) => Object.assign(persisted, structuredClone(value)),
    },
  },
  alarms: {
    get: async () => ({ name: "situareness_collect" }),
    create: async () => {},
    onAlarm: emitter("alarm"),
  },
  offscreen: { createDocument: async () => {} },
  action: { onClicked: emitter("action") },
  tabs: { create: async () => {}, update: async () => {} },
  windows: { update: async () => {} },
  permissions: {
    request: async (req) => {
      permissionRequests.push(req);
      return true;
    },
  },
};

globalThis.fetch = async (url) => {
  if (url.startsWith("chrome-extension:")) return new Response(JSON.stringify(defaults));
  if (url.includes("/api/v1/pair")) {
    return new Response(JSON.stringify({ token: "placeholder-256bit-token", appliance_id: "lan-node-1" }));
  }
  if (url.includes("/api/v1/health")) {
    return new Response(JSON.stringify({ status: "healthy", ram_mb: 1800 }));
  }
  if (url.includes("isc.sans.edu")) {
    return new Response(JSON.stringify({ status: "yellow" }));
  }
  return new Response(JSON.stringify({ features: [] }));
};

await import("../../extension/background.js?v2test");

const send = (message) =>
  new Promise((resolve) =>
    listeners.message(message, { id: "test", url: room }, resolve),
  );

test("background v2 handlers support taxonomy, registry, inspector, probe, appliance, correlations, and permissions", async () => {
  const tax = await send({ type: "GET_TAXONOMY_STATE" });
  assert.equal(tax.ok, true);
  assert.equal(tax.levels[1].label, "LEVEL 1: IMMEDIATE PROTECTIVE ACTION");

  const reg = await send({ type: "GET_REGISTRY" });
  assert.equal(reg.ok, true);
  assert.equal(reg.registry.version, 2);
  assert.ok(reg.coverage.length >= 50);

  const probe = await send({ type: "PROBE_SOURCES", source_ids: ["SRC-12"] });
  assert.equal(probe.ok, true);
  assert.equal(probe.results[0].source.id, "SRC-12");
  assert.equal(probe.results[0].source.status, "ok");

  const insp = await send({ type: "GET_INSPECTOR_STATE" });
  assert.equal(insp.ok, true);
  assert.equal(insp.part_b_sources.length, 1);

  const pair = await send({
    type: "PAIR_APPLIANCE",
    base_url: "http://192.168.1.40:8080",
    pin: "123456",
  });
  assert.equal(pair.ok, true);
  assert.equal(pair.appliance.paired, true);
  assert.equal(pair.appliance.appliance_id, "lan-node-1");
  assert.equal(pair.appliance.token, undefined);

  const cfg = await send({
    type: "SET_APPLIANCE_CONFIG",
    enabled: true,
    check_health: true,
  });
  assert.equal(cfg.ok, true);
  assert.equal(cfg.appliance.last_health.status, "healthy");

  const corr = await send({
    type: "GET_CORRELATIONS",
    signals: { cyber_oob_patch: true },
  });
  assert.equal(corr.ok, true);
  assert.equal(corr.correlations.matches[0].rule_id, "RULE_3_SEVERE_CYBER_PRECURSOR");

  const perm = await send({
    type: "REQUEST_HOST_PERMISSIONS",
    origins: ["https://api.cloudflare.com/*", "http://192.168.1.40:8080/*"],
  });
  assert.equal(perm.ok, true);
  assert.equal(perm.granted, true);
  assert.equal(permissionRequests.length, 1);

  const badPerm = await send({
    type: "REQUEST_HOST_PERMISSIONS",
    origins: ["http://public.example.com/*"],
  });
  assert.equal(badPerm.ok, false);
  assert.match(badPerm.error, /Invalid permission origin/);
});
