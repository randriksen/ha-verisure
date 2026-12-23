"""Battery status for Verisure devices."""

from dataclasses import dataclass
import json
from typing import TYPE_CHECKING, Any, override

import requests
from verisure import Session as Verisure

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    BATTERY_RETRY_INTERVAL,
    BATTERY_SCAN_INTERVAL,
    CONF_GIID,
    DEVICE_TYPE_NAME,
    DOMAIN,
    LOGGER,
)

if TYPE_CHECKING:
    from .coordinator import VerisureConfigEntry

# Only the schema served to My Pages has the battery data. Verisure picks the
# schema from the application id, and only these hosts have it.
MYPAGES_URLS = (
    "https://m-api01.verisure.com/graphql/mypages",
    "https://m-api02.verisure.com/graphql/mypages",
)
MYPAGES_APPLICATION_ID = "MyPages_Login"
REQUEST_TIMEOUT = (10.0, 30.0)

BATTERY_QUERY = """query BatteryStatus($giid: String!) {
  installation(giid: $giid) {
    deviceBatteryLifeCycle {
      devices {
        device {
          deviceLabel
          gui {
            label
            __typename
          }
          __typename
        }
        status
        predictionData {
          estimatedBatteryPercentage
          __typename
        }
        __typename
      }
      __typename
    }
    __typename
  }
}
"""

# Every other status, such as BATTERY_CHANGE_RECOMMENDED, needs attention.
STATUS_GOOD = "GOOD"
# No battery, such as the gateway
STATUS_UNAVAILABLE = "UNAVAILABLE"
# Verisure has lost contact with the device, so the battery is unknown
STATUS_SUPERVISION = "SUPERVISION"


@dataclass(frozen=True, slots=True)
class VerisureBattery:
    """Battery status of one device."""

    status: str | None
    level: int | None
    device_type: str | None = None

    @property
    def is_low(self) -> bool | None:
        """Return True when Verisure says the battery needs attention."""
        if self.status in (None, STATUS_UNAVAILABLE, STATUS_SUPERVISION):
            return None
        return self.status != STATUS_GOOD


def _normalize(label: str) -> str:
    """Return a device label without spaces, in upper case."""
    return "".join(label.split()).upper()


def request_battery_status(session: Verisure, giid: str) -> dict[str, Any]:
    """Read the battery status of all devices in an installation."""
    # vsure has no public method for the My Pages schema yet. The cookies are
    # passed as a plain dict, since the jar is bound to the host vsure uses.
    cookies = dict((session._cookies or {}).items())  # noqa: SLF001
    error: Exception | None = None
    for url in MYPAGES_URLS:
        try:
            response = requests.post(
                url,
                headers={
                    "APPLICATION_ID": MYPAGES_APPLICATION_ID,
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                cookies=cookies,
                data=json.dumps(
                    {
                        "operationName": "BatteryStatus",
                        "variables": {"giid": giid},
                        "query": BATTERY_QUERY,
                    }
                ),
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
        except requests.HTTPError as err:
            if err.response is not None and err.response.status_code < 500:
                # The other host would say the same
                raise
            error = err
        except requests.RequestException as err:
            error = err
        else:
            return response.json()
    assert error is not None
    raise error


def parse_battery_status(response: dict[str, Any]) -> dict[str, VerisureBattery] | None:
    """Return the batteries by normalized device label, None if there is no data."""
    installation = (response.get("data") or {}).get("installation") or {}
    life_cycle = installation.get("deviceBatteryLifeCycle")
    if life_cycle is None:
        return None

    batteries = {}
    for item in life_cycle.get("devices") or []:
        if not (label := (item.get("device") or {}).get("deviceLabel")):
            continue
        level = (item.get("predictionData") or {}).get("estimatedBatteryPercentage")
        # The API reports -1 when it has no estimate
        if level is not None and not 0 <= level <= 100:
            level = None
        batteries[_normalize(label)] = VerisureBattery(
            item.get("status"), level, (item["device"].get("gui") or {}).get("label")
        )
    return batteries


class VerisureBatteryCoordinator(DataUpdateCoordinator[dict[str, VerisureBattery]]):
    """Read the battery status, far less often than the rest.

    The session is kept alive by the main coordinator. A failure here only
    affects the battery entities.
    """

    config_entry: VerisureConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: VerisureConfigEntry, session: Verisure
    ) -> None:
        """Initialize the battery coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} battery status",
            update_interval=BATTERY_SCAN_INTERVAL,
        )
        self.data = {}
        self._session = session

    @override
    async def _async_update_data(self) -> dict[str, VerisureBattery]:
        """Fetch the battery status."""
        try:
            response = await self.hass.async_add_executor_job(
                request_battery_status,
                self._session,
                self.config_entry.data[CONF_GIID],
            )
        except (requests.RequestException, ValueError) as err:
            raise UpdateFailed(
                f"Could not read battery status: {err}",
                retry_after=BATTERY_RETRY_INTERVAL.total_seconds(),
            ) from err

        if (batteries := parse_battery_status(response)) is None:
            messages = [error.get("message") for error in response.get("errors") or []]
            raise UpdateFailed(
                f"No battery status in the response: {messages}",
                retry_after=BATTERY_RETRY_INTERVAL.total_seconds(),
            )
        return batteries

    def device_info(self, label: str) -> DeviceInfo:
        """Return the device a battery belongs to."""
        data = self.config_entry.runtime_data.data
        for key in ("climate", "door_window", "locks", "smart_plugs", "cameras"):
            for serial_number in data[key]:
                if _normalize(serial_number) == label:
                    # The other entities of the device describe it
                    return DeviceInfo(identifiers={(DOMAIN, serial_number)})

        # Verisure formats labels as "ABCD 1234"
        serial_number = f"{label[:4]} {label[4:]}"
        device_type = self.data[label].device_type
        model = DEVICE_TYPE_NAME.get(device_type or "", device_type)
        return DeviceInfo(
            name=f"{model or 'Verisure'} {serial_number}",
            manufacturer="Verisure",
            model=model,
            identifiers={(DOMAIN, serial_number)},
            via_device_id=dr.async_get_device_id_by_identifier(
                self.hass,
                (DOMAIN, self.config_entry.data[CONF_GIID]),
                config_entry_id=self.config_entry.entry_id,
            ),
            configuration_url="https://mypages.verisure.com",
        )


class VerisureBatteryEntity(CoordinatorEntity[VerisureBatteryCoordinator]):
    """Base for battery entities."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: VerisureBatteryCoordinator, label: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._label = label
        self._attr_device_info = coordinator.device_info(label)

    @property
    def battery(self) -> VerisureBattery | None:
        """Return the battery of this device."""
        return self.coordinator.data.get(self._label)

    @property
    @override
    def available(self) -> bool:
        """Return True if there is a battery status.

        A level moves over months, so the last one stays valid when a read fails.
        """
        return self.battery is not None
