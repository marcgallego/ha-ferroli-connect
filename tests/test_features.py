"""Weekly programme, holiday, level temperatures, thermostat sensors, push, reauth, diagnostics."""

import struct
from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    PRESET_AWAY,
    PRESET_ECO,
    PRESET_NONE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    HVACMode,
)
from homeassistant.components.climate import DOMAIN as CLIMATE
from homeassistant.const import ATTR_ENTITY_ID, CONF_PASSWORD, CONF_USERNAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ferroli_connect import protocol
from custom_components.ferroli_connect.api import FerroliApi, FerroliAuthError
from custom_components.ferroli_connect.const import DOMAIN, MODE_HOLIDAY
from custom_components.ferroli_connect.diagnostics import async_get_config_entry_diagnostics
from custom_components.ferroli_connect.push import FerroliPush
from custom_components.ferroli_connect.schedule import (
    ScheduleError,
    slots_to_text,
    text_to_slots,
)

from .conftest import THERMOSTAT, WEEKDAY, WEEKEND

CLIMATE_ID = "climate.sala"
MONDAY = "text.sala_schedule_monday"
CREDS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}


@pytest.fixture(autouse=True)
def no_delay():
    with (
        patch("custom_components.ferroli_connect.coordinator.REFRESH_DELAY", 0),
        patch("custom_components.ferroli_connect.coordinator.PENDING_TIMEOUT", 0),
    ):
        yield


async def _setup(hass) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=CREDS, unique_id="user@example.com")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def _messages(pkt: bytes) -> dict[int, bytes]:
    out, p = {}, 22
    while p < len(pkt):
        flag, length = struct.unpack(">HH", pkt[p : p + 4])
        out[flag] = pkt[p + 4 : p + 4 + length]
        p += 4 + length
    return out


def _last(api) -> dict[int, bytes]:
    return _messages(api.send.await_args_list[-1].args[1])


def _midnight(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


# ------------------------------------------------------------------ protocol
def test_program_roundtrip_matches_app_layout():
    raw = "1111111111110000000000000000000022221111111111111800"
    slots = protocol.decode_program(raw)
    assert len(slots) == 48
    # last byte of the data holds the first two slots (Program.getData)
    assert slots[:12] == [1] * 12 and slots[12:16] == [2] * 4 and slots[16] == 0
    assert protocol.encode_program(slots).hex() == raw
    with pytest.raises(ValueError):
        protocol.encode_program([0] * 47)
    assert protocol.decode_program(None) is None


def test_program_values_are_clamped():
    data = protocol.encode_program([5] * 48)
    assert data[:24] == bytes([0x22] * 24)


def test_set_program_one_packet_several_days():
    msgs = _messages(protocol.set_program("0a1b2c3d", {1: [2] * 48, 5: [0] * 48}))
    assert msgs[0x0017] == bytes.fromhex("0a1b2c3d")
    assert msgs[0x101E] == bytes([0x22] * 24) + b"\x18\x00"
    assert msgs[0x1022] == bytes(24) + b"\x18\x00"


def test_holiday_and_level_packets():
    msgs = _messages(protocol.start_holiday("0a1b2c3d", 2000, 1000))
    assert msgs[0x100F] == b"\x02"
    assert msgs[0x101B] == struct.pack(">IIB", 2000, 1000, 1)
    msgs = _messages(protocol.set_level_temp("0a1b2c3d", protocol.LEVEL_ECO, 17.5))
    assert msgs[0x1005] == b"\x00\xaf"


def test_parse_packet():
    assert protocol.parse_packet(protocol.set_mode("0A1B2C3D", 1)) == (
        "thermostat",
        "0a1b2c3d",
        {"100F": "01"},
    )
    assert protocol.parse_packet(protocol.set_dhw_temp(50)) == ("boiler", None, {"2003": "01f4"})
    assert protocol.parse_packet(b'{"json": 1}' + bytes(20)) is None
    assert protocol.parse_packet(protocol.set_mode("0a1b2c3d", 1)[:-1]) is None
    assert protocol.parse_packet(b"\x00") is None


def test_parse_thermostat_extras():
    s = protocol.parse_thermostat(
        {"0018": "ffffffd3", "101B": "6b0f5f806b0e0e0000", "1005": "00b4", "0013": "01"}
    )
    assert s["wifi_signal"] == -45
    assert s["holiday"] == {"end": 0x6B0F5F80, "start": 0x6B0E0E00, "enabled": False}
    assert s["econ_temp"] == 18.0
    assert s["low_battery"] is True
    assert protocol.parse_thermostat({})["low_battery"] is None


# ------------------------------------------------------------------ schedule text
def test_schedule_text_roundtrip():
    slots = text_to_slots(WEEKDAY)
    assert slots[:13] == [1] * 13 and slots[13] == 2 and slots[17] == 1 and slots[34] == 2
    assert slots_to_text(slots) == WEEKDAY
    assert text_to_slots("00:00 T1; 12:00 Comfort") == [0] * 24 + [2] * 24
    assert text_to_slots("1" * 48) == [1] * 48


def test_schedule_text_long_falls_back_to_digits():
    alternating = [0, 2] * 24
    text = slots_to_text(alternating)
    assert text == "02" * 24
    assert text_to_slots(text) == alternating


@pytest.mark.parametrize(
    "text",
    ["", "06:00 eco", "00:00 eco, 06:15 comfort", "00:00 hot", "garbage", "00:00 eco, 24:00 eco"],
)
def test_schedule_text_errors(text):
    with pytest.raises(ScheduleError):
        text_to_slots(text)


# ------------------------------------------------------------------ entities
async def test_schedule_text_entities(hass, fake_api, programme_entities):
    await _setup(hass)
    assert hass.states.get(MONDAY).state == WEEKDAY
    assert hass.states.get("text.sala_schedule_sunday").state == WEEKEND

    new = "00:00 frost, 07:00 comfort, 22:00 frost"
    await hass.services.async_call(
        "text", "set_value", {ATTR_ENTITY_ID: MONDAY, "value": new}, blocking=True
    )
    msgs = _last(fake_api)
    assert set(msgs) == {0x0017, 0x101E}
    assert protocol.decode_program(msgs[0x101E].hex()) == text_to_slots(new)
    assert hass.states.get(MONDAY).state == new

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "text", "set_value", {ATTR_ENTITY_ID: MONDAY, "value": "08:00 eco"}, blocking=True
        )


async def test_schedule_services(hass, fake_api, programme_entities):
    await _setup(hass)
    result = await hass.services.async_call(
        DOMAIN, "get_schedule", {ATTR_ENTITY_ID: CLIMATE_ID}, blocking=True, return_response=True
    )
    assert result[CLIMATE_ID]["mon"] == WEEKDAY

    await hass.services.async_call(
        DOMAIN,
        "set_schedule",
        {ATTR_ENTITY_ID: CLIMATE_ID, "days": ["sat", "sun"], "schedule": "00:00 comfort"},
        blocking=True,
    )
    assert fake_api.send.await_count == 1
    msgs = _last(fake_api)
    assert msgs[0x101D] == msgs[0x1023] == bytes([0x22] * 24) + b"\x18\x00"
    assert hass.states.get("text.sala_schedule_saturday").state == "00:00 comfort"

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "set_schedule",
            {ATTR_ENTITY_ID: CLIMATE_ID, "days": ["mon"], "schedule": "nope"},
            blocking=True,
        )


async def test_holiday_date_and_preset(hass, fake_api):
    await _setup(hass)
    climate = hass.states.get(CLIMATE_ID)
    assert climate.attributes[ATTR_PRESET_MODE] == PRESET_NONE
    assert climate.attributes["preset_modes"] == [PRESET_NONE, PRESET_ECO]
    assert hass.states.get("date.sala_holiday_until").state == "unknown"
    today = datetime.now(UTC).date()
    end = today + timedelta(days=7)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "date",
            "set_value",
            {ATTR_ENTITY_ID: "date.sala_holiday_until", "date": today},
            blocking=True,
        )

    # choosing the date starts holiday mode, from tomorrow
    await hass.services.async_call(
        "date", "set_value", {ATTR_ENTITY_ID: "date.sala_holiday_until", "date": end}, blocking=True
    )
    msgs = _last(fake_api)
    assert msgs[0x100F] == bytes([MODE_HOLIDAY])
    assert msgs[0x101B] == struct.pack(
        ">IIB", _midnight(end), _midnight(today + timedelta(days=1)), 1
    )
    climate = hass.states.get(CLIMATE_ID)
    assert climate.attributes[ATTR_PRESET_MODE] == PRESET_AWAY
    assert climate.state == HVACMode.HEAT
    assert hass.states.get("date.sala_holiday_until").state == end.isoformat()

    # in holiday mode, changing the date only moves the end
    later = end + timedelta(days=3)
    await hass.services.async_call(
        "date",
        "set_value",
        {ATTR_ENTITY_ID: "date.sala_holiday_until", "date": later},
        blocking=True,
    )
    msgs = _last(fake_api)
    assert set(msgs) == {0x0017, 0x101B}
    assert struct.unpack(">IIB", msgs[0x101B])[0] == _midnight(later)
    assert hass.states.get("date.sala_holiday_until").state == later.isoformat()

    # preset normal ends it: heating in manual, holiday switched off in the same packet
    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_PRESET_MODE: PRESET_NONE},
        blocking=True,
    )
    msgs = _last(fake_api)
    assert msgs[0x100F] == b"\x01"
    assert msgs[0x101B] == struct.pack(
        ">IIB", _midnight(later), _midnight(today + timedelta(days=1)), 0
    )
    assert fake_api.state["holiday"]["enabled"] is False
    assert hass.states.get("date.sala_holiday_until").state == "unknown"

    # with the holiday off, a mode change carries no holiday data
    await hass.services.async_call(
        CLIMATE,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: CLIMATE_ID, ATTR_HVAC_MODE: HVACMode.OFF},
        blocking=True,
    )
    assert set(_last(fake_api)) == {0x100F, 0x0017}


async def test_away_preset_starts_a_two_day_holiday(hass, fake_api):
    await _setup(hass)
    # not offered outside holiday mode, but still accepted from automations
    climate = hass.data["climate"].get_entity(CLIMATE_ID)
    await climate.async_set_preset_mode(PRESET_AWAY)
    today = datetime.now(UTC).date()
    assert struct.unpack(">IIB", _last(fake_api)[0x101B])[0] == _midnight(today + timedelta(days=2))


def test_set_mode_clears_enabled_holiday_only():
    on = {"end": 2000, "start": 1000, "enabled": True}
    assert _messages(protocol.set_mode("0a1b2c3d", 1, on))[0x101B] == struct.pack(
        ">IIB", 2000, 1000, 0
    )
    off = {**on, "enabled": False}
    assert 0x101B not in _messages(protocol.set_mode("0a1b2c3d", 1, off))
    assert 0x101B not in _messages(protocol.set_mode("0a1b2c3d", 1))


async def test_holiday_service(hass, fake_api):
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "set_holiday",
            {ATTR_ENTITY_ID: CLIMATE_ID, "end_date": datetime.now(UTC).date().isoformat()},
            blocking=True,
        )
    end = datetime.now(UTC).date() + timedelta(days=2)
    await hass.services.async_call(
        DOMAIN,
        "set_holiday",
        {ATTR_ENTITY_ID: CLIMATE_ID, "end_date": end.isoformat()},
        blocking=True,
    )
    assert _last(fake_api)[0x100F] == bytes([MODE_HOLIDAY])


async def test_level_temperatures(hass, fake_api, programme_entities):
    await _setup(hass)
    assert float(hass.states.get("number.sala_eco_temperature_t2").state) == 18.0
    assert float(hass.states.get("number.sala_frost_temperature_t1").state) == 8.0
    await hass.services.async_call(
        "number",
        "set_value",
        {ATTR_ENTITY_ID: "number.sala_comfort_temperature_t3", "value": 21.5},
        blocking=True,
    )
    assert _last(fake_api)[0x1004] == b"\x00\xd7"
    assert float(hass.states.get("number.sala_comfort_temperature_t3").state) == 21.5


async def test_thermostat_sensors(hass, fake_api):
    await _setup(hass)
    assert float(hass.states.get("sensor.sala_outside_temperature").state) == 6.0
    assert hass.states.get("binary_sensor.sala_battery").state == "off"
    # WiFi signal is diagnostic and disabled by default
    entry = er.async_get(hass).async_get("sensor.sala_wifi_signal")
    assert entry.disabled_by is not None


# ------------------------------------------------------------------ push
async def test_push_packets_update_state(hass, fake_api):
    entry = await _setup(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    fake_api.push_cls.return_value.start.assert_called_once()

    # thermostat reports a new room temperature (21.0)
    pkt = protocol._packet(
        3, [protocol._thermostat_id(THERMOSTAT.sdid), protocol._msg(0x1000, b"\x00\xd2")]
    )
    coordinator.handle_packet(THERMOSTAT.device_code, pkt)
    await hass.async_block_till_done()
    assert hass.states.get(CLIMATE_ID).attributes["current_temperature"] == 21.0

    # boiler reports modulation 77 %
    pkt = protocol._packet(3, [protocol._boiler_id(), protocol._msg(0x2023, b"\x4d")])
    coordinator.handle_packet(THERMOSTAT.device_code, pkt)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.ferroli_boiler_modulation").state == "77"

    # unknown box / other thermostat / garbage are ignored
    coordinator.handle_packet("OTHER", pkt)
    coordinator.handle_packet(THERMOSTAT.device_code, protocol.set_mode("ffffffff", 1))
    coordinator.handle_packet(THERMOSTAT.device_code, b"junk")
    await hass.async_block_till_done()
    assert hass.states.get("sensor.ferroli_boiler_modulation").state == "77"

    # polling slows down while push is connected
    assert coordinator.update_interval == timedelta(seconds=60)
    fake_api.push_cls.return_value.connected = True
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=600)

    assert await hass.config_entries.async_unload(entry.entry_id)
    fake_api.push_cls.return_value.stop.assert_called()


INFO = {
    "token": {"user_slug": "u", "app_code": "a", "token": "t"},
    "config": {
        "domain": "broker",
        "ssl_port": 8883,
        "topic": {
            "1": {
                "FROM_DEV": "/dev2app/{product_code}/{device_code}/{app_client_id}",
                "DEV_REALT": "/dev2app/{product_code}/{device_code}",
            },
            "2": {"TO_DEV": "/app2dev/{product_code}/{device_code}/{app_client_id}"},
        },
    },
}


def test_push_client_lifecycle():
    calls = []
    got = []
    push = FerroliPush(MagicMock(), lambda f, *a: calls.append((f, a)), lambda *a: got.append(a))
    with patch("paho.mqtt.client.Client") as client_cls:
        client = client_cls.return_value
        push.start(INFO, [THERMOSTAT], auth_failed=lambda: None)
        client.connect_async.assert_called_once_with("broker", 8883, keepalive=60)
        client.loop_start.assert_called_once()
        assert not push.connected
        with pytest.raises(ConnectionError):
            push.publish(THERMOSTAT, b"x")

        ok = MagicMock(is_failure=False)
        push._handle_connect(client, None, None, ok)
        assert push.connected
        topics = sorted(c.args[0] for c in client.subscribe.call_args_list)
        assert topics[0] == "/dev2app/PRODUCT/BOX123"
        assert topics[1].startswith("/dev2app/PRODUCT/BOX123/") and topics[1].endswith("$of$a")

        client.publish.return_value.is_published.return_value = True
        push.publish(THERMOSTAT, b"payload")
        topic = client.publish.call_args.args[0]
        assert topic.startswith("/app2dev/PRODUCT/BOX123/")

        msg = MagicMock(topic="/dev2app/PRODUCT/BOX123", payload=b"abc")
        push._handle_message(client, None, msg)
        push._handle_message(client, None, MagicMock(topic="/other", payload=b""))
        assert len(calls) == 1
        func, args = calls[0]
        func(*args)
        assert got == [("BOX123", b"abc")]

        push._handle_disconnect(client, None, None, ok)
        assert not push.connected

        failed = MagicMock(is_failure=True)
        push._handle_connect(client, None, None, failed)
        assert len(calls) == 2  # auth_failed scheduled

        push.stop()
        client.loop_stop.assert_called_once()


def test_push_without_topics_is_disabled():
    push = FerroliPush(MagicMock(), MagicMock(), MagicMock())
    with patch("paho.mqtt.client.Client") as client_cls:
        push.start({"token": INFO["token"], "config": {"topic": {}}}, [THERMOSTAT], lambda: None)
        client_cls.assert_not_called()


async def test_api_send_prefers_push(hass):
    api = FerroliApi(MagicMock(), "u", "p")
    api.push = MagicMock(connected=True)
    with patch("custom_components.ferroli_connect.api.MIN_SEND_INTERVAL", 0):
        await api.send(THERMOSTAT, b"pkt")
    api.push.publish.assert_called_once_with(THERMOSTAT, b"pkt")


# ------------------------------------------------------------------ reauth
async def test_reauth(hass, fake_api):
    entry = await _setup(hass)
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    fake_api.login.side_effect = FerroliAuthError("bad")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    fake_api.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "new", "remember_password": True}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {
        CONF_USERNAME: "user@example.com",
        "token": "jwt-token",
        CONF_PASSWORD: "new",
    }


async def test_config_flow_remember_password(hass, fake_api):
    r = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    r = await hass.config_entries.flow.async_configure(
        r["flow_id"], {**CREDS, "remember_password": True}
    )
    assert r["data"] == {**CREDS, "token": "jwt-token"}


async def test_existing_entry_keeps_password_and_gets_token(hass, fake_api):
    entry = await _setup(hass)  # created before 0.3: password only
    assert entry.data == {**CREDS, "token": "jwt-token"}


async def test_auth_failure_starts_reauth(hass, fake_api):
    fake_api.get_thermostat_state.side_effect = FerroliAuthError("expired")
    entry = MockConfigEntry(domain=DOMAIN, data=CREDS, unique_id="user@example.com")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == config_entries.SOURCE_REAUTH for f in flows)


# ------------------------------------------------------------------ diagnostics
async def test_diagnostics_are_redacted(hass, fake_api):
    entry = await _setup(hass)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    text = str(diag)
    for secret in ("secret", "user@example.com", "0a1b2c3d", "BOX123", "Sala"):
        assert secret not in text
    assert diag["thermostats"][0]["state"]["current_temp"] == 19.0
