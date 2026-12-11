import test from "node:test";
import assert from "node:assert/strict";

import {
  fetchHaHealth,
  HA_BRIDGE_STORAGE_KEY,
  haOriginPattern,
  MAX_HA_RESPONSE_BYTES,
  redactHaBridgeConfig,
  validateHaBridgeConfig,
} from "../../extension/lib/ha-bridge.js";

const EXAMPLE_TOKEN = "example-ha-bridge-token-0123456789";

test("HA bridge storage key and config validation accept valid HTTPS and local HTTP origins", () => {
  assert.equal(HA_BRIDGE_STORAGE_KEY, "situareness_ha_bridge_v1");

  const disabledDefault = validateHaBridgeConfig({});
  assert.deepEqual(disabledDefault, {
    enabled: false,
    base_url: "",
    entity_id: "sensor.situareness_monitoring",
    token: "",
  });

  const httpsCfg = validateHaBridgeConfig({
    enabled: true,
    base_url: "https://HA.Example.COM:8123/",
    entity_id: "sensor.situareness_monitoring",
    token: `  ${EXAMPLE_TOKEN}  `,
  });
  assert.equal(httpsCfg.base_url, "https://ha.example.com:8123");
  assert.equal(httpsCfg.token, EXAMPLE_TOKEN);
  assert.equal(haOriginPattern(httpsCfg.base_url), "https://ha.example.com/*");

  for (const localUrl of [
    "http://localhost:8123/",
    "http://127.0.0.1:8123",
    "http://homeassistant.local:8123",
    "http://ha.home.local/",
  ]) {
    const cfg = validateHaBridgeConfig({
      enabled: true,
      base_url: localUrl,
      token: EXAMPLE_TOKEN,
    });
    assert.ok(cfg.base_url.startsWith("http://"));
  }
  assert.equal(
    haOriginPattern("http://homeassistant.local:8123"),
    "http://homeassistant.local/*",
  );
  assert.equal(haOriginPattern("http://localhost:8123"), "http://localhost/*");
  assert.equal(haOriginPattern("http://127.0.0.1:8123"), "http://127.0.0.1/*");
});

test("validateHaBridgeConfig rejects public HTTP, RFC1918 HTTP, IPv6 HTTP, unsafe URLs, bad entity IDs, and bad tokens", () => {
  const rejectedUrls = [
    "http://example.com:8123",
    "http://8.8.8.8:8123",
    "http://192.168.1.25:8123",
    "http://10.0.0.10:8123",
    "http://172.16.0.5:8123",
    "http://[::1]:8123",
    "ftp://homeassistant.local",
    "javascript:alert(1)",
    "https://user:pass@ha.example.com",
    "https://ha.example.com?foo=bar",
    "https://ha.example.com#frag",
    "https://ha.example.com/api",
    "https://ha.example.com?",
    "https://ha.example.com#",
  ];
  for (const url of rejectedUrls) {
    assert.throws(
      () =>
        validateHaBridgeConfig({
          enabled: true,
          base_url: url,
          token: EXAMPLE_TOKEN,
        }),
      /^Error: Invalid/,
      `Expected rejection for ${url}`,
    );
  }

  assert.throws(
    () =>
      validateHaBridgeConfig({
        enabled: true,
        base_url: "",
        token: EXAMPLE_TOKEN,
      }),
    /^Error: Invalid/,
  );
  assert.throws(
    () =>
      validateHaBridgeConfig({
        enabled: true,
        base_url: "https://ha.example.com",
        token: "",
      }),
    /^Error: Invalid/,
  );

  for (const badEntity of [
    "binary_sensor.situareness",
    "sensor.UPPER",
    "sensor.bad-dash",
    "sensor.",
    `sensor.${"a".repeat(101)}`,
  ]) {
    assert.throws(
      () =>
        validateHaBridgeConfig({
          enabled: false,
          entity_id: badEntity,
        }),
      /^Error: Invalid/,
    );
  }

  for (const badToken of [
    "token with spaces",
    "token\nnewline",
    "token\x00ctrl",
    "a".repeat(2049),
  ]) {
    assert.throws(
      () =>
        validateHaBridgeConfig({
          enabled: true,
          base_url: "https://ha.example.com",
          token: badToken,
        }),
      /^Error: Invalid/,
    );
  }
});

test("redactHaBridgeConfig never exposes the token", () => {
  const redacted = redactHaBridgeConfig({
    enabled: true,
    base_url: "https://ha.example.com",
    entity_id: "sensor.situareness_monitoring",
    token: EXAMPLE_TOKEN,
  });
  assert.deepEqual(redacted, {
    enabled: true,
    base_url: "https://ha.example.com",
    entity_id: "sensor.situareness_monitoring",
    token_configured: true,
  });
  assert.equal(JSON.stringify(redacted).includes(EXAMPLE_TOKEN), false);
});

test("fetchHaHealth handles disabled/unconfigured and permission_required without fetching", async () => {
  let fetchCount = 0;
  const countingFetch = async () => {
    fetchCount += 1;
    throw new Error("should not fetch");
  };

  assert.deepEqual(
    await fetchHaHealth(
      {
        enabled: false,
        base_url: "https://ha.example.com",
        entity_id: "sensor.situareness_monitoring",
        token: EXAMPLE_TOKEN,
      },
      { fetchImpl: countingFetch },
    ),
    { status: "not_connected" },
  );
  assert.equal(fetchCount, 0);

  const permDenied = await fetchHaHealth(
    {
      enabled: true,
      base_url: "https://ha.example.com",
      entity_id: "sensor.situareness_monitoring",
      token: EXAMPLE_TOKEN,
    },
    {
      fetchImpl: countingFetch,
      hasPermission: async () => false,
      now: () => new Date("2026-12-11T03:00:00Z"),
    },
  );
  assert.equal(fetchCount, 0);
  assert.equal(permDenied.status, "permission_required");
  assert.equal(permDenied.error, "permission_required");
  assert.equal(permDenied.checked_at, "2026-12-11T03:00:00.000Z");
});

test("fetchHaHealth uses strict GET options, maps healthy attributes, and omits tokens and event lists", async () => {
  const calls = [];
  const now = new Date("2026-12-11T03:00:00Z");
  const result = await fetchHaHealth(
    {
      enabled: true,
      base_url: "https://ha.example.com:8123",
      entity_id: "sensor.situareness_monitoring",
      token: EXAMPLE_TOKEN,
    },
    {
      now: () => now,
      hasPermission: async (pattern) => {
        assert.equal(pattern, "https://ha.example.com/*");
        return true;
      },
      fetchImpl: async (url, init) => {
        calls.push({ url, init });
        return new Response(
          JSON.stringify({
            entity_id: "sensor.situareness_monitoring",
            state: "2",
            attributes: {
              shadow: false,
              active_count: 2,
              evidence_degraded: false,
              output_blocked: false,
              degraded_reason: null,
              maintenance_status: "ok",
              last_success: "2026-12-11T02:58:00Z",
              expired_unsent: 0,
              acknowledged_count: 1,
              active_silences_count: 3,
              events: [{ id: "secret-event", headline: "Private location" }],
            },
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      },
    },
  );

  assert.equal(calls.length, 1);
  assert.equal(
    calls[0].url,
    "https://ha.example.com:8123/api/states/sensor.situareness_monitoring",
  );
  assert.equal(calls[0].init.method, "GET");
  assert.equal(calls[0].init.redirect, "error");
  assert.equal(calls[0].init.credentials, "omit");
  assert.equal(calls[0].init.cache, "no-store");
  assert.equal(calls[0].init.headers.Authorization, `Bearer ${EXAMPLE_TOKEN}`);
  assert.equal(calls[0].init.headers.Accept, "application/json");
  assert.ok(calls[0].init.signal instanceof AbortSignal);

  assert.deepEqual(result, {
    status: "healthy",
    configured: true,
    checked_at: "2026-12-11T03:00:00.000Z",
    ha_live: true,
    active_count: 2,
    degraded: false,
    degraded_reason: null,
    maintenance_status: "ok",
    last_success: "2026-12-11T02:58:00Z",
    expired_unsent: 0,
    acknowledged_count: 1,
    active_silences_count: 3,
    error: null,
  });
  const serialized = JSON.stringify(result);
  assert.equal(serialized.includes(EXAMPLE_TOKEN), false);
  assert.equal(Object.hasOwn(result, "events"), false);
});

test("fetchHaHealth flags degraded for evidence_degraded, stale last_success, and stale maintenance_status", async () => {
  const cfg = {
    enabled: true,
    base_url: "http://homeassistant.local:8123",
    entity_id: "sensor.situareness_monitoring",
    token: EXAMPLE_TOKEN,
  };
  const now = () => new Date("2026-12-11T03:00:00Z");

  const evidenceDeg = await fetchHaHealth(cfg, {
    now,
    fetchImpl: async () =>
      new Response(
        JSON.stringify({
          state: "0",
          attributes: {
            shadow: true,
            active_count: null,
            evidence_degraded: true,
            output_blocked: true,
            degraded_reason: "cancellation_evidence_overflow_".padEnd(100, "x"),
            last_success: "2026-12-11T02:59:00Z",
          },
        }),
      ),
  });
  assert.equal(evidenceDeg.status, "degraded");
  assert.equal(evidenceDeg.degraded, true);
  assert.equal(evidenceDeg.ha_live, false);
  assert.equal(evidenceDeg.active_count, null);
  assert.equal(evidenceDeg.degraded_reason.length, 80);

  const staleSuccess = await fetchHaHealth(cfg, {
    now,
    fetchImpl: async () =>
      new Response(
        JSON.stringify({
          state: "0",
          attributes: {
            shadow: true,
            active_count: 0,
            evidence_degraded: false,
            output_blocked: false,
            last_success: "2026-12-11T02:45:00Z",
          },
        }),
      ),
  });
  assert.equal(staleSuccess.status, "degraded");
  assert.equal(staleSuccess.degraded, true);

  const staleMaintenance = await fetchHaHealth(cfg, {
    now,
    fetchImpl: async () =>
      new Response(
        JSON.stringify({
          state: "0",
          attributes: {
            shadow: true,
            active_count: 0,
            maintenance_status: "collector_stale",
            last_success: "2026-12-11T02:59:00Z",
          },
        }),
      ),
  });
  assert.equal(staleMaintenance.status, "degraded");
  assert.equal(staleMaintenance.maintenance_status, "collector_stale");
});

test("fetchHaHealth treats unavailable and unknown HA entity states as degraded", async () => {
  const cfg = {
    enabled: true,
    base_url: "http://homeassistant.local:8123",
    entity_id: "sensor.situareness_monitoring",
    token: EXAMPLE_TOKEN,
  };
  const now = () => new Date("2026-12-11T03:00:00Z");

  for (const [rawState, expectedReason] of [
    ["unavailable", "sensor_unavailable"],
    ["unknown", "sensor_unknown"],
    ["  UnAvailable ", "sensor_unavailable"],
    ["  UNKNOWN ", "sensor_unknown"],
  ]) {
    const res = await fetchHaHealth(cfg, {
      now,
      fetchImpl: async () =>
        new Response(JSON.stringify({ state: rawState, attributes: {} }), {
          status: 200,
          headers: { "content-type": "application/json" },
        }),
    });
    assert.equal(res.status, "degraded");
    assert.equal(res.degraded, true);
    assert.equal(res.ha_live, false);
    assert.equal(res.degraded_reason, expectedReason);
  }
});

test("fetchHaHealth maps auth errors, 404, HTTP errors, network failure, timeout, and oversize body", async () => {
  const cfg = {
    enabled: true,
    base_url: "https://ha.example.com",
    entity_id: "sensor.situareness_monitoring",
    token: EXAMPLE_TOKEN,
  };

  for (const code of [401, 403]) {
    const res = await fetchHaHealth(cfg, {
      fetchImpl: async () => new Response("denied", { status: code }),
    });
    assert.equal(res.status, "auth_error");
  }

  const notFound = await fetchHaHealth(cfg, {
    fetchImpl: async () => new Response("missing", { status: 404 }),
  });
  assert.equal(notFound.status, "unreachable");
  assert.equal(notFound.error, "entity_not_found");

  const serverErr = await fetchHaHealth(cfg, {
    fetchImpl: async () => new Response("err", { status: 502 }),
  });
  assert.equal(serverErr.status, "unreachable");
  assert.equal(serverErr.error, "http_502");

  const netErr = await fetchHaHealth(cfg, {
    fetchImpl: async () => {
      throw new Error(`boom ${EXAMPLE_TOKEN}`);
    },
  });
  assert.equal(netErr.status, "unreachable");
  assert.equal(netErr.error, "network_error");
  assert.equal(JSON.stringify(netErr).includes(EXAMPLE_TOKEN), false);

  const timedOut = await fetchHaHealth(cfg, {
    timeoutMs: 20,
    fetchImpl: () => new Promise(() => {}),
  });
  assert.equal(timedOut.status, "unreachable");
  assert.equal(timedOut.error, "timeout");

  let cancelled = false;
  const oversizedStream = new ReadableStream({
    pull(controller) {
      controller.enqueue(new Uint8Array(64 * 1024));
    },
    cancel() {
      cancelled = true;
    },
  });
  const tooLarge = await fetchHaHealth(cfg, {
    fetchImpl: async () => new Response(oversizedStream, { status: 200 }),
  });
  assert.equal(tooLarge.status, "unreachable");
  assert.equal(tooLarge.error, "response_too_large");
  assert.equal(cancelled, true);

  const tooLargeHeader = await fetchHaHealth(cfg, {
    fetchImpl: async () =>
      new Response("{}", {
        status: 200,
        headers: { "content-length": String(MAX_HA_RESPONSE_BYTES + 1) },
      }),
  });
  assert.equal(tooLargeHeader.status, "unreachable");
  assert.equal(tooLargeHeader.error, "response_too_large");
});
