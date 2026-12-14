"""The Heating state sensor: what the heating is doing now, in one word."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ferroli_connect.const import (
    CONF_AWAY_DELAY,
    CONF_PRESENCE,
    CONF_SCHEDULE,
    DOMAIN,
    MODE_HOLIDAY,
    MODE_OFF,
)

STATE_ID = "sensor.sala_heating_state"
SCHEDULE = "schedule.casa"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}


@pytest.fixture(autouse=True)
def fast():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
        patch("custom_components.ferroli_connect.scheduler.OWN_ECHO", timedelta(0)),
    ):
        yield


async def _setup(hass, options=None) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN, data=CREDS, unique_id="user@example.com", options=options or {}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _state(hass) -> str:
    return hass.states.get(STATE_ID).state


async def _refresh(hass) -> None:
    await next(iter(hass.data[DOMAIN].values())).async_refresh()
    await hass.async_block_till_done()


async def test_without_a_schedule_it_is_set_by_hand(hass, fake_api):
    await _setup(hass)
    assert _state(hass) == "manual"
    assert hass.states.get(STATE_ID).attributes["icon"] == "mdi:hand-back-right"


async def test_off_and_holiday(hass, fake_api):
    await _setup(hass)
    fake_api.state["mode"] = MODE_OFF
    await _refresh(hass)
    assert _state(hass) == "off"
    fake_api.state["mode"] = MODE_HOLIDAY
    await _refresh(hass)
    assert _state(hass) == "away"


async def test_follows_the_schedule(hass, fake_api):
    fake_api.state["manual_temp"] = 20.5
    hass.states.async_set(SCHEDULE, "on", {"next_event": dt_util.now() + timedelta(hours=2)})
    await _setup(hass, {CONF_SCHEDULE: SCHEDULE})
    assert _state(hass) == "comfort"

    hass.states.async_set(SCHEDULE, "off", {"next_event": dt_util.now() + timedelta(hours=9)})
    await hass.async_block_till_done()
    assert _state(hass) == "night"

    # warming up early for the next block already counts as comfort
    hass.states.async_set(SCHEDULE, "off", {"next_event": dt_util.now() + timedelta(minutes=5)})
    await hass.async_block_till_done()
    assert _state(hass) == "comfort"

    hass.states.async_set(SCHEDULE, "off", {"next_event": dt_util.now() + timedelta(hours=9)})
    await hass.async_block_till_done()

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.sala", "temperature": 22},
        blocking=True,
    )
    assert _state(hass) == "manual"


async def test_away_when_nobody_is_home(hass, fake_api, freezer):
    hass.states.async_set("person.anna", "home")
    await _setup(hass, {CONF_PRESENCE: ["person.anna"], CONF_AWAY_DELAY: 10})
    hass.states.async_set("person.anna", "not_home")
    await hass.async_block_till_done()
    freezer.tick(timedelta(minutes=11))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert _state(hass) == "away"
