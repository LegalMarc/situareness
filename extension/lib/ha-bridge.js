export const HA_BRIDGE_STORAGE_KEY = "situareness_ha_bridge_v1";
export const DEFAULT_HA_ENTITY_ID = "sensor.situareness_monitoring";
export const HA_FETCH_TIMEOUT_MS = 8000;
export const MAX_HA_RESPONSE_BYTES = 128 * 1024;
export const HA_STALE_AFTER_MS = 10 * 60 * 1000;

const ENTITY_ID_RE = /^sensor\.[a-z0-9_]{1,100}$/;
const LOCAL_MDNS_HOST_RE =
  /^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*\.local$/;
const CONTROL_OR_SPACE_RE = /[\s\u0000-\u001f\u007f-\u009f]/;
const STALE_MAINTENANCE_TERMS = [
  "stale",
  "dead",
  "degraded",
  "overdue",
  "offline",
  "error",
  "unhealthy",
];

const isObject = (value) =>
  value !== null && typeof value === "object" && !Array.isArray(value);

function isAllowedHttpHost(hostname) {
  const host = hostname.toLowerCase();
  return (
    host === "localhost" ||
    host === "127.0.0.1" ||
    LOCAL_MDNS_HOST_RE.test(host)
  );
}

function normalizeBaseUrl(rawUrl, required) {
  if (rawUrl === undefined || rawUrl === null) {
    if (required) {
      throw new Error(
        "Invalid Home Assistant base URL: required when bridge is enabled.",
      );
    }
    return "";
  }
  if (typeof rawUrl !== "string") {
    throw new Error("Invalid Home Assistant base URL.");
  }
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    if (required) {
      throw new Error(
        "Invalid Home Assistant base URL: required when bridge is enabled.",
      );
    }
    return "";
  }
  if (trimmed.length > 2048 || CONTROL_OR_SPACE_RE.test(trimmed)) {
    throw new Error("Invalid Home Assistant base URL.");
  }
  let parsed;
  try {
    parsed = new URL(trimmed);
  } catch {
    throw new Error("Invalid Home Assistant base URL.");
  }
  if (parsed.username || parsed.password) {
    throw new Error(
      "Invalid Home Assistant base URL: embedded credentials are not allowed.",
    );
  }
  if (
    parsed.search ||
    parsed.hash ||
    trimmed.includes("?") ||
    trimmed.includes("#")
  ) {
    throw new Error(
      "Invalid Home Assistant base URL: query strings and fragments are not allowed.",
    );
  }
  if (parsed.pathname !== "/") {
    throw new Error(
      "Invalid Home Assistant base URL: path must be root only.",
    );
  }
  if (parsed.protocol === "https:") {
    if (!parsed.hostname) {
      throw new Error("Invalid Home Assistant base URL.");
    }
    return parsed.origin;
  }
  if (parsed.protocol === "http:") {
    if (!isAllowedHttpHost(parsed.hostname)) {
      throw new Error(
        "Invalid Home Assistant base URL: plain HTTP is allowed only for localhost, 127.0.0.1, or *.local; use HTTPS for other hosts.",
      );
    }
    return parsed.origin;
  }
  throw new Error(
    "Invalid Home Assistant base URL: scheme must be HTTPS (or HTTP for localhost, 127.0.0.1, or *.local).",
  );
}

function normalizeEntityId(rawEntityId) {
  if (rawEntityId === undefined || rawEntityId === null) {
    return DEFAULT_HA_ENTITY_ID;
  }
  if (typeof rawEntityId !== "string") {
    throw new Error("Invalid Home Assistant entity ID.");
  }
  const trimmed = rawEntityId.trim();
  if (!trimmed) return DEFAULT_HA_ENTITY_ID;
  if (!ENTITY_ID_RE.test(trimmed)) {
    throw new Error(
      "Invalid Home Assistant entity ID: must match sensor.<object_id>.",
    );
  }
  return trimmed;
}

function normalizeToken(rawToken, required) {
  if (rawToken === undefined || rawToken === null) {
    if (required) {
      throw new Error(
        "Invalid Home Assistant token: required when bridge is enabled.",
      );
    }
    return "";
  }
  if (typeof rawToken !== "string") {
    throw new Error("Invalid Home Assistant token.");
  }
  const trimmed = rawToken.trim();
  if (!trimmed) {
    if (required) {
      throw new Error(
        "Invalid Home Assistant token: required when bridge is enabled.",
      );
    }
    return "";
  }
  if (trimmed.length > 2048) {
    throw new Error(
      "Invalid Home Assistant token: exceeds 2048 characters.",
    );
  }
  if (CONTROL_OR_SPACE_RE.test(trimmed)) {
    throw new Error(
      "Invalid Home Assistant token: whitespace and control characters are not allowed.",
    );
  }
  return trimmed;
}

/** Validate and normalize local Home Assistant bridge settings. */
export function validateHaBridgeConfig(raw) {
  if (!isObject(raw)) {
    throw new Error("Invalid Home Assistant bridge configuration.");
  }
  const enabled = raw.enabled === undefined ? false : raw.enabled;
  if (typeof enabled !== "boolean") {
    throw new Error("Invalid Home Assistant bridge enabled flag.");
  }
  const base_url = normalizeBaseUrl(raw.base_url, enabled);
  const entity_id = normalizeEntityId(raw.entity_id);
  const token = normalizeToken(raw.token, enabled);
  return { enabled, base_url, entity_id, token };
}

/** Return redacted bridge metadata without exposing the stored token. */
export function redactHaBridgeConfig(cfg) {
  return {
    enabled: cfg?.enabled === true,
    base_url: typeof cfg?.base_url === "string" ? cfg.base_url : "",
    entity_id:
      typeof cfg?.entity_id === "string" && cfg.entity_id
        ? cfg.entity_id
        : DEFAULT_HA_ENTITY_ID,
    token_configured: typeof cfg?.token === "string" && cfg.token.length > 0,
  };
}

/** Convert a validated Home Assistant base URL into a Chrome host-permission pattern. */
export function haOriginPattern(baseUrl) {
  if (typeof baseUrl !== "string" || !baseUrl.trim()) return null;
  try {
    const normalized = normalizeBaseUrl(baseUrl, true);
    const parsed = new URL(normalized);
    return `${parsed.protocol}//${parsed.hostname.toLowerCase()}/*`;
  } catch {
    return null;
  }
}

/** Check whether Chrome optional host permission is granted for the HA base URL. */
export async function hasHaOriginPermission(
  baseUrl,
  permissionsApi = globalThis.chrome?.permissions,
) {
  const pattern = haOriginPattern(baseUrl);
  if (!pattern) return false;
  if (!permissionsApi || typeof permissionsApi.contains !== "function") {
    return false;
  }
  try {
    return Boolean(await permissionsApi.contains({ origins: [pattern] }));
  } catch {
    return false;
  }
}

/** Request Chrome optional host permission for the exact HA origin from a click gesture. */
export async function requestHaOriginPermission(
  baseUrl,
  permissionsApi = globalThis.chrome?.permissions,
) {
  const pattern = haOriginPattern(baseUrl);
  if (!pattern) {
    return {
      granted: false,
      origin: null,
      error: "Invalid Home Assistant base URL.",
    };
  }
  if (!permissionsApi || typeof permissionsApi.request !== "function") {
    return {
      granted: false,
      origin: pattern,
      error: "Chrome optional permissions API is unavailable.",
    };
  }
  try {
    const granted = Boolean(
      await permissionsApi.request({ origins: [pattern] }),
    );
    return {
      granted,
      origin: pattern,
      error: granted ? null : `Host permission denied for ${pattern}.`,
    };
  } catch (error) {
    return {
      granted: false,
      origin: pattern,
      error: error?.message || `Host permission request failed for ${pattern}.`,
    };
  }
}

function sanitizeShortString(value, maxLen = 80) {
  if (typeof value !== "string") return null;
  const cleaned = value.replace(/[\u0000-\u001f\u007f-\u009f]/g, "").trim();
  if (!cleaned) return null;
  return cleaned.slice(0, maxLen);
}

function finiteNumberOrNull(value) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function finiteStateNumberOrNull(stateValue) {
  if (typeof stateValue === "number" && Number.isFinite(stateValue)) {
    return stateValue;
  }
  if (typeof stateValue === "string" && /^\d+$/.test(stateValue.trim())) {
    const parsed = Number(stateValue.trim());
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function sanitizeTimestamp(value) {
  if (typeof value !== "string") return null;
  const trimmed = value.trim();
  if (!trimmed || !Number.isFinite(Date.parse(trimmed))) return null;
  return trimmed.slice(0, 80);
}

function isMaintenanceStale(maintenanceStatus) {
  if (typeof maintenanceStatus !== "string" || !maintenanceStatus) return false;
  const lowered = maintenanceStatus.toLowerCase();
  return STALE_MAINTENANCE_TERMS.some((term) => lowered.includes(term));
}

function buildHaResult(overrides) {
  return {
    status: overrides.status,
    configured: true,
    checked_at: overrides.checked_at,
    ha_live: Boolean(overrides.ha_live),
    active_count: finiteNumberOrNull(overrides.active_count),
    degraded: Boolean(overrides.degraded),
    degraded_reason: sanitizeShortString(overrides.degraded_reason, 80),
    maintenance_status: sanitizeShortString(overrides.maintenance_status, 80),
    last_success: sanitizeTimestamp(overrides.last_success),
    expired_unsent: finiteNumberOrNull(overrides.expired_unsent),
    acknowledged_count: finiteNumberOrNull(overrides.acknowledged_count),
    active_silences_count: finiteNumberOrNull(overrides.active_silences_count),
    error: sanitizeShortString(overrides.error, 40),
  };
}

/** Sanitize a persisted HA health snapshot for state restoration. */
export function sanitizeStoredHaHealth(snapshot) {
  if (!isObject(snapshot) || typeof snapshot.status !== "string") {
    return { status: "not_connected" };
  }
  const allowed = new Set([
    "not_connected",
    "healthy",
    "degraded",
    "unreachable",
    "auth_error",
    "permission_required",
  ]);
  if (!allowed.has(snapshot.status) || snapshot.status === "not_connected") {
    return { status: "not_connected" };
  }
  return buildHaResult({
    ...snapshot,
    checked_at: sanitizeTimestamp(snapshot.checked_at),
  });
}

class ResponseTooLargeError extends Error {
  constructor() {
    super("Response exceeded 128 KiB limit.");
    this.name = "ResponseTooLargeError";
  }
}

async function readBoundedResponseJson(response, sizeController) {
  const headerLength = Number(response.headers?.get?.("content-length"));
  if (Number.isFinite(headerLength) && headerLength > MAX_HA_RESPONSE_BYTES) {
    if (response.body && typeof response.body.cancel === "function") {
      await response.body.cancel().catch(() => {});
    }
    sizeController.abort();
    throw new ResponseTooLargeError();
  }
  if (response.body && typeof response.body.getReader === "function") {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let totalBytes = 0;
    let text = "";
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        totalBytes += value.byteLength;
        if (totalBytes > MAX_HA_RESPONSE_BYTES) {
          await reader.cancel().catch(() => {});
          sizeController.abort();
          throw new ResponseTooLargeError();
        }
        text += decoder.decode(value, { stream: true });
      }
      text += decoder.decode();
    } finally {
      reader.releaseLock();
    }
    return JSON.parse(text);
  }
  if (typeof response.text === "function") {
    const text = await response.text();
    if (new TextEncoder().encode(text).byteLength > MAX_HA_RESPONSE_BYTES) {
      throw new ResponseTooLargeError();
    }
    return JSON.parse(text);
  }
  if (typeof response.json === "function") {
    return await response.json();
  }
  throw new Error("Missing response body.");
}

/** Fetch read-only monitoring health from Home Assistant and return sanitized fields only. */
export async function fetchHaHealth(
  cfg,
  {
    fetchImpl = globalThis.fetch,
    now = () => new Date(),
    hasPermission,
    timeoutMs = HA_FETCH_TIMEOUT_MS,
  } = {},
) {
  if (!cfg || cfg.enabled !== true || !cfg.base_url || !cfg.token) {
    return { status: "not_connected" };
  }
  let validated;
  try {
    validated = validateHaBridgeConfig(cfg);
  } catch {
    return { status: "not_connected" };
  }
  if (!validated.enabled || !validated.base_url || !validated.token) {
    return { status: "not_connected" };
  }

  const nowValue = typeof now === "function" ? now() : new Date();
  const nowMs =
    nowValue instanceof Date ? nowValue.getTime() : Date.parse(nowValue);
  const safeNowMs = Number.isFinite(nowMs) ? nowMs : Date.now();
  const checkedAt = new Date(safeNowMs).toISOString();

  const pattern = haOriginPattern(validated.base_url);
  if (!pattern) {
    return { status: "not_connected" };
  }

  if (typeof hasPermission === "function") {
    let permitted = false;
    try {
      permitted = Boolean(await hasPermission(pattern));
    } catch {
      permitted = false;
    }
    if (!permitted) {
      return buildHaResult({
        status: "permission_required",
        checked_at: checkedAt,
        error: "permission_required",
      });
    }
  }

  const url = `${validated.base_url}/api/states/${encodeURIComponent(validated.entity_id)}`;
  const timeoutSignal = AbortSignal.timeout(timeoutMs);
  const sizeController = new AbortController();
  const signal =
    typeof AbortSignal.any === "function"
      ? AbortSignal.any([timeoutSignal, sizeController.signal])
      : timeoutSignal;

  let onAbort;
  const timeoutRace = new Promise((_, reject) => {
    onAbort = () => reject(new DOMException("Timed out", "TimeoutError"));
    if (timeoutSignal.aborted) onAbort();
    else timeoutSignal.addEventListener("abort", onAbort, { once: true });
  });

  try {
    let response;
    try {
      response = await Promise.race([
        fetchImpl(url, {
          method: "GET",
          headers: {
            Authorization: `Bearer ${validated.token}`,
            Accept: "application/json",
          },
          redirect: "error",
          credentials: "omit",
          cache: "no-store",
          signal,
        }),
        timeoutRace,
      ]);
    } catch (error) {
      const timedOut = error?.name === "TimeoutError" || timeoutSignal.aborted;
      return buildHaResult({
        status: "unreachable",
        checked_at: checkedAt,
        error: timedOut ? "timeout" : "network_error",
      });
    }

    if (response.status === 401 || response.status === 403) {
      return buildHaResult({
        status: "auth_error",
        checked_at: checkedAt,
        error: response.status === 401 ? "unauthorized" : "forbidden",
      });
    }
    if (response.status === 404) {
      return buildHaResult({
        status: "unreachable",
        checked_at: checkedAt,
        error: "entity_not_found",
      });
    }
    if (!response.ok) {
      return buildHaResult({
        status: "unreachable",
        checked_at: checkedAt,
        error: `http_${response.status}`,
      });
    }

    let payload;
    try {
      payload = await Promise.race([
        readBoundedResponseJson(response, sizeController),
        timeoutRace,
      ]);
    } catch (error) {
      if (error instanceof ResponseTooLargeError) {
        return buildHaResult({
          status: "unreachable",
          checked_at: checkedAt,
          error: "response_too_large",
        });
      }
      if (error?.name === "TimeoutError" || timeoutSignal.aborted) {
        return buildHaResult({
          status: "unreachable",
          checked_at: checkedAt,
          error: "timeout",
        });
      }
      if (error instanceof SyntaxError) {
        return buildHaResult({
          status: "unreachable",
          checked_at: checkedAt,
          error: "invalid_json",
        });
      }
      return buildHaResult({
        status: "unreachable",
        checked_at: checkedAt,
        error: "network_error",
      });
    }

    if (!isObject(payload)) {
      return buildHaResult({
        status: "unreachable",
        checked_at: checkedAt,
        error: "invalid_json",
      });
    }

    const attrs = isObject(payload.attributes) ? payload.attributes : {};
    const rawState =
      typeof payload?.state === "string"
        ? payload.state.trim().toLowerCase()
        : "";
    const stateUnavailableOrUnknown =
      rawState === "unavailable" || rawState === "unknown";
    const haLive = !stateUnavailableOrUnknown && attrs.shadow === false;
    const activeCount =
      attrs.active_count !== undefined
        ? finiteNumberOrNull(attrs.active_count)
        : finiteStateNumberOrNull(payload.state);
    const degradedReason = sanitizeShortString(attrs.degraded_reason, 80);
    const effectiveDegradedReason = stateUnavailableOrUnknown
      ? degradedReason ||
        (rawState === "unavailable" ? "sensor_unavailable" : "sensor_unknown")
      : degradedReason;
    const maintenanceStatus = sanitizeShortString(attrs.maintenance_status, 80);
    const lastSuccess = sanitizeTimestamp(attrs.last_success);
    const lastSuccessMs = lastSuccess ? Date.parse(lastSuccess) : NaN;
    const staleByLastSuccess =
      Number.isFinite(lastSuccessMs) &&
      safeNowMs - lastSuccessMs > HA_STALE_AFTER_MS;
    const staleByMaintenance = isMaintenanceStale(maintenanceStatus);
    const degraded =
      stateUnavailableOrUnknown ||
      attrs.evidence_degraded === true ||
      attrs.output_blocked === true ||
      Boolean(degradedReason) ||
      staleByLastSuccess ||
      staleByMaintenance;

    return buildHaResult({
      status: degraded ? "degraded" : "healthy",
      checked_at: checkedAt,
      ha_live: haLive,
      active_count: activeCount,
      degraded,
      degraded_reason: effectiveDegradedReason,
      maintenance_status: maintenanceStatus,
      last_success: lastSuccess,
      expired_unsent: finiteNumberOrNull(attrs.expired_unsent),
      acknowledged_count: finiteNumberOrNull(attrs.acknowledged_count),
      active_silences_count: finiteNumberOrNull(attrs.active_silences_count),
      error: null,
    });
  } finally {
    if (onAbort) timeoutSignal.removeEventListener("abort", onAbort);
  }
}
