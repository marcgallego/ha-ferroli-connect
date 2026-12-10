"""Binary packets must match what the official app sends."""

import struct

from custom_components.ferroli_connect import protocol

from .conftest import RAW_STATE


def _messages(packet: bytes) -> list[tuple[int, bytes]]:
    ptype, info_len, _id, version = struct.unpack(">HBBB", packet[:5])
    assert ptype == protocol.TYPE_CONTROL
    assert info_len == 19 and version == 1
    assert len(packet) >= 24  # 2+1+1+1+8+8+1 header bytes... = 22, then messages
    out, p = [], 22
    while p < len(packet):
        flag, length = struct.unpack(">HH", packet[p : p + 4])
        out.append((flag, packet[p + 4 : p + 4 + length]))
        p += 4 + length
    assert p == len(packet)
    return out


def test_header_length():
    pkt = protocol.set_mode("0a1b2c3d", 1)
    # header is 22 bytes; WorkMode (4+1) + ThermostatID (4+4)
    assert len(pkt) == 22 + 5 + 8


def test_manual_temp_new_firmware():
    msgs = _messages(protocol.set_manual_temp("0a1b2c3d", 20.5, True))
    assert msgs == [(0x1010, b"\x00\xcd"), (0x0017, bytes.fromhex("0a1b2c3d"))]


def test_manual_temp_old_firmware_uses_comfort():
    msgs = _messages(protocol.set_manual_temp("0a1b2c3d", 21, False))
    assert msgs[0] == (0x1004, b"\x00\xd2")


def test_mode_and_override():
    assert _messages(protocol.set_mode("0a1b2c3d", 4))[0] == (0x100F, b"\x04")
    assert _messages(protocol.set_override_state("0a1b2c3d", True))[0] == (0x1016, b"\x01")
    assert _messages(protocol.set_override_state("0a1b2c3d", False))[0] == (0x1016, b"\x00")
    assert _messages(protocol.set_override_temp("0a1b2c3d", 19.5))[0] == (0x1017, b"\x00\xc3")
    assert _messages(protocol.set_frost_temp("0a1b2c3d", 7))[0] == (0x1039, b"\x00\x46")


def test_message_id_rolls_over():
    ids = {protocol.set_mode("0a1b2c3d", 0)[3] for _ in range(300)}
    assert ids <= set(range(256))


def test_parse_real_payload():
    s = protocol.parse_thermostat(RAW_STATE)
    assert s["current_temp"] == 19.0
    assert s["target_temp"] == 21.0
    assert s["manual_temp"] == 21.0
    assert s["mode"] == 1
    assert s["heating"] is True
    assert s["override"] is False
    assert s["frost_temp"] == 12.0
    assert s["outside_temp"] == 6.0
    assert s["low_battery"] is False


def test_parse_negative_and_missing():
    s = protocol.parse_thermostat({"1000": "ffec", "200C": "0178"})
    assert s["current_temp"] == -2.0
    assert s["outside_temp"] == -2.4  # 0x178 = 376 -> (376-400)/10
    assert s["mode"] is None and s["target_temp"] is None


def test_parse_empty():
    s = protocol.parse_thermostat({})
    assert s["current_temp"] is None and s["heating"] is False
