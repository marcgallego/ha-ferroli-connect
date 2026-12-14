"""Home/Away assist: heating off while nobody is home.

When every tracked person has left (and stays away for a few minutes) each
thermostat is switched off (Ferroli frost protection). When someone comes back
heating goes on again: at what the schedule says, or as it was before. If the
thermostat was switched on by hand in the meantime, it is left as it is.

Coming home: when someone's location (phone GPS) gets closer to home and they
would arrive in less time than the house needs to warm up, heating goes on
before they arrive. If they don't get home after all, it goes off again. On
Android, the phone's detected activity (in a vehicle, on a bike, walking...)
makes the speed estimate better and ignores GPS jumps while standing still.

What was there before is stored on disk, so a restart while away still restores it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.const import STATE_HOME, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.location import distance

from . import protocol
from .const import (
    CONF_AWAY_DELAY,
    CONF_PRESENCE,
    DEFAULT_AWAY_DELAY,
    DOMAIN,
    MODE_HOLIDAY,
    MODE_MANUAL,
    MODE_OFF,
)

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1

# Already off or on holiday: leave these alone.
SKIP_MODES = (MODE_HOLIDAY, MODE_OFF)


# Coming home: a move towards home counts from this far, over at least this long.
MIN_APPROACH_KM = 0.3
MIN_SAMPLE_TIME = timedelta(seconds=30)
MAX_ACCURACY_M = 1000  # ignore fixes vaguer than this
SPEED_KMH = (5.0, 100.0)  # clamp the measured speed
# Android's detected activity: likely speeds (km/h) for each way of moving.
ACTIVITY_SPEED_KMH = {
    "in_vehicle": (20.0, 100.0),
    "on_bicycle": (8.0, 30.0),
    "running": (6.0, 15.0),
    "on_foot": (3.0, 7.0),
    "walking": (3.0, 7.0),
}
NOT_MOVING = ("still", "tilting")
MARGIN = timedelta(minutes=10)  # start a bit earlier than strictly needed
MIN_COMING = timedelta(minutes=30)  # give up if not home by then (at least)
MAX_WARMUP = timedelta(hours=3)


@dataclass
class _Fix:
    km: float
    at: datetime


def _is_home(state: str) -> bool:
    return state in (STATE_HOME, STATE_ON)


class PresenceManager:
    """Watch people and switch every thermostat of one account off and back on."""

    def __init__(self, hass: HomeAssistant, coordinator, options: dict[str, Any]) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.options = options
        self.entities: list[str] = list(options.get(CONF_PRESENCE) or [])
        self.delay = timedelta(minutes=options.get(CONF_AWAY_DELAY, DEFAULT_AWAY_DELAY))
        entry_id = coordinator.config_entry.entry_id
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.presence")
        # thermostat uid -> {"mode": int, "temp": float} saved when switching off
        self.saved: dict[str, dict] = {}
        # thermostat uid -> assist switched off by the user
        self.paused: set[str] = set()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._timer: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[], None]] = []
        self._fixes: dict[str, _Fix] = {}  # entity -> last distance from home
        self.coming_until: datetime | None = None
        self._coming_timer: CALLBACK_TYPE | None = None

    # ------------------------------------------------------------- lifecycle
    async def async_start(self) -> None:
        stored = await self._store.async_load() or {}
        self.saved = stored.get("saved", {})
        self.paused = set(stored.get("paused", []))
        self.coordinator.async_update_listeners()
        self._notify()
        if self.entities:
            self._unsubs.append(
                async_track_state_change_event(self.hass, self.entities, self._changed)
            )
            await self.async_evaluate()

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        self._cancel_timer()
        if self._coming_timer is not None:
            self._coming_timer()
            self._coming_timer = None

    async def _save(self) -> None:
        await self._store.async_save({"saved": self.saved, "paused": sorted(self.paused)})

    @callback
    def add_listener(self, update: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(update)
        return lambda: self._listeners.remove(update)

    def _notify(self) -> None:
        for update in list(self._listeners):
            update()

    # ----------------------------------------------------------------- state
    @property
    def enabled(self) -> bool:
        return bool(self.entities)

    @property
    def home(self) -> bool:
        """Someone is home. Unknown states count as home, so nothing happens by mistake."""
        states = [self.hass.states.get(e) for e in self.entities]
        known = [s for s in states if s and s.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE)]
        return not known or any(_is_home(s.state) for s in known)

    def forget(self, uid: str) -> None:
        """Changed by hand: what was saved when leaving no longer applies."""
        if self.saved.pop(uid, None) is not None:
            self.hass.async_create_task(self._save())
            self._notify()

    def is_away(self, uid: str) -> bool:
        """Switched off because nobody is home (not once switched on by hand)."""
        return uid in self.saved and self._state(uid).get("mode") == MODE_OFF

    def is_paused(self, uid: str) -> bool:
        return uid in self.paused

    @property
    def coming_home(self) -> bool:
        return self.coming_until is not None and dt_util.utcnow() < self.coming_until

    # ------------------------------------------------------------ presence
    @callback
    def _changed(self, event: Event) -> None:
        self.hass.async_create_task(self._async_changed(event.data.get("new_state")))

    async def _async_changed(self, new_state) -> None:
        if new_state is not None and not self.home:
            await self._check_coming(new_state)
        await self.async_evaluate()

    async def async_evaluate(self) -> None:
        if self.home:
            self._cancel_timer()
            self._end_coming()
            for uid in list(self.saved):
                if uid not in self.paused:
                    await self.async_restore(uid)
        elif self.coming_home:
            self._cancel_timer()
        elif self._timer is None and self._pending_away():
            self._timer = async_call_later(self.hass, self.delay, self._away_timer)
        self._notify()

    def _pending_away(self) -> list[str]:
        return [
            uid
            for uid in self.coordinator.thermostats
            if uid not in self.saved and uid not in self.paused
        ]

    @callback
    def _away_timer(self, _now) -> None:
        self._timer = None
        self.hass.async_create_task(self._go_away())

    async def _go_away(self) -> None:
        if self.home:
            return
        for uid in self._pending_away():
            await self.async_away(uid)

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer()
            self._timer = None

    # ---------------------------------------------------------- coming home
    def _home_km(self, state) -> float | None:
        lat, lon = state.attributes.get("latitude"), state.attributes.get("longitude")
        if lat is None or lon is None:
            return None
        zone = self.hass.states.get("zone.home")
        home = (
            (zone.attributes.get("latitude"), zone.attributes.get("longitude"))
            if zone is not None
            else (self.hass.config.latitude, self.hass.config.longitude)
        )
        meters = distance(lat, lon, home[0], home[1])
        return None if meters is None else meters / 1000

    async def _check_coming(self, state) -> None:
        """Someone is getting closer: heat now if the house needs longer than the trip."""
        accuracy = state.attributes.get("gps_accuracy")
        if isinstance(accuracy, (int, float)) and accuracy > MAX_ACCURACY_M:
            return  # too vague to tell if they got closer
        km = self._home_km(state)
        if km is None:
            return
        activity = self._activity(state)
        if activity in NOT_MOVING:
            return  # GPS jumps while standing still are not a trip home
        now = dt_util.utcnow()
        last = self._fixes.get(state.entity_id)
        if last is None or km > last.km:
            self._fixes[state.entity_id] = _Fix(km, now)  # first fix, or going away
            return
        if last.km - km < MIN_APPROACH_KM or now - last.at < MIN_SAMPLE_TIME:
            return  # not enough movement yet: keep the older fix to measure against
        self._fixes[state.entity_id] = _Fix(km, now)
        hours = (now - last.at).total_seconds() / 3600
        low, high = ACTIVITY_SPEED_KMH.get(activity, SPEED_KMH)
        speed = min(max((last.km - km) / hours, low), high)
        eta = timedelta(hours=km / speed)
        off = [uid for uid in list(self.saved) if self.is_away(uid) and uid not in self.paused]
        if not off or eta > max(self._warmup(uid) for uid in off) + MARGIN:
            return
        _LOGGER.info("Someone is on the way home (%.1f km, about %s): heating on", km, eta)
        self._start_coming(max(eta * 2, MIN_COMING))
        for uid in off:
            await self.async_restore(uid)

    def _activity(self, state) -> str | None:
        """The detected activity of the phone behind a person or tracker (Android app)."""
        tracker = state.attributes.get("source") or state.entity_id
        registry = er.async_get(self.hass)
        entry = registry.async_get(tracker)
        if entry is None or entry.device_id is None:
            return None
        for other in er.async_entries_for_device(registry, entry.device_id):
            if other.domain == "sensor" and other.unique_id.endswith("detected_activity"):
                activity = self.hass.states.get(other.entity_id)
                return activity.state if activity is not None else None
        return None

    def _warmup(self, uid: str) -> timedelta:
        """How long the house needs to get back to its temperature."""
        state = self._state(uid)
        room = state.get("current_temp")
        scheduler = self.coordinator.scheduler
        target = self.saved.get(uid, {}).get("temp")
        if scheduler is not None and scheduler.has_schedule:
            target = scheduler.target(uid) or target
        if room is None or target is None or target <= room:
            return timedelta(0)
        rate = scheduler.heat_rate(uid) if scheduler is not None else 1.0
        return min(timedelta(hours=(target - room) / max(rate, 0.2)), MAX_WARMUP)

    def _start_coming(self, length: timedelta) -> None:
        self._end_coming()
        self.coming_until = dt_util.utcnow() + length
        self._coming_timer = async_call_later(self.hass, length, self._coming_over)

    def _end_coming(self) -> None:
        self.coming_until = None
        if self._coming_timer is not None:
            self._coming_timer()
            self._coming_timer = None

    @callback
    def _coming_over(self, _now) -> None:
        """Not home after all: back to the usual away handling."""
        self._coming_timer = None
        self.coming_until = None
        self._fixes.clear()
        self.hass.async_create_task(self.async_evaluate())

    # ------------------------------------------------------------ commands
    def _temp_key(self, uid: str) -> str:
        return "manual_temp" if self.coordinator.thermostats[uid].new_firmware else "comfort_temp"

    def _state(self, uid: str) -> dict:
        data = self.coordinator.data
        return data.thermostats.get(uid, {}) if data else {}

    async def async_away(self, uid: str) -> None:
        """Save the current mode and temperature, then switch heating off."""
        state = self._state(uid)
        if uid in self.saved or not state or state.get("mode") in SKIP_MODES:
            return
        t = self.coordinator.thermostats[uid]
        self.saved[uid] = {"mode": state.get("mode"), "temp": state.get(self._temp_key(uid))}
        await self._save()
        _LOGGER.info("Nobody home: %s off", t.name)
        await self.coordinator.async_command(
            t, protocol.set_mode(t.sdid, MODE_OFF, state.get("holiday")), mode=MODE_OFF
        )
        self._updated()

    async def async_restore(self, uid: str) -> None:
        """Heating back on, unless it was switched on by hand meanwhile."""
        saved = self.saved.pop(uid, None)
        await self._save()
        state = self._state(uid)
        if saved is None or not state or state.get("mode") != MODE_OFF:
            if saved is not None:
                _LOGGER.info("Thermostat changed while away, keeping it as it is")
            self._updated()
            return
        t = self.coordinator.thermostats[uid]
        scheduler = self.coordinator.scheduler
        mode = saved.get("mode")
        if mode is None:
            mode = MODE_MANUAL
        _LOGGER.info("Someone is home: %s on again", t.name)
        if scheduler is not None and scheduler.is_active(uid) and mode == MODE_MANUAL:
            # The schedule decides the temperature.
            await self.coordinator.async_command(
                t, protocol.set_mode(t.sdid, MODE_MANUAL), mode=MODE_MANUAL
            )
            await scheduler.async_resume(uid)
        else:
            # Switching off keeps the manual temperature, so only the mode comes back.
            await self.coordinator.async_command(t, protocol.set_mode(t.sdid, mode), mode=mode)
        self._updated()

    async def async_set_paused(self, uid: str, paused: bool) -> None:
        if paused:
            self.paused.add(uid)
        else:
            self.paused.discard(uid)
        await self._save()
        if not paused:
            await self.async_evaluate()
        self._notify()

    def _updated(self) -> None:
        self.coordinator.async_update_listeners()
        self._notify()
