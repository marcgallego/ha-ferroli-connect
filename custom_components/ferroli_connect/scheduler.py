"""Schedule run by Home Assistant, like a Nest.

A schedule helper (the weekly grid) says when the house should be warm:

- inside a block: the day temperature (a number entity per thermostat), or the
  block's own `temperature` (its additional data in the schedule helper);
- outside (at night): the night temperature (another number entity).

It starts heating early so the day temperature is reached when a block starts,
and when a phone alarm rings at night (wake up). How long that takes is learned
from the room temperature while heating up, and adjusted for the outside
temperature (met.no or any sensor).

A temperature set by hand (in Home Assistant, the app or on the thermostat)
holds until the next change of the schedule. Holiday and off (also when nobody
is home) win over the schedule: it only drives the thermostat in manual mode.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.const import STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import protocol
from .const import (
    CONF_ALARMS,
    CONF_NIGHT_TEMP,
    CONF_OUTSIDE,
    CONF_SCHEDULE,
    DEFAULT_COMFORT_TEMP,
    DEFAULT_NIGHT_TEMP,
    DOMAIN,
    MODE_MANUAL,
)

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1

TICK = timedelta(minutes=2)
# A first guess for a badly insulated house with radiators, until it is learned.
DEFAULT_RATE = 1.0  # °C per hour
MIN_RATE, MAX_RATE = 0.2, 6.0
MAX_PREHEAT = timedelta(hours=3)
# Learning: a heat-up counts if the room rose at least this much, over at least this long.
MIN_RISE = 1.0
MIN_LEARN_TIME = timedelta(minutes=20)
LEARN_WEIGHT = 0.3
# Our own commands can come back late from the cloud: not a change by hand.
OWN_ECHO = timedelta(seconds=90)

# Wake up: warm by the time a phone alarm rings, at least this long before, and for this long.
WAKE_LEAD = timedelta(minutes=30)
WAKE_FOR = timedelta(hours=1)
WAKE_WITHIN = timedelta(hours=12)  # alarms further away are not for tonight
BLOCK_TEMP = "temperature"  # additional data of a schedule block
MIN_TEMP, MAX_TEMP = 5.0, 30.0

COMFORT, NIGHT, PREHEAT, WAKE = "comfort", "night", "preheat", "wake"
HEAT_PHASES = (COMFORT, PREHEAT, WAKE)


@dataclass
class _Heatup:
    since: str  # ISO time
    start_temp: float
    target: float
    outside: float | None


class ScheduleManager:
    """Drive the manual temperature of every thermostat from a schedule helper."""

    def __init__(self, hass: HomeAssistant, coordinator, options: dict[str, Any]) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.schedule_entity: str | None = options.get(CONF_SCHEDULE)
        self.outside_entity: str | None = options.get(CONF_OUTSIDE)
        self.alarm_entities: list[str] = options.get(CONF_ALARMS, [])
        # Options of older versions: only the first value of the night temperature.
        self.default_night: float = options.get(CONF_NIGHT_TEMP, DEFAULT_NIGHT_TEMP)
        entry_id = coordinator.config_entry.entry_id
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.schedule")
        self.comfort: dict[str, float] = {}
        self.night: dict[str, float] = {}
        self._wake_for: datetime | None = None  # the alarm being woken up for
        self.rate: dict[str, float] = {}  # learned heat-up rate, °C/h
        self.rate_outside: dict[str, float] = {}  # outside temperature it was learned at
        self.phase: dict[str, str] = {}
        self.held: set[str] = set()  # changed by hand: leave alone until the phase changes
        self._sent: dict[str, tuple[float, datetime]] = {}
        self._heatup: dict[str, _Heatup] = {}
        self._unsubs: list[CALLBACK_TYPE] = []
        self._listeners: list[Callable[[], None]] = []

    @property
    def enabled(self) -> bool:
        return bool(self.schedule_entity)

    @property
    def has_schedule(self) -> bool:
        return bool(self.schedule_entity)

    # ------------------------------------------------------------- lifecycle
    async def async_load(self) -> None:
        """Read what was learned (before Home/Away assist starts, which asks us)."""
        stored = await self._store.async_load() or {}
        self.comfort = stored.get("comfort", {})
        self.night = stored.get("night", {})
        wake_for = stored.get("wake_for")
        self._wake_for = dt_util.parse_datetime(wake_for) if wake_for else None
        self.rate = stored.get("rate", {})
        self.rate_outside = stored.get("rate_outside", {})
        self.held = set(stored.get("held", []))
        self.phase = stored.get("phase", {})
        self._heatup = {uid: _Heatup(**h) for uid, h in stored.get("heatup", {}).items()}

    async def async_start(self) -> None:
        if not self.enabled:
            return
        # The night temperature of older versions' Configure: keep it, as saving
        # Configure again drops it from the options.
        missing = [uid for uid in self.coordinator.thermostats if uid not in self.night]
        for uid in missing:
            self.night[uid] = self.default_night
        if missing:
            await self._save()
        self._unsubs += [
            async_track_state_change_event(
                self.hass, [self.schedule_entity, *self.alarm_entities], self._changed
            ),
            async_track_time_interval(self.hass, self._tick, TICK),
            self.coordinator.async_add_listener(self._coordinator_update),
        ]
        await self.async_apply()

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    async def _save(self) -> None:
        await self._store.async_save(
            {
                "comfort": self.comfort,
                "night": self.night,
                "wake_for": self._wake_for.isoformat() if self._wake_for else None,
                "rate": self.rate,
                "rate_outside": self.rate_outside,
                "held": sorted(self.held),
                "phase": self.phase,
                "heatup": {uid: asdict(h) for uid, h in self._heatup.items()},
            }
        )

    @callback
    def add_listener(self, update: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    # ----------------------------------------------------------------- inputs
    def comfort_temp(self, uid: str) -> float:
        return self.comfort.get(uid, DEFAULT_COMFORT_TEMP)

    async def async_set_comfort(self, uid: str, temp: float) -> None:
        self.comfort[uid] = temp
        await self._save()
        await self.async_apply()

    def night_temp(self, uid: str) -> float:
        return self.night.get(uid, self.default_night)

    async def async_set_night(self, uid: str, temp: float) -> None:
        self.night[uid] = temp
        await self._save()
        await self.async_apply()

    def block_temp(self) -> float | None:
        """The `temperature` of the schedule block running now, if it has one."""
        state = self.hass.states.get(self.schedule_entity) if self.schedule_entity else None
        if state is None or state.state != STATE_ON:
            return None
        try:
            value = float(state.attributes[BLOCK_TEMP])
        except (KeyError, TypeError, ValueError):
            return None
        return min(max(value, MIN_TEMP), MAX_TEMP)

    def next_alarm(self) -> datetime | None:
        """The earliest alarm of the chosen phones still to ring (within the next 12 h)."""
        now = dt_util.utcnow()
        alarms = []
        for entity_id in self.alarm_entities:
            state = self.hass.states.get(entity_id)
            when = dt_util.parse_datetime(state.state) if state else None
            if when is not None and now <= when <= now + WAKE_WITHIN:
                alarms.append(when)
        return min(alarms, default=None)

    def heat_rate(self, uid: str) -> float:
        return self.rate.get(uid, DEFAULT_RATE)

    @property
    def outside_temp(self) -> float | None:
        """From the chosen weather/sensor entity, else what the thermostat reports."""
        if self.outside_entity and (state := self.hass.states.get(self.outside_entity)):
            value = (
                state.attributes.get("temperature") if state.domain == "weather" else state.state
            )
            try:
                return float(value)
            except (TypeError, ValueError):
                pass
        for state in self.coordinator.data.thermostats.values() if self.coordinator.data else []:
            if state.get("outside_temp") is not None:
                return state["outside_temp"]
        return None

    def _schedule_on(self) -> bool | None:
        state = self.hass.states.get(self.schedule_entity) if self.schedule_entity else None
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            return None
        return state.state == STATE_ON

    def _next_on(self) -> datetime | None:
        """When the next comfort block starts (only while outside one)."""
        state = self.hass.states.get(self.schedule_entity) if self.schedule_entity else None
        if state is None or state.state == STATE_ON:
            return None
        value = state.attributes.get("next_event")
        if isinstance(value, str):
            value = dt_util.parse_datetime(value)
        return value if isinstance(value, datetime) else None

    def preheat_time(self, uid: str, room: float | None) -> timedelta:
        """How long it takes to reach comfort from `room`, at today's outside temperature."""
        rise = self.comfort_temp(uid) - (room if room is not None else self.night_temp(uid))
        if rise <= 0:
            return timedelta(0)
        rate = self.heat_rate(uid)
        outside, learned_at = self.outside_temp, self.rate_outside.get(uid)
        if outside is not None and learned_at is not None:
            # Colder outside means the house loses more heat, so it warms up slower.
            comfort = self.comfort_temp(uid)
            factor = (comfort - learned_at) / max(comfort - outside, 1.0)
            rate *= min(max(factor, 0.5), 1.5)
        return min(timedelta(hours=rise / max(rate, MIN_RATE)), MAX_PREHEAT)

    # ------------------------------------------------------------- decisions
    def _state(self, uid: str) -> dict:
        data = self.coordinator.data
        return data.thermostats.get(uid, {}) if data else {}

    def _temp_key(self, uid: str) -> str:
        return "manual_temp" if self.coordinator.thermostats[uid].new_firmware else "comfort_temp"

    def wanted_phase(self, uid: str) -> str | None:
        phase = self._schedule_phase(uid)
        if phase == NIGHT and self._waking(uid):
            return WAKE
        return phase

    def _waking(self, uid: str) -> bool:
        """Warm by the time an alarm rings, and for a while after it rang."""
        now = dt_util.utcnow()
        if self._wake_for is not None and self._wake_for <= now < self._wake_for + WAKE_FOR:
            return True
        alarm = self.next_alarm()
        if alarm is None:
            return False
        room = self._state(uid).get("current_temp")
        return now >= alarm - max(self.preheat_time(uid, room), WAKE_LEAD)

    def _follow_alarm(self) -> bool:
        """Keep the alarm being woken up for: once it rang, its sensor moves to the next one.

        Before it rings it follows the sensor, so an alarm turned off stops the wake up.
        """
        now, old = dt_util.utcnow(), self._wake_for
        if old is not None and now >= old + WAKE_FOR:
            self._wake_for = None
        elif old is not None and now < old:
            self._wake_for = None  # not rung yet: set again below if still waking
        if self._wake_for is None and WAKE in self.phase.values():
            self._wake_for = self.next_alarm()
        return self._wake_for != old

    def _schedule_phase(self, uid: str | None) -> str | None:
        on = self._schedule_on()
        if on is None:
            return None
        if on:
            return COMFORT
        next_on = self._next_on()
        room = self._state(uid).get("current_temp") if uid else None
        if next_on is not None and dt_util.now() >= next_on - self.preheat_time(uid, room):
            return PREHEAT
        return NIGHT

    def target(self, uid: str) -> float | None:
        phase = self.phase.get(uid)
        if phase is None:
            return None
        if phase == NIGHT:
            return self.night_temp(uid)
        if phase == COMFORT and (block := self.block_temp()) is not None:
            return block
        return self.comfort_temp(uid)

    def _in_charge(self, uid: str) -> bool:
        """The schedule drives this thermostat now (manual mode, not held)."""
        return self._state(uid).get("mode") == MODE_MANUAL and uid not in self.held

    def is_active(self, uid: str) -> bool:
        return self.enabled and self.phase.get(uid) is not None

    # ------------------------------------------------------------- updating
    @callback
    def _changed(self, _event: Event) -> None:
        self.hass.async_create_task(self.async_apply())

    @callback
    def _tick(self, _now) -> None:
        self.hass.async_create_task(self.async_apply())

    @callback
    def _coordinator_update(self) -> None:
        """Spot temperatures set by hand outside Home Assistant, and learn heat-ups."""
        changed = False
        for uid in self.coordinator.thermostats:
            changed |= self._learn(uid)
            if uid in self.held or not self._in_charge(uid):
                continue
            current = self._state(uid).get(self._temp_key(uid))
            sent = self._sent.get(uid)
            if (
                sent is not None
                and current is not None
                and current != sent[0]
                and dt_util.utcnow() - sent[1] >= OWN_ECHO
            ):
                _LOGGER.info("Temperature changed by hand: schedule waits until its next change")
                self.held.add(uid)
                changed = True
        if changed:
            self.hass.async_create_task(self._save())
            self._notify()

    def note_manual(self, uid: str) -> None:
        """A temperature set from Home Assistant: hold it until the schedule changes."""
        if self.is_active(uid):
            self.held.add(uid)
            self._sent.pop(uid, None)
            self.hass.async_create_task(self._save())
            self._notify()

    async def async_resume(self, uid: str) -> None:
        """Back to the schedule now (e.g. when someone comes home)."""
        self.held.discard(uid)
        self._sent.pop(uid, None)
        await self.async_apply()

    async def async_apply(self) -> None:
        """Work out each thermostat's phase and send the temperature if needed."""
        if not self.enabled:
            return
        changed = self._follow_alarm()
        for uid, t in self.coordinator.thermostats.items():
            phase, old = self.wanted_phase(uid), self.phase.get(uid)
            if phase != old:
                _LOGGER.debug("%s: schedule %s -> %s", t.name, old, phase)
                self.phase[uid] = phase
                self.held.discard(uid)  # a hand-set temperature lasts until here
                if old is None and phase is not None:
                    # Schedule just chosen (or first start): don't overwrite what the
                    # thermostat has now; the schedule takes over at its next change.
                    self._adopt(uid)
                if phase in HEAT_PHASES and old not in HEAT_PHASES:
                    self._start_heatup(uid)
                await self._save()
            target = self.target(uid)
            if target is None or not self._in_charge(uid):
                continue
            state = self._state(uid)
            key = self._temp_key(uid)
            if state.get(key) == target:
                self._sent[uid] = (target, self._sent.get(uid, (target, dt_util.utcnow()))[1])
                continue
            self._sent[uid] = (target, dt_util.utcnow())
            await self.coordinator.async_command(
                t, protocol.set_manual_temp(t.sdid, target, t.new_firmware), **{key: target}
            )
        if self._follow_alarm() or changed:
            await self._save()
        self._notify()

    def _adopt(self, uid: str) -> None:
        state = self._state(uid)
        target = self.target(uid)
        if (
            target is not None
            and state.get("mode") == MODE_MANUAL
            and state.get(self._temp_key(uid)) not in (None, target)
        ):
            self.held.add(uid)

    # ------------------------------------------------------------- learning
    def _start_heatup(self, uid: str) -> None:
        room = self._state(uid).get("current_temp")
        if room is None:
            return
        self._heatup[uid] = _Heatup(
            since=dt_util.utcnow().isoformat(),
            start_temp=room,
            target=self.comfort_temp(uid),
            outside=self.outside_temp,
        )

    def _learn(self, uid: str) -> bool:
        """When the room reaches the comfort temperature, update the heat-up rate."""
        heatup = self._heatup.get(uid)
        if heatup is None:
            return False
        state = self._state(uid)
        room = state.get("current_temp")
        if self.phase.get(uid) == NIGHT or state.get("mode") != MODE_MANUAL or uid in self.held:
            del self._heatup[uid]  # interrupted: nothing to learn
            return True
        if room is None or room < heatup.target - 0.2:
            return False
        del self._heatup[uid]
        hours = (dt_util.utcnow() - dt_util.parse_datetime(heatup.since)).total_seconds() / 3600
        rise = room - heatup.start_temp
        if rise < MIN_RISE or hours < MIN_LEARN_TIME.total_seconds() / 3600:
            return True
        measured = min(max(rise / hours, MIN_RATE), MAX_RATE)
        old = self.rate.get(uid)
        self.rate[uid] = measured if old is None else old + LEARN_WEIGHT * (measured - old)
        if heatup.outside is not None:
            old_out = self.rate_outside.get(uid)
            self.rate_outside[uid] = (
                heatup.outside
                if old_out is None
                else old_out + LEARN_WEIGHT * (heatup.outside - old_out)
            )
        _LOGGER.info("Heat-up rate %.2f °C/h (measured %.2f)", self.rate[uid], measured)
        return True
