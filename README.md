# Ferroli CONNECT per a Home Assistant

Integració personalitzada que exposa els termostats de l'app **Ferroli CONNECT**
com a entitats `climate` a Home Assistant.

> Projecte no oficial, sense cap relació amb Ferroli ni Topband. Fa servir el mateix
> núvol que l'app oficial, per tant cal connexió a internet.

## Instal·lació

**HACS (repositori personalitzat):** HACS → ⋮ → *Custom repositories* → afegeix
l'URL d'aquest repo amb tipus *Integration* → instal·la **Ferroli CONNECT** → reinicia.

**Manual:** copia `custom_components/ferroli_connect` a `<config>/custom_components/`
i reinicia Home Assistant.

Després: *Configuració → Dispositius i serveis → Afegeix integració → Ferroli CONNECT*
i introdueix l'usuari i la contrasenya de l'app.

## Funcionalitat

| Mode HA | Mode Ferroli | Canviar la temperatura fa… |
|---------|--------------|----------------------------|
| `auto`  | Programa (0) | *override* temporal fins al següent canvi del programa (com l'app) |
| `heat`  | Manual (1)   | fixa la consigna manual |
| `off`   | Apagat / antigel (4) | fixa la temperatura antigel |

- Estat cada 60 s: temperatura actual i consigna, si està escalfant, temperatura exterior, bateria baixa.
- Els modes vacances (2) i festa (3) es mostren com a `auto` (atribut `ferroli_mode`) però no es poden activar.

## Com funciona

Obtingut per enginyeria inversa de l'app Android:

- **Lectura:** HTTP a `eu-api.topband-cloud.com`
  (`apps/topiot_ferroli_temperature_controller/thermostat_points/{box}/{sdid}`), que retorna
  cada paràmetre com a text hexadecimal indexat pel seu codi (`1000` temperatura actual, `100F` mode…).
- **Ordres:** paquets binaris publicats per MQTT (TLS, `eu-mqtt.topband-cloud.com:8883`)
  al tema `TO_DEV` del WiFi box. Format a [`protocol.py`](custom_components/ferroli_connect/protocol.py).
- El WiFi box **descarta un paquet que arriba massa aviat després de l'anterior**; per això
  les ordres s'envien en sèrie amb 5 s de separació (`MIN_SEND_INTERVAL`).
- Les ordres s'apliquen en segons, però el valor que el termostat diu que aplica (`1001`,
  `target_temp`) i l'estat d'escalfar (`1009`) poden trigar uns minuts a actualitzar-se.
  Per això l'entitat mostra la consigna del mode actiu (manual, override o antigel).
- Firmware del termostat ≥ `0x2A`: la temperatura manual és el codi `1010`; en versions
  anteriors, `1004` (confort).

## Proves

```bash
# Tests de la integració amb un núvol simulat (no cal compte)
uv venv --python 3.14 .venv-test
uv pip install --python .venv-test/bin/python -r requirements-test.txt
.venv-test/bin/python -m pytest -q
```

Prova contra el termostat real, sense Home Assistant. Les credencials van a `.env`
(`FERROLI_USER=` / `FERROLI_PASSWORD=`, ignorat per git) o es demanen per teclat:

```bash
python3 -m venv .venv && .venv/bin/pip install aiohttp paho-mqtt
.venv/bin/python tools/test_connection.py --raw          # només lectura
.venv/bin/python tools/test_connection.py --temp 20.5    # canvia la temperatura
.venv/bin/python tools/test_connection.py --all          # prova totes les ordres i restaura l'estat
```

Registre de depuració a Home Assistant:

```yaml
logger:
  logs:
    custom_components.ferroli_connect: debug
```
