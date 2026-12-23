"""Events from the Verisure event log."""

import asyncio
from typing import Any, override

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_GIID, DOMAIN
from .coordinator import VerisureConfigEntry, VerisureDataUpdateCoordinator

EVENT_OTHER = "other"

# Seconds between events. The state is a time in milliseconds, and must differ.
EVENT_GAP = 0.01

# The categories to read for each entity, and what the codes in them mean. A code
# that is not listed becomes "other", so a test or an all-clear is not an alarm.
EMERGENCY_CATEGORIES = ("INTRUSION", "FIRE", "SOS", "WATER", "ANIMAL")
EMERGENCY_CODES = {
    "BA": "intrusion",
    "FA": "fire",
    "IA": "mouse",
    "WA": "water",
}
WARNING_CATEGORIES = ("TECHNICAL", "WARNING")
WARNING_CODES = {
    "FK": "lock_failure",
    "TA": "sabotage",
    "TR": "sabotage_restored",
    "UJ": "contact_restored",
    "US": "contact_lost",
    "XR": "battery_restored",
    "XT": "battery_low",
    "YC": "contact_lost",
    "YK": "contact_restored",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: VerisureConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Verisure events based on a config entry."""
    async_add_entities(
        [
            VerisureEvent(
                entry.runtime_data, "emergency", EMERGENCY_CATEGORIES, EMERGENCY_CODES
            ),
            VerisureEvent(
                entry.runtime_data, "device_warning", WARNING_CATEGORIES, WARNING_CODES
            ),
        ]
    )


class VerisureEvent(CoordinatorEntity[VerisureDataUpdateCoordinator], EventEntity):
    """Events of some categories in the Verisure event log."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: VerisureDataUpdateCoordinator,
        key: str,
        categories: tuple[str, ...],
        codes: dict[str, str],
    ) -> None:
        """Initialize the event entity."""
        super().__init__(coordinator)
        giid = coordinator.config_entry.data[CONF_GIID]
        self._attr_translation_key = key
        self._attr_unique_id = f"{giid}_{key}"
        self._attr_event_types = [*sorted(set(codes.values())), EVENT_OTHER]
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, giid)})
        self._categories = categories
        self._codes = codes
        # What is in the log at startup has already happened
        self._seen: set[str] | None = None
        self._new_events()

    def _new_events(self) -> list[dict[str, Any]]:
        """Return the events that were not in the log before, oldest first."""
        if (log := self.coordinator.data["events"]) is None:
            return []
        events = {
            event["eventId"]: event
            for event in log
            if event.get("eventCategory") in self._categories
        }
        if self._seen is None:
            self._seen = set(events)
            return []
        new = [event for key, event in events.items() if key not in self._seen]
        self._seen.update(events)
        return sorted(new, key=lambda event: event["eventTime"])

    def _area(self, device: dict[str, Any]) -> str | None:
        """Return the room, from Home Assistant when Verisure does not know it."""
        if area := device.get("area"):
            return area
        entry = dr.async_get(self.hass).async_get_device_by_identifier(
            (DOMAIN, device.get("deviceLabel") or ""),
            self.coordinator.config_entry.entry_id,
        )
        if entry is None or entry.area_id is None:
            return None
        area_entry = ar.async_get(self.hass).async_get_area(entry.area_id)
        return area_entry.name if area_entry else None

    async def _async_fire(self, events: list[dict[str, Any]]) -> None:
        """Fire events one by one."""
        for index, event in enumerate(events):
            if index:
                await asyncio.sleep(EVENT_GAP)
            device = event.get("device") or {}
            self._trigger_event(
                self._codes.get(event.get("eventType") or "", EVENT_OTHER),
                {
                    "area": self._area(device),
                    "device_label": device.get("deviceLabel"),
                    "event_time": event["eventTime"],
                    "category": event["eventCategory"],
                    "code": event.get("eventType"),
                },
            )
            self.async_write_ha_state()

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Handle updated data from the coordinator."""
        if events := self._new_events():
            self.coordinator.config_entry.async_create_task(
                self.hass, self._async_fire(events), f"{self.entity_id} events"
            )
        super()._handle_coordinator_update()
