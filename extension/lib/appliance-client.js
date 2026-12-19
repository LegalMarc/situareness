// Optional hybrid LAN Appliance client (APP-006 / APP-007 browser side).
// Uses 100% extension-context fetch/streams (Chrome 142-156 LNA compliant).

const PRIVATE_LAN_HOST =
  /^(localhost|127\.0\.0\.1|[a-z0-9-]+\.local|192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})$/i;

export function validateApplianceUrl(rawUrl) {
  if (typeof rawUrl !== "string" || !rawUrl.trim() || rawUrl.length > 512) {
    throw new Error("Invalid appliance URL.");
  }
  let parsed;
  try {
    parsed = new URL(rawUrl.trim());
  } catch {
    throw new Error("Invalid appliance URL.");
  }
  if (
    (parsed.protocol !== "http:" && parsed.protocol !== "https:") ||
    parsed.username ||
    parsed.password ||
    !PRIVATE_LAN_HOST.test(parsed.hostname)
  ) {
    throw new Error("Invalid appliance URL: must be a local or LAN origin without credentials.");
  }
  return parsed.origin;
}

export function validatePin(pin) {
  const s = typeof pin === "string" ? pin.trim() : String(pin ?? "");
  if (!/^\d{6}$/.test(s)) {
    throw new Error("Invalid pairing PIN: must be 6 digits.");
  }
  return s;
}

export function parseSseChunk(buffer, chunk) {
  const text = buffer + chunk;
  const blocks = text.split(/\r?\n\r?\n/);
  const remainder = blocks.pop() ?? "";
  const events = [];
  for (const block of blocks) {
    if (!block.trim()) continue;
    let event = "message";
    let id = null;
    const dataLines = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith(":")) continue;
      const idx = line.indexOf(":");
      const field = idx === -1 ? line : line.slice(0, idx);
      const value = idx === -1 ? "" : line.slice(idx + 1).replace(/^ /, "");
      if (field === "event") event = value;
      else if (field === "id") id = value;
      else if (field === "data") dataLines.push(value);
    }
    const rawData = dataLines.join("\n");
    let data = rawData;
    try {
      data = JSON.parse(rawData);
    } catch {
      // Keep raw string if not JSON.
    }
    events.push({ event, id, data });
  }
  return { events, remainder };
}

export class ApplianceClient {
  constructor({ baseUrl, token = null, fetcher = fetch, timeoutMs = 8000 } = {}) {
    this.baseUrl = validateApplianceUrl(baseUrl);
    this.token = typeof token === "string" && token.trim() ? token.trim() : null;
    this.fetcher = fetcher;
    this.timeoutMs = timeoutMs;
  }

  _headers(extra = {}, includeAuth = true) {
    const headers = { ...extra };
    if (includeAuth && this.token) {
      headers.Authorization = `Bearer ${this.token}`;
    }
    return headers;
  }

  async _request(path, { method = "GET", body = null, auth = true, responseType = "json", headers = {} } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      const response = await this.fetcher(`${this.baseUrl}${path}`, {
        method,
        signal: controller.signal,
        redirect: "error",
        credentials: "omit",
        cache: "no-store",
        headers: this._headers(
          body !== null ? { "Content-Type": "application/json", ...headers } : headers,
          auth,
        ),
        ...(body !== null ? { body: JSON.stringify(body) } : {}),
      });
      if (!response.ok) {
        throw new Error(`Appliance returned HTTP ${response.status}.`);
      }
      if (responseType === "arrayBuffer") return await response.arrayBuffer();
      return await response.json();
    } finally {
      clearTimeout(timer);
    }
  }

  async health() {
    return this._request("/api/v1/health");
  }

  async pair(pin) {
    const validPin = validatePin(pin);
    const res = await this._request("/api/v1/pair", {
      method: "POST",
      body: { pin: validPin },
      auth: false,
    });
    if (typeof res?.token === "string" && res.token.trim()) {
      this.token = res.token.trim();
    }
    return res;
  }

  async events(params = {}) {
    const qs = new URLSearchParams();
    if (params.since) qs.set("since", String(params.since));
    if (params.limit != null) qs.set("limit", String(params.limit));
    if (params.level != null) qs.set("level", String(params.level));
    if (params.domain != null) qs.set("domain", String(params.domain));
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return this._request(`/api/v1/events${suffix}`);
  }

  async cameras() {
    return this._request("/api/v1/cameras");
  }

  async rfStatus() {
    return this._request("/api/v1/rf/status");
  }

  async rfClip(clipId) {
    if (typeof clipId !== "string" || !/^[a-zA-Z0-9._-]+$/.test(clipId)) {
      throw new Error("Invalid RF clip ID.");
    }
    return this._request(`/api/v1/rf/clips/${encodeURIComponent(clipId)}.opus`, {
      responseType: "arrayBuffer",
      headers: { Accept: "audio/ogg, audio/opus" },
    });
  }

  async haHealth() {
    return this._request("/api/v1/ha/health");
  }

  async connectStream({ onEvent, onError, signal } = {}) {
    const response = await this.fetcher(`${this.baseUrl}/api/v1/stream`, {
      method: "GET",
      signal,
      redirect: "error",
      credentials: "omit",
      cache: "no-store",
      headers: this._headers({ Accept: "text/event-stream" }),
    });
    if (!response.ok || !response.body) {
      throw new Error(`Appliance stream failed (${response.status}).`);
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        const parsed = parseSseChunk(buffer, decoder.decode(value, { stream: true }));
        buffer = parsed.remainder;
        for (const ev of parsed.events) {
          if (typeof onEvent === "function") onEvent(ev);
        }
      }
    } catch (error) {
      if (typeof onError === "function") onError(error);
      else throw error;
    } finally {
      reader.releaseLock();
    }
  }
}
