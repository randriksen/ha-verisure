"""Tests for events from the Verisure event log."""

from collections.abc import Generator
from copy import deepcopy
from datetime import timedelta
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import MockConfigEntry, async_fire_time_changed
from verisure import ResponseError

from custom_components.verisure.const import (
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    EVENT_CATEGORIES,
)
from custom_components.verisure.event import EMERGENCY_CATEGORIES, WARNING_CATEGORIES
from homeassistant.const import EVENT_STATE_CHANGED, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers import area_registry as ar, device_registry as dr

from .conftest import OVERVIEW

EMERGENCY = "event.verisure_alarm_emergency"
WARNING = "event.verisure_alarm_device_warning"


def _event(
    number: int,
    category: str,
    code: str,
    area: str | None = "Kitchen",
    label: str = "ABCD 1234",
) -> dict:
    return {
        "device": {"deviceLabel": label, "area": area},
        "eventId": f"id-{number}",
        "eventTime": f"2026-12-23T12:00:{number:02}.000Z",
        "eventCategory": category,
        "eventType": code,
    }


def _set_log(session: MagicMock, *events: dict) -> None:
    overview = deepcopy(OVERVIEW)
    overview.append(
        {"data": {"installation": {"eventLog": {"pagedList": list(events)}}}}
    )
    session.request.return_value = overview


@pytest.fixture(autouse=True)
def no_gap() -> Generator[None]:
    """Do not wait on a clock that the tests have stopped."""
    with patch("custom_components.verisure.event.EVENT_GAP", 0):
        yield


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    with patch(
        "custom_components.verisure.PLATFORMS",
        [Platform.BINARY_SENSOR, Platform.EVENT],
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    freezer.tick(DEFAULT_SCAN_INTERVAL + timedelta(seconds=1))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_only_new_events_fire(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_verisure: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Old events stay quiet at startup, and each new one fires once."""
    log = {"variables": {}}
    mock_verisure.event_log.return_value = log
    old = _event(1, "FIRE", "FA")
    _set_log(mock_verisure, old)
    await _setup(hass, mock_config_entry)

    assert log["variables"]["eventCategories"] == EVENT_CATEGORIES
    assert log in mock_verisure.request.call_args.args
    assert hass.states.get(EMERGENCY).state == "unknown"
    assert hass.states.get(WARNING).state == "unknown"

    _set_log(mock_verisure, _event(2, "FIRE", "FA", "Living room"), old)
    await _poll(hass, freezer)
    state = hass.states.get(EMERGENCY)
    assert state.attributes["event_type"] == "fire"
    assert state.attributes["area"] == "Living room"
    assert state.attributes["event_time"] == "2026-12-23T12:00:02.000Z"
    assert hass.states.get(WARNING).state == "unknown"

    await _poll(hass, freezer)
    mock_config_entry.runtime_data.async_update_listeners()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(EMERGENCY).state == state.state


@pytest.mark.parametrize(
    ("entity_id", "category", "code", "event_type"),
    [
        (EMERGENCY, "FIRE", "FA", "fire"),
        (EMERGENCY, "WATER", "WA", "water"),
        (EMERGENCY, "INTRUSION", "BA", "intrusion"),
        (EMERGENCY, "ANIMAL", "IA", "mouse"),
        (EMERGENCY, "FIRE", "FH", "other"),
        (WARNING, "WARNING", "FK", "lock_failure"),
        (WARNING, "TECHNICAL", "US", "contact_lost"),
        (WARNING, "TECHNICAL", "UJ", "contact_restored"),
        (WARNING, "TECHNICAL", "??", "other"),
    ],
)
async def test_event_types(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_verisure: MagicMock,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    category: str,
    code: str,
    event_type: str,
) -> None:
    """Codes become event types, and unknown codes are never an alarm."""
    _set_log(mock_verisure)
    await _setup(hass, mock_config_entry)
    _set_log(mock_verisure, _event(1, category, code))
    await _poll(hass, freezer)

    attributes = hass.states.get(entity_id).attributes
    assert attributes["event_type"] == event_type
    assert attributes["code"] == code
    assert attributes["category"] == category


async def test_several_events_fire_in_order(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_verisure: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """Every event in one poll is reported, oldest first."""
    _set_log(mock_verisure)
    await _setup(hass, mock_config_entry)
    seen: list[str] = []

    def listener(event: Event) -> None:
        if event.data["entity_id"] == WARNING:
            seen.append(event.data["new_state"].attributes["event_type"])

    remove = hass.bus.async_listen(EVENT_STATE_CHANGED, listener)
    _set_log(mock_verisure, _event(2, "TECHNICAL", "UJ"), _event(1, "TECHNICAL", "US"))
    await _poll(hass, freezer)
    remove()
    assert seen == ["contact_lost", "contact_restored"]


async def test_failed_reads_do_not_replay_or_lose_events(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_verisure: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """A log that could not be read is not an empty log."""
    # No log in the first answer
    mock_verisure.request.return_value = OVERVIEW
    await _setup(hass, mock_config_entry)
    _set_log(mock_verisure, _event(1, "WATER", "WA"))
    await _poll(hass, freezer)
    assert hass.states.get(EMERGENCY).state == "unknown"

    mock_verisure.request.side_effect = ResponseError(502, "bad gateway")
    await _poll(hass, freezer)
    mock_verisure.request.side_effect = None
    _set_log(mock_verisure, _event(2, "FIRE", "FA"), _event(1, "WATER", "WA"))
    await _poll(hass, freezer)
    assert hass.states.get(EMERGENCY).attributes["event_type"] == "fire"


async def test_room_from_home_assistant(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_verisure: MagicMock,
    freezer: FrozenDateTimeFactory,
    device_registry: dr.DeviceRegistry,
    area_registry: ar.AreaRegistry,
) -> None:
    """Use the area in Home Assistant when Verisure has none."""
    _set_log(mock_verisure)
    await _setup(hass, mock_config_entry)
    device = device_registry.async_get_device_by_identifier(
        (DOMAIN, "door-1"), mock_config_entry.entry_id
    )
    area = area_registry.async_get_or_create("Office")
    device_registry.async_update_device(device.id, area_id=area.id)

    _set_log(mock_verisure, _event(1, "INTRUSION", "BA", None, "door-1"))
    await _poll(hass, freezer)
    assert hass.states.get(EMERGENCY).attributes["area"] == "Office"

    _set_log(mock_verisure, _event(2, "SOS", "PA") | {"device": None})
    await _poll(hass, freezer)
    assert hass.states.get(EMERGENCY).attributes["event_type"] == "other"
    assert hass.states.get(EMERGENCY).attributes["area"] is None


def test_all_categories_are_read() -> None:
    """Every category an entity listens to is asked for."""
    assert {*EMERGENCY_CATEGORIES, *WARNING_CATEGORIES} == set(EVENT_CATEGORIES)
