"""Prova del mode local: fa de servidor MQTT perquè el WiFi box s'hi connecti.

El box es connecta a eu-mqtt.topband-cloud.com:1883 sense xifrar. Si el DNS de casa
fa que aquest nom apunti a aquest ordinador, el box es connectarà aquí. L'script:

- accepta la connexió i mostra l'usuari i el client id del box (la contrasenya, només
  emmascarada; la desa sencera a tools/.local_device.json, que no es puja al repo);
- mostra els topics als quals se subscriu i on publica;
- descodifica els paquets amb el mateix protocol que la integració.

No envia cap ordre al box. Mentre dura la prova l'app oficial no funciona, perquè el
box no parla amb el núvol; en treure la regla del DNS i reiniciar el box, tot torna
com abans.

Ús:
    .venv/bin/python tools/local_probe.py              # escolta 10 minuts al port 1883
    .venv/bin/python tools/local_probe.py --minutes 30
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.util
import json
import socket
import struct
import sys
import time
import types
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "ferroli_connect"
pkg = types.ModuleType("ferroli_connect")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["ferroli_connect"] = pkg
for name in ("const", "schedule", "protocol"):
    spec = importlib.util.spec_from_file_location(f"ferroli_connect.{name}", PKG_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

from ferroli_connect import protocol  # noqa: E402

OUT = Path(__file__).resolve().parent / ".local_device.json"

CONNECT, CONNACK, PUBLISH, PUBACK, PUBREC, PUBREL, PUBCOMP = 1, 2, 3, 4, 5, 6, 7
SUBSCRIBE, SUBACK, UNSUBSCRIBE, UNSUBACK, PINGREQ, PINGRESP, DISCONNECT = 8, 9, 10, 11, 12, 13, 14


def _str(data: bytes, p: int) -> tuple[bytes, int]:
    (n,) = struct.unpack_from(">H", data, p)
    return data[p + 2 : p + 2 + n], p + 2 + n


def _mask(secret: str) -> str:
    return f"{secret[:2]}…({len(secret)} caràcters)" if secret else "(cap)"


def _now() -> str:
    return time.strftime("%H:%M:%S")


async def _read_packet(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    first = (await reader.readexactly(1))[0]
    mult, length = 1, 0
    while True:
        b = (await reader.readexactly(1))[0]
        length += (b & 0x7F) * mult
        if not b & 0x80:
            break
        mult *= 128
    body = await reader.readexactly(length) if length else b""
    return first >> 4, first & 0x0F, body


def _packet(kind: int, flags: int, body: bytes) -> bytes:
    out, n = bytearray([kind << 4 | flags]), len(body)
    while True:
        b, n = n % 128, n // 128
        out.append(b | (0x80 if n else 0))
        if not n:
            break
    return bytes(out) + body


class Probe:
    def __init__(self) -> None:
        self.device: dict = {"subscribed": [], "published": []}
        self.packets = 0

    def save(self) -> None:
        OUT.write_text(json.dumps(self.device, indent=2), encoding="utf-8")

    def on_connect(self, body: bytes) -> int:
        name, p = _str(body, 0)
        level, flags = body[p], body[p + 1]
        p += 4  # level, flags, keepalive
        if level == 5:  # MQTT 5: skip the properties
            n, shift = 0, 0
            while True:
                b = body[p]
                p += 1
                n |= (b & 0x7F) << shift
                shift += 7
                if not b & 0x80:
                    break
            p += n
        client_id, p = _str(body, p)
        if flags & 0x04:  # will
            _, p = _str(body, p)
            _, p = _str(body, p)
        username = password = b""
        if flags & 0x80:
            username, p = _str(body, p)
        if flags & 0x40:
            password, p = _str(body, p)
        self.device.update(
            {
                "protocol": f"{name.decode(errors='replace')} {level}",
                "client_id": client_id.decode(errors="replace"),
                "username": username.decode(errors="replace"),
                "password": password.decode(errors="replace"),
            }
        )
        self.save()
        print(f"\n✅ {_now()} El box s'ha connectat ({self.device['protocol']})")
        print(f"   client id : {self.device['client_id']}")
        print(f"   usuari    : {self.device['username']}")
        print(f"   contrasenya: {_mask(self.device['password'])}  (sencera a {OUT.name})")
        return level

    def on_subscribe(self, body: bytes) -> tuple[int, list[int]]:
        (packet_id,) = struct.unpack_from(">H", body, 0)
        p, granted = 2, []
        while p < len(body):
            topic, p = _str(body, p)
            qos = body[p] & 0x03
            p += 1
            granted.append(qos)
            t = topic.decode(errors="replace")
            if t not in self.device["subscribed"]:
                self.device["subscribed"].append(t)
                print(f"   📥 se subscriu a {t}  (QoS {qos})")
        self.save()
        return packet_id, granted

    def on_publish(self, flags: int, body: bytes) -> tuple[int, int | None]:
        qos = (flags >> 1) & 0x03
        topic, p = _str(body, 0)
        packet_id = None
        if qos:
            (packet_id,) = struct.unpack_from(">H", body, p)
            p += 2
        payload = body[p:]
        t = topic.decode(errors="replace")
        if t not in self.device["published"]:
            self.device["published"].append(t)
            self.save()
            print(f"   📤 publica a {t}")
        self.packets += 1
        parsed = protocol.parse_packet(payload)
        if parsed is None:
            text = payload[:80].decode(errors="replace") if payload[:1] == b"{" else payload.hex()
            print(f"   {_now()} {len(payload)} bytes: {text[:160]}")
        else:
            kind, _, fields = parsed
            shown = ", ".join(f"{k}={v}" for k, v in list(fields.items())[:12])
            print(f"   {_now()} {kind}: {shown}")
        return qos, packet_id

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        print(f"\n🔌 {_now()} Connexió des de {peer[0]}")
        try:
            while True:
                kind, flags, body = await _read_packet(reader)
                if kind == CONNECT:
                    level = self.on_connect(body)
                    connack = b"\x00\x00\x00" if level == 5 else b"\x00\x00"
                    writer.write(_packet(CONNACK, 0, connack))
                elif kind == SUBSCRIBE:
                    packet_id, granted = self.on_subscribe(body)
                    writer.write(_packet(SUBACK, 0, struct.pack(">H", packet_id) + bytes(granted)))
                elif kind == UNSUBSCRIBE:
                    writer.write(_packet(UNSUBACK, 0, body[:2]))
                elif kind == PUBLISH:
                    qos, packet_id = self.on_publish(flags, body)
                    if qos == 1:
                        writer.write(_packet(PUBACK, 0, struct.pack(">H", packet_id)))
                    elif qos == 2:
                        writer.write(_packet(PUBREC, 0, struct.pack(">H", packet_id)))
                elif kind == PUBREL:
                    writer.write(_packet(PUBCOMP, 0, body[:2]))
                elif kind == PINGREQ:
                    writer.write(_packet(PINGRESP, 0, b""))
                elif kind == DISCONNECT:
                    print(f"   {_now()} El box s'ha desconnectat")
                    break
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            print(f"   {_now()} Connexió tancada")
        finally:
            writer.close()


def _local_ip() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 1))  # no envia res: només tria la interfície
            return s.getsockname()[0]
        except OSError:
            return "?"


async def main(args: argparse.Namespace) -> int:
    probe = Probe()
    server = await asyncio.start_server(probe.handle, "0.0.0.0", args.port)
    print(f"Escoltant al port {args.port} durant {args.minutes} minuts.")
    print(f"La regla del DNS ha d'apuntar eu-mqtt.topband-cloud.com a {_local_ip()}.")
    print("Reinicia el box (desendolla'l uns segons) perquè torni a buscar el servidor.")
    async with server:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(server.serve_forever(), timeout=args.minutes * 60)
    if "client_id" not in probe.device:
        print("\n❌ El box no s'ha connectat. Comprova el DNS (nslookup) i reinicia'l.")
        return 1
    print(f"\n✅ Fet: {probe.packets} paquets rebuts. Dades del box a {OUT}")
    print("   Treu la regla del DNS i reinicia el box perquè torni al núvol.")
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--minutes", type=float, default=10)
    p.add_argument("--port", type=int, default=1883)
    sys.exit(asyncio.run(main(p.parse_args())))
