"""Fixtures: a fake Ferroli cloud so the integration runs without credentials."""

from __future__ import annotations

import struct
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.ferroli_connect.api import Thermostat
from custom_components.ferroli_connect.protocol import (
    decode_program,
    encode_program,
    parse_boiler,
    parse_thermostat,
)
from custom_components.ferroli_connect.schedule import text_to_slots

WEEKDAY = "00:00 eco, 06:30 comfort, 08:30 eco, 17:00 comfort, 22:30 eco"
WEEKEND = "00:00 eco, 07:00 frost, 15:00 eco"


def _program(text: str) -> str:
    return encode_program(text_to_slots(text)).hex()


# Real payload captured from the user's thermostat (identifiers anonymised).
RAW_STATE = {
    "1000": "00be",
    "1001": "00d2",
    "1002": "0000",
    "1003": "0000",
    "1004": "00c8",
    "1009": "01",
    "100F": "01",
    "1010": "00d2",
    "1016": "00",
    "1017": "00d2",
    "1039": "0078",
    "200C": "01cc",
    "0013": "00",
    "0018": "ffffffd3",
    "1005": "00b4",
    "1006": "0050",
    # Weekly programme (synthetic): weekend eco with a frost gap, weekdays comfort twice
    **{
        f"{0x101D + d:04X}": encode_program(
            text_to_slots(WEEKEND if d in (0, 6) else WEEKDAY)
        ).hex()
        for d in range(7)
    },
    "101B": "6b0f5f806b0e0e0000",
}

# Boiler payload (typical values; field codes from the app's BoilerMessage)
RAW_BOILER = {
    "2000": "0258",
    "200B": "02bc",
    "2006": "55",
    "2008": "1e",
    "2002": "01e0",
    "2003": "01f4",
    "2009": "3c",
    "200A": "19",
    "2023": "2d",
    "2019": "0f",
    "201A": "01",
    "2028": "0262",
    "2027": "0208",
    "2018": "01",
    "2014": "02",
    "200E": "00",
    "2025": "0320",
}

THERMOSTAT = Thermostat(
    product_code="PRODUCT",
    device_code="BOX123",
    box_slug="box-slug",
    sdid="0a1b2c3d",
    name="Sala",
    version="0000002e",
    online=True,
)


FLAG_TO_KEY = {
    0x100F: ("mode", False),
    0x1010: ("manual_temp", True),
    0x1004: ("comfort_temp", True),
    0x1016: ("override", False),
    0x1017: ("override_temp", True),
    0x1039: ("frost_temp", True),
    0x1005: ("econ_temp", True),
    0x1006: ("level_frost_temp", True),
}
BOILER_FLAG_TO_KEY = {
    0x200B: ("heating_water_target", True),
    0x2003: ("dhw_target", True),
    0x2018: ("season", False),
}


def _apply(state: dict, boiler: dict, pkt: bytes) -> None:
    """Behave like the WiFi box: decode a control packet and update the state."""
    flags = set()
    p = 22
    while p < len(pkt):
        flag, length = struct.unpack(">HH", pkt[p : p + 4])
        flags.add(flag)
        p += 4 + length
    if 0x2024 in flags:
        state, table = boiler, BOILER_FLAG_TO_KEY
    else:
        table = FLAG_TO_KEY
    p = 22
    while p < len(pkt):
        flag, length = struct.unpack(">HH", pkt[p : p + 4])
        value = int.from_bytes(pkt[p + 4 : p + 4 + length], "big")
        if 0x101D <= flag <= 0x1023 and table is FLAG_TO_KEY:
            state["program"][flag - 0x101D] = decode_program(pkt[p + 4 : p + 4 + length].hex())
        elif flag == 0x101B:
            end, start, enabled = struct.unpack(">IIB", pkt[p + 4 : p + 4 + length])
            state["holiday"] = {"end": end, "start": start, "enabled": bool(enabled)}
        elif flag in table:
            key, is_temp = table[flag]
            state[key] = value / 10 if is_temp else (bool(value) if key == "override" else value)
        p += 4 + length


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def fake_api():
    """Patch FerroliApi with an in-memory fake that records sent packets."""
    state = parse_thermostat(dict(RAW_STATE))
    with (
        patch("custom_components.ferroli_connect.coordinator.FerroliPush", autospec=True) as push,
        patch("custom_components.ferroli_connect.FerroliApi", autospec=True) as cls,
        patch("custom_components.ferroli_connect.config_flow.FerroliApi", new=cls),
    ):
        api = cls.return_value
        api.login = AsyncMock()
        api.token = "jwt-token"
        api.get_thermostats = AsyncMock(return_value=[THERMOSTAT])
        api.get_thermostat_state = AsyncMock(side_effect=lambda t: dict(state))
        boiler = parse_boiler(dict(RAW_BOILER))
        api.get_boiler_state = AsyncMock(side_effect=lambda slug: dict(boiler))
        api.send = AsyncMock(side_effect=lambda t, pkt: _apply(state, boiler, pkt))
        api.boiler = boiler
        api.state = state
        api.push_cls = push
        push.return_value.connected = False  # polling only, unless a test says otherwise
        yield api


@pytest.fixture
def programme_entities():
    """Enable the thermostat-programme entities, disabled by default."""
    with (
        patch(
            "custom_components.ferroli_connect.text.FerroliScheduleDay"
            "._attr_entity_registry_enabled_default",
            True,
        ),
        patch(
            "custom_components.ferroli_connect.number.FerroliLevelTemp"
            "._attr_entity_registry_enabled_default",
            True,
        ),
    ):
        yield
