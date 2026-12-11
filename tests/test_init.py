"""Config flow, setup and climate entity behaviour."""

from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.components.climate import (
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    HVACAction,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ferroli_connect import protocol
from custom_components.ferroli_connect.api import FerroliApiError, FerroliAuthError
from custom_components.ferroli_connect.const import DOMAIN

ENTITY = "climate.sala"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}


@pytest.fixture(autouse=True)
def no_delay():
    with patch("custom_components.ferroli_connect.climate.REFRESH_DELAY", 0):
        yield


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=CREDS, unique_id="user@example.com")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _sent(api) -> list[bytes]:
    return [c.args[1] for c in api.send.await_args_list]


# ------------------------------------------------------------------ config flow
async def test_config_flow_ok(hass, fake_api):
    r = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert r["type"] is FlowResultType.FORM
    r = await hass.config_entries.flow.async_configure(r["flow_id"], CREDS)
    assert r["type"] is FlowResultType.CREATE_ENTRY
    # only the token is stored unless "remember password" is ticked
    assert r["data"] == {CONF_USERNAME: "user@example.com", "token": "jwt-token"}


@pytest.mark.parametrize(
    ("patch_attr", "exc", "error"),
    [
        ("login", FerroliAuthError("bad"), "invalid_auth"),
        ("login", FerroliApiError("down"), "cannot_connect"),
    ],
)
async def test_config_flow_errors(hass, fake_api, patch_attr, exc, error):
    getattr(fake_api, patch_attr).side_effect = exc
    r = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    r = await hass.config_entries.flow.async_configure(r["flow_id"], CREDS)
    assert r["type"] is FlowResultType.FORM
    assert r["errors"] == {"base": error}


async def test_config_flow_no_devices(hass, fake_api):
    fake_api.get_thermostats.return_value = []
    r = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    r = await hass.config_entries.flow.async_configure(r["flow_id"], CREDS)
    assert r["errors"] == {"base": "no_devices"}


async def test_config_flow_duplicate(hass, fake_api):
    await _setup(hass)
    r = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    r = await hass.config_entries.flow.async_configure(r["flow_id"], CREDS)
    assert r["type"] is FlowResultType.ABORT
    assert r["reason"] == "already_configured"


# ------------------------------------------------------------------ setup
async def test_setup_and_unload(hass, fake_api):
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_setup_auth_failure_starts_reauth(hass, fake_api):
    fake_api.get_thermostats.side_effect = FerroliAuthError("expired")
    entry = MockConfigEntry(domain=DOMAIN, data=CREDS)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_setup_cloud_down_retries(hass, fake_api):
    fake_api.get_thermostats.side_effect = FerroliApiError("down")
    entry = MockConfigEntry(domain=DOMAIN, data=CREDS)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY


# ------------------------------------------------------------------ climate state
async def test_state_manual(hass, fake_api):
    await _setup(hass)
    s = hass.states.get(ENTITY)
    assert s.state == HVACMode.HEAT
    assert s.attributes["current_temperature"] == 19.0
    assert s.attributes[ATTR_TEMPERATURE] == 21.0
    assert s.attributes[ATTR_HVAC_ACTION] == HVACAction.HEATING
    assert s.attributes["min_temp"] == 5.0 and s.attributes["max_temp"] == 35.0
    assert s.attributes["outside_temperature"] == 6.0
    assert s.attributes["ferroli_mode"] == "manual"


async def test_state_auto_with_override(hass, fake_api):
    fake_api.state.update(mode=0, override=True, override_temp=19.5, target_temp=17.0)
    await _setup(hass)
    s = hass.states.get(ENTITY)
    assert s.state == HVACMode.AUTO
    assert s.attributes[ATTR_TEMPERATURE] == 19.5


async def test_state_auto_without_override(hass, fake_api):
    fake_api.state.update(mode=0, override=False, target_temp=17.0)
    await _setup(hass)
    assert hass.states.get(ENTITY).attributes[ATTR_TEMPERATURE] == 17.0


async def test_state_off(hass, fake_api):
    fake_api.state.update(mode=4, heating=False)
    await _setup(hass)
    s = hass.states.get(ENTITY)
    assert s.state == HVACMode.OFF
    assert s.attributes[ATTR_HVAC_ACTION] == HVACAction.OFF
    assert s.attributes[ATTR_TEMPERATURE] == 12.0


async def test_state_holiday_shown_as_auto(hass, fake_api):
    fake_api.state.update(mode=2)
    await _setup(hass)
    s = hass.states.get(ENTITY)
    assert s.state == HVACMode.AUTO
    assert s.attributes["ferroli_mode"] == "holiday"


async def test_unavailable_when_cloud_fails(hass, fake_api):
    await _setup(hass)
    fake_api.get_thermostat_state.side_effect = FerroliApiError("down")
    coordinator = hass.data[DOMAIN][next(iter(hass.data[DOMAIN]))]
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "unavailable"


# ------------------------------------------------------------------ climate commands
async def _call(hass, service, **data):
    await hass.services.async_call(
        CLIMATE, service, {ATTR_ENTITY_ID: ENTITY, **data}, blocking=True
    )
    await hass.async_block_till_done()


async def test_set_temp_manual(hass, fake_api):
    await _setup(hass)
    await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 20.5})
    (pkt,) = _sent(fake_api)
    assert pkt[22:] == protocol.set_manual_temp("0a1b2c3d", 20.5, True)[22:]
    assert hass.states.get(ENTITY).attributes[ATTR_TEMPERATURE] == 20.5  # optimistic


async def test_set_temp_auto_enables_override(hass, fake_api):
    fake_api.state.update(mode=0, override=False)
    await _setup(hass)
    await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 19.5})
    sent = _sent(fake_api)
    assert [p[22:] for p in sent] == [
        protocol.set_override_state("0a1b2c3d", True)[22:],
        protocol.set_override_temp("0a1b2c3d", 19.5)[22:],
    ]
    assert hass.states.get(ENTITY).attributes[ATTR_TEMPERATURE] == 19.5


async def test_set_temp_auto_override_already_on(hass, fake_api):
    fake_api.state.update(mode=0, override=True, override_temp=20)
    await _setup(hass)
    await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 18})
    assert len(_sent(fake_api)) == 1


async def test_set_temp_off_sets_frost(hass, fake_api):
    fake_api.state.update(mode=4)
    await _setup(hass)
    await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 8})
    assert _sent(fake_api)[0][22:] == protocol.set_frost_temp("0a1b2c3d", 8)[22:]


@pytest.mark.parametrize(
    ("hvac", "mode"), [(HVACMode.AUTO, 0), (HVACMode.HEAT, 1), (HVACMode.OFF, 4)]
)
async def test_set_hvac_mode(hass, fake_api, hvac, mode):
    await _setup(hass)
    await _call(hass, SERVICE_SET_HVAC_MODE, **{ATTR_HVAC_MODE: hvac})
    assert _sent(fake_api)[0][22:] == protocol.set_mode("0a1b2c3d", mode)[22:]
    assert hass.states.get(ENTITY).state == hvac


async def test_turn_on_off(hass, fake_api):
    await _setup(hass)
    await _call(hass, SERVICE_TURN_OFF)
    await _call(hass, SERVICE_TURN_ON)
    assert [p[22:] for p in _sent(fake_api)] == [
        protocol.set_mode("0a1b2c3d", 4)[22:],
        protocol.set_mode("0a1b2c3d", 0)[22:],
    ]


async def test_send_failure_raises(hass, fake_api):
    await _setup(hass)
    fake_api.send.side_effect = FerroliApiError("MQTT connect failed")
    with pytest.raises(FerroliApiError):
        await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 20})


async def test_refresh_after_command(hass, fake_api):
    await _setup(hass)
    calls = fake_api.get_thermostat_state.await_count
    await _call(hass, SERVICE_SET_TEMPERATURE, **{ATTR_TEMPERATURE: 20})
    await hass.async_block_till_done()
    assert fake_api.get_thermostat_state.await_count > calls
