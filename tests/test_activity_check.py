"""A repair issue for each Android phone without the detected activity sensor."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.ferroli_connect.const import CONF_PRESENCE, DOMAIN

CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}


@pytest.fixture(autouse=True)
def fast():
    with patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0):
        yield


def _phone(hass, name: str, maker: str, activity: str | None, disabled: bool = False):
    app = MockConfigEntry(domain="mobile_app")
    app.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=app.entry_id,
        identifiers={("mobile_app", name)},
        name=name,
        manufacturer=maker,
    )
    registry = er.async_get(hass)
    tracker = registry.async_get_or_create(
        "device_tracker",
        "mobile_app",
        f"{name}_tracker",
        device_id=device.id,
        suggested_object_id=name,
    )
    sensor = registry.async_get_or_create(
        "sensor",
        "mobile_app",
        f"{name}_detected_activity",
        device_id=device.id,
        suggested_object_id=f"{name}_detected_activity",
        disabled_by=er.RegistryEntryDisabler.INTEGRATION if disabled else None,
    )
    if activity is not None:
        hass.states.async_set(sensor.entity_id, activity)
    _located(hass, tracker.entity_id)
    return device, tracker.entity_id, sensor


def _located(hass, tracker: str, accuracy: float = 15) -> None:
    hass.states.async_set(
        tracker,
        "home",
        {"latitude": 41.6, "longitude": 2.3, "gps_accuracy": accuracy, "friendly_name": tracker},
    )


async def _setup(hass, people: list[str]) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=CREDS,
        unique_id="user@example.com",
        options={CONF_PRESENCE: people},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _issues(hass) -> dict:
    return {
        issue_id: issue
        for (domain, issue_id), issue in ir.async_get(hass).issues.items()
        if domain == DOMAIN
    }


async def test_warns_for_android_without_activity_only(hass, fake_api):
    pixel, pixel_tracker, pixel_sensor = _phone(hass, "pixel", "Google", None, disabled=True)
    _, galaxy_tracker, _ = _phone(hass, "galaxy", "samsung", "in_vehicle")
    _, iphone_tracker, _ = _phone(hass, "iphone", "Apple", None)
    hass.states.async_set("person.anna", "home", {"source": pixel_tracker})
    hass.states.async_set("person.pau", "home", {"device_trackers": [galaxy_tracker]})
    hass.states.async_set("person.jan", "home", {"source": iphone_tracker})
    entry = await _setup(hass, ["person.anna", "person.pau", "person.jan"])

    issues = _issues(hass)
    assert set(issues) == {f"activity_{pixel.id}"}
    issue = issues[f"activity_{pixel.id}"]
    assert issue.translation_key == "activity_off"
    assert issue.translation_placeholders == {"phone": "pixel"}

    # turned on in the app: the warning goes away
    er.async_get(hass).async_update_entity(pixel_sensor.entity_id, disabled_by=None)
    hass.states.async_set(pixel_sensor.entity_id, "still")
    await hass.async_block_till_done()
    assert _issues(hass) == {}

    # and it's cleaned up on unload
    er.async_get(hass).async_update_entity(
        pixel_sensor.entity_id, disabled_by=er.RegistryEntryDisabler.USER
    )
    await hass.async_block_till_done()
    assert _issues(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert _issues(hass) == {}


async def test_nothing_without_people(hass, fake_api):
    _phone(hass, "pixel", "Google", None, disabled=True)
    await _setup(hass, [])
    assert _issues(hass) == {}


async def test_warns_about_missing_and_approximate_location(hass, fake_api, freezer):
    _, pixel_tracker, _ = _phone(hass, "pixel", "Google", "still")
    _located(hass, pixel_tracker, accuracy=3000)  # precise location off
    hass.states.async_set("person.anna", "home", {"source": pixel_tracker})
    hass.states.async_set("person.pau", "home", {"friendly_name": "Pau"})  # no phone
    hass.states.async_set("binary_sensor.door", "on")  # presence without location: fine
    await _setup(hass, ["person.anna", "person.pau", "binary_sensor.door"])
    assert _issues(hass) == {}  # only once it lasts

    freezer.tick(timedelta(hours=6))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    issues = _issues(hass)
    assert set(issues) == {"no_location_person.pau", f"imprecise_{pixel_tracker}"}
    assert issues["no_location_person.pau"].translation_placeholders == {"person": "Pau"}

    # precise location back on: that warning goes away at the next check
    _located(hass, pixel_tracker, accuracy=12)
    hass.bus.async_fire(er.EVENT_ENTITY_REGISTRY_UPDATED, {"action": "update", "entity_id": "x"})
    await hass.async_block_till_done()
    assert set(_issues(hass)) == {"no_location_person.pau"}


async def test_phone_offline_for_a_while_is_not_warned_about(hass, fake_api, freezer):
    _, tracker, sensor = _phone(hass, "pixel", "Google", "unavailable")
    hass.states.async_set("person.anna", "home", {"source": tracker})
    await _setup(hass, ["person.anna"])
    assert _issues(hass) == {}

    # back after a few hours: nothing was ever raised
    freezer.tick(timedelta(hours=5))
    hass.states.async_set(sensor.entity_id, "still")
    await hass.async_block_till_done()
    freezer.tick(timedelta(hours=8))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert _issues(hass) == {}

    # silent for more than 12 hours: now it's worth a warning
    hass.states.async_set(sensor.entity_id, "unavailable")
    for _ in range(13):
        freezer.tick(timedelta(hours=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
    assert len(_issues(hass)) == 1


async def test_waiting_survives_a_reload(hass, fake_api, freezer):
    hass.states.async_set("person.pau", "home", {"friendly_name": "Pau"})  # no phone
    entry = await _setup(hass, ["person.pau"])
    freezer.tick(timedelta(minutes=40))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert _issues(hass) == {}

    # a restart or reload doesn't start the hour over
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _issues(hass) == {}
    freezer.tick(timedelta(minutes=30))
    hass.bus.async_fire(er.EVENT_ENTITY_REGISTRY_UPDATED, {"action": "update", "entity_id": "x"})
    await hass.async_block_till_done()
    assert set(_issues(hass)) == {"no_location_person.pau"}

    # and once raised, a reload brings it straight back
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert set(_issues(hass)) == {"no_location_person.pau"}
