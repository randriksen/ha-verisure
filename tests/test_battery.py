"""Tests for battery status, short outages and removing devices."""

from collections.abc import Generator
from copy import deepcopy
from datetime import timedelta
import json
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
import requests
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from verisure import RateLimitError, RequestError, ResponseError

from custom_components.verisure import async_remove_config_entry_device
from custom_components.verisure.battery import MYPAGES_URLS, parse_battery_status
from custom_components.verisure.const import (
    BATTERY_RETRY_INTERVAL,
    BATTERY_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    STALE_DATA_LIMIT,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .conftest import OVERVIEW

DOOR = "binary_sensor.hallway_opening"
LEVEL = "sensor.hallway_battery"
LOW = "binary_sensor.hallway_battery"
ALARM = "alarm_control_panel.verisure_alarm"
LOCK = "lock.front_door"


def _item(
    label: str, status: str | None, level: int | None, device_type: str = "MAGNETIC"
) -> dict:
    return {
        "device": {"deviceLabel": label, "gui": {"label": device_type}},
        "status": status,
        "predictionData": (
            None if level is None else {"estimatedBatteryPercentage": level}
        ),
    }


def _response(*items: dict) -> dict:
    return {"data": {"installation": {"deviceBatteryLifeCycle": {"devices": items}}}}


def _http_error(status: int) -> requests.HTTPError:
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(response=response)


@pytest.fixture
def session(
    mock_verisure: MagicMock, mock_battery_post: MagicMock
) -> Generator[MagicMock]:
    """Return a session where the door has a label like the real ones."""
    overview = deepcopy(OVERVIEW)
    installation = overview[0]["data"]["installation"]
    installation["doorWindows"][0]["device"]["deviceLabel"] = "ABCD 1234"
    installation["climates"] = []
    mock_verisure.request.return_value = overview
    mock_battery_post.return_value.json.return_value = _response(
        _item("ABCD 1234", "GOOD", 83)
    )
    with patch(
        "custom_components.verisure.PLATFORMS",
        [
            Platform.ALARM_CONTROL_PANEL,
            Platform.BINARY_SENSOR,
            Platform.LOCK,
            Platform.SENSOR,
        ],
    ):
        yield mock_verisure


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def _advance(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, delta: timedelta
) -> None:
    freezer.tick(delta + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_battery_entities(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    session: MagicMock,
    mock_battery_post: MagicMock,
    entity_registry: er.EntityRegistry,
) -> None:
    """Battery entities end up on the device they belong to."""
    await _setup(hass, mock_config_entry)

    call = mock_battery_post.call_args
    assert call.args == (MYPAGES_URLS[0],)
    assert call.kwargs["headers"]["APPLICATION_ID"] == "MyPages_Login"
    assert call.kwargs["cookies"] == {"vs-access": "token"}
    assert json.loads(call.kwargs["data"])["variables"] == {"giid": "12345"}
    assert hass.states.get(LEVEL).state == "83"
    assert hass.states.get(LOW).state == "off"
    door = entity_registry.async_get(DOOR)
    assert entity_registry.async_get(LEVEL).device_id == door.device_id
    assert entity_registry.async_get(LOW).device_id == door.device_id


async def test_low_battery_without_estimate(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    session: MagicMock,
    mock_battery_post: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A device without an estimate has no level until there is one."""
    mock_battery_post.return_value.json.return_value = _response(
        _item("ABCD 1234", "BATTERY_CHANGE_RECOMMENDED", -1),
        _item("KEYP 0001", "BATTERY_CHANGE_MANDATORY", -1, "KEYPAD"),
        _item("GATE 0001", "UNAVAILABLE", -1, "GATEWAY_CU"),
    )
    await _setup(hass, mock_config_entry)

    assert hass.states.get(LEVEL) is None
    assert hass.states.get(LOW).state == "on"
    assert (
        hass.states.get(LOW).attributes["battery_status"]
        == "BATTERY_CHANGE_RECOMMENDED"
    )
    assert hass.states.get("binary_sensor.keypad_keyp_0001_battery").state == "on"
    assert not [i for i in hass.states.async_entity_ids() if "gate" in i]

    mock_battery_post.return_value.json.return_value = _response(
        _item("ABCD 1234", "GOOD", 100)
    )
    await _advance(hass, freezer, BATTERY_SCAN_INTERVAL)

    assert hass.states.get(LEVEL).state == "100"
    assert hass.states.get(LOW).state == "off"


async def test_lost_contact_is_not_a_low_battery(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    session: MagicMock,
    mock_battery_post: MagicMock,
) -> None:
    """The battery is unknown when Verisure has lost contact with the device."""
    mock_battery_post.return_value.json.return_value = _response(
        _item("ABCD 1234", "SUPERVISION", -1)
    )
    await _setup(hass, mock_config_entry)

    assert hass.states.get(LEVEL) is None
    assert hass.states.get(LOW).state == "unknown"
    assert hass.states.get(LOW).attributes["battery_status"] == "SUPERVISION"


@pytest.mark.parametrize(
    ("failure", "requests_made"),
    [
        ({"side_effect": requests.ConnectionError("no route")}, 2),
        ({"side_effect": _http_error(502)}, 2),
        ({"side_effect": _http_error(401)}, 1),
        ({"return_value.json.return_value": {"errors": [{"message": "no"}]}}, 1),
        ({"return_value.json.side_effect": ValueError("not json")}, 1),
    ],
)
async def test_battery_failure_leaves_the_rest_alone(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    session: MagicMock,
    mock_battery_post: MagicMock,
    freezer: FrozenDateTimeFactory,
    failure: dict,
    requests_made: int,
) -> None:
    """A failed battery read is retried, and other entities keep working."""
    good = mock_battery_post.return_value.json.return_value
    working = {
        "side_effect": None,
        "return_value.json.side_effect": None,
        "return_value.json.return_value": good,
    }
    mock_battery_post.configure_mock(**failure)
    await _setup(hass, mock_config_entry)

    assert hass.states.get(LEVEL) is None
    assert hass.states.get(DOOR).state == "off"
    assert mock_battery_post.call_count == requests_made

    mock_battery_post.configure_mock(**working)
    await _advance(hass, freezer, BATTERY_RETRY_INTERVAL)
    assert hass.states.get(LEVEL).state == "83"

    mock_battery_post.reset_mock()
    mock_battery_post.configure_mock(**failure)
    await _advance(hass, freezer, BATTERY_SCAN_INTERVAL)
    assert mock_battery_post.call_count == requests_made
    assert hass.states.get(LEVEL).state == "83"


def test_parse_ignores_broken_items() -> None:
    """Items without a label are skipped."""
    response = _response({"device": None, "status": "GOOD"}, _item("a 1", None, 101))
    batteries = parse_battery_status(response)
    assert list(batteries) == ["A1"]
    assert batteries["A1"].level is None
    assert batteries["A1"].is_low is None


@pytest.mark.parametrize(
    "error", [ResponseError(502, "bad gateway"), RequestError("timeout")]
)
async def test_short_outage(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    session: MagicMock,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    """Doors stay through a short outage, the alarm and lock never show old data."""
    await _setup(hass, mock_config_entry)
    session.request.side_effect = error

    await _advance(hass, freezer, DEFAULT_SCAN_INTERVAL)
    assert hass.states.get(DOOR).state == "off"
    assert hass.states.get(ALARM).state == "unavailable"
    assert hass.states.get(LOCK).state == "unavailable"

    await _advance(hass, freezer, STALE_DATA_LIMIT)
    assert hass.states.get(DOOR).state == "unavailable"

    session.request.side_effect = None
    await _advance(hass, freezer, DEFAULT_SCAN_INTERVAL)
    assert hass.states.get(DOOR).state == "off"
    assert hass.states.get(ALARM).state == "disarmed"
    assert hass.states.get(LOCK).state == "locked"


async def test_partial_answer_keeps_doors(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    session: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A door query that fails on its own keeps the last reading for a while."""
    await _setup(hass, mock_config_entry)
    partial = deepcopy(session.request.return_value)
    del partial[0]["data"]["installation"]["doorWindows"]
    session.request.return_value = partial

    await _advance(hass, freezer, DEFAULT_SCAN_INTERVAL)
    assert hass.states.get(DOOR).state == "off"
    assert hass.states.get(ALARM).state == "disarmed"

    await _advance(hass, freezer, STALE_DATA_LIMIT)
    assert hass.states.get(DOOR).state == "unavailable"
    assert hass.states.get(ALARM).state == "disarmed"


async def test_rate_limit_backs_off(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    session: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A rate limit on the overview defers the next poll."""
    await _setup(hass, mock_config_entry)
    session.request.side_effect = RateLimitError("AUT_00021")
    await _advance(hass, freezer, DEFAULT_SCAN_INTERVAL)
    calls = session.request.call_count

    await _advance(hass, freezer, DEFAULT_SCAN_INTERVAL)
    assert session.request.call_count == calls
    assert hass.states.get(DOOR).state == "unavailable"


async def test_remove_device(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    session: MagicMock,
    device_registry: dr.DeviceRegistry,
) -> None:
    """Only devices that Verisure no longer reports can be removed."""
    await _setup(hass, mock_config_entry)

    def device(serial_number: str) -> dr.DeviceEntry:
        return device_registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id,
            identifiers={(DOMAIN, serial_number)},
        )

    for serial_number, removable in (
        ("OLD1 0000", True),
        ("ABCD 1234", False),
        ("12345", False),
    ):
        assert (
            await async_remove_config_entry_device(
                hass, mock_config_entry, device(serial_number)
            )
            is removable
        )
