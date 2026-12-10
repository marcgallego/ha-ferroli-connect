# Ferroli CONNECT for Home Assistant

Custom integration that exposes the thermostats of the **Ferroli CONNECT** app
as `climate` entities in Home Assistant.

> Unofficial project, not affiliated with Ferroli or Topband. It uses the same
> cloud as the official app, so an internet connection is required.

## Installation

**HACS (custom repository):** HACS → ⋮ → *Custom repositories* → add this
repository's URL with type *Integration* → install **Ferroli CONNECT** → restart.

**Manual:** copy `custom_components/ferroli_connect` into `<config>/custom_components/`
and restart Home Assistant.

Then go to *Settings → Devices & services → Add integration → Ferroli CONNECT*
and enter the username and password you use in the app.

## Features

| HA mode | Ferroli mode | Changing the temperature… |
|---------|--------------|---------------------------|
| `auto`  | Schedule (0) | sets a temporary override until the next schedule change (same as the app) |
| `heat`  | Manual (1)   | sets the manual setpoint |
| `off`   | Off / frost protection (4) | sets the frost protection temperature |

- State is polled every 60 s: current temperature and setpoint, heating status, outdoor temperature, low battery.
- Holiday (2) and party (3) modes are shown as `auto` (attribute `ferroli_mode`) but cannot be activated.

**Boiler** (a separate device, read from `boiler_points/{box}`). Entities are only created
for the values your boiler actually reports:

| Entity | Type |
|--------|------|
| Modulation (%) | sensor |
| Heating water, hot water, flow, return temperature; flue temperature (disabled by default) | sensor |
| Pressure (bar), error code | sensor |
| Flame, heating active, hot water active | binary sensor |
| Heating water setpoint, hot water setpoint (whole °C, limits reported by the boiler) | number |
| Season mode: summer / winter / off | select |

## How it works

Reverse engineered from the Android app:

- **Reading:** HTTP to `eu-api.topband-cloud.com`
  (`apps/topiot_ferroli_temperature_controller/thermostat_points/{box}/{sdid}`), which returns
  every parameter as a hex string keyed by its code (`1000` current temperature, `100F` mode…).
- **Commands:** binary packets published over MQTT (TLS, `eu-mqtt.topband-cloud.com:8883`)
  to the WiFi box's `TO_DEV` topic. The format is documented in
  [`protocol.py`](custom_components/ferroli_connect/protocol.py).
- The WiFi box **drops a packet that arrives too soon after the previous one**, so
  commands are sent one at a time, 5 s apart (`MIN_SEND_INTERVAL`).
- Commands take effect within seconds, but the setpoint the thermostat reports as active
  (`1001`, `target_temp`) and the heating status (`1009`) can take a few minutes to update.
  That's why the entity shows the setpoint of the active mode (manual, override or frost).
- Thermostat firmware ≥ `0x2A`: the manual temperature is code `1010`; on older versions,
  `1004` (comfort).

## Testing

```bash
# Integration tests against a simulated cloud (no account needed)
uv venv --python 3.14 .venv-test
uv pip install --python .venv-test/bin/python -r requirements-test.txt
.venv-test/bin/python -m pytest -q --cov   # fails below 90 % coverage
```

Testing against a real thermostat, without Home Assistant. Credentials are read from `.env`
(`FERROLI_USER=` / `FERROLI_PASSWORD=`, ignored by git) or prompted for:

```bash
python3 -m venv .venv && .venv/bin/pip install aiohttp paho-mqtt
.venv/bin/python tools/test_connection.py --raw          # read only
.venv/bin/python tools/test_connection.py --temp 20.5    # change the temperature
.venv/bin/python tools/test_connection.py --dhw 50       # hot water setpoint
.venv/bin/python tools/test_connection.py --all          # try every command and restore the state
```

Debug logging in Home Assistant:

```yaml
logger:
  logs:
    custom_components.ferroli_connect: debug
```

## Contributing

Commits must follow [Conventional Commits](https://www.conventionalcommits.org/)
(`feat: …`, `fix(climate): …`, `docs: …`, `feat!: …` for breaking changes). CI rejects
anything else, and the PR title must follow it too since it becomes the squash-merge message.

Set up the git hooks once (lint, format and commit-message checks run locally):

```bash
uv pip install --python .venv-test/bin/python pre-commit
.venv-test/bin/pre-commit install
```

Releases are automated with [release-please](https://github.com/googleapis/release-please):
every push to `main` updates a release PR that bumps the version in `manifest.json`, writes
`CHANGELOG.md` from the commit messages, and, once merged, tags `vX.Y.Z` and publishes the
GitHub release that HACS installs. `feat` bumps the minor version, `fix` the patch (while
below 1.0, breaking changes bump the minor). Don't edit versions or tags by hand.

## License

[MIT](LICENSE)
