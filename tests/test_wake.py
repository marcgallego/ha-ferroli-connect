"""Day and night temperatures, a block's own temperature and waking up with phone alarms."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.const import ATTR_ENTITY_ID, CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ferroli_connect.const import (
    CONF_ALARMS,
    CONF_NIGHT_TEMP,
    CONF_SCHEDULE,
    DOMAIN,
)

CLIMATE_ID = "climate.sala"
STATE_ID = "sensor.sala_heating_state"
DAY_ID = "number.sala_day_temperature"
NIGHT_ID = "number.sala_night_temperature"
SCHEDULE = "schedule.casa"
ALARM = "sensor.phone_next_alarm"
OTHER_ALARM = "sensor.other_phone_next_alarm"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}
OPTIONS = {CONF_SCHEDULE: SCHEDULE, CONF_ALARMS: [ALARM, OTHER_ALARM]}
NIGHT = "2026-12-15 04:00:00+00:00"


@pytest.fixture(autouse=True)
def fast():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
        patch("custom_components.ferroli_connect.scheduler.OWN_ECHO", timedelta(0)),
    ):
        yield


def _schedule(hass, on: bool, next_in=timedelta(hours=5), **data) -> None:
    hass.states.async_set(
        SCHEDULE, "on" if on else "off", {"next_event": dt_util.now() + next_in, **data}
    )


def _alarm(hass, entity_id: str, in_: timedelta | None) -> None:
    value = (dt_util.utcnow() + in_).isoformat() if in_ is not None else "unavailable"
    hass.states.async_set(entity_id, value, {"device_class": "timestamp"})


async def _setup(hass, options=OPTIONS) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data=CREDS, unique_id="user@example.com", options=options
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _later(hass, freezer, delta: timedelta) -> None:
    freezer.tick(delta)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


def _phase(hass) -> str:
    return hass.states.get(CLIMATE_ID).attributes["schedule"]


async def test_day_and_night_temperatures(hass, fake_api):
    _schedule(hass, on=False)
    await _setup(hass, options={CONF_SCHEDULE: SCHEDULE, CONF_NIGHT_TEMP: 16.0})
    # what Configure had before is the first night temperature
    assert float(hass.states.get(NIGHT_ID).state) == 16.0
    assert float(hass.states.get(DAY_ID).state) == 20.5
    _schedule(hass, on=True)
    await hass.async_block_till_done()

    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: NIGHT_ID, "value": 17.5}, blocking=True
    )
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: DAY_ID, "value": 21}, blocking=True
    )
    assert fake_api.state["manual_temp"] == 21.0
    _schedule(hass, on=False)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 17.5
    assert hass.states.get(STATE_ID).state == "night"


async def test_night_temperature_kept_when_configure_is_saved_again(hass, fake_api):
    _schedule(hass, on=False)
    entry = await _setup(hass, options={CONF_SCHEDULE: SCHEDULE, CONF_NIGHT_TEMP: 16.0})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {CONF_SCHEDULE: SCHEDULE})
    await hass.async_block_till_done()
    assert CONF_NIGHT_TEMP not in entry.options
    assert float(hass.states.get(NIGHT_ID).state) == 16.0


async def test_a_block_with_its_own_temperature(hass, fake_api):
    _schedule(hass, on=False)
    await _setup(hass)
    _schedule(hass, on=True, temperature=22)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 22.0

    # the next block has none: the day temperature
    _schedule(hass, on=True)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 20.5

    _schedule(hass, on=True, temperature="warm")  # not a number: ignored
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 20.5


async def test_warm_when_the_alarm_rings(hass, fake_api, freezer):
    freezer.move_to(NIGHT)
    fake_api.state["current_temp"] = 20.0  # half an hour to warm up at 1 °C/h
    _schedule(hass, on=False)
    _alarm(hass, ALARM, timedelta(hours=1, minutes=45))
    await _setup(hass)
    _schedule(hass, on=True)
    await hass.async_block_till_done()
    _schedule(hass, on=False)  # day block at 09:00
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 17.0

    await _later(hass, freezer, timedelta(hours=1, minutes=10))
    assert _phase(hass) == "night"
    await _later(hass, freezer, timedelta(minutes=6))
    assert _phase(hass) == "wake"
    assert fake_api.state["manual_temp"] == 20.5
    assert hass.states.get(STATE_ID).state == "wake"

    # it rings: the sensor moves to tomorrow's alarm, still warm for an hour
    await _later(hass, freezer, timedelta(minutes=30))
    _alarm(hass, ALARM, timedelta(hours=24))
    await hass.async_block_till_done()
    assert _phase(hass) == "wake"
    await _later(hass, freezer, timedelta(minutes=50))
    assert _phase(hass) == "wake"
    await _later(hass, freezer, timedelta(minutes=12))
    assert _phase(hass) == "night"
    assert fake_api.state["manual_temp"] == 17.0


async def test_earlier_when_it_takes_longer_to_warm_up(hass, fake_api, freezer):
    freezer.move_to(NIGHT)
    fake_api.state["current_temp"] = 18.5  # two hours at 1 °C/h
    _schedule(hass, on=False)
    _alarm(hass, OTHER_ALARM, timedelta(hours=3))
    _alarm(hass, ALARM, timedelta(hours=8))
    await _setup(hass)
    await _later(hass, freezer, timedelta(minutes=56))
    assert _phase(hass) == "night"
    await _later(hass, freezer, timedelta(minutes=6))  # two hours before it rings
    assert _phase(hass) == "wake"


async def test_alarm_turned_off_before_it_rings(hass, fake_api, freezer):
    freezer.move_to(NIGHT)
    fake_api.state["current_temp"] = 20.0
    _schedule(hass, on=False)
    _alarm(hass, ALARM, timedelta(minutes=20))
    await _setup(hass)
    _schedule(hass, on=False, next_in=timedelta(hours=4))
    await hass.async_block_till_done()
    assert _phase(hass) == "wake"

    _alarm(hass, ALARM, None)
    await hass.async_block_till_done()
    assert _phase(hass) == "night"


async def test_alarms_far_away_or_by_day_change_nothing(hass, fake_api, freezer):
    freezer.move_to(NIGHT)
    fake_api.state["current_temp"] = 20.0
    _schedule(hass, on=False, next_in=timedelta(hours=20))
    _alarm(hass, ALARM, timedelta(hours=13))
    await _setup(hass)
    assert _phase(hass) == "night"

    _schedule(hass, on=True)
    _alarm(hass, ALARM, timedelta(minutes=10))
    await hass.async_block_till_done()
    assert _phase(hass) == "comfort"


async def test_alarms_are_suggested_in_the_options(hass, fake_api):
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor", "mobile_app", "abc_next_alarm", suggested_object_id="phone_next_alarm"
    )
    registry.async_get_or_create(
        "sensor", "mobile_app", "abc_battery_level", suggested_object_id="phone_battery"
    )
    registry.async_get_or_create(
        "sensor",
        "mobile_app",
        "def_next_alarm",
        suggested_object_id="old_phone_next_alarm",
        disabled_by=er.RegistryEntryDisabler.USER,
    )
    entry = await _setup(hass, options={})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    assert suggested[CONF_ALARMS] == [ALARM]
