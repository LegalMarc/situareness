"""HA-002: Authenticated read-only GET /api/situareness/health HTTP bridge.

Exposes sanitized ARMED / DEGRADED / SHADOW status to the optional LAN
appliance or Chrome room with zero write privileges and zero private
footprints, coordinates, device identifiers, or credentials.
"""

from __future__ import annotations

from .const import DOMAIN
from .delivery import live
from .relay import native_poll_backstop_active, relay_enabled

HEALTH_API_URL = "/api/situareness/health"
HEALTH_API_NAME = "api:situareness:health"

ALLOWED_HEALTH_STATUSES = frozenset({"ARMED", "DEGRADED", "SHADOW"})

try:
    from homeassistant.components.http import HomeAssistantView as _HAView
except Exception:  # pragma: no cover - fallback for stdlib unit test environment

    class _HAView:
        """Minimal stand-in when Home Assistant HTTP is not imported."""

        url: str = ""
        name: str = ""
        requires_auth: bool = True

        def json(self, result, status_code: int = 200):
            return {"status_code": status_code, "body": result}


def derive_health_status(snapshot: dict | None, config: dict | None = None) -> str:
    """Derive sanitized ARMED / DEGRADED / SHADOW state from a coordinator snapshot."""
    snap = snapshot if isinstance(snapshot, dict) else {}
    degraded = bool(
        snap.get("evidence_degraded")
        or snap.get("quarantine_ambiguous")
        or snap.get("degraded_reason")
        or (isinstance(snap.get("expired_unsent"), int) and snap["expired_unsent"] > 0)
        or snap.get("stopped")
        or snap.get("status") == "degraded"
    )
    if degraded:
        return "DEGRADED"
    if isinstance(config, dict):
        is_live = live(config)
    else:
        is_live = snap.get("mode") == "live"
    return "ARMED" if is_live else "SHADOW"


def build_health_payload(snapshot: dict | None, config: dict | None = None) -> dict:
    """Build a strictly sanitized read-only health response payload.

    Never includes private location points, names, phone services, speakers,
    TTS entities, Bearer tokens, raw config, or alert instructions.
    """
    snap = snapshot if isinstance(snapshot, dict) else {}
    status = derive_health_status(snap, config)
    is_live = live(config) if isinstance(config, dict) else snap.get("mode") == "live"
    return {
        "status": status,
        "mode": "live" if is_live else "shadow",
        "degraded": status == "DEGRADED",
        "evidence_degraded": bool(snap.get("evidence_degraded", False)),
        "quarantine_ambiguous": bool(snap.get("quarantine_ambiguous", False)),
        "degraded_reason": (
            snap.get("degraded_reason")
            if isinstance(snap.get("degraded_reason"), str)
            else None
        ),
        "partial": bool(snap.get("partial", False)),
        "active_count": int(snap.get("active_count", 0) or 0),
        "pending_count": int(snap.get("pending_count", 0) or 0),
        "deliverable_count": int(snap.get("deliverable_count", 0) or 0),
        "suspended_count": int(snap.get("suspended_count", 0) or 0),
        "expired_unsent": int(snap.get("expired_unsent", 0) or 0),
        "last_success": (
            snap.get("last_success")
            if isinstance(snap.get("last_success"), str)
            else None
        ),
        "native_poll_backstop_active": native_poll_backstop_active(config),
        "relay_enabled": relay_enabled(config),
    }


def _select_coordinator(hass):
    domain_data = getattr(hass, "data", None)
    if not isinstance(domain_data, dict):
        return None
    entries = domain_data.get(DOMAIN)
    if not isinstance(entries, dict):
        return None
    for value in entries.values():
        if hasattr(value, "data") and hasattr(value, "config"):
            return value
    return None


class SituarenessHealthView(_HAView):
    """Authenticated read-only GET /api/situareness/health view."""

    url = HEALTH_API_URL
    name = HEALTH_API_NAME
    requires_auth = True

    def __init__(self, hass=None) -> None:
        self._hass = hass

    async def get(self, request):
        """Return sanitized ARMED / DEGRADED / SHADOW JSON with zero write side effects."""
        hass = self._hass
        if hass is None and hasattr(request, "app"):
            app = request.app
            if isinstance(app, dict):
                hass = app.get("hass")
        coordinator = _select_coordinator(hass) if hass is not None else None
        snapshot = (
            getattr(coordinator, "data", None) if coordinator is not None else None
        )
        config = (
            getattr(coordinator, "config", None) if coordinator is not None else None
        )
        payload = build_health_payload(snapshot, config)
        return self.json(payload, status_code=200)


def register_health_view(hass) -> bool:
    """Register the read-only health view once per Home Assistant instance."""
    http = getattr(hass, "http", None)
    if http is None or not hasattr(http, "register_view"):
        return False
    domain_data = hass.data.setdefault(DOMAIN, {})
    if domain_data.get("_health_view_registered"):
        return False
    http.register_view(SituarenessHealthView(hass))
    domain_data["_health_view_registered"] = True
    return True
