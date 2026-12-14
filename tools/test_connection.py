"""Prova la integració Ferroli CONNECT sense Home Assistant.

Ús:
    .venv/bin/python tools/test_connection.py                 # només lectura
    .venv/bin/python tools/test_connection.py --temp 20.5     # canvia la temperatura
    .venv/bin/python tools/test_connection.py --mode heat     # auto | heat | off

Les credencials es llegeixen del fitxer .env de l'arrel del projecte
(FERROLI_USER / FERROLI_PASSWORD). Si hi falten, es demanen per teclat.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.util
import json
import logging
import os
import sys
import types
from pathlib import Path

# Carrega api.py/protocol.py/const.py sense importar __init__.py (que necessita Home Assistant)
PKG_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "ferroli_connect"
pkg = types.ModuleType("ferroli_connect")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["ferroli_connect"] = pkg
for name in ("const", "protocol", "api", "schedule", "push"):
    spec = importlib.util.spec_from_file_location(f"ferroli_connect.{name}", PKG_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)

import aiohttp  # noqa: E402
from ferroli_connect import protocol  # noqa: E402
from ferroli_connect.api import FerroliApi, FerroliAuthError  # noqa: E402
from ferroli_connect.const import APP_SLUG, BASE_URL, MODE_AUTO, MODE_MANUAL, MODE_OFF  # noqa: E402
from ferroli_connect.push import FerroliPush  # noqa: E402
from ferroli_connect.schedule import DAYS, slots_to_text, text_to_slots  # noqa: E402

MODES = {"auto": MODE_AUTO, "heat": MODE_MANUAL, "off": MODE_OFF}
SEASONS = {
    "summer": protocol.SEASON_SUMMER,
    "winter": protocol.SEASON_WINTER,
    "off": protocol.SEASON_OFF,
}


def load_env(path: Path) -> None:
    """Llegeix KEY=valor d'un .env (sense sobreescriure variables ja definides)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if value:
            os.environ.setdefault(key.strip(), value)


async def main(args: argparse.Namespace) -> int:
    load_env(Path(__file__).resolve().parent.parent / ".env")
    user = os.environ.get("FERROLI_USER") or input("Usuari Ferroli CONNECT: ").strip()
    password = os.environ.get("FERROLI_PASSWORD") or getpass.getpass("Contrasenya: ")

    async with aiohttp.ClientSession() as session:
        api = FerroliApi(session, user, password)
        try:
            await api.login()
        except FerroliAuthError as err:
            print(f"❌ Login incorrecte: {err}")
            return 1
        print("✅ Login correcte")

        thermostats = await api.get_thermostats()
        print(f"✅ {len(thermostats)} termostat(s) trobat(s)")
        if not thermostats:
            return 1

        for t in thermostats:
            print(
                f"\n— {t.name}  (versió {t.version}, nou firmware={t.new_firmware}, online={t.online})"
            )
            state = await api.get_thermostat_state(t)
            raw = state.pop("raw")
            program = state.pop("program")
            for k, v in state.items():
                print(f"   {k:16} {v}")
            for i, day in enumerate(DAYS):
                print(f"   programa {day}  {slots_to_text(program[i]) if program[i] else '—'}")
            if args.raw:
                print("   raw:", json.dumps(raw, indent=1))

        t = thermostats[args.index]
        print(f"\n— Caldera (WiFi box de «{t.name}»)")
        try:
            boiler = await api.get_boiler_state(t.box_slug)
        except Exception as err:  # noqa: BLE001
            print(f"   ❌ No s'ha pogut llegir: {err!r}")
            boiler = None
        if boiler:
            braw = boiler.pop("raw")
            for k, v in boiler.items():
                print(f"   {k:20} {v}")
            if args.raw:
                print("   raw:", json.dumps(braw, indent=1))

        if args.schedule:
            day, text = args.schedule
            idx = DAYS.index(day)
            slots = text_to_slots(text)
            await api.send(t, protocol.set_program(t.sdid, {idx: slots}))
            print(f"✅ Programa {day} enviat: {slots_to_text(slots)}")
            st = await wait_for(api, t, lambda st: st["program"][idx] == slots, timeout=90)
            ok = st["program"][idx] == slots
            print(f"{'✅' if ok else '❌'} El núvol diu: {slots_to_text(st['program'][idx])}")

        if args.resume:
            st = await api.get_thermostat_state(t)
            if st["mode"] != MODE_AUTO:
                print(
                    "\nℹ️  --resume prova anul·lar un override: posa'l abans en auto (--mode auto)"
                )
            elif not st["override"]:
                print("\nℹ️  No hi ha override. Crea'n un amb --temp (en auto) i torna a provar")
            else:
                await api.send(t, protocol.set_override_state(t.sdid, False))
                print(f"\n✅ Anul·lació de l'override enviada (era {st['override_temp']} °C)")
                st = await wait_for(api, t, lambda st: not st["override"], timeout=60)
                ok = not st["override"]
                print(
                    f"{'✅' if ok else '❌'} El núvol diu: override={st['override']}, "
                    f"consigna {st['target_temp']} °C"
                )
        if args.token_info:
            await token_info(session, api)
        if args.push:
            await listen(api, thermostats, args.push)
        if args.new:
            await run_new(api, t)

        if args.all:
            code = await run_all(api, t)
            if boiler:
                code |= await run_boiler(api, t, boiler)
            return code
        if args.heat_water is not None or args.dhw is not None or args.season:
            print("\nEnviant ordres a la caldera...")
            if args.heat_water is not None:
                await api.send(t, protocol.set_heating_water_temp(args.heat_water))
                print(f"✅ Consigna aigua calefacció {args.heat_water} enviada")
            if args.dhw is not None:
                await api.send(t, protocol.set_dhw_temp(args.dhw))
                print(f"✅ Consigna aigua calenta {args.dhw} enviada")
            if args.season:
                await api.send(t, protocol.set_season(SEASONS[args.season]))
                print(f"✅ Mode {args.season} enviat")
            print("Esperant 10 s i rellegint l'estat...")
            await asyncio.sleep(10)
            b = await api.get_boiler_state(t.box_slug)
            for k in ("heating_water_target", "dhw_target", "season"):
                print(f"   {k:20} {b[k]}")
        if args.mode or args.temp is not None:
            print(f"\nEnviant ordres a «{t.name}»...")
            if args.mode:
                holiday = (await api.get_thermostat_state(t))["holiday"]
                await api.send(t, protocol.set_mode(t.sdid, MODES[args.mode], holiday))
                print(f"✅ Mode {args.mode} enviat")
                if holiday and holiday["enabled"]:
                    print("   (i vacances desactivades)")
            if args.temp is not None:
                mode = (await api.get_thermostat_state(t))["mode"]
                if args.mode:
                    mode = MODES[args.mode]
                if mode == MODE_MANUAL:
                    await api.send(t, protocol.set_manual_temp(t.sdid, args.temp, t.new_firmware))
                elif mode == MODE_OFF:
                    await api.send(t, protocol.set_frost_temp(t.sdid, args.temp))
                else:
                    await api.send(t, protocol.set_override_state(t.sdid, True))
                    await api.send(t, protocol.set_override_temp(t.sdid, args.temp))
                print(f"✅ Temperatura {args.temp} enviada (mode {mode})")

            print("Esperant 10 s i rellegint l'estat...")
            await asyncio.sleep(10)
            state = await api.get_thermostat_state(t)
            state.pop("raw")
            for k in (
                "mode",
                "holiday",
                "target_temp",
                "manual_temp",
                "override",
                "override_temp",
                "frost_temp",
            ):
                print(f"   {k:16} {state[k]}")
    return 0


async def wait_for(api: FerroliApi, t, check, timeout: float = 40) -> dict:
    """Rellegeix l'estat cada 3 s fins que check(state) és cert o s'acaba el temps."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        state = await api.get_thermostat_state(t)
        if check(state) or loop.time() > end:
            return state


async def run_all(api: FerroliApi, t) -> int:
    """Prova totes les ordres i torna el termostat a l'estat inicial."""
    s0 = await api.get_thermostat_state(t)
    initial = {
        k: s0[k]
        for k in ("mode", "manual_temp", "comfort_temp", "override", "override_temp", "frost_temp")
    }
    print(f"\n=== Proves completes a «{t.name}»")
    print(f"Estat inicial: {initial}")
    results: list[tuple[str, bool, str]] = []

    async def step(name: str, payloads: list[bytes], check, show: tuple[str, ...]) -> bool:
        try:
            for p in payloads:
                await api.send(t, p)
            st = await wait_for(api, t, check)
            ok = bool(check(st))
            detail = ", ".join(f"{k}={st[k]}" for k in show)
        except Exception as err:  # noqa: BLE001
            ok, detail = False, f"error: {err!r}"
        results.append((name, ok, detail))
        print(f"{'✅' if ok else '❌'} {name:45} {detail}")
        return ok

    sdid, nf = t.sdid, t.new_firmware
    manual_key = "manual_temp" if nf else "comfort_temp"
    base_manual = initial[manual_key] or 20.0
    test_manual = base_manual - 0.5 if base_manual > 10 else base_manual + 0.5
    test_override = 19.5 if (initial["override_temp"] or 0) != 19.5 else 18.5
    base_frost = initial["frost_temp"] or 12.0
    test_frost = base_frost - 1 if base_frost > 6 else base_frost + 1

    try:
        # 1. Sessió: token caducat -> ha de tornar a fer login sol
        api._token = "token_invalid"
        try:
            await api.get_thermostat_state(t)
            results.append(("Re-login amb token caducat", True, ""))
            print(f"✅ {'Re-login amb token caducat':45}")
        except Exception as err:  # noqa: BLE001
            results.append(("Re-login amb token caducat", False, repr(err)))
            print(f"❌ {'Re-login amb token caducat':45} {err!r}")

        # 2. Mode manual + temperatura manual
        await step(
            "Mode manual (heat)",
            [protocol.set_mode(sdid, MODE_MANUAL)],
            lambda s: s["mode"] == MODE_MANUAL,
            ("mode",),
        )
        await step(
            f"Temperatura manual {test_manual}",
            [protocol.set_manual_temp(sdid, test_manual, nf)],
            lambda s: s[manual_key] == test_manual,
            ("mode", manual_key, "target_temp"),
        )

        # 3. Mode auto + override temporal
        await step(
            "Mode auto (programa)",
            [protocol.set_mode(sdid, MODE_AUTO)],
            lambda s: s["mode"] == MODE_AUTO,
            ("mode", "target_temp"),
        )
        await step(
            f"Override temporal {test_override}",
            [
                protocol.set_override_state(sdid, True),
                protocol.set_override_temp(sdid, test_override),
            ],
            lambda s: s["override"] and s["override_temp"] == test_override,
            ("override", "override_temp", "target_temp"),
        )
        await step(
            "Cancel·lar override",
            [protocol.set_override_state(sdid, False)],
            lambda s: not s["override"],
            ("override", "target_temp"),
        )

        # 4. Mode off + temperatura antigel
        await step(
            "Mode off (antigel)",
            [protocol.set_mode(sdid, MODE_OFF)],
            lambda s: s["mode"] == MODE_OFF,
            ("mode", "heating"),
        )
        await step(
            f"Temperatura antigel {test_frost}",
            [protocol.set_frost_temp(sdid, test_frost)],
            lambda s: s["frost_temp"] == test_frost,
            ("frost_temp",),
        )

        # 5. Reconnexió MQTT amb credencials noves
        api._mqtt = None
        await step(
            f"Restaurar antigel {base_frost} (MQTT nou)",
            [protocol.set_frost_temp(sdid, base_frost)],
            lambda s: s["frost_temp"] == base_frost,
            ("frost_temp",),
        )
    finally:
        # 6. Restaurar l'estat inicial
        print("\nRestaurant l'estat inicial...")
        try:
            await api.send(t, protocol.set_mode(sdid, initial["mode"]))
            await api.send(t, protocol.set_manual_temp(sdid, base_manual, nf))
            if initial["mode"] == MODE_AUTO and initial["override"]:
                await api.send(t, protocol.set_override_state(sdid, True))
                await api.send(t, protocol.set_override_temp(sdid, initial["override_temp"]))
            st = await wait_for(
                api, t, lambda s: s["mode"] == initial["mode"] and s[manual_key] == base_manual
            )
            final = {k: st[k] for k in initial}
            restored = final["mode"] == initial["mode"] and final[manual_key] == base_manual
            print(f"{'✅' if restored else '⚠️ '} Estat final:  {final}")
        except Exception as err:  # noqa: BLE001
            print(f"❌ No s'ha pogut restaurar: {err!r}  — revisa el termostat a l'app!")

    ok = sum(1 for _, r, _ in results if r)
    print(f"\nResultat: {ok}/{len(results)} proves correctes")
    return 0 if ok == len(results) else 1


async def run_boiler(api: FerroliApi, t, b0: dict) -> int:
    """Prova les consignes d'aigua i el mode estacional de la caldera, i les restaura."""
    print("\n=== Proves de la caldera")
    results: list[bool] = []

    async def step(name, payload, check, show):
        try:
            await api.send(t, payload)
            st = await wait_for_boiler(api, t, check)
            ok = bool(check(st))
            detail = ", ".join(f"{k}={st[k]}" for k in show)
        except Exception as err:  # noqa: BLE001
            ok, detail = False, f"error: {err!r}"
        results.append(ok)
        print(f"{'✅' if ok else '❌'} {name:45} {detail}")

    def other(value, lo, hi):
        return value - 1 if value - 1 >= lo else value + 1

    hw0, dhw0, season0 = b0["heating_water_target"], b0["dhw_target"], b0["season"]
    try:
        if hw0 is not None:
            v = other(hw0, b0["heating_water_min"], b0["heating_water_max"])
            await step(
                f"Consigna aigua calefacció {v}",
                protocol.set_heating_water_temp(v),
                lambda s: s["heating_water_target"] == v,
                ("heating_water_target",),
            )
        if dhw0 is not None:
            v2 = other(dhw0, b0["dhw_min"], b0["dhw_max"])
            await step(
                f"Consigna aigua calenta {v2}",
                protocol.set_dhw_temp(v2),
                lambda s: s["dhw_target"] == v2,
                ("dhw_target",),
            )
        if season0 is not None:
            s2 = (
                protocol.SEASON_SUMMER
                if season0 != protocol.SEASON_SUMMER
                else protocol.SEASON_WINTER
            )
            await step(
                f"Mode estacional {s2}",
                protocol.set_season(s2),
                lambda s: s["season"] == s2,
                ("season",),
            )
    finally:
        print("\nRestaurant la caldera...")
        try:
            if season0 is not None:
                await api.send(t, protocol.set_season(season0))
            if hw0 is not None:
                await api.send(t, protocol.set_heating_water_temp(hw0))
            if dhw0 is not None:
                await api.send(t, protocol.set_dhw_temp(dhw0))
            st = await wait_for_boiler(
                api,
                t,
                lambda s: (
                    (s["season"], s["heating_water_target"], s["dhw_target"])
                    == (season0, hw0, dhw0)
                ),
            )
            final = (st["season"], st["heating_water_target"], st["dhw_target"])
            restored = final == (season0, hw0, dhw0)
            print(
                f"{'✅' if restored else '⚠️ '} Final (mode, calefacció, aigua calenta): {final}  inicial: {(season0, hw0, dhw0)}"
            )
        except Exception as err:  # noqa: BLE001
            print(f"❌ No s'ha pogut restaurar la caldera: {err!r}  — revisa-la a l'app!")
    print(f"Resultat caldera: {sum(results)}/{len(results)} proves correctes")
    return 0 if all(results) else 1


def _jwt_times(token: str) -> dict:
    import base64
    import time

    body = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    now = time.time()
    # Només temps: el token conté el correu, no l'imprimim.
    return {
        k: f"{(claims[k] - now) / 3600:+.1f} h"
        for k in ("exp", "orig_iat", "iat")
        if isinstance(claims.get(k), (int, float))
    }


async def token_info(session, api: FerroliApi) -> None:
    """Quant dura el token i si es pot renovar (per decidir si cal desar la contrasenya)."""
    print("\n=== Token")
    print("   actual (relatiu a ara):", _jwt_times(api._token))
    async with session.post(
        BASE_URL + "api/token/refashion", headers={"APPSLUG": APP_SLUG}, data={"token": api._token}
    ) as resp:
        body = await resp.json(content_type=None)
        if resp.status < 300 and "token" in body:
            print("   ✅ renovació acceptada, nou:", _jwt_times(body["token"]))
        else:
            print(f"   ❌ renovació rebutjada ({resp.status})")


async def listen(api: FerroliApi, thermostats, seconds: int) -> None:
    """Obre la connexió MQTT persistent i mostra el que envia la caixa WiFi."""
    loop = asyncio.get_running_loop()

    def on_packet(device_code: str, payload: bytes) -> None:
        print(f"   📨 {device_code[-4:]} {protocol.parse_packet(payload) or payload.hex()}")

    push = FerroliPush(api, loop.call_soon_threadsafe, on_packet)
    api.push = push
    info = await api.mqtt_info(refresh=True)
    boxes = list({t.box_slug: t for t in thermostats}.values())
    await loop.run_in_executor(None, push.start, info, boxes, lambda: print("   ❌ MQTT refusat"))
    print(f"\n=== Escoltant MQTT {seconds} s (canvia alguna cosa a l'app o al termòstat)…")
    await asyncio.sleep(3)
    print("   connectat" if push.connected else "   ⚠️ encara no connectat")
    await asyncio.sleep(max(seconds - 3, 0))
    await loop.run_in_executor(None, push.stop)
    api.push = None


async def run_new(api: FerroliApi, t) -> None:
    """Prova programa, temperatures de nivell i vacances, i ho restaura tot."""
    s0 = await api.get_thermostat_state(t)
    sdid = t.sdid
    print(f"\n=== Proves noves a «{t.name}»")

    async def check(name, payload, cond, restore, restore_cond):
        await api.send(t, payload)
        st = await wait_for(api, t, cond, timeout=90)
        print(f"{'✅' if cond(st) else '❌'} {name}")
        await api.send(t, restore)
        st = await wait_for(api, t, restore_cond, timeout=90)
        print(f"   {'✅' if restore_cond(st) else '❌'} restaurat")

    # 1. Programa del dilluns: canvia la franja 03:00-03:30 i torna-la
    day = DAYS.index("mon")
    original = s0["program"][day]
    if original:
        changed = list(original)
        changed[6] = 2 if changed[6] != 2 else 1
        print("   dilluns ara:", slots_to_text(original))
        print("   dilluns prova:", slots_to_text(changed))
        await check(
            "programa dilluns (format i ordre de les franges)",
            protocol.set_program(sdid, {day: changed}),
            lambda st: st["program"][day] == changed,
            protocol.set_program(sdid, {day: original}),
            lambda st: st["program"][day] == original,
        )
        assert text_to_slots(slots_to_text(original)) == original

    # 2. Temperatura econòmica (T2) +0.5 °C
    eco = s0["econ_temp"]
    if eco is not None:
        await check(
            f"temperatura eco {eco} → {eco + 0.5}",
            protocol.set_level_temp(sdid, protocol.LEVEL_ECO, eco + 0.5),
            lambda st: st["econ_temp"] == eco + 0.5,
            protocol.set_level_temp(sdid, protocol.LEVEL_ECO, eco),
            lambda st: st["econ_temp"] == eco,
        )

    # 3. Vacances fins demà passat, i torna al mode d'abans
    import datetime as dt

    today = dt.datetime.now(dt.UTC).date()

    def midnight(d):
        return int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC).timestamp())

    end = midnight(today + dt.timedelta(days=2))
    start = midnight(today + dt.timedelta(days=1))
    mode0 = s0["mode"]
    await check(
        "mode vacances fins demà passat",
        protocol.start_holiday(sdid, end, start),
        lambda st: st["mode"] == 2 and (st["holiday"] or {}).get("end") == end,
        protocol.set_mode(sdid, mode0, {"end": end, "start": start, "enabled": True}),
        lambda st: st["mode"] == mode0 and not (st["holiday"] or {}).get("enabled"),
    )


async def wait_for_boiler(api: FerroliApi, t, check, timeout: float = 40) -> dict:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while True:
        st = await api.get_boiler_state(t.box_slug)
        if check(st) or loop.time() > end:
            return st


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=MODES)
    p.add_argument("--temp", type=float)
    p.add_argument("--index", type=int, default=0, help="quin termostat (si n'hi ha més d'un)")
    p.add_argument("--raw", action="store_true", help="mostra el JSON cru del núvol")
    p.add_argument("--debug", action="store_true")
    p.add_argument("--heat-water", type=float, help="consigna de l'aigua de calefacció (°C)")
    p.add_argument("--dhw", type=float, help="consigna de l'aigua calenta sanitària (°C)")
    p.add_argument("--season", choices=SEASONS, help="mode estacional de la caldera")
    p.add_argument("--all", action="store_true", help="prova totes les ordres i restaura l'estat")
    p.add_argument(
        "--schedule",
        nargs=2,
        metavar=("DIA", "PROGRAMA"),
        help='p. ex. mon "00:00 eco, 07:30 comfort, 08:00 eco"',
    )
    p.add_argument("--new", action="store_true", help="prova programa, nivells i vacances")
    p.add_argument("--push", type=int, metavar="SEGONS", help="escolta MQTT aquests segons")
    p.add_argument("--resume", action="store_true", help="anul·la l'override (torna al programa)")
    p.add_argument("--token-info", action="store_true", help="durada i renovació del token")
    a = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.debug else logging.WARNING)
    sys.exit(asyncio.run(main(a)))
