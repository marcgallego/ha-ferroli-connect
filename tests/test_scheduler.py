"""Schedule run by Home Assistant: comfort/night from a schedule helper, preheat, learning."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.components.climate import DOMAIN as CLIMATE
from homeassistant.const import ATTR_ENTITY_ID, CONF_PASSWORD, CONF_USERNAME
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ferroli_connect.const import (
    CONF_AWAY_DELAY,
    CONF_NIGHT_TEMP,
    CONF_OUTSIDE,
    CONF_PRESENCE,
    CONF_SCHEDULE,
    DOMAIN,
    MODE_MANUAL,
    MODE_OFF,
)

CLIMATE_ID = "climate.sala"
SCHEDULE = "schedule.casa"
COMFORT_ID = "number.sala_comfort_temperature"
RATE_ID = "sensor.sala_heat_up_rate"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}
OPTIONS = {CONF_SCHEDULE: SCHEDULE, CONF_NIGHT_TEMP: 16.0, CONF_AWAY_DELAY: 10}


@pytest.fixture(autouse=True)
def fast():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
        patch("custom_components.ferroli_connect.scheduler.OWN_ECHO", timedelta(0)),
    ):
        yield


def _schedule(hass, on: bool, next_in: timedelta | None = timedelta(hours=10)) -> None:
    attrs = {"next_event": dt_util.now() + next_in} if next_in else {}
    hass.states.async_set(SCHEDULE, "on" if on else "off", attrs)


async def _setup(hass, options=OPTIONS) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data=CREDS, unique_id="user@example.com", options=options
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _scheduler(hass):
    return hass.data[DOMAIN][next(iter(hass.data[DOMAIN]))].scheduler


async def _refresh(hass) -> None:
    coordinator = hass.data[DOMAIN][next(iter(hass.data[DOMAIN]))]
    await coordinator.async_refresh()
    await hass.async_block_till_done()


async def _after(hass, minutes: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=minutes))
    await hass.async_block_till_done()


def _attrs(hass) -> dict:
    return hass.states.get(CLIMATE_ID).attributes


async def test_follows_the_schedule(hass, fake_api):
    _schedule(hass, on=False)
    await _setup(hass)
    # just chosen: what was set by hand stays until the schedule's next change
    assert fake_api.send.await_count == 0
    assert fake_api.state["manual_temp"] == 21.0
    assert _attrs(hass)["schedule"] == "night"
    assert _attrs(hass)["schedule_held"] is True
    assert float(hass.states.get(COMFORT_ID).state) == 20.5

    _schedule(hass, on=True)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 20.5
    assert _attrs(hass)["schedule"] == "comfort"

    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: COMFORT_ID, "value": 21}, blocking=True
    )
    assert fake_api.state["manual_temp"] == 21.0

    # nothing is sent again while it already matches
    sent = fake_api.send.await_count
    await _after(hass, 5)
    assert fake_api.send.await_count == sent


async def test_unknown_schedule_does_nothing(hass, fake_api):
    hass.states.async_set(SCHEDULE, "unavailable")
    await _setup(hass)
    assert fake_api.send.await_count == 0
    assert "schedule" not in _attrs(hass) or _attrs(hass)["schedule"] is None


async def test_preheat_starts_early(hass, fake_api):
    fake_api.state["current_temp"] = 18.0
    # 2.5 °C to go at the default 1 °C/h: start 2.5 h before
    _schedule(hass, on=False, next_in=timedelta(hours=4))
    await _setup(hass)
    assert _attrs(hass)["schedule"] == "night"

    _schedule(hass, on=False, next_in=timedelta(hours=2))
    await hass.async_block_till_done()
    assert _attrs(hass)["schedule"] == "preheat"
    assert fake_api.state["manual_temp"] == 20.5


async def test_hand_change_holds_until_the_schedule_changes(hass, fake_api):
    _schedule(hass, on=True)
    await _setup(hass)
    await hass.services.async_call(
        CLIMATE, "set_temperature", {ATTR_ENTITY_ID: CLIMATE_ID, "temperature": 19}, blocking=True
    )
    assert _attrs(hass)["schedule_held"] is True
    await _after(hass, 5)
    assert fake_api.state["manual_temp"] == 19.0

    _schedule(hass, on=False)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 16.0
    assert _attrs(hass)["schedule_held"] is False


async def test_change_from_the_app_also_holds(hass, fake_api):
    _schedule(hass, on=True)
    await _setup(hass)
    fake_api.state["manual_temp"] = 22.0  # set on the thermostat or in the app
    await _refresh(hass)
    assert _attrs(hass)["schedule_held"] is True
    await _after(hass, 5)
    assert fake_api.state["manual_temp"] == 22.0


async def test_off_and_holiday_are_left_alone(hass, fake_api):
    fake_api.state["mode"] = MODE_OFF
    _schedule(hass, on=True)
    await _setup(hass)
    assert fake_api.send.await_count == 0

    # switching heating on goes straight to the schedule temperature
    await hass.services.async_call(
        CLIMATE, "set_hvac_mode", {ATTR_ENTITY_ID: CLIMATE_ID, "hvac_mode": "heat"}, blocking=True
    )
    assert fake_api.state["manual_temp"] == 20.5


async def test_away_wins_and_coming_home_returns_to_the_schedule(hass, fake_api):
    hass.states.async_set("person.anna", "home")
    fake_api.state["manual_temp"] = 20.5
    _schedule(hass, on=True)
    await _setup(hass, options={**OPTIONS, CONF_PRESENCE: ["person.anna"]})

    hass.states.async_set("person.anna", "not_home")
    await hass.async_block_till_done()
    await _after(hass, 11)
    assert fake_api.state["mode"] == MODE_OFF

    # the schedule doesn't heat while nobody is home
    await _after(hass, 5)
    assert fake_api.state["mode"] == MODE_OFF

    # back home outside a block: on again at the night temperature
    _schedule(hass, on=False)
    hass.states.async_set("person.anna", "home")
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_MANUAL
    assert fake_api.state["manual_temp"] == 16.0
    _schedule(hass, on=True)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 20.5


async def test_old_options_get_the_default_night_temperature(hass, fake_api):
    _schedule(hass, on=True)
    await _setup(hass, options={CONF_SCHEDULE: SCHEDULE, "away_temperature": 13.0})
    _schedule(hass, on=False)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 17.0


async def test_schedule_just_chosen_takes_over_at_its_next_change(hass, fake_api):
    fake_api.state["manual_temp"] = 21.5  # set by hand before choosing the schedule
    _schedule(hass, on=False)
    await _setup(hass)
    await _after(hass, 10)
    assert fake_api.state["manual_temp"] == 21.5

    _schedule(hass, on=True)
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 20.5
    assert _attrs(hass)["schedule_held"] is False


async def test_learns_the_heat_up_rate(hass, fake_api, freezer):
    freezer.move_to("2026-12-15 05:00:00+00:00")
    fake_api.state["current_temp"] = 16.5
    _schedule(hass, on=False)
    await _setup(hass)
    assert float(hass.states.get(RATE_ID).state) == 1.0

    _schedule(hass, on=True)
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=2))
    fake_api.state["current_temp"] = 20.4
    await _refresh(hass)
    # 3.9 °C in 2 h
    assert float(hass.states.get(RATE_ID).state) == pytest.approx(1.95, abs=0.01)

    # the next one is averaged in
    _schedule(hass, on=False)
    await hass.async_block_till_done()
    fake_api.state["current_temp"] = 17.4
    await _refresh(hass)
    _schedule(hass, on=True)
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=3))
    fake_api.state["current_temp"] = 20.4
    await _refresh(hass)
    assert float(hass.states.get(RATE_ID).state) == pytest.approx(1.95 + 0.3 * (1.0 - 1.95))


async def test_interrupted_heat_up_is_not_learned(hass, fake_api, freezer):
    freezer.move_to("2026-12-15 05:00:00+00:00")
    fake_api.state["current_temp"] = 16.5
    _schedule(hass, on=True)
    await _setup(hass)
    await hass.services.async_call(
        CLIMATE, "set_temperature", {ATTR_ENTITY_ID: CLIMATE_ID, "temperature": 23}, blocking=True
    )
    freezer.tick(timedelta(hours=1))
    fake_api.state["current_temp"] = 20.5
    await _refresh(hass)
    assert float(hass.states.get(RATE_ID).state) == 1.0


async def test_colder_outside_means_earlier(hass, fake_api):
    hass.states.async_set("weather.casa", "cloudy", {"temperature": 10.0})
    _schedule(hass, on=False)
    await _setup(hass, options={**OPTIONS, CONF_OUTSIDE: "weather.casa"})
    scheduler = _scheduler(hass)
    uid = next(iter(scheduler.coordinator.thermostats))
    scheduler.rate[uid], scheduler.rate_outside[uid] = 1.0, 10.0
    assert scheduler.outside_temp == 10.0
    mild = scheduler.preheat_time(uid, 18.0)
    hass.states.async_set("weather.casa", "snowy", {"temperature": 0.0})
    assert scheduler.preheat_time(uid, 18.0) > mild
    assert scheduler.preheat_time(uid, 21.0) == timedelta(0)
    assert scheduler.preheat_time(uid, 0.0) == timedelta(hours=3)  # capped

    # a sensor works too, and without any the thermostat's own value is used
    hass.states.async_set("sensor.fora", "4.5")
    scheduler.outside_entity = "sensor.fora"
    assert scheduler.outside_temp == 4.5
    scheduler.outside_entity = None
    assert scheduler.outside_temp == fake_api.state["outside_temp"]


async def test_without_a_schedule_nothing_changes(hass, fake_api):
    await _setup(hass, options={})
    assert hass.states.get(COMFORT_ID) is None
    assert hass.states.get(RATE_ID) is None
    assert "schedule" not in _attrs(hass)
    assert fake_api.send.await_count == 0


async def test_learning_survives_a_restart(hass, fake_api):
    _schedule(hass, on=True)
    entry = await _setup(hass)
    await hass.services.async_call(
        "number", "set_value", {ATTR_ENTITY_ID: COMFORT_ID, "value": 21.5}, blocking=True
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert float(hass.states.get(COMFORT_ID).state) == 21.5
