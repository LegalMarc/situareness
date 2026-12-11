"""Validate private administrator-owned configuration."""

import math
import re
from .domain import timestamp

STATES = {"NY", "DC"}
IDENT = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
SERVICE = re.compile(r"^mobile_app_[a-z0-9_]+$")
ENTITY = re.compile(r"^[a-z_]+\.[a-z0-9_]+$")


def _validate_phones(phones, field_name="phones"):
    if (
        not isinstance(phones, list)
        or len(phones) > 50
        or any(not isinstance(x, str) or not SERVICE.fullmatch(x) for x in phones)
    ):
        raise ValueError(f"invalid {field_name}")
    return list(dict.fromkeys(phones))


def _bounded_int(raw_obj, key, default, low, high, prefix):
    if key not in raw_obj:
        return default
    val = raw_obj[key]
    if isinstance(val, bool) or not isinstance(val, int) or not low <= val <= high:
        raise ValueError(f"{prefix}.{key} must be an integer in {low}..{high}")
    return val


def validate(raw):
    if not isinstance(raw, dict):
        raise ValueError("configuration must be an object")
    states = raw.get("states", sorted(STATES))
    if (
        not isinstance(states, list)
        or not states
        or len(states) > 10
        or any(
            not isinstance(s, str) or not re.fullmatch(r"[A-Z]{2}", s) for s in states
        )
    ):
        raise ValueError("states must be a nonempty list of state codes")
    locations = raw.get("locations", {})
    if not isinstance(locations, dict) or len(locations) > 50:
        raise ValueError("locations must be an object")
    speaker_count = 0
    for name, loc in locations.items():
        if (
            not isinstance(name, str)
            or not IDENT.fullmatch(name)
            or not isinstance(loc, dict)
        ):
            raise ValueError("invalid location")
        name_value = loc.get("name", name)
        if (
            not isinstance(name_value, str)
            or not name_value.strip()
            or len(name_value) > 100
            or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in name_value)
        ):
            raise ValueError("invalid location name")
        p = loc.get("point")
        if p is not None and (
            not isinstance(p, list)
            or len(p) != 2
            or any(
                isinstance(v, bool)
                or not isinstance(v, (int, float))
                or not math.isfinite(v)
                for v in p
            )
            or not -180 <= p[0] <= 180
            or not -90 <= p[1] <= 90
        ):
            raise ValueError("invalid point")
        speakers = loc.get("speakers", [])
        if not isinstance(speakers, list) or any(
            not isinstance(x, str)
            or not ENTITY.fullmatch(x)
            or not x.startswith("media_player.")
            for x in speakers
        ):
            raise ValueError("invalid speakers")
        speaker_count += len(speakers)
    if speaker_count > 100:
        raise ValueError("too many speakers")
    phones = _validate_phones(raw.get("phones", []), field_name="phone services")
    approved = raw.get("approved_rules", {})
    if not isinstance(approved, dict) or len(approved) > 100:
        raise ValueError("invalid approved rules")
    for event, prefixes in approved.items():
        if (
            not isinstance(event, str)
            or not event.strip()
            or len(event) > 100
            or not isinstance(prefixes, list)
            or not prefixes
            or len(prefixes) > 50
            or any(
                not isinstance(p, str) or len(p.strip()) < 10 or len(p) > 300
                for p in prefixes
            )
        ):
            raise ValueError("invalid event or instruction prefixes")
    tts = raw.get("tts_entity")
    if tts is not None and (
        not isinstance(tts, str)
        or not ENTITY.fullmatch(tts)
        or not tts.startswith("tts.")
    ):
        raise ValueError("invalid TTS entity")
    for key in (
        "live_enabled",
        "commissioning_passed",
        "allow_zone_geometry_qualification",
    ):
        if key in raw and not isinstance(raw[key], bool):
            raise ValueError(f"{key} must be boolean")
    nwws_raw = raw.get("nwws_oi")
    if nwws_raw is None:
        nwws_raw = {}
    elif not isinstance(nwws_raw, dict):
        raise ValueError("nwws_oi must be an object")
    if "enabled" in nwws_raw and not isinstance(nwws_raw["enabled"], bool):
        raise ValueError("nwws_oi.enabled must be boolean")
    for secret_key in ("host", "username", "password"):
        val = nwws_raw.get(secret_key)
        if val is not None and (
            not isinstance(val, str)
            or len(val) > 256
            or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in val)
        ):
            raise ValueError(f"invalid nwws_oi.{secret_key}")
    if "credentials_configured" in nwws_raw:
        if not isinstance(nwws_raw["credentials_configured"], bool):
            raise ValueError("nwws_oi.credentials_configured must be boolean")
        credentials_configured = nwws_raw["credentials_configured"]
    else:
        credentials_configured = all(
            isinstance(nwws_raw.get(k), str) and bool(nwws_raw[k].strip())
            for k in ("host", "username", "password")
        )
    ack = raw.get("acknowledge_degraded_at")
    if ack is not None:
        if (
            not isinstance(ack, str)
            or not ack.strip()
            or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in ack)
        ):
            raise ValueError("acknowledge_degraded_at must be a string")
        ack_stripped = ack.strip()
        ack_ts = timestamp(ack_stripped) if len(ack_stripped) <= 100 else None
        ack = ack_ts.isoformat() if ack_ts is not None else ack_stripped[:101]
    maint_raw = raw.get("maintenance", {}) if "maintenance" in raw else {}
    if not isinstance(maint_raw, dict):
        raise ValueError("maintenance must be an object")
    maintenance = {
        "stale_after_seconds": _bounded_int(
            maint_raw, "stale_after_seconds", 300, 60, 86400, "maintenance"
        ),
        "cooldown_seconds": _bounded_int(
            maint_raw, "cooldown_seconds", 900, 60, 86400, "maintenance"
        ),
        "phones": _validate_phones(
            maint_raw.get("phones", []) if "phones" in maint_raw else [],
            field_name="maintenance.phones",
        ),
    }
    repeat_raw = raw.get("repeat_policy", {}) if "repeat_policy" in raw else {}
    if not isinstance(repeat_raw, dict):
        raise ValueError("repeat_policy must be an object")
    repeat_policy = {
        "max_repeats": _bounded_int(
            repeat_raw, "max_repeats", 0, 0, 5, "repeat_policy"
        ),
        "interval_seconds": _bounded_int(
            repeat_raw, "interval_seconds", 300, 60, 3600, "repeat_policy"
        ),
    }
    return {
        "states": list(dict.fromkeys(states)),
        "locations": locations,
        "phones": phones,
        "approved_rules": approved,
        "tts_entity": tts,
        "live_enabled": raw.get("live_enabled", False),
        "commissioning_passed": raw.get("commissioning_passed", False),
        "allow_zone_geometry_qualification": raw.get(
            "allow_zone_geometry_qualification", False
        ),
        "nwws_oi": {
            "enabled": nwws_raw.get("enabled", False),
            "credentials_configured": credentials_configured,
        },
        "acknowledge_degraded_at": ack,
        "maintenance": maintenance,
        "repeat_policy": repeat_policy,
    }
