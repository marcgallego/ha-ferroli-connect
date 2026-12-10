"""HTTP client against a mocked cloud (aioclient_mock)."""

import pytest

from custom_components.ferroli_connect.api import FerroliApi, FerroliAuthError
from custom_components.ferroli_connect.const import APP_PREFIX, BASE_URL

from .conftest import RAW_STATE, THERMOSTAT

MQTT_TOKEN = {"user_slug": "u1", "app_code": "APP", "token": "mqtt-token"}
MQTT_CONF = {
    "domain": "eu-mqtt.example",
    "ssl_port": 8883,
    "topic": {"2": {"TO_DEV": "/app2dev/{product_code}/{device_code}/{app_client_id}"}},
}
DEVICES = {
    "results": [
        {
            "product_code": "PRODUCT",
            "device_code": "BOX123",
            "slug": "box-slug",
            "name": "Box",
            "online": True,
            "child_devices": [
                {"sdid": "0a1b2c3d", "name": "Sala", "version": "0000002e", "online": True},
                {"sdid": "", "name": "ignored"},
            ],
        }
    ]
}


@pytest.fixture
def cloud(aioclient_mock):
    aioclient_mock.post(BASE_URL + "api/token", json={"token": "jwt"})
    aioclient_mock.get(BASE_URL + "api/mqtt/token", json=MQTT_TOKEN)
    aioclient_mock.get(BASE_URL + "api/mqtt/app", json=MQTT_CONF)
    aioclient_mock.get(BASE_URL + "api/users/u1/devices", json=DEVICES)
    aioclient_mock.get(f"{BASE_URL}{APP_PREFIX}/thermostat_points/BOX123/0a1b2c3d", json=RAW_STATE)
    return aioclient_mock


async def test_full_read(hass, cloud):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    api = FerroliApi(async_get_clientsession(hass), "u", "p")
    thermostats = await api.get_thermostats()
    assert thermostats == [THERMOSTAT]
    assert thermostats[0].new_firmware
    state = await api.get_thermostat_state(thermostats[0])
    assert state["current_temp"] == 19.0
    # login sent APPSLUG + form, reads sent JWT
    login = cloud.mock_calls[0]
    assert login[0] == "POST" and login[2] == {"username": "u", "password": "p"}
    assert cloud.mock_calls[-1][3]["Authorization"] == "JWT jwt"


async def test_bad_login(hass, aioclient_mock):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    aioclient_mock.post(BASE_URL + "api/token", status=400, json={"error": "Bad Request"})
    with pytest.raises(FerroliAuthError):
        await FerroliApi(async_get_clientsession(hass), "user", "bad").login()


def test_old_firmware_flag():
    from dataclasses import replace

    assert not replace(THERMOSTAT, version="00000029").new_firmware
    assert replace(THERMOSTAT, version="0000002a").new_firmware
    assert not replace(THERMOSTAT, version=None).new_firmware
    assert not replace(THERMOSTAT, version="zz").new_firmware


async def test_send_is_spaced(hass):
    """Back-to-back commands must be spaced: the WiFi box drops the second one."""
    from unittest.mock import patch

    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from custom_components.ferroli_connect import api as api_mod

    api = FerroliApi(async_get_clientsession(hass), "u", "p")
    api._mqtt = {"token": MQTT_TOKEN, "config": MQTT_CONF}
    sleeps: list[float] = []

    async def fake_sleep(s):
        sleeps.append(s)

    with (
        patch.object(api_mod, "_publish") as pub,
        patch.object(api_mod.asyncio, "sleep", fake_sleep),
    ):
        await api.send(THERMOSTAT, b"a")
        await api.send(THERMOSTAT, b"b")
    assert pub.call_count == 2
    assert sleeps and sleeps[0] > api_mod.MIN_SEND_INTERVAL - 1


async def test_send_retries_once(hass, aioclient_mock):
    """A transient MQTT timeout is retried with fresh credentials."""
    from unittest.mock import patch

    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    from custom_components.ferroli_connect import api as api_mod

    aioclient_mock.post(BASE_URL + "api/token", json={"token": "jwt"})
    aioclient_mock.get(BASE_URL + "api/mqtt/token", json=MQTT_TOKEN)
    aioclient_mock.get(BASE_URL + "api/mqtt/app", json=MQTT_CONF)
    api = FerroliApi(async_get_clientsession(hass), "u", "p")

    async def no_sleep(_):
        return None

    with (
        patch.object(api_mod, "_publish", side_effect=[TimeoutError("timed out"), None]) as pub,
        patch.object(api_mod.asyncio, "sleep", no_sleep),
    ):
        await api.send(THERMOSTAT, b"x")
    assert pub.call_count == 2

    with (
        patch.object(api_mod, "_publish", side_effect=TimeoutError("timed out")),
        patch.object(api_mod.asyncio, "sleep", no_sleep),
        pytest.raises(TimeoutError),
    ):
        await api.send(THERMOSTAT, b"x")
