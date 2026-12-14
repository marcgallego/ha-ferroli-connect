# Ferroli CONNECT for Home Assistant

Custom integration that exposes the thermostats of the **Ferroli CONNECT** app
(and the boiler behind them) in Home Assistant, including the weekly schedule.

> Unofficial project, not affiliated with Ferroli or Topband. It uses the same
> cloud as the official app, so an internet connection is required.

## Installation

**HACS (custom repository):** HACS → ⋮ → *Custom repositories* → add this
repository's URL with type *Integration* → install **Ferroli CONNECT** → restart.

**Manual:** copy `custom_components/ferroli_connect` into `<config>/custom_components/`
and restart Home Assistant.

Then go to *Settings → Devices & services → Add integration → Ferroli CONNECT*
and enter the username and password you use in the app. Home Assistant stores a session
token that renews itself every month, not the password, unless you tick *Remember password*
(then it can log in again on its own if the token ever can't be renewed, e.g. after more
than 30 days offline). If the cloud rejects it, Home Assistant asks for the password again. Requires Home Assistant 2025.10 or newer.

## Features

| HA mode | Ferroli mode | Changing the temperature… |
|---------|--------------|---------------------------|
| `auto`  | Schedule (0) | sets a temporary override until the next schedule change (same as the app) |
| `heat`  | Manual (1)   | sets the manual setpoint |
| `off`   | Off / frost protection (4) | sets the frost protection temperature |

- Preset **away** = holiday mode (2). It runs until the date in the *Holiday end* entity
  (default: the day after tomorrow), or call `ferroli_connect.set_holiday`.
  Leaving holiday mode from Home Assistant also switches the holiday off. The official app
  leaves it on, and the thermostat then goes back into holiday mode by itself on the start date.
- Preset **temporary** shows while a temperature changed in auto mode holds until the next
  schedule change. Preset **none**, or the *Resume schedule* button, goes back to the
  schedule: it cancels the temporary change, and from any other mode switches to auto.
- Preset **eco** holds the eco temperature (manual mode) until you change something or pick
  preset **none**, which brings back the previous mode and temperature.
- Changes arrive within seconds over a persistent MQTT connection, like in the app;
  the cloud is also polled every 60 s as a fallback.

**Thermostat extras** (same device as the climate entity):

| Entity | Type |
|--------|------|
| Schedule Monday … Sunday | text (editable) |
| Comfort (T3), eco (T2), frost (T1) temperatures used by the schedule | number |
| Holiday end | date |
| Outside temperature (from the thermostat; without an outdoor probe it may come from Ferroli's weather service) | sensor |
| Battery (low), WiFi signal (disabled by default) | binary sensor / sensor |
| Heating time today (hours the thermostat asked for heat, from midnight) | sensor |
| Home/Away assist (only when people are chosen, see below) | switch |
| Resume schedule | button |

### Home/Away assist

Like Nest Eco. In **Settings → Devices & services → Ferroli CONNECT → Configure**, pick the
people to follow (persons, device trackers, or binary sensors where on = home), the eco
temperature (default 16 °C) and how long everyone must be away first (default 10 minutes).

- When everyone is away, each thermostat switches to manual at the eco temperature
  (holiday and off are left alone).
- When someone comes back, the previous mode and temperature return. If you changed the
  thermostat while away, your change is kept.
- Presence that is unknown or unavailable counts as home, so nothing changes by mistake.
- The *Home/Away assist* switch pauses it per thermostat.

### Weekly schedule

Each day is written as the times where the level changes, in whole or half hours,
starting at 00:00:

```text
00:00 eco, 06:30 comfort, 08:30 frost, 17:00 comfort, 22:30 eco
```

Edit the *Schedule <day>* text entities directly, or copy one programme to several days:

```yaml
action: ferroli_connect.set_schedule
target:
  entity_id: climate.living_room
data:
  days: [mon, tue, wed, thu, fri]
  schedule: "00:00 eco, 06:30 comfort, 08:30 frost, 17:00 comfort, 22:30 eco"
```

`ferroli_connect.get_schedule` returns the whole week. A 48-digit string
(`0` frost, `1` eco, `2` comfort, one per half hour) is also accepted.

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
- **Push:** one persistent MQTT connection subscribed to the box's `FROM_DEV` and
  `DEV_REALT` topics; incoming packets use the same codes and are merged into the state.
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
.venv/bin/python tools/test_connection.py --new          # schedule, level temperature, holiday (restored)
.venv/bin/python tools/test_connection.py --resume       # cancel a temporary change (auto mode)
.venv/bin/python tools/test_connection.py --push 120     # print what the WiFi box pushes over MQTT
.venv/bin/python tools/test_connection.py --token-info   # token lifetime and refresh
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
