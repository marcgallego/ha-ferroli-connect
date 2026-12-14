"""Coming home: heating goes on before arriving when someone heads home."""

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
    DOMAIN,
    MODE_MANUAL,
    MODE_OFF,
)

SWITCH_ID = "switch.sala_home_away_assist"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}
OPTIONS = {CONF_PRESENCE: ["person.anna"], CONF_AWAY_DELAY: 10}
KM = 1 / 111.0  # degrees of latitude per km


@pytest.fixture(autouse=True)
def fast():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
    ):
        yield


async def _setup(hass) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data=CREDS, unique_id="user@example.com", options=OPTIONS
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _anna(hass, km: float | None, state: str = "not_home") -> None:
    attrs = {}
    if km is not None:
        attrs = {
            "latitude": hass.config.latitude + km * KM,
            "longitude": hass.config.longitude,
            "gps_accuracy": 10,
        }
    hass.states.async_set("person.anna", state, attrs)


async def _after(hass, freezer, minutes: float) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


async def _away_and_off(hass, fake_api, freezer, km: float = 40) -> None:
    fake_api.state["current_temp"] = 17.0  # 4 °C below 21: about 4 h at 1 °C/h
    _anna(hass, 0.0, "home")
    await _setup(hass)
    _anna(hass, km)
    await hass.async_block_till_done()
    await _after(hass, freezer, 11)
    assert fake_api.state["mode"] == MODE_OFF


async def test_heading_home_turns_heating_on_early(hass, fake_api, freezer):
    await _away_and_off(hass, fake_api, freezer)

    # 40 km -> 30 km: about 23 km/h, home in 78 min, the house needs longer
    await _after(hass, freezer, 15)
    _anna(hass, 30)
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_MANUAL
    assert fake_api.state["manual_temp"] == 21.0
    assert hass.states.get(SWITCH_ID).attributes["coming_home"] is True

    # still on the way: it doesn't switch off again
    await _after(hass, freezer, 20)
    _anna(hass, 15)
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_MANUAL

    _anna(hass, 0.0, "home")
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_MANUAL
    assert hass.states.get(SWITCH_ID).attributes["coming_home"] is False


async def test_far_away_and_slow_waits(hass, fake_api, freezer):
    fake_api.state["current_temp"] = 20.0  # only 1 °C to go: about an hour
    _anna(hass, 0.0, "home")
    await _setup(hass)
    _anna(hass, 300)
    await hass.async_block_till_done()
    await _after(hass, freezer, 11)
    assert fake_api.state["mode"] == MODE_OFF

    # 300 -> 290 km: about 23 km/h, many hours away
    await _after(hass, freezer, 15)
    _anna(hass, 290)
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_OFF


async def test_going_further_away_does_nothing(hass, fake_api, freezer):
    await _away_and_off(hass, fake_api, freezer, km=10)
    await _after(hass, freezer, 15)
    _anna(hass, 20)
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_OFF


async def test_not_arriving_switches_off_again(hass, fake_api, freezer):
    await _away_and_off(hass, fake_api, freezer)
    await _after(hass, freezer, 15)
    _anna(hass, 30)
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_MANUAL

    # never arrives: after the expected trip (x2) and the usual delay, off again
    # (10 km in 26 min since the last fix: about 23 km/h, so 78 min to go)
    await _after(hass, freezer, 150)
    assert fake_api.state["mode"] == MODE_MANUAL
    await _after(hass, freezer, 10)
    await _after(hass, freezer, 11)
    assert fake_api.state["mode"] == MODE_OFF
    assert hass.states.get(SWITCH_ID).attributes["coming_home"] is False


async def test_without_location_nothing_happens(hass, fake_api, freezer):
    fake_api.state["current_temp"] = 17.0
    _anna(hass, None, "home")
    await _setup(hass)
    _anna(hass, None)
    await hass.async_block_till_done()
    await _after(hass, freezer, 11)
    await _after(hass, freezer, 15)
    _anna(hass, None)
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_OFF


async def test_paused_assist_ignores_the_trip(hass, fake_api, freezer):
    await _away_and_off(hass, fake_api, freezer)
    await hass.services.async_call("switch", "turn_off", {"entity_id": SWITCH_ID}, blocking=True)
    await _after(hass, freezer, 15)
    _anna(hass, 30)
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_OFF
