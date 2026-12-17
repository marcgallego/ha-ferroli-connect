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

Simple, like a Nest: the thermostat is **heat** or **off**, with one temperature.
Home Assistant runs the schedule, so the thermostat is kept in manual mode.

| HA | Ferroli mode | Changing the temperature… |
|----|--------------|---------------------------|
| `heat` | Manual (1) | sets the temperature |
| `off`  | Off / frost protection (4) | switches to heat at that temperature |

- No eco preset: at night the schedule lowers the temperature, and when nobody is home
  Home/Away assist switches heating off (both below).
- **Holiday**: choose the last day in *Holiday until* (or call `ferroli_connect.set_holiday`);
  the thermostat stays in holiday mode from tomorrow until then, and the preset shows
  **away**. Preset **normal** ends it early. Leaving holiday mode also switches the holiday
  off (the official app leaves it on, and the thermostat then goes back into it by itself).
- If the thermostat is put in its own programme from the app, it shows as `heat`; changing
  the temperature from Home Assistant switches it back to manual.
- Changes arrive within seconds over a persistent MQTT connection, like in the app;
  the cloud is also polled every 60 s as a fallback.

**Thermostat extras** (same device as the climate entity):

| Entity | Type |
|--------|------|
| Holiday until | date |
| Thermostat programme: Schedule Monday … Sunday, and its comfort (T3), eco (T2), frost (T1) temperatures (disabled by default: Home Assistant runs the schedule) | text / number |
| Outside temperature (from the thermostat; without an outdoor probe it may come from Ferroli's weather service) | sensor |
| Battery (low), WiFi signal (disabled by default) | binary sensor / sensor |
| Heating time today (hours the thermostat asked for heat, from midnight) | sensor |
| Home/Away assist (only when people are chosen, see below) | switch |
| Comfort temperature, heat-up rate (only with a schedule, see below) | number / sensor |
| Heating state: day (also while warming up for a block), night, waking up, set by hand, away or off | sensor |

### Schedule

Draw when the house should be warm with Home Assistant's **Schedule** helper (*Settings →
Devices & services → Helpers → Create helper → Schedule*), a weekly grid where you drag
blocks. Then pick it in **Configure** on the integration, with the outside temperature
(the Met.no weather entity, or any temperature sensor).

- Inside a block: the *Day temperature* (an entity per thermostat, default 20.5 °C).
  Outside (at night): the *Night temperature* (another entity, default 17 °C).
- A block can have its own temperature: in the block's advanced settings, add
  `temperature: 21` as additional data. Blocks without it use the day temperature.
- **Waking up:** pick the phones' *Next alarm* sensors (Home Assistant app) in **Configure**.
  At night, the house reaches the day temperature by the time the first alarm rings
  (starting at least 30 minutes before, earlier when it takes longer to warm up), and stays
  there for an hour after. Only alarms in the next 12 hours count; an alarm turned off
  before it rings stops it. If the day block starts before the alarm, the schedule wins.
- Heating starts early so it is warm when a block starts. How long the house takes to warm
  up is learned each time it heats up (*Heat-up rate*, starts at 1 °C/h) and corrected for
  the outside temperature: colder means earlier. At most 3 hours early.
- A temperature set by hand (wheel, app or thermostat) holds until the next change of the
  schedule, like a Nest.
- Holiday and off (by hand or because nobody is home) win over the schedule; it only drives
  the thermostat in heat (manual) mode. Coming back home returns to what the schedule says.
- The climate entity shows `schedule` (comfort, preheat, wake or night) and `schedule_held`.

### Setting it up

**Configure** opens already filled in with what was found: every person, the Met.no weather
and the phones (for alerts and alarms) from the Home Assistant app.
Check it and save. Only fields never set are suggested; one left empty stays empty.

**Settings → Repairs** tells you what is missing for heating up before arriving, phone by
phone: a person with no location, a phone sharing only an approximate location (precise
location off), or an Android phone without *Detected activity*. Each warning goes away by
itself once fixed.

### Home/Away assist

In **Settings → Devices & services → Ferroli CONNECT → Configure**, pick the people to
follow (persons, device trackers, or binary sensors where on = home) and how long everyone
must be away first (default 10 minutes).

- When everyone is away, heating switches off (the thermostat's frost protection stays on).
  Thermostats already off or on holiday are left alone.
- When someone comes back, heating comes on again: at what the schedule says, or as it was
  before. If you switched it on by hand while away, it is left as it is.
- **Coming home**: for people with a location (the Home Assistant app on the phone), heating
  goes on before they arrive. When someone gets closer to home and would arrive sooner than
  the house needs to warm up (from the learned heat-up rate, 1 °C/h until learned), it
  switches on. If they don't arrive after all (twice the expected trip, at least 30
  minutes), it goes off again. The switch shows `coming_home`. On Android, the phone's
  detected activity (found by itself, if enabled in the app) gives a better speed estimate
  and ignores GPS jumps while standing still.
- Presence that is unknown or unavailable counts as home, so nothing changes by mistake.
- The *Home/Away assist* switch pauses it per thermostat.

### Heating water from the weather

Turn on **Heating water from the weather** in **Configure**. Home Assistant then sets the
boiler's heating water temperature from the outside temperature (the one chosen there,
e.g. Met.no): cooler water when it's mild, so a condensing boiler burns less gas.

- 0 °C outside or colder: *Water on cold days* (default 60 °C). 16 °C or warmer: *Water on
  mild days* (default 40 °C). In between, a straight line. Changes under 2 °C aren't sent.
- If the house struggles to warm up (heating for 45 minutes and still 1.5 °C or more below
  the target), the water goes to the cold-day temperature until the room is within 0.5 °C.
- It's checked every 15 minutes. While it's on, a heating water temperature set by hand is
  replaced at the next check.

### Alerts

Always shown in Home Assistant's notifications, and sent to the phones chosen in
**Configure → Send alerts to** (pre-filled with the Home Assistant app on each phone):

- the boiler reports an error code;
- the heating water pressure is below 0.8 bar;
- the thermostat battery is low;
- heating has been on for 3 hours and the room is still 1 °C or more below the target
  without warming up;
- the room is below 10 °C;
- no news from the boiler for 30 minutes (cloud, internet or WiFi box down).

Each alert is sent once when it starts and once when it is over (also after a restart), in
Catalan or English, following Home Assistant's language.

### Thermostat programme (advanced)

Home Assistant runs the schedule, so the thermostat's own programme is not used. To edit it
anyway, enable the *Schedule* entities. Each day is written as the times where the level changes, in whole or half hours,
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
