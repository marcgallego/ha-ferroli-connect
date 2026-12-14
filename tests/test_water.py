"""Heating water temperature from the outside temperature."""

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
    CONF_OUTSIDE,
    CONF_WATER_AUTO,
    CONF_WATER_MAX,
    CONF_WATER_MIN,
    DOMAIN,
    MODE_MANUAL,
)
from custom_components.ferroli_connect.water import curve

CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}
WEATHER = "weather.forecast_home"
OPTIONS = {CONF_WATER_AUTO: True, CONF_OUTSIDE: WEATHER, CONF_WATER_MIN: 40, CONF_WATER_MAX: 60}


@pytest.fixture(autouse=True)
def fast():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
    ):
        yield


def _outside(hass, temp: float) -> None:
    hass.states.async_set(WEATHER, "cloudy", {"temperature": temp})


async def _setup(hass, options=OPTIONS) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data=CREDS, unique_id="user@example.com", options=options
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _later(hass, freezer, minutes: float) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("outside", "water"), [(-5, 60), (0, 60), (8, 50), (12, 45), (16, 40), (25, 40)]
)
def test_curve(outside, water):
    assert curve(outside, 40, 60) == water


async def test_follows_the_weather(hass, fake_api, freezer):
    fake_api.state["heating"] = False
    _outside(hass, 8)
    await _setup(hass)
    assert fake_api.boiler["heating_water_target"] == 50

    # a small change isn't worth a command
    sent = fake_api.send.await_count
    _outside(hass, 9)
    await _later(hass, freezer, 15)
    assert fake_api.send.await_count == sent

    # milder: cooler water
    _outside(hass, 14)
    await _later(hass, freezer, 15)
    assert fake_api.boiler["heating_water_target"] == 42


async def test_off_by_default(hass, fake_api):
    _outside(hass, 8)
    before = fake_api.boiler["heating_water_target"]
    await _setup(hass, options={CONF_OUTSIDE: WEATHER})
    assert fake_api.boiler["heating_water_target"] == before
    assert fake_api.send.await_count == 0


async def test_struggling_house_gets_the_hottest_water(hass, fake_api, freezer):
    fake_api.state.update(mode=MODE_MANUAL, manual_temp=21.0, current_temp=18.0, heating=True)
    _outside(hass, 12)
    await _setup(hass)
    assert fake_api.boiler["heating_water_target"] == 45

    await _later(hass, freezer, 15)
    await _later(hass, freezer, 15)
    await _later(hass, freezer, 16)  # 46 min heating, still 3 °C short
    assert fake_api.boiler["heating_water_target"] == 60

    # nearly there: back on the curve
    fake_api.state["current_temp"] = 20.6
    await _later(hass, freezer, 15)
    assert fake_api.boiler["heating_water_target"] == 45


async def test_no_outside_temperature_does_nothing(hass, fake_api):
    fake_api.state["outside_temp"] = None
    before = fake_api.boiler["heating_water_target"]
    await _setup(hass, options={CONF_WATER_AUTO: True, CONF_OUTSIDE: "weather.nowhere"})
    assert fake_api.boiler["heating_water_target"] == before


async def test_kept_within_what_the_boiler_allows(hass, fake_api):
    fake_api.boiler["heating_water_max"] = 55
    _outside(hass, -3)
    await _setup(hass)
    assert fake_api.boiler["heating_water_target"] == 55
