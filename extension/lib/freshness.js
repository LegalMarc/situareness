export function sourceFreshness(source, now = Date.now()) {
  if (source?.enabled === false || source?.runtime_support === "proposed")
    return "disabled";
  if (!source || source.status === "error" || source.status === "permission_required")
    return "error";
  const stamp = Date.parse(source.last_success_at || "");
  if (!Number.isFinite(stamp)) return source.status === "ok" ? "stale" : "idle";
  const interval = Number(source.interval_minutes);
  const staleAfterMinutes =
    Number.isFinite(interval) && interval > 0 ? Math.max(2, interval * 2) : 30;
  const staleAfter = staleAfterMinutes * 60_000;
  const cacheAgeSeconds = source?.http_meta?.age_seconds;
  if (
    source?.http_meta?.clock_skew === true ||
    (typeof cacheAgeSeconds === "number" &&
      Number.isFinite(cacheAgeSeconds) &&
      cacheAgeSeconds * 1000 > staleAfter)
  ) {
    return "stale";
  }
  return stamp > now || now - stamp > staleAfter ? "stale" : "ok";
}

export function describeSourceState(source, now = Date.now()) {
  if (source?.runtime_support === "proposed") {
    return {
      code: "unsupported_proposed",
      label: "Unsupported · proposed",
      detail:
        source.access_status === "manual_only"
          ? "Manual or HTML channel only; no verified runtime adapter."
          : "Researched candidate; runtime adapter not enabled.",
    };
  }
  if (source?.enabled === false) {
    return {
      code: "disabled",
      label: "Disabled",
      detail: "Source is currently disabled in settings.",
    };
  }
  if (source?.status === "permission_required") {
    return {
      code: "permission_required",
      label: "Permission required",
      detail:
        source.last_error ||
        "Grant optional host permission for this source origin in settings.",
    };
  }
  const freshness = sourceFreshness(source, now);
  if (freshness === "error") {
    return {
      code: "failed",
      label: "Failed · cached data retained",
      detail: source?.last_error || "Last collection attempt failed.",
    };
  }
  if (freshness === "stale") {
    const httpAge = source?.http_meta?.age_seconds;
    const skew = source?.http_meta?.clock_skew;
    const reasons = [];
    if (typeof httpAge === "number" && Number.isFinite(httpAge)) {
      reasons.push(`HTTP cache Age ${httpAge}s`);
    }
    if (skew) reasons.push("remote HTTP clock skew detected");
    const detail = reasons.length
      ? `Authentic source, stale measurement (${reasons.join(", ")}).`
      : "Authentic source, overdue fetch or local clock skew.";
    return {
      code: "authentic_but_stale",
      label: "Authentic · stale",
      detail,
    };
  }
  if (freshness === "ok") {
    if (source?.event_count === 0) {
      return {
        code: "healthy_no_items",
        label: "Healthy · no current items",
        detail:
          "Source responded cleanly with zero current items (absence is not an all-clear).",
      };
    }
    return {
      code: "healthy_active",
      label: "Healthy",
      detail: "Latest fetch succeeded within polling interval.",
    };
  }
  return {
    code: "idle",
    label: "Awaiting first collection",
    detail: "Enabled source has not completed a fetch yet.",
  };
}
