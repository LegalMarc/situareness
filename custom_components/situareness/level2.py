"""HA-004 & HA-005: Opt-in Level 2 notification policy, actuators, acknowledgment, and stale-collector notices.

All Level 2 outputs (notifications, amber helper/LED, UPS automation) are
strictly disabled by default behind ``level2_opt_in: False``,
``live_enabled: False``, and ``commissioning_passed: False``.

Zero horn, siren, or alarm_control_panel controls are permitted.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

from .delivery import live

DEFAULT_LEVEL2_OPT_IN = False
LEVEL2_ACTION_LABEL = "LEVEL 2: ELEVATED PRECURSOR / SYSTEMIC"
LEVEL2_COOLDOWN = timedelta(hours=4)
AMBER_RGB = (251, 191, 36)  # #FBBF24 verified design token
MAX_BOUNDED_REPEATS = 3
DEFAULT_REPEAT_INTERVAL_SECONDS = 120
DEFAULT_MAINTENANCE_COOLDOWN = timedelta(hours=1)

LEVEL2_ALLOWED_PROVENANCE = frozenset(
    {"originator", "authorized_distributor", "secondary_aggregator"}
)
LEVEL2_FORBIDDEN_PROVENANCE = frozenset({"auto_stt", "osint_estimate"})
FORBIDDEN_ACTUATOR_DOMAINS = frozenset({"siren", "alarm_control_panel"})
ALLOWED_AMBER_DOMAINS = frozenset({"light", "input_boolean"})
ALLOWED_UPS_DOMAINS = frozenset({"automation", "script"})
_ENTITY_RE = re.compile(r"^(?P<domain>[a-z_]+)\.(?P<object>[a-z0-9_]+)$")
_HHMM_RE = re.compile(r"^(?P<hour>[0-1][0-9]|2[0-3]):(?P<minute>[0-5][0-9])$")


def level2_enabled(config: dict | None) -> bool:
    """Level 2 HA outputs require live_enabled, commissioning_passed, AND level2_opt_in."""
    if not isinstance(config, dict):
        return False
    return live(config) and config.get("level2_opt_in") is True


def _validate_actuator_entity(
    entity_id: str | None, *, allowed_domains: frozenset[str]
) -> str | None:
    if not isinstance(entity_id, str):
        return None
    match = _ENTITY_RE.fullmatch(entity_id.strip())
    if not match:
        return None
    domain = match.group("domain")
    if domain in FORBIDDEN_ACTUATOR_DOMAINS or domain not in allowed_domains:
        return None
    return entity_id.strip()


def _parse_hhmm(value: str) -> int:
    match = _HHMM_RE.fullmatch(value.strip())
    if not match:
        raise ValueError(f"invalid HH:MM quiet-hours time: {value!r}")
    return int(match.group("hour")) * 60 + int(match.group("minute"))


def in_quiet_hours(now: datetime, quiet_hours: dict | None) -> bool:
    """Return True when ``now`` falls within the configured quiet-hours window."""
    if not isinstance(quiet_hours, dict) or not quiet_hours.get("enabled", True):
        return False
    start_str = quiet_hours.get("start")
    end_str = quiet_hours.get("end")
    if not isinstance(start_str, str) or not isinstance(end_str, str):
        return False
    start_min = _parse_hhmm(start_str)
    end_min = _parse_hhmm(end_str)
    offset_minutes = quiet_hours.get("utc_offset_minutes", 0)
    if isinstance(offset_minutes, bool) or not isinstance(offset_minutes, int):
        offset_minutes = 0
    local_dt = now.astimezone(timezone(timedelta(minutes=offset_minutes)))
    cur_min = local_dt.hour * 60 + local_dt.minute
    if start_min == end_min:
        return False
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def build_amber_led_payload(
    config: dict | None,
    *,
    incident_id: str,
    domain: str,
    brightness_pct: int = 40,
) -> dict | None:
    """Build a non-horn amber helper/LED service call payload if Level 2 is enabled."""
    if not level2_enabled(config):
        return None
    assert isinstance(config, dict)
    entity_id = _validate_actuator_entity(
        config.get("level2_amber_entity"), allowed_domains=ALLOWED_AMBER_DOMAINS
    )
    if entity_id is None:
        return None
    ent_domain = entity_id.split(".", 1)[0]
    if ent_domain == "input_boolean":
        return {
            "domain": "input_boolean",
            "service": "turn_on",
            "data": {"entity_id": entity_id},
            "meta": {
                "incident_id": incident_id,
                "source_domain": domain,
                "label": LEVEL2_ACTION_LABEL,
            },
        }
    clamped = max(1, min(100, int(brightness_pct)))
    return {
        "domain": "light",
        "service": "turn_on",
        "data": {
            "entity_id": entity_id,
            "rgb_color": list(AMBER_RGB),
            "brightness_pct": clamped,
        },
        "meta": {
            "incident_id": incident_id,
            "source_domain": domain,
            "label": LEVEL2_ACTION_LABEL,
        },
    }


def build_ups_automation_payload(
    config: dict | None,
    *,
    incident_id: str,
    domain: str,
    reason: str,
) -> dict | None:
    """Build an opt-in UPS automation/script trigger payload if Level 2 is enabled."""
    if not level2_enabled(config):
        return None
    assert isinstance(config, dict)
    entity_id = _validate_actuator_entity(
        config.get("level2_ups_entity"), allowed_domains=ALLOWED_UPS_DOMAINS
    )
    if entity_id is None:
        return None
    ent_domain = entity_id.split(".", 1)[0]
    if ent_domain == "automation":
        return {
            "domain": "automation",
            "service": "trigger",
            "data": {"entity_id": entity_id},
            "meta": {
                "incident_id": incident_id,
                "source_domain": domain,
                "reason": reason[:160],
                "label": LEVEL2_ACTION_LABEL,
            },
        }
    return {
        "domain": "script",
        "service": "turn_on",
        "data": {"entity_id": entity_id},
        "meta": {
            "incident_id": incident_id,
            "source_domain": domain,
            "reason": reason[:160],
            "label": LEVEL2_ACTION_LABEL,
        },
    }


class Level2PolicyEngine:
    """Opt-in Level 2 policy: 4h per-domain cooldown, escalation-only re-alert, quiet-hours queue."""

    def __init__(self, cooldown: timedelta = LEVEL2_COOLDOWN) -> None:
        self._cooldown = cooldown
        self._domain_last_sent: dict[str, datetime] = {}
        self._incident_state: dict[str, dict] = {}
        self._quiet_queue: list[dict] = []

    def evaluate(
        self,
        event: dict,
        config: dict | None,
        *,
        now: datetime,
    ) -> dict:
        """Evaluate a Level 2 precursor event against gates, provenance, cooldown, and quiet hours."""
        if not level2_enabled(config):
            return {"action": "suppressed", "reason": "level2_disabled"}
        assert isinstance(config, dict)

        provenance = event.get("provenance")
        if (
            provenance in LEVEL2_FORBIDDEN_PROVENANCE
            or provenance not in LEVEL2_ALLOWED_PROVENANCE
        ):
            return {"action": "suppressed", "reason": "disallowed_provenance"}
        if provenance == "secondary_aggregator" and not event.get(
            "corroborated", False
        ):
            return {"action": "suppressed", "reason": "uncorroborated_secondary"}

        incident_id = str(event.get("id") or "")
        domain = str(event.get("domain") or "general")
        fingerprint = str(event.get("fingerprint") or incident_id)
        level = int(event.get("level", 2))
        if not incident_id:
            return {"action": "suppressed", "reason": "missing_incident_id"}

        prior = self._incident_state.get(incident_id)
        if prior is not None:
            escalated = level == 1 and prior["level"] > 1
            net_new_action = fingerprint != prior["fingerprint"]
            if not escalated and not net_new_action:
                return {"action": "suppressed", "reason": "escalation_only"}

        last_domain = self._domain_last_sent.get(domain)
        if (
            prior is None
            and last_domain is not None
            and now - last_domain < self._cooldown
        ):
            return {"action": "suppressed", "reason": "domain_cooldown"}

        notification = {
            "title": LEVEL2_ACTION_LABEL,
            "message": f"{LEVEL2_ACTION_LABEL}: {event.get('summary', event.get('event', 'Systemic precursor'))}",
            "incident_id": incident_id,
            "domain": domain,
            "provenance": provenance,
            "data": {
                "level": level,
                "action_label": LEVEL2_ACTION_LABEL,
                "push": {"sound": {"name": "default", "critical": 0}},
            },
        }
        amber = build_amber_led_payload(config, incident_id=incident_id, domain=domain)
        ups = (
            build_ups_automation_payload(
                config,
                incident_id=incident_id,
                domain=domain,
                reason=str(event.get("summary") or domain),
            )
            if event.get("ups_relevant") is True
            else None
        )

        self._incident_state[incident_id] = {
            "level": level,
            "fingerprint": fingerprint,
            "updated_at": now,
        }
        self._domain_last_sent[domain] = now

        if in_quiet_hours(now, config.get("level2_quiet_hours")):
            queued = {
                "incident_id": incident_id,
                "domain": domain,
                "queued_at": now.isoformat(),
                "notification": notification,
                "amber_payload": amber,
                "ups_payload": ups,
            }
            self._quiet_queue.append(queued)
            return {
                "action": "queued_quiet_hours",
                "notification": notification,
                "amber_payload": amber,
                "ups_payload": ups,
            }

        return {
            "action": "deliver",
            "notification": notification,
            "amber_payload": amber,
            "ups_payload": ups,
        }

    def flush_quiet_queue(self, config: dict | None, *, now: datetime) -> list[dict]:
        """Release queued quiet-hours items once quiet hours end."""
        if not level2_enabled(config):
            return []
        assert isinstance(config, dict)
        if in_quiet_hours(now, config.get("level2_quiet_hours")):
            return []
        released = list(self._quiet_queue)
        self._quiet_queue.clear()
        return released

    @property
    def quiet_queue_size(self) -> int:
        return len(self._quiet_queue)


class HouseholdAckTracker:
    """HA-005: Separate household acknowledgment and bounded repeat scheduler.

    Service acceptance never counts as human receipt or acknowledgment.
    """

    def __init__(
        self,
        *,
        max_repeats: int = MAX_BOUNDED_REPEATS,
        repeat_interval_seconds: int = DEFAULT_REPEAT_INTERVAL_SECONDS,
    ) -> None:
        self._max_repeats = max(1, min(MAX_BOUNDED_REPEATS, int(max_repeats)))
        self._repeat_interval = timedelta(seconds=max(30, int(repeat_interval_seconds)))
        self._incidents: dict[str, dict] = {}

    def record_attempt(self, incident_id: str, *, now: datetime) -> dict:
        """Record a delivery attempt (never marks the incident acknowledged)."""
        rec = self._incidents.setdefault(
            incident_id,
            {
                "attempts": 0,
                "last_attempt_at": None,
                "acknowledged": False,
                "acknowledged_by": None,
                "acknowledged_at": None,
            },
        )
        rec["attempts"] += 1
        rec["last_attempt_at"] = now
        return dict(rec)

    def acknowledge(self, incident_id: str, *, actor: str, now: datetime) -> dict:
        """Explicitly record household acknowledgment, stopping further repeats."""
        rec = self._incidents.setdefault(
            incident_id,
            {
                "attempts": 0,
                "last_attempt_at": None,
                "acknowledged": False,
                "acknowledged_by": None,
                "acknowledged_at": None,
            },
        )
        rec["acknowledged"] = True
        rec["acknowledged_by"] = actor.strip()[:64] or "household"
        rec["acknowledged_at"] = now
        return dict(rec)

    def should_repeat(self, incident_id: str, *, now: datetime) -> bool:
        """Return True only when unacknowledged, under repeat cap, and interval elapsed."""
        rec = self._incidents.get(incident_id)
        if rec is None:
            return True
        if rec["acknowledged"]:
            return False
        if rec["attempts"] >= self._max_repeats:
            return False
        last = rec["last_attempt_at"]
        if last is None:
            return True
        return now - last >= self._repeat_interval

    def status(self, incident_id: str) -> dict | None:
        rec = self._incidents.get(incident_id)
        return dict(rec) if rec is not None else None


class StaleCollectorMonitor:
    """HA-005: Quiet maintenance notices for stale or dead collectors."""

    def __init__(
        self,
        *,
        maintenance_cooldown: timedelta = DEFAULT_MAINTENANCE_COOLDOWN,
    ) -> None:
        self._cooldown = maintenance_cooldown
        self._collectors: dict[str, dict] = {}

    def register_collector(
        self,
        collector_id: str,
        *,
        expected_interval_seconds: int = 60,
        stale_multiplier: int = 3,
    ) -> None:
        threshold = max(
            60, int(expected_interval_seconds) * max(2, int(stale_multiplier))
        )
        self._collectors[collector_id] = {
            "expected_interval_seconds": int(expected_interval_seconds),
            "stale_after_seconds": threshold,
            "last_success": None,
            "last_notice_at": None,
            "stale": False,
        }

    def record_success(self, collector_id: str, *, now: datetime) -> None:
        entry = self._collectors.setdefault(
            collector_id,
            {
                "expected_interval_seconds": 60,
                "stale_after_seconds": 180,
                "last_success": None,
                "last_notice_at": None,
                "stale": False,
            },
        )
        entry["last_success"] = now
        entry["stale"] = False

    def check(self, *, now: datetime) -> list[dict]:
        """Return quiet maintenance notices for stale collectors (non-critical, no speakers/horns)."""
        notices: list[dict] = []
        for collector_id, entry in sorted(self._collectors.items()):
            last_ok = entry["last_success"]
            stale_after = timedelta(seconds=entry["stale_after_seconds"])
            is_stale = last_ok is None or (now - last_ok > stale_after)
            entry["stale"] = is_stale
            if not is_stale:
                continue
            last_notice = entry["last_notice_at"]
            if last_notice is not None and now - last_notice < self._cooldown:
                continue
            entry["last_notice_at"] = now
            age_seconds = (
                int((now - last_ok).total_seconds()) if last_ok is not None else None
            )
            notices.append(
                {
                    "collector_id": collector_id,
                    "severity": "maintenance",
                    "quiet": True,
                    "critical_push": False,
                    "speaker_tts": False,
                    "age_seconds": age_seconds,
                    "message": (
                        f"Situareness collector '{collector_id}' has not reported a healthy poll "
                        f"for {age_seconds}s."
                        if age_seconds is not None
                        else f"Situareness collector '{collector_id}' has never reported a healthy poll."
                    ),
                }
            )
        return notices
