"""Boiler entities: sensors, binary sensors, water setpoints and season mode."""

from unittest.mock import patch

import pytest
from homeassistant.components.number import ATTR_VALUE, SERVICE_SET_VALUE
from homeassistant.components.select import ATTR_OPTION, SERVICE_SELECT_OPTION
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ferroli_connect import protocol
from custom_components.ferroli_connect.api import FerroliApiError
from custom_components.ferroli_connect.const import DOMAIN

from .conftest import RAW_BOILER
from .test_init import CREDS


@pytest.fixture(autouse=True)
def no_delay():
    with (
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
    ):
        yield


async def _setup(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CREDS, unique_id="user@example.com")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _eid(hass, platform: str, key: str) -> str:
    return er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"BOX123_boiler_{key}")


def test_parse_boiler():
    b = protocol.parse_boiler(RAW_BOILER)
    assert b["heating_water_temp"] == 60.0
    assert b["heating_water_target"] == 70.0
    assert (b["heating_water_min"], b["heating_water_max"]) == (30, 85)
    assert b["dhw_temp"] == 48.0 and b["dhw_target"] == 50.0
    assert (b["dhw_min"], b["dhw_max"]) == (25, 60)
    assert b["modulation"] == 45
    assert b["pressure"] == 1.5
    assert b["flame"] is True and b["heating_active"] is True and b["dhw_active"] is False
    assert b["flow_temp"] == 61.0 and b["return_temp"] == 52.0
    assert b["season"] == 1 and b["error_code"] == 0


def test_parse_real_boiler():
    """Payload from a real boiler (OpenTherm, no pressure/return/flue/season)."""
    raw = {
        "200F": "02",
        "200E": "00",
        "200D": "00",
        "200C": "01c2",
        "200B": "02bc",
        "2009": "37",
        "2008": "14",
        "2007": "50",
        "2027": "0000",
        "2003": "0190",
        "2025": "00",
        "2024": "5555aaaa",
        "2002": "01f7",
        "200A": "28",
        "2023": "01",
        "2001": "023a",
        "2000": "021e",
        "2019": "00",
        "2014": "0a",
        "201A": "01",
    }
    b = protocol.parse_boiler(raw)
    assert b["heating_water_temp"] == 54.2 and b["heating_water_target"] == 70.0
    assert (b["heating_water_min"], b["heating_water_max"]) == (20, 80)
    assert b["dhw_temp"] == 50.3 and b["dhw_target"] == 40.0
    assert (b["dhw_min"], b["dhw_max"]) == (40, 55)
    assert b["modulation"] == 1 and b["flame"] and b["heating_active"] and not b["dhw_active"]
    for key in ("pressure", "flow_temp", "return_temp", "flue_temp", "season"):
        assert b[key] is None, key


def test_parse_boiler_defaults():
    b = protocol.parse_boiler({})
    assert (b["heating_water_min"], b["heating_water_max"]) == (30, 85)
    assert (b["dhw_min"], b["dhw_max"]) == (25, 60)
    assert b["modulation"] is None and b["pressure"] is None


def test_boiler_packets():
    pkt = protocol.set_dhw_temp(52)
    assert pkt[22:] == bytes.fromhex("200300020208202400045555aaaa")
    assert protocol.set_heating_water_temp(65)[22:26] == bytes.fromhex("200b0002")
    assert protocol.set_season(0)[22:27] == bytes.fromhex("2018000100")


async def test_sensors(hass, fake_api):
    await _setup(hass)
    assert hass.states.get(_eid(hass, "sensor", "modulation")).state == "45"
    assert hass.states.get(_eid(hass, "sensor", "heating_water_temp")).state == "60.0"
    assert hass.states.get(_eid(hass, "sensor", "dhw_temp")).state == "48.0"
    assert hass.states.get(_eid(hass, "sensor", "pressure")).state == "1.5"
    assert hass.states.get(_eid(hass, "binary_sensor", "flame")).state == "on"
    assert hass.states.get(_eid(hass, "binary_sensor", "heating_active")).state == "on"
    assert hass.states.get(_eid(hass, "binary_sensor", "dhw_active")).state == "off"
    # flue temperature is created but disabled by default
    assert er.async_get(hass).async_get(_eid(hass, "sensor", "flue_temp")).disabled


async def test_set_dhw(hass, fake_api):
    await _setup(hass)
    eid = _eid(hass, "number", "dhw_target")
    s = hass.states.get(eid)
    assert s.state == "50.0"
    assert (s.attributes["min"], s.attributes["max"]) == (25, 60)
    await hass.services.async_call(
        "number", SERVICE_SET_VALUE, {ATTR_ENTITY_ID: eid, ATTR_VALUE: 55}, blocking=True
    )
    await hass.async_block_till_done()
    (call,) = fake_api.send.await_args_list
    assert call.args[1][22:] == protocol.set_dhw_temp(55)[22:]
    assert hass.states.get(eid).state == "55.0"


async def test_set_heating_water(hass, fake_api):
    await _setup(hass)
    eid = _eid(hass, "number", "heating_water_target")
    assert hass.states.get(eid).attributes["max"] == 85
    await hass.services.async_call(
        "number", SERVICE_SET_VALUE, {ATTR_ENTITY_ID: eid, ATTR_VALUE: 65.4}, blocking=True
    )
    await hass.async_block_till_done()
    assert fake_api.send.await_args.args[1][22:] == protocol.set_heating_water_temp(65)[22:]
    assert hass.states.get(eid).state == "65.0"


async def test_season_select(hass, fake_api):
    await _setup(hass)
    eid = _eid(hass, "select", "season")
    assert hass.states.get(eid).state == "winter"
    await hass.services.async_call(
        "select", SERVICE_SELECT_OPTION, {ATTR_ENTITY_ID: eid, ATTR_OPTION: "summer"}, blocking=True
    )
    await hass.async_block_till_done()
    assert fake_api.send.await_args.args[1][22:] == protocol.set_season(0)[22:]
    assert hass.states.get(eid).state == "summer"


async def test_no_boiler_data_keeps_thermostat(hass, fake_api):
    fake_api.get_boiler_state.side_effect = FerroliApiError("404")
    await _setup(hass)
    assert hass.states.get("climate.sala") is not None
    assert _eid(hass, "sensor", "modulation") is None


async def test_unsupported_field_not_created(hass, fake_api):
    for key in ("pressure", "dhw_target"):
        fake_api.boiler[key] = None
    await _setup(hass)
    assert _eid(hass, "sensor", "pressure") is None
    assert _eid(hass, "number", "dhw_target") is None
    assert _eid(hass, "number", "heating_water_target") is not None
