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


def _jwt(exp: float) -> str:
    import base64
    import json

    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"h.{body}.s"


async def test_token_only_and_refresh(hass, aioclient_mock):
    import time

    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    stored = []
    fresh = _jwt(time.time() + 30 * 86400)
    aioclient_mock.post(BASE_URL + "api/token/refashion", json={"token": fresh})
    session = async_get_clientsession(hass)

    # far from expiry: nothing to do
    api = FerroliApi(session, "u", token=_jwt(time.time() + 20 * 86400), on_token=stored.append)
    await api.ensure_fresh_token()
    assert aioclient_mock.call_count == 0

    # close to expiry: renewed and handed to the owner to store
    old = _jwt(time.time() + 86400)
    api = FerroliApi(session, "u", token=old, on_token=stored.append)
    await api.ensure_fresh_token()
    assert api.token == fresh and stored == [fresh]
    assert aioclient_mock.mock_calls[-1][2] == {"token": old}


async def test_expired_token_without_password_needs_reauth(hass, aioclient_mock):
    import time

    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    aioclient_mock.post(BASE_URL + "api/token/refashion", status=401, json={})
    api = FerroliApi(async_get_clientsession(hass), "u", token=_jwt(time.time() - 10))
    with pytest.raises(FerroliAuthError):
        await api.ensure_fresh_token()


async def test_expired_token_with_password_logs_in(hass, aioclient_mock):
    import time

    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    aioclient_mock.post(BASE_URL + "api/token/refashion", status=401, json={})
    aioclient_mock.post(BASE_URL + "api/token", json={"token": "new"})
    api = FerroliApi(async_get_clientsession(hass), "u", "p", token=_jwt(time.time() - 10))
    await api.ensure_fresh_token()
    assert api.token == "new"


async def test_rejected_token_on_read_without_password(hass, aioclient_mock):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    aioclient_mock.get(BASE_URL + "api/mqtt/token", status=401)
    api = FerroliApi(async_get_clientsession(hass), "u", token="bad")
    with pytest.raises(FerroliAuthError):
        await api.get_thermostats()
