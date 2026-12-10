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

# Boiler (addressed with BoilerID instead of ThermostatID)
FLAG_BOILER_ID = 0x2024
BOILER_ID = 0x5555AAAA  # fixed value used by the app
FLAG_HEATING_WATER_TARGET = 0x200B
FLAG_DHW_TARGET = 0x2003
FLAG_SEASON = 0x2018

SEASON_SUMMER = 0
SEASON_WINTER = 1
SEASON_OFF = 2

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


def _boiler_id() -> bytes:
    return _msg(FLAG_BOILER_ID, struct.pack(">I", BOILER_ID))


def set_heating_water_temp(temp: float) -> bytes:
    """Central heating flow setpoint (°C)."""
    return _packet(TYPE_CONTROL, [_msg(FLAG_HEATING_WATER_TARGET, _temp(temp)), _boiler_id()])


def set_dhw_temp(temp: float) -> bytes:
    """Domestic hot water setpoint (°C)."""
    return _packet(TYPE_CONTROL, [_msg(FLAG_DHW_TARGET, _temp(temp)), _boiler_id()])


def set_season(mode: int) -> bytes:
    """Boiler season mode: 0 summer (DHW only), 1 winter (heating + DHW), 2 off."""
    return _packet(TYPE_CONTROL, [_msg(FLAG_SEASON, _byte(mode)), _boiler_id()])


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


def _limit(*values: str | None, default: float) -> float:
    """First non-zero whole-degree limit, else the app's default."""
    for value in values:
        if v := _hex_int(value):
            return float(v)
    return default


def _nonzero(value: float | None) -> float | None:
    """Boilers that don't measure something report 0: treat it as unknown."""
    return value or None


def parse_boiler(data: dict) -> dict:
    """Turn the raw boiler_points JSON into a friendly dict (see BoilerMessage in the app)."""
    ot_status = _hex_int(data.get("2014")) or 0
    return {
        "heating_water_temp": _hex_temp(data.get("2000")),
        "heating_water_target": _hex_temp(data.get("200B")),
        "heating_water_min": _limit(data.get("2008"), default=30),
        # 2007 = max setpoint allowed; 2006 = boiler max temperature
        "heating_water_max": _limit(data.get("2007"), data.get("2006"), default=85),
        "dhw_temp": _hex_temp(data.get("2002")),
        "dhw_target": _hex_temp(data.get("2003")),
        "dhw_min": _limit(data.get("200A"), default=25),
        "dhw_max": _limit(data.get("2009"), default=60),
        "modulation": _hex_int(data.get("2023")),
        "pressure": _nonzero((_hex_int(data.get("2019")) or 0) / 10),
        "flame": _hex_int(data.get("201A")) == 1,
        "flow_temp": _nonzero(_hex_temp(data.get("2028"))),
        "return_temp": _nonzero(_hex_temp(data.get("2027"))),
        "flue_temp": _nonzero(_hex_temp(data.get("2025"))),
        "season": _hex_int(data.get("2018")),
        "heating_active": bool(ot_status & 2),
        "dhw_active": bool(ot_status & 4),
        "error_code": _hex_int(data.get("200E")),
        "raw": data,
    }
