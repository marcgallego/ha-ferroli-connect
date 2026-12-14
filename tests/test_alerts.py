"""Alerts: boiler error, low pressure, battery, not warming up, cold house, offline."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import ServiceCall
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ferroli_connect.const import CONF_NOTIFY, DOMAIN, MODE_MANUAL

CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}
PHONE = "notify.mobile_app_pixel"


@pytest.fixture(autouse=True)
def fast():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
    ):
        yield


@pytest.fixture
def phone(hass):
    sent: list[dict] = []

    async def _notify(call: ServiceCall) -> None:
        sent.append(dict(call.data))

    hass.services.async_register("notify", "mobile_app_pixel", _notify)
    return sent


async def _setup(hass, options=None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CREDS,
        unique_id="user@example.com",
        options=options if options is not None else {CONF_NOTIFY: [PHONE]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _coordinator(hass):
    return next(iter(hass.data[DOMAIN].values()))


async def _refresh(hass) -> None:
    await _coordinator(hass).async_refresh()
    await hass.async_block_till_done()


def _notifications(hass) -> dict:
    from homeassistant.components.persistent_notification import _async_get_or_create_notifications

    return {k: v for k, v in _async_get_or_create_notifications(hass).items() if DOMAIN in k}


async def test_nothing_when_all_is_well(hass, fake_api, phone):
    await _setup(hass)
    assert phone == []
    assert _notifications(hass) == {}


async def test_boiler_error_raised_once_then_resolved(hass, fake_api, phone):
    await _setup(hass)
    fake_api.boiler["error_code"] = 37
    await _refresh(hass)
    assert len(phone) == 1
    assert "37" in phone[0]["message"]
    assert len(_notifications(hass)) == 1

    await _refresh(hass)  # still on: not sent again
    assert len(phone) == 1

    fake_api.boiler["error_code"] = 0
    await _refresh(hass)
    assert len(phone) == 2
    assert _notifications(hass) == {}


async def test_low_pressure_and_battery(hass, fake_api, phone):
    fake_api.boiler["pressure"] = 0.5
    fake_api.state["low_battery"] = True
    await _setup(hass)
    titles = {m["title"] for m in phone}
    assert titles == {"Low boiler pressure", "Thermostat battery low"}


async def test_catalan_texts(hass, fake_api, phone):
    hass.config.language = "ca"
    fake_api.state["low_battery"] = True
    await _setup(hass)
    assert phone[0]["title"] == "Pila del termòstat baixa"


async def test_not_warming_up(hass, fake_api, phone, freezer):
    fake_api.state.update(mode=MODE_MANUAL, manual_temp=21.0, current_temp=17.0, heating=True)
    await _setup(hass)
    for _ in range(6):  # 3 h, room stuck
        freezer.tick(timedelta(minutes=30))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
    assert [m["title"] for m in phone] == ["The house isn't warming up"]

    fake_api.state["current_temp"] = 20.5  # warm enough now
    await _refresh(hass)
    assert phone[-1]["title"] == "Solved"


async def test_slowly_warming_is_fine(hass, fake_api, phone, freezer):
    fake_api.state.update(mode=MODE_MANUAL, manual_temp=21.0, current_temp=16.0, heating=True)
    await _setup(hass)
    for _ in range(6):
        freezer.tick(timedelta(minutes=30))
        fake_api.state["current_temp"] += 0.3
        await _refresh(hass)
    assert phone == []


async def test_cold_house(hass, fake_api, phone):
    fake_api.state["current_temp"] = 8.0
    await _setup(hass)
    assert phone[0]["title"] == "The house is very cold"


async def test_offline(hass, fake_api, phone, freezer):
    await _setup(hass)
    fake_api.get_thermostat_state.side_effect = ConnectionError("down")
    await _refresh(hass)
    assert phone == []
    freezer.tick(timedelta(minutes=31))
    await _refresh(hass)
    async_fire_time_changed(hass, dt_util.utcnow())  # the 5-minute check
    await hass.async_block_till_done()
    assert phone[0]["title"] == "No news from the boiler"


async def test_not_sent_again_after_a_restart(hass, fake_api, phone):
    fake_api.state["low_battery"] = True
    entry = await _setup(hass)
    assert len(phone) == 1
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert len(phone) == 1


async def test_without_phones_only_ha_notification(hass, fake_api, phone):
    fake_api.state["low_battery"] = True
    await _setup(hass, options={})
    assert phone == []
    assert len(_notifications(hass)) == 1


async def test_phones_are_suggested_in_the_options(hass, fake_api, phone):
    entry = await _setup(hass, options={})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }
    assert suggested[CONF_NOTIFY] == [PHONE]
