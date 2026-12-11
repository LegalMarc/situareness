export const BUNDLED_HOSTS = Object.freeze([
  "api.weather.gov",
  "earthquake.usgs.gov",
  "feeds.bbci.co.uk",
]);

export function originPatternForUrl(value) {
  if (typeof value !== "string" || value.length > 4096) return null;
  try {
    const parsed = new URL(value);
    if (
      parsed.protocol !== "https:" ||
      parsed.username ||
      parsed.password ||
      !parsed.hostname
    ) {
      return null;
    }
    return `https://${parsed.hostname.toLowerCase()}/*`;
  } catch {
    return null;
  }
}

export function isBundledOriginUrl(value) {
  try {
    const host = new URL(value).host.toLowerCase();
    return BUNDLED_HOSTS.includes(host);
  } catch {
    return false;
  }
}

export async function hasOriginPermission(
  url,
  permissionsApi = globalThis.chrome?.permissions,
) {
  const pattern = originPatternForUrl(url);
  if (!pattern) return false;
  if (!permissionsApi || typeof permissionsApi.contains !== "function") {
    return isBundledOriginUrl(url);
  }
  try {
    return Boolean(await permissionsApi.contains({ origins: [pattern] }));
  } catch {
    return false;
  }
}

export async function requestOriginPermission(
  url,
  permissionsApi = globalThis.chrome?.permissions,
) {
  const pattern = originPatternForUrl(url);
  if (!pattern) {
    return { granted: false, origin: null, error: "Invalid HTTPS source URL." };
  }
  if (!permissionsApi || typeof permissionsApi.request !== "function") {
    return {
      granted: false,
      origin: pattern,
      error: "Chrome optional permissions API is unavailable.",
    };
  }
  try {
    const granted = Boolean(await permissionsApi.request({ origins: [pattern] }));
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

export async function removeOriginPermission(
  url,
  permissionsApi = globalThis.chrome?.permissions,
) {
  const pattern = originPatternForUrl(url);
  if (!pattern) return false;
  if (!permissionsApi || typeof permissionsApi.remove !== "function") {
    return false;
  }
  try {
    return Boolean(await permissionsApi.remove({ origins: [pattern] }));
  } catch {
    return false;
  }
}
