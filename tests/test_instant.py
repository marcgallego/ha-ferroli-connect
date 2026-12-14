"""Changes show straight away and stale cloud values don't undo them."""

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.components.climate import ATTR_TEMPERATURE, SERVICE_SET_TEMPERATURE
from homeassistant.components.climate import DOMAIN as CLIMATE
from homeassistant.const import ATTR_ENTITY_ID, CONF_PASSWORD, CONF_USERNAME
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ferroli_connect import protocol
from custom_components.ferroli_connect.const import DOMAIN

from .conftest import THERMOSTAT

CLIMATE_ID = "climate.sala"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}


@pytest.fixture(autouse=True)
def no_delay():
    with patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0):
        yield


async def _setup(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=CREDS, unique_id="user@example.com")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return hass.data[DOMAIN][entry.entry_id]


def _target(hass) -> float:
    return hass.states.get(CLIMATE_ID).attributes[ATTR_TEMPERATURE]


async def test_shown_before_the_command_goes_out(hass, fake_api):
    await _setup(hass)
    release = asyncio.Event()
    apply = fake_api.send.side_effect

    async def slow_send(t, pkt):
        await release.wait()  # e.g. waiting for the gap between two commands
        apply(t, pkt)

    fake_api.send.side_effect = slow_send
    task = hass.async_create_task(
        hass.services.async_call(
            CLIMATE,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_TEMPERATURE: 23},
            blocking=True,
        )
    )
    await asyncio.sleep(0.05)
    assert _target(hass) == 23
    release.set()
    await task


async def test_stale_cloud_does_not_undo_a_change(hass, fake_api):
    await _setup(hass)
    stale = dict(fake_api.state)  # the cloud still reports the old temperature
    fake_api.get_thermostat_state.side_effect = lambda t: dict(stale)

    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_TEMPERATURE: 23},
        blocking=True,
    )
    await hass.async_block_till_done()  # the read-back after the command
    assert fake_api.get_thermostat_state.await_count > 1
    assert _target(hass) == 23

    # the cloud catches up, then reports the old value again: still not undone
    coordinator = hass.data[DOMAIN][next(iter(hass.data[DOMAIN]))]
    stale["manual_temp"] = 23.0
    await coordinator.async_refresh()
    stale["manual_temp"] = 16.0
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _target(hass) == 23


def _pushed(coordinator, temp: float) -> None:
    """The thermostat reports its manual temperature over MQTT."""
    pkt = protocol.set_manual_temp(THERMOSTAT.sdid, temp, THERMOSTAT.new_firmware)
    coordinator.handle_packet(THERMOSTAT.device_code, pkt)


async def test_change_on_the_thermostat_is_shown(hass, fake_api):
    fake_api.push_cls.return_value.connected = True
    coordinator = await _setup(hass)
    stale = dict(fake_api.state)
    fake_api.get_thermostat_state.side_effect = lambda t: dict(stale)
    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_TEMPERATURE: 23},
        blocking=True,
    )
    # an earlier value pushed before the thermostat took ours: ignored
    _pushed(coordinator, 19)
    await hass.async_block_till_done()
    assert _target(hass) == 23

    _pushed(coordinator, 23)  # confirmed
    await coordinator.async_refresh()  # the cloud is still behind
    await hass.async_block_till_done()
    assert _target(hass) == 23

    _pushed(coordinator, 18)  # then someone turns the thermostat down
    await hass.async_block_till_done()
    assert _target(hass) == 18


async def test_pending_value_expires(hass, fake_api):
    coordinator = await _setup(hass)
    stale = dict(fake_api.state)
    fake_api.get_thermostat_state.side_effect = lambda t: dict(stale)
    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_TEMPERATURE: 23},
        blocking=True,
    )
    # the thermostat never took it: after a while the cloud's value is shown again
    with patch("custom_components.ferroli_connect.coordinator.time.monotonic", return_value=1e12):
        await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _target(hass) == stale["manual_temp"]


async def test_failed_command_puts_the_old_value_back(hass, fake_api):
    await _setup(hass)
    before = _target(hass)
    fake_api.send.side_effect = TimeoutError("broker")
    with pytest.raises(TimeoutError):
        await hass.services.async_call(
            CLIMATE,
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_TEMPERATURE: 23},
            blocking=True,
        )
    assert _target(hass) == before


async def test_with_push_no_read_back(hass, fake_api):
    fake_api.push_cls.return_value.connected = True
    await _setup(hass)
    calls = fake_api.get_thermostat_state.await_count
    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_TEMPERATURE: 23},
        blocking=True,
    )
    await hass.async_block_till_done()
    assert fake_api.get_thermostat_state.await_count == calls
    assert _target(hass) == 23
