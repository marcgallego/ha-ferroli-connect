"""Home/Away assist, the Eco preset and the heating time sensor."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.components.climate import (
    ATTR_PRESET_MODE,
    PRESET_ECO,
    PRESET_NONE,
    SERVICE_SET_PRESET_MODE,
)
from homeassistant.components.climate import DOMAIN as CLIMATE
from homeassistant.const import ATTR_ENTITY_ID, CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ferroli_connect.const import (
    CONF_AWAY_DELAY,
    CONF_AWAY_TEMP,
    CONF_PRESENCE,
    DOMAIN,
    MODE_AUTO,
    MODE_MANUAL,
)

CLIMATE_ID = "climate.sala"
SWITCH_ID = "switch.sala_home_away_assist"
HEATING_ID = "sensor.sala_heating_time_today"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}
OPTIONS = {CONF_PRESENCE: ["person.anna", "person.pau"], CONF_AWAY_TEMP: 16.0, CONF_AWAY_DELAY: 10}


@pytest.fixture(autouse=True)
def no_delay():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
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


def _people(hass, anna: str, pau: str) -> None:
    hass.states.async_set("person.anna", anna)
    hass.states.async_set("person.pau", pau)


async def _after(hass, minutes: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=minutes))
    await hass.async_block_till_done()


def _preset(hass) -> str:
    return hass.states.get(CLIMATE_ID).attributes[ATTR_PRESET_MODE]


async def test_everyone_away_then_back(hass, fake_api):
    _people(hass, "home", "home")
    fake_api.state["mode"] = MODE_AUTO
    await _setup(hass)
    assert hass.states.get(SWITCH_ID).state == "on"
    assert hass.states.get(SWITCH_ID).attributes["someone_home"] is True

    # one leaves: nothing happens
    _people(hass, "not_home", "home")
    await _after(hass, 30)
    assert fake_api.send.await_count == 0

    # the other leaves: only after the delay
    _people(hass, "not_home", "work")
    await hass.async_block_till_done()
    await _after(hass, 5)
    assert fake_api.send.await_count == 0
    await _after(hass, 11)
    assert fake_api.state["mode"] == MODE_MANUAL
    assert fake_api.state["manual_temp"] == 16.0
    assert _preset(hass) == PRESET_ECO
    assert hass.states.get(SWITCH_ID).attributes["eco"] is True

    # someone comes back: the previous temperature and auto mode return
    _people(hass, "home", "work")
    await hass.async_block_till_done()
    assert fake_api.state["mode"] == MODE_AUTO
    assert fake_api.state["manual_temp"] == 21.0
    assert _preset(hass) == PRESET_NONE


async def test_coming_back_before_the_delay_changes_nothing(hass, fake_api):
    _people(hass, "home", "home")
    await _setup(hass)
    _people(hass, "not_home", "not_home")
    await _after(hass, 5)
    _people(hass, "home", "not_home")
    await _after(hass, 20)
    assert fake_api.send.await_count == 0


async def test_change_by_hand_while_away_is_kept(hass, fake_api):
    _people(hass, "not_home", "not_home")
    await _setup(hass)
    await _after(hass, 11)
    assert fake_api.state["manual_temp"] == 16.0

    await hass.services.async_call(
        CLIMATE, "set_temperature", {ATTR_ENTITY_ID: CLIMATE_ID, "temperature": 19}, blocking=True
    )
    assert _preset(hass) == PRESET_NONE
    sent = fake_api.send.await_count
    _people(hass, "home", "not_home")
    await hass.async_block_till_done()
    assert fake_api.send.await_count == sent
    assert fake_api.state["manual_temp"] == 19.0


async def test_switch_off_pauses_the_assist(hass, fake_api):
    _people(hass, "home", "home")
    await _setup(hass)
    await hass.services.async_call("switch", "turn_off", {ATTR_ENTITY_ID: SWITCH_ID}, blocking=True)
    _people(hass, "not_home", "not_home")
    await _after(hass, 20)
    assert fake_api.send.await_count == 0

    # switching it back on while everyone is away goes eco after the delay
    await hass.services.async_call("switch", "turn_on", {ATTR_ENTITY_ID: SWITCH_ID}, blocking=True)
    await _after(hass, 11)
    assert fake_api.state["manual_temp"] == 16.0


async def test_unknown_presence_counts_as_home(hass, fake_api):
    _people(hass, "unknown", "unavailable")
    await _setup(hass)
    await _after(hass, 20)
    assert fake_api.send.await_count == 0


async def test_eco_preset_by_hand(hass, fake_api):
    _people(hass, "home", "home")
    await _setup(hass)
    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_PRESET_MODE: PRESET_ECO},
        blocking=True,
    )
    assert fake_api.state["manual_temp"] == 16.0
    assert _preset(hass) == PRESET_ECO

    # by hand it stays, even when people come and go
    _people(hass, "not_home", "home")
    await hass.async_block_till_done()
    _people(hass, "home", "home")
    await hass.async_block_till_done()
    assert _preset(hass) == PRESET_ECO

    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_PRESET_MODE: PRESET_NONE},
        blocking=True,
    )
    assert fake_api.state["manual_temp"] == 21.0
    assert _preset(hass) == PRESET_NONE


async def test_eco_preset_without_people(hass, fake_api):
    await _setup(hass, options={})
    assert hass.states.get(SWITCH_ID) is None
    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_PRESET_MODE: PRESET_ECO},
        blocking=True,
    )
    assert fake_api.state["manual_temp"] == 16.0


async def test_eco_survives_a_restart(hass, fake_api):
    _people(hass, "not_home", "not_home")
    entry = await _setup(hass)
    await _after(hass, 11)
    assert fake_api.state["manual_temp"] == 16.0
    await _after(hass, 1)  # let the store write

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    sent = fake_api.send.await_count
    assert _preset(hass) == PRESET_ECO
    assert fake_api.send.await_count == sent  # not sent twice

    _people(hass, "home", "not_home")
    await hass.async_block_till_done()
    assert fake_api.state["manual_temp"] == 21.0


async def test_options_flow_reloads(hass, fake_api):
    entry = await _setup(hass, options={})
    assert hass.states.get(SWITCH_ID) is None

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_PRESENCE: ["person.anna"], CONF_AWAY_TEMP: 15.5, CONF_AWAY_DELAY: 0},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH_ID) is not None
    assert entry.options[CONF_AWAY_TEMP] == 15.5


async def test_token_update_does_not_reload(hass, fake_api):
    entry = await _setup(hass)
    with patch.object(hass.config_entries, "async_reload") as reload:
        hass.config_entries.async_update_entry(entry, data={**entry.data, "token": "new"})
        await hass.async_block_till_done()
    reload.assert_not_called()


async def test_heating_time_today(hass, fake_api, freezer):
    freezer.move_to("2026-12-12 10:00:00+00:00")
    assert fake_api.state["heating"] is True
    await _setup(hass, options={})
    assert float(hass.states.get(HEATING_ID).state) == 0

    freezer.tick(timedelta(minutes=30))
    await _after(hass, 0)
    assert float(hass.states.get(HEATING_ID).state) == pytest.approx(0.5, abs=0.02)

    # stops counting when the heating stops
    fake_api.state["heating"] = False
    coordinator = hass.data[DOMAIN][next(iter(hass.data[DOMAIN]))]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=2))
    await _after(hass, 0)
    assert float(hass.states.get(HEATING_ID).state) == pytest.approx(0.5, abs=0.02)

    # a new day starts from zero
    freezer.move_to("2026-12-13 10:00:00+00:00")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert float(hass.states.get(HEATING_ID).state) == 0
