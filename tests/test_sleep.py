"""Sleep mode: a phone in sleep/airplane mode after bedtime lowers heating for the night."""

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
    CONF_NIGHT_TEMP,
    CONF_SCHEDULE,
    CONF_SLEEP,
    DOMAIN,
)

CLIMATE_ID = "climate.sala"
SCHEDULE = "schedule.casa"
PHONE = "binary_sensor.phone_focus"
AIRPLANE = "binary_sensor.phone_airplane_mode"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}
OPTIONS = {CONF_SLEEP: [PHONE, AIRPLANE], CONF_NIGHT_TEMP: 17.0}


@pytest.fixture(autouse=True)
def fast():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
        patch("custom_components.ferroli_connect.scheduler.OWN_ECHO", timedelta(0)),
    ):
        yield


async def _setup(hass, options=OPTIONS) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data=CREDS, unique_id="user@example.com", options=options
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _set(hass, entity: str, state: str, **attrs) -> None:
    hass.states.async_set(entity, state, attrs)


async def _tick(hass, freezer, minutes: float) -> None:
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


def _attrs(hass) -> dict:
    return hass.states.get(CLIMATE_ID).attributes


@pytest.fixture
async def evening(hass, freezer):
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-15 21:30:00+00:00")
    return freezer


async def test_without_schedule_sleep_and_wake(hass, fake_api, evening):
    _set(hass, PHONE, "off")
    _set(hass, AIRPLANE, "off")
    await _setup(hass)
    assert fake_api.send.await_count == 0

    # before bedtime: nothing
    _set(hass, PHONE, "on")
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 21.0

    # bedtime passes with the phone still in sleep mode
    await _tick(hass, evening, 32)
    assert fake_api.state["manual_temp"] == 17.0
    assert _attrs(hass)["schedule"] == "sleep"

    # morning: phone wakes up, the temperature from before comes back
    _set(hass, PHONE, "off")
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 21.0


async def test_airplane_mode_after_bedtime(hass, fake_api, evening):
    _set(hass, PHONE, "off")
    _set(hass, AIRPLANE, "off")
    await _setup(hass)
    await _tick(hass, evening, 60)
    _set(hass, AIRPLANE, "on")
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 17.0


async def test_changed_by_hand_at_night_is_kept_on_waking(hass, fake_api, evening):
    _set(hass, PHONE, "off")
    await _setup(hass)
    await _tick(hass, evening, 60)
    _set(hass, PHONE, "on")
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 17.0

    await hass.services.async_call(
        "climate",
        "set_temperature",
        {"entity_id": CLIMATE_ID, "temperature": 19},
        blocking=True,
    )
    _set(hass, PHONE, "off")
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 19.0


async def test_with_schedule_sleep_wins_over_a_block_and_morning_wakes(hass, fake_api, evening):
    fake_api.state["manual_temp"] = 20.5
    _set(hass, PHONE, "off")
    _set(hass, SCHEDULE, "on", next_event=dt_util.now() + timedelta(hours=2))
    await _setup(hass, options={**OPTIONS, CONF_SCHEDULE: SCHEDULE})
    assert _attrs(hass)["schedule"] == "comfort"

    await _tick(hass, evening, 45)  # 22:15, still inside the evening block
    _set(hass, PHONE, "on")
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 17.0
    assert _attrs(hass)["schedule"] == "sleep"

    # the block ends during the night: still the night temperature
    _set(hass, SCHEDULE, "off", next_event=dt_util.now() + timedelta(hours=8))
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 17.0

    # 07:00: the morning block starts, the phone is still in sleep mode
    evening.move_to("2026-12-16 07:00:00+00:00")
    _set(hass, SCHEDULE, "on", next_event=dt_util.now() + timedelta(hours=2))
    await hass.async_block_till_done()
    assert _attrs(hass)["schedule"] == "comfort"
    assert fake_api.state["manual_temp"] == 20.5


async def test_sleep_survives_a_restart(hass, fake_api, evening):
    _set(hass, PHONE, "off")
    entry = await _setup(hass)
    await _tick(hass, evening, 60)
    _set(hass, PHONE, "on")
    await hass.async_block_till_done()
    await _tick(hass, evening, 1)  # let the store write
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 17.0

    _set(hass, PHONE, "off")
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 21.0


async def test_no_comfort_number_without_a_schedule(hass, fake_api, evening):
    await _setup(hass)
    assert hass.states.get("number.sala_comfort_temperature") is None
