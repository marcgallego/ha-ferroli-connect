"""Fixtures: a fake Ferroli cloud so the integration runs without credentials."""

from __future__ import annotations

import struct
from unittest.mock import AsyncMock, patch

import pytest

from custom_components.ferroli_connect.api import Thermostat
from custom_components.ferroli_connect.protocol import parse_thermostat

# Real payload captured from the user's thermostat (identifiers anonymised).
RAW_STATE = {
    "1000": "00be", "1001": "00d2", "1002": "0000", "1003": "0000", "1004": "00c8",
    "1009": "01", "100F": "01", "1010": "00d2", "1016": "00", "1017": "00d2",
    "1039": "0078", "200C": "01cc", "0013": "00",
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
}


def _apply(state: dict, pkt: bytes) -> None:
    """Behave like the thermostat: decode a control packet and update the state."""
    p = 22
    while p < len(pkt):
        flag, length = struct.unpack(">HH", pkt[p : p + 4])
        value = int.from_bytes(pkt[p + 4 : p + 4 + length], "big")
        if flag in FLAG_TO_KEY:
            key, is_temp = FLAG_TO_KEY[flag]
            state[key] = value / 10 if is_temp else (bool(value) if key == "override" else value)
        p += 4 + length


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def fake_api():
    """Patch FerroliApi with an in-memory fake that records sent packets."""
    state = parse_thermostat(dict(RAW_STATE))
    with patch("custom_components.ferroli_connect.FerroliApi", autospec=True) as cls, patch(
        "custom_components.ferroli_connect.config_flow.FerroliApi", new=cls
    ):
        api = cls.return_value
        api.login = AsyncMock()
        api.get_thermostats = AsyncMock(return_value=[THERMOSTAT])
        api.get_thermostat_state = AsyncMock(side_effect=lambda t: dict(state))
        api.send = AsyncMock(side_effect=lambda t, pkt: _apply(state, pkt))
        api.state = state
        yield api
