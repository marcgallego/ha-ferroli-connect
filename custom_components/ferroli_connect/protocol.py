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
FLAG_ECON_TEMP = 0x1005
FLAG_FROST_TEMP = 0x1006
FLAG_HOLIDAY = 0x101B
# Weekly programme, one message per day: Sunday 0x101D ... Saturday 0x1023
FLAG_PROGRAM_SUNDAY = 0x101D

# Programme levels (Program.setData clamps to 0..2; the app labels them T1/T2/T3)
LEVEL_FROST = 0  # T1, temperature 0x1006
LEVEL_ECO = 1  # T2, temperature 0x1005
LEVEL_COMFORT = 2  # T3, temperature 0x1004
SLOTS_PER_DAY = 48  # half-hour slots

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
    return struct.pack(">H", round(value * 10) & 0xFFFF)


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


def set_mode(sdid: str, mode: int, holiday: dict | None = None) -> bytes:
    """Change thermostat work mode (0 auto, 1 manual, 4 off/frost).

    Pass the current holiday dict to switch it off in the same packet. The app
    leaves it enabled, and the thermostat then goes back into holiday mode on
    its own when the start date comes.
    """
    msgs = [_msg(FLAG_WORK_MODE, _byte(mode)), _thermostat_id(sdid)]
    if holiday and holiday.get("enabled"):
        data = struct.pack(">IIB", holiday["end"], holiday["start"], 0)
        msgs.append(_msg(FLAG_HOLIDAY, data))
    return _packet(TYPE_CONTROL, msgs)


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


def set_level_temp(sdid: str, level: int, temp: float) -> bytes:
    """Temperature of a programme level (T1 frost, T2 eco, T3 comfort)."""
    flag = {
        LEVEL_FROST: FLAG_FROST_TEMP,
        LEVEL_ECO: FLAG_ECON_TEMP,
        LEVEL_COMFORT: FLAG_COMFORT_TEMP,
    }
    return _packet(TYPE_CONTROL, [_thermostat_id(sdid), _msg(flag[level], _temp(temp))])


def encode_program(slots: list[int]) -> bytes:
    """48 half-hour levels -> 26-byte Program payload (see Program.setData in the app).

    Byte 23 holds slots 0 (high nibble) and 1, byte 22 slots 2 and 3, … byte 0
    slots 46 and 47; then the length (24) and a type byte (0).
    """
    if len(slots) != SLOTS_PER_DAY:
        raise ValueError(f"need {SLOTS_PER_DAY} slots, got {len(slots)}")
    data = bytearray(24)
    for i in range(24):
        hi, lo = (min(max(int(v), 0), 2) for v in slots[2 * i : 2 * i + 2])
        data[23 - i] = (hi << 4) | lo
    return bytes(data) + bytes([24, 0])


def decode_program(value: str | None) -> list[int] | None:
    """Inverse of encode_program, from the hex string the cloud returns."""
    if not value or len(value) < 48:
        return None
    data = bytes.fromhex(value)[:24]
    slots: list[int] = []
    for i in range(24):
        b = data[23 - i]
        slots += [b >> 4 & 0x0F, b & 0x0F]
    return slots


def set_program(sdid: str, days: dict[int, list[int]]) -> bytes:
    """Write the programme of several days (0 = Sunday … 6 = Saturday) in one packet,
    like the app's "apply to other days"."""
    msgs = [_thermostat_id(sdid)]
    for day, slots in sorted(days.items()):
        msgs.append(_msg(FLAG_PROGRAM_SUNDAY + day, encode_program(slots)))
    return _packet(TYPE_CONTROL, msgs)


def set_holiday(sdid: str, end: int, start: int) -> bytes:
    """Holiday end/start as UTC midnights (unix seconds), enable flag set (as the app)."""
    data = struct.pack(">IIB", end, start, 1)
    return _packet(TYPE_CONTROL, [_msg(FLAG_HOLIDAY, data), _thermostat_id(sdid)])


def start_holiday(sdid: str, end: int, start: int) -> bytes:
    """Switch to holiday mode (2) until `end`, in one packet like ThermostatActivity.changeMode."""
    return _packet(
        TYPE_CONTROL,
        [
            _msg(FLAG_WORK_MODE, _byte(2)),
            _thermostat_id(sdid),
            _msg(FLAG_HOLIDAY, struct.pack(">IIB", end, start, 1)),
        ],
    )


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


def _holiday(value: str | None) -> dict | None:
    if not value or len(value) != 18:
        return None
    end, start, enable = struct.unpack(">IIB", bytes.fromhex(value))
    return {"end": end, "start": start, "enabled": bool(enable)}


def _signed32(value: str | None) -> int | None:
    v = _hex_int(value)
    if v is None:
        return None
    return v - (1 << 32) if v >= 1 << 31 else v


def parse_thermostat(data: dict) -> dict:
    """Turn the raw thermostat_points JSON into a friendly dict."""
    return {
        "econ_temp": _hex_temp(data.get("1005")),
        "level_frost_temp": _hex_temp(data.get("1006")),
        "holiday": _holiday(data.get("101B")),
        "program": [decode_program(data.get(f"{FLAG_PROGRAM_SUNDAY + d:04X}")) for d in range(7)],
        "wifi_signal": _signed32(data.get("0018")),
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
        "low_battery": None if data.get("0013") is None else _hex_int(data.get("0013")) == 1,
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


# ---------------------------------------------------------------------------
# Packets pushed by the WiFi box over MQTT (same TLV layout as the commands)

HEADER_LEN = 22


def parse_packet(payload: bytes) -> tuple[str, str | None, dict[str, str]] | None:
    """Decode a binary packet into (kind, id, {"%04X" flag: hex value}).

    kind is "thermostat" (id = sdid), "boiler" (id = None) or "other". The
    values use exactly the same hex encoding as the thermostat_points /
    boiler_points JSON, so parse_thermostat / parse_boiler work on them.
    """
    if len(payload) < HEADER_LEN or payload[:1] == b"{":
        return None
    fields: dict[str, str] = {}
    p = HEADER_LEN
    while p + 4 <= len(payload):
        flag, length = struct.unpack(">HH", payload[p : p + 4])
        value = payload[p + 4 : p + 4 + length]
        if len(value) != length:
            return None  # truncated
        fields[f"{flag:04X}"] = value.hex()
        p += 4 + length
    if p != len(payload):
        return None
    if "0017" in fields:
        return "thermostat", fields.pop("0017").lower(), fields
    if "2024" in fields:
        fields.pop("2024")
        return "boiler", None, fields
    return "other", None, fields
