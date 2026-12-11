"""Read-only monitor health and redacted event summaries."""

from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN

COMMISSIONING_ATTRIBUTES = (
    "maintenance_status",
    "acknowledged_count",
    "active_silences_count",
    "output_stopped_count",
    "repeat_policy_enabled",
    "enrollment_ready",
)


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities(
        [SituarenessSensor(hass.data[DOMAIN][entry.entry_id], entry.entry_id)]
    )


class SituarenessSensor(CoordinatorEntity, SensorEntity):
    _attr_name = "Situareness monitoring"
    _attr_icon = "mdi:weather-lightning-rainy"
    _unrecorded_attributes = frozenset(
        {
            "events",
            "last_success",
            "degraded_at",
            "degraded_until",
            "expired_unsent_at",
            "expired_unsent_until",
            "transport_comparison",
        }
    )

    def __init__(self, coordinator, entry_id):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry_id}_monitoring"

    @property
    def native_value(self):
        return self.coordinator.data["active_count"]

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data
        if not isinstance(data, dict):
            return data
        if all(key in data for key in COMMISSIONING_ATTRIBUTES):
            return data
        return {
            "maintenance_status": "ok",
            "acknowledged_count": 0,
            "active_silences_count": 0,
            "output_stopped_count": 0,
            "repeat_policy_enabled": False,
            "enrollment_ready": False,
            **data,
        }
