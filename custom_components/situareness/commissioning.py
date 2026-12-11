"""Health maintenance, alert acknowledgment, repeat, silence, and output-stop helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json

from .domain import timestamp

MAX_ACKNOWLEDGMENTS = 200
MAX_SILENCES = 100
MAX_OUTPUT_STOPS = 200
MAINTENANCE_CHANNEL = "situareness_maintenance"
VALID_SILENCE_SCOPES = frozenset({"location", "event", "incident"})
_ENROLLMENT_NOTE = (
    "Home Assistant service acceptance does not establish human receipt; "
    "physical tests (locked screen, mute/Focus, Wi-Fi/cellular, and coordinated "
    "audible speaker tests) are required before commissioning."
)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in value)


def _parse_ts(value, *, field_name: str, required: bool = True) -> datetime | None:
    if value is None:
        if required:
            raise ValueError(f"{field_name} is required")
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError(f"{field_name} must include timezone offset")
        utc = value.astimezone(timezone.utc)
        if not 2 <= utc.year <= 9998:
            raise ValueError(f"{field_name} year out of range")
        return utc
    if isinstance(value, str):
        parsed = timestamp(value)
        if parsed is not None:
            return parsed
    raise ValueError(f"{field_name} must be a valid timezone-aware timestamp")


def _validate_token(
    value, *, field_name: str, max_len: int = 512, reject_wildcards: bool = False
) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string")
    if _has_control_chars(value):
        raise ValueError(f"invalid {field_name}")
    stripped = value.strip()
    if not stripped or len(stripped) > max_len:
        raise ValueError(f"invalid {field_name}")
    if reject_wildcards and ("*" in stripped or "?" in stripped):
        raise ValueError(f"{field_name} must not contain wildcards")
    return stripped


def _validate_int_range(value, *, field_name: str, low: int, high: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not low <= value <= high
    ):
        raise ValueError(f"{field_name} must be an integer in {low}..{high}")
    return value


def _sanitize_reason(reason) -> str | None:
    if reason is None:
        return None
    if not isinstance(reason, str):
        raise ValueError("reason must be a string")
    cleaned = "".join(
        " " if ch in ("\r", "\n", "\t") else ch
        for ch in reason
        if ch in ("\r", "\n", "\t") or not (ord(ch) < 32 or 127 <= ord(ch) <= 159)
    )
    normalized = " ".join(cleaned.split())[:200].strip()
    return normalized or None


def evaluate_maintenance_notice(
    last_success,
    now,
    degraded: bool,
    degraded_reason: str | None,
    stale_after_seconds: int = 300,
    last_notice_at=None,
    cooldown_seconds: int = 900,
) -> dict | None:
    """Return a quiet maintenance notice descriptor or None when healthy/in cooldown."""
    now_ts = _parse_ts(now, field_name="now")
    last_success_ts = _parse_ts(last_success, field_name="last_success", required=False)
    last_notice_ts = _parse_ts(
        last_notice_at, field_name="last_notice_at", required=False
    )
    stale_secs = _validate_int_range(
        stale_after_seconds,
        field_name="stale_after_seconds",
        low=60,
        high=86400,
    )
    cooldown_secs = _validate_int_range(
        cooldown_seconds,
        field_name="cooldown_seconds",
        low=60,
        high=86400,
    )
    is_stale = (
        last_success_ts is not None
        and (now_ts - last_success_ts).total_seconds() >= stale_secs
    )
    is_degraded = bool(degraded)
    if not is_stale and not is_degraded:
        return None
    if last_notice_ts is not None:
        elapsed = (now_ts - last_notice_ts).total_seconds()
        if 0 <= elapsed < cooldown_secs:
            return None
    if is_stale:
        elapsed_mins = max(1, int((now_ts - last_success_ts).total_seconds() // 60))
        return {
            "channel": MAINTENANCE_CHANNEL,
            "quiet": True,
            "reason": "stale_collector",
            "title": "Situareness collector stale",
            "message": (
                f"Situareness has not completed a poll in {elapsed_mins} minute(s). "
                "Check Home Assistant connectivity and rely on official alert channels."
            ),
        }
    safe_reason = (
        degraded_reason
        if isinstance(degraded_reason, str)
        and degraded_reason
        and all(ch.isalnum() or ch == "_" for ch in degraded_reason)
        else "unknown"
    )
    return {
        "channel": MAINTENANCE_CHANNEL,
        "quiet": True,
        "reason": "degraded",
        "title": "Situareness monitoring degraded",
        "message": (
            f"Situareness monitoring is degraded (reason: {safe_reason}). "
            "Inspect situareness_degraded in Home Assistant and rely on official alert channels."
        ),
    }


class AcknowledgmentRegistry:
    """Bounded FIFO registry of household alert acknowledgments by (incident_id, fingerprint)."""

    MAX_ACKNOWLEDGMENTS = MAX_ACKNOWLEDGMENTS

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], dict] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def __bool__(self) -> bool:
        return bool(self._entries)

    def acknowledge(
        self, incident_id: str, fingerprint: str, now, by: str | None = None
    ) -> dict:
        """Record an acknowledgment for one specific (incident_id, fingerprint)."""
        iid = _validate_token(incident_id, field_name="incident_id", max_len=512)
        fp = _validate_token(fingerprint, field_name="fingerprint", max_len=256)
        ack_ts = _parse_ts(now, field_name="now")
        actor: str | None = None
        if by is not None:
            if not isinstance(by, str):
                raise ValueError("by must be a string")
            stripped_by = by.strip()
            if len(stripped_by) > 100 or _has_control_chars(stripped_by):
                raise ValueError("invalid by")
            actor = stripped_by or None
        key = (iid, fp)
        if key not in self._entries and len(self._entries) >= self.MAX_ACKNOWLEDGMENTS:
            self._entries.pop(next(iter(self._entries)))
        entry = {
            "incident_id": iid,
            "fingerprint": fp,
            "acknowledged_at": ack_ts.isoformat(),
            "by": actor,
        }
        self._entries[key] = entry
        return dict(entry)

    def is_acknowledged(self, incident_id: str, fingerprint: str) -> bool:
        """Return True only when the exact (incident_id, fingerprint) was acknowledged."""
        if not isinstance(incident_id, str) or not isinstance(fingerprint, str):
            return False
        return (incident_id, fingerprint) in self._entries

    def to_list(self) -> list[dict]:
        """Serialize acknowledgments as a bounded JSON-safe list."""
        return [dict(entry) for entry in self._entries.values()]

    @classmethod
    def from_list(cls, data) -> AcknowledgmentRegistry:
        """Validate and restore an AcknowledgmentRegistry from persisted list data."""
        if not isinstance(data, list) or len(data) > cls.MAX_ACKNOWLEDGMENTS:
            raise ValueError("acknowledgments must be a bounded list")
        registry = cls()
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("acknowledgment entry must be an object")
            registry.acknowledge(
                item.get("incident_id"),
                item.get("fingerprint"),
                item.get("acknowledged_at"),
                by=item.get("by"),
            )
        return registry


@dataclass(frozen=True)
class RepeatPolicy:
    """Bounded repeat configuration for unacknowledged active live alerts."""

    max_repeats: int = 0
    interval_seconds: int = 300

    def __post_init__(self) -> None:
        _validate_int_range(self.max_repeats, field_name="max_repeats", low=0, high=5)
        _validate_int_range(
            self.interval_seconds, field_name="interval_seconds", low=60, high=3600
        )


def plan_repeats(
    policy: RepeatPolicy,
    config: dict,
    record: dict | None,
    incident_id: str,
    fingerprint: str,
    first_delivered_at,
    repeats_sent: int,
    now,
    acknowledged: bool,
    silenced: bool,
    stopped: bool,
) -> dict | None:
    """Return at most one due repeat descriptor when live, active, and unsuppressed."""
    from .delivery import live

    if not isinstance(policy, RepeatPolicy):
        raise ValueError("policy must be a RepeatPolicy")
    if policy.max_repeats <= 0 or not live(config):
        return None
    if acknowledged or silenced or stopped:
        return None
    if not isinstance(record, dict):
        return None
    if record.get("state") != "active" or record.get("fingerprint") != fingerprint:
        return None
    if (
        isinstance(repeats_sent, bool)
        or not isinstance(repeats_sent, int)
        or not 0 <= repeats_sent < policy.max_repeats
    ):
        return None
    now_ts = _parse_ts(now, field_name="now")
    first_ts = _parse_ts(
        first_delivered_at, field_name="first_delivered_at", required=False
    )
    if first_ts is None or first_ts > now_ts:
        return None
    repeat_index = repeats_sent + 1
    due_seconds = policy.interval_seconds * repeat_index
    if (now_ts - first_ts).total_seconds() < due_seconds:
        return None
    key = hashlib.sha256(
        json.dumps([incident_id, fingerprint, "repeat", repeat_index]).encode("utf-8")
    ).hexdigest()
    return {
        "key": key,
        "incident_id": incident_id,
        "fingerprint": fingerprint,
        "repeat_index": repeat_index,
        "due_at": datetime.fromtimestamp(
            first_ts.timestamp() + due_seconds, tz=timezone.utc
        ).isoformat(),
    }


class SilenceRegistry:
    """Bounded registry of time-limited silences scoped to location, event, or incident."""

    MAX_SILENCES = MAX_SILENCES

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], dict] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def __bool__(self) -> bool:
        return bool(self._entries)

    def _prune_expired(self, now_ts: datetime) -> None:
        expired_keys = [
            key
            for key, entry in self._entries.items()
            if (_parse_ts(entry["expires_at"], field_name="expires_at") <= now_ts)
        ]
        for key in expired_keys:
            self._entries.pop(key, None)

    def add(
        self,
        scope_type: str,
        scope_value: str,
        duration_minutes: int,
        now,
        reason: str | None = None,
    ) -> dict:
        """Add or update an explicit bounded silence without wildcards."""
        if not isinstance(scope_type, str) or scope_type not in VALID_SILENCE_SCOPES:
            raise ValueError("scope_type must be location, event, or incident")
        value = _validate_token(
            scope_value,
            field_name="scope_value",
            max_len=512,
            reject_wildcards=True,
        )
        mins = _validate_int_range(
            duration_minutes, field_name="duration_minutes", low=1, high=1440
        )
        now_ts = _parse_ts(now, field_name="now")
        clean_reason = _sanitize_reason(reason)
        self._prune_expired(now_ts)
        key = (scope_type, value)
        if key not in self._entries and len(self._entries) >= self.MAX_SILENCES:
            self._entries.pop(next(iter(self._entries)))
        expires_ts = datetime.fromtimestamp(
            now_ts.timestamp() + mins * 60, tz=timezone.utc
        )
        entry = {
            "scope_type": scope_type,
            "scope_value": value,
            "created_at": now_ts.isoformat(),
            "expires_at": expires_ts.isoformat(),
            "reason": clean_reason,
        }
        self._entries[key] = entry
        return dict(entry)

    def clear(
        self, scope_type: str | None = None, scope_value: str | None = None
    ) -> int:
        """Clear matching silences and return how many were removed."""
        if scope_type is None and scope_value is None:
            count = len(self._entries)
            self._entries.clear()
            return count
        if scope_type is None:
            raise ValueError("scope_type is required when scope_value is provided")
        if not isinstance(scope_type, str) or scope_type not in VALID_SILENCE_SCOPES:
            raise ValueError("scope_type must be location, event, or incident")
        if scope_value is None:
            keys = [k for k in self._entries if k[0] == scope_type]
            for k in keys:
                self._entries.pop(k, None)
            return len(keys)
        value = _validate_token(
            scope_value,
            field_name="scope_value",
            max_len=512,
            reject_wildcards=True,
        )
        removed = self._entries.pop((scope_type, value), None)
        return 1 if removed is not None else 0

    def active(self, now) -> list[dict]:
        """Return currently active non-expired silence entries."""
        now_ts = _parse_ts(now, field_name="now")
        return [
            dict(entry)
            for entry in self._entries.values()
            if _parse_ts(entry["expires_at"], field_name="expires_at") > now_ts
        ]

    def is_silenced(
        self,
        incident_id: str | None,
        event: str | None,
        location_id: str
        | list[str]
        | tuple[str, ...]
        | set[str]
        | frozenset[str]
        | None,
        now,
    ) -> bool:
        """Return True if an active silence matches incident, event, or location(s)."""
        active_entries = self.active(now)
        if not active_entries:
            return False
        by_scope: dict[str, set[str]] = {scope: set() for scope in VALID_SILENCE_SCOPES}
        for entry in active_entries:
            by_scope[entry["scope_type"]].add(entry["scope_value"])
        if isinstance(incident_id, str) and incident_id in by_scope["incident"]:
            return True
        if isinstance(event, str) and event in by_scope["event"]:
            return True
        if isinstance(location_id, str):
            return location_id in by_scope["location"]
        if isinstance(location_id, (list, tuple, set, frozenset)) and location_id:
            loc_strs = [loc for loc in location_id if isinstance(loc, str)]
            return len(loc_strs) == len(location_id) and all(
                loc in by_scope["location"] for loc in loc_strs
            )
        return False

    def to_list(self) -> list[dict]:
        """Serialize silences as a bounded JSON-safe list."""
        return [dict(entry) for entry in self._entries.values()]

    @classmethod
    def from_list(cls, data, now=None) -> SilenceRegistry:
        """Validate persisted silences strictly and drop expired entries."""
        if not isinstance(data, list) or len(data) > cls.MAX_SILENCES:
            raise ValueError("silences must be a bounded list")
        now_ts = (
            datetime.now(timezone.utc)
            if now is None
            else _parse_ts(now, field_name="now")
        )
        registry = cls()
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("silence entry must be an object")
            scope_type = item.get("scope_type")
            if (
                not isinstance(scope_type, str)
                or scope_type not in VALID_SILENCE_SCOPES
            ):
                raise ValueError("invalid silence scope_type")
            scope_value = _validate_token(
                item.get("scope_value"),
                field_name="scope_value",
                max_len=512,
                reject_wildcards=True,
            )
            created_ts = _parse_ts(item.get("created_at"), field_name="created_at")
            expires_ts = _parse_ts(item.get("expires_at"), field_name="expires_at")
            reason = item.get("reason")
            if reason is not None and (
                not isinstance(reason, str)
                or len(reason) > 200
                or _has_control_chars(reason)
            ):
                raise ValueError("invalid silence reason")
            if expires_ts <= now_ts:
                continue
            key = (scope_type, scope_value)
            if (
                key not in registry._entries
                and len(registry._entries) >= cls.MAX_SILENCES
            ):
                registry._entries.pop(next(iter(registry._entries)))
            registry._entries[key] = {
                "scope_type": scope_type,
                "scope_value": scope_value,
                "created_at": created_ts.isoformat(),
                "expires_at": expires_ts.isoformat(),
                "reason": reason,
            }
        return registry


class OutputStopState:
    """Bounded FIFO state recording explicit output stops per (incident_id, fingerprint)."""

    MAX_OUTPUT_STOPS = MAX_OUTPUT_STOPS

    def __init__(self) -> None:
        self._entries: dict[tuple[str, str], dict] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def __bool__(self) -> bool:
        return bool(self._entries)

    def stop(self, incident_id: str, fingerprint: str, now) -> dict:
        """Record an output stop for one (incident_id, fingerprint) pair."""
        iid = _validate_token(incident_id, field_name="incident_id", max_len=512)
        fp = _validate_token(fingerprint, field_name="fingerprint", max_len=256)
        stop_ts = _parse_ts(now, field_name="now")
        key = (iid, fp)
        if key not in self._entries and len(self._entries) >= self.MAX_OUTPUT_STOPS:
            self._entries.pop(next(iter(self._entries)))
        entry = {
            "incident_id": iid,
            "fingerprint": fp,
            "stopped_at": stop_ts.isoformat(),
        }
        self._entries[key] = entry
        return dict(entry)

    def is_stopped(self, incident_id: str, fingerprint: str) -> bool:
        """Return True when (incident_id, fingerprint) has been stopped."""
        if not isinstance(incident_id, str) or not isinstance(fingerprint, str):
            return False
        return (incident_id, fingerprint) in self._entries

    def to_list(self) -> list[dict]:
        """Serialize stopped outputs as a bounded JSON-safe list."""
        return [dict(entry) for entry in self._entries.values()]

    @classmethod
    def from_list(cls, data) -> OutputStopState:
        """Validate and restore OutputStopState from persisted list data."""
        if not isinstance(data, list) or len(data) > cls.MAX_OUTPUT_STOPS:
            raise ValueError("stopped_outputs must be a bounded list")
        state = cls()
        for item in data:
            if not isinstance(item, dict):
                raise ValueError("stopped output entry must be an object")
            state.stop(
                item.get("incident_id"),
                item.get("fingerprint"),
                item.get("stopped_at"),
            )
        return state


def build_stop_commands(config: dict, locations=None) -> list[dict]:
    """Build media_player.media_stop service calls strictly for configured speakers."""
    allowed_locations = None
    if locations is not None:
        if isinstance(locations, (list, tuple, set, frozenset)):
            allowed_locations = {
                _validate_token(loc, field_name="locations", max_len=64)
                for loc in locations
            }
        else:
            raise ValueError("locations must be a collection of location IDs")
    commands = []
    seen_entities: set[str] = set()
    config_locations = config.get("locations", {})
    if not isinstance(config_locations, dict):
        return []
    for loc_id, loc_cfg in config_locations.items():
        if allowed_locations is not None and loc_id not in allowed_locations:
            continue
        if not isinstance(loc_cfg, dict):
            continue
        for speaker in loc_cfg.get("speakers", ()):
            if (
                isinstance(speaker, str)
                and speaker.startswith("media_player.")
                and speaker not in seen_entities
            ):
                seen_entities.add(speaker)
                commands.append(
                    {
                        "domain": "media_player",
                        "service": "media_stop",
                        "data": {"entity_id": speaker},
                    }
                )
    return commands


def enrollment_readiness(config: dict) -> dict:
    """Return redacted counts, booleans, and physical-test notice without identifiers."""
    locations = config.get("locations", {})
    if not isinstance(locations, dict):
        locations = {}
    phones_configured = len(config.get("phones", ()))
    locations_with_point = sum(
        isinstance(loc, dict) and loc.get("point") is not None
        for loc in locations.values()
    )
    speakers = sum(
        len(loc.get("speakers", ()))
        for loc in locations.values()
        if isinstance(loc, dict)
    )
    tts_configured = bool(config.get("tts_entity"))
    live_enabled = config.get("live_enabled") is True
    commissioning_passed = config.get("commissioning_passed") is True
    has_rules = bool(config.get("approved_rules"))
    ready = (
        phones_configured > 0
        and locations_with_point > 0
        and has_rules
        and (speakers == 0 or tts_configured)
    )
    return {
        "phones_configured": phones_configured,
        "locations_with_point": locations_with_point,
        "speakers": speakers,
        "tts_configured": tts_configured,
        "live_enabled": live_enabled,
        "commissioning_passed": commissioning_passed,
        "ready": ready,
        "note": _ENROLLMENT_NOTE,
    }
