"""Binary protocol used by the Ferroli/Topband WiFi box (sent over MQTT).

Packet layout (big endian), reverse engineered from com.topband.sdk.boiler:
    u16 packet type   (1 query, 2 control)
    u8  info length   (always 19)
    u8  message id    (rolling 0..255)
    u8  version       (1)
    u64 wifi stamp    (0)
    u64 app stamp     (ms since epoch)
    u8  timezone      (UTC offset hours + 12)
    messages...       each: u16 flag, u16 length, data
"""

from __future__ import annotations

import itertools
import struct
import time

TYPE_QUERY = 1
TYPE_CONTROL = 2

FLAG_THERMOSTAT_ID = 0x0017
FLAG_WORK_MODE = 0x100F
FLAG_COMFORT_TEMP = 0x1004
FLAG_MANUAL_TEMP = 0x1010
FLAG_OVERRIDE_STATE = 0x1016
FLAG_OVERRIDE_TEMP = 0x1017
FLAG_OFF_FROST_TEMP = 0x1039

_counter = itertools.count(1)


def _msg(flag: int, data: bytes) -> bytes:
    return struct.pack(">HH", flag, len(data)) + data


def _temp(value: float) -> bytes:
    return struct.pack(">H", int(round(value * 10)) & 0xFFFF)


def _byte(value: int) -> bytes:
    return bytes([value & 0xFF])


def _packet(packet_type: int, messages: list[bytes]) -> bytes:
    tz = (-time.timezone // 3600) + 12  # raw offset, no DST (as the app)
    header = struct.pack(
        ">HBBBQQB",
        packet_type,
        19,
        next(_counter) % 256,
        1,
        0,
        int(time.time() * 1000),
        tz & 0xFF,
    )
    return header + b"".join(messages)


def _thermostat_id(sdid: str) -> bytes:
    return _msg(FLAG_THERMOSTAT_ID, bytes.fromhex(sdid))


def set_mode(sdid: str, mode: int) -> bytes:
    """Change thermostat work mode (0 auto, 1 manual, 4 off/frost)."""
    return _packet(TYPE_CONTROL, [_msg(FLAG_WORK_MODE, _byte(mode)), _thermostat_id(sdid)])


def set_manual_temp(sdid: str, temp: float, new_firmware: bool) -> bytes:
    """Set the target temperature used in manual mode."""
    flag = FLAG_MANUAL_TEMP if new_firmware else FLAG_COMFORT_TEMP
    return _packet(TYPE_CONTROL, [_msg(flag, _temp(temp)), _thermostat_id(sdid)])


def set_override_state(sdid: str, active: bool) -> bytes:
    """Enable/disable the temporary override of the programme (auto mode)."""
    return _packet(
        TYPE_CONTROL, [_msg(FLAG_OVERRIDE_STATE, _byte(int(active))), _thermostat_id(sdid)]
    )


def set_override_temp(sdid: str, temp: float) -> bytes:
    """Temperature used while the override is active."""
    return _packet(TYPE_CONTROL, [_msg(FLAG_OVERRIDE_TEMP, _temp(temp)), _thermostat_id(sdid)])


def set_frost_temp(sdid: str, temp: float) -> bytes:
    """Frost protection temperature used while the thermostat is off."""
    return _packet(TYPE_CONTROL, [_msg(FLAG_OFF_FROST_TEMP, _temp(temp)), _thermostat_id(sdid)])


# ---------------------------------------------------------------------------
# Decoding of the JSON returned by thermostat_points (hex strings per flag)


def _hex_int(value: str | None, signed: bool = False) -> int | None:
    if not value:
        return None
    raw = bytes.fromhex(value if len(value) % 2 == 0 else "0" + value)
    return int.from_bytes(raw, "big", signed=signed)


def _hex_temp(value: str | None, signed: bool = False) -> float | None:
    v = _hex_int(value, signed)
    return None if v is None else v / 10


def _outside_temp(value: str | None) -> float | None:
    v = _hex_int(value)
    return None if v is None else (v - 400) / 10


def parse_thermostat(data: dict) -> dict:
    """Turn the raw thermostat_points JSON into a friendly dict."""
    return {
        "current_temp": _hex_temp(data.get("1000"), signed=True),
        "target_temp": _hex_temp(data.get("1001")),
        "target_temp_max": _hex_temp(data.get("1002")),
        "target_temp_min": _hex_temp(data.get("1003")),
        "comfort_temp": _hex_temp(data.get("1004")),
        "heating": _hex_int(data.get("1009")) == 1,
        "mode": _hex_int(data.get("100F")),
        "manual_temp": _hex_temp(data.get("1010")),
        "override": _hex_int(data.get("1016")) == 1,
        "override_temp": _hex_temp(data.get("1017")),
        "frost_temp": _hex_temp(data.get("1039")),
        # encoded as (°C * 10) + 400, see OutTemperature in the app
        "outside_temp": _outside_temp(data.get("200C")),
        "low_battery": _hex_int(data.get("0013")) == 1,
        "raw": data,
    }
