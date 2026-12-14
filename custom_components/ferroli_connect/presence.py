"""Home/Away assist: hold a lower temperature while nobody is home (like Nest Eco).

When every tracked person has left (and stays away for a few minutes) each
thermostat is switched to manual at the eco temperature. When someone comes
back the previous mode and temperature are restored, unless the thermostat was
changed by hand in the meantime: then that choice is respected.

What was there before going eco is stored on disk, so a restart while away
still restores it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from homeassistant.const import STATE_HOME, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_state_change_event
from homeassistant.helpers.storage import Store

from . import protocol
from .const import (
    CONF_AWAY_DELAY,
    CONF_AWAY_TEMP,
    CONF_PRESENCE,
    DEFAULT_AWAY_DELAY,
    DEFAULT_AWAY_TEMP,
    DOMAIN,
    MODE_HOLIDAY,
    MODE_MANUAL,
    MODE_OFF,
)

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1

# Already as low as eco or lower: leave these alone.
SKIP_MODES = (MODE_HOLIDAY, MODE_OFF)


def _is_home(state: str) -> bool:
    return state in (STATE_HOME, STATE_ON)


class PresenceManager:
    """Watch people and switch every thermostat of one account to eco and back."""

    def __init__(self, hass: HomeAssistant, coordinator, options: dict[str, Any]) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.options = options
        self.entities: list[str] = list(options.get(CONF_PRESENCE) or [])
        self.away_temp: float = options.get(CONF_AWAY_TEMP, DEFAULT_AWAY_TEMP)
        self.delay = timedelta(minutes=options.get(CONF_AWAY_DELAY, DEFAULT_AWAY_DELAY))
        entry_id = coordinator.config_entry.entry_id
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.presence")
        # thermostat uid -> {"mode": int, "temp": float} saved when going eco
        self.saved: dict[str, dict] = {}
        # thermostat uid -> assist switched off by the user
        self.paused: set[str] = set()
        self._unsubs: list[CALLBACK_TYPE] = []
        self._timer: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[], None]] = []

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
        """The temperature was set by hand: what eco saved no longer applies."""
        if self.saved.pop(uid, None) is not None:
            self.hass.async_create_task(self._save())
            self._notify()

    def is_eco(self, uid: str) -> bool:
        """Holding the eco temperature (not once someone changed it by hand)."""
        state = self._state(uid)
        return (
            uid in self.saved
            and state.get("mode") == MODE_MANUAL
            and state.get(self._temp_key(uid)) == self.away_temp
        )

    def is_paused(self, uid: str) -> bool:
        return uid in self.paused

    # ------------------------------------------------------------ presence
    @callback
    def _changed(self, event: Event) -> None:
        self.hass.async_create_task(self.async_evaluate())

    async def async_evaluate(self) -> None:
        if self.home:
            self._cancel_timer()
            for uid, saved in list(self.saved.items()):
                if uid not in self.paused and not saved.get("by_hand"):
                    await self.async_restore(uid)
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
            await self.async_eco(uid)

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer()
            self._timer = None

    # ------------------------------------------------------------ commands
    def _temp_key(self, uid: str) -> str:
        return "manual_temp" if self.coordinator.thermostats[uid].new_firmware else "comfort_temp"

    def _state(self, uid: str) -> dict:
        data = self.coordinator.data
        return data.thermostats.get(uid, {}) if data else {}

    async def async_eco(self, uid: str, by_hand: bool = False) -> None:
        """Save the current mode and temperature, then hold the eco temperature.

        By hand (the eco preset) it stays until changed, whoever comes home.
        """
        state = self._state(uid)
        if self.is_eco(uid) or not state or state.get("mode") in SKIP_MODES:
            return
        t = self.coordinator.thermostats[uid]
        key = self._temp_key(uid)
        self.saved[uid] = {"mode": state.get("mode"), "temp": state.get(key), "by_hand": by_hand}
        await self._save()
        _LOGGER.info("%s to eco (%s °C)", t.name, self.away_temp)
        command = self.coordinator.async_command
        if state.get("mode") != MODE_MANUAL:
            holiday = state.get("holiday")
            await command(
                t,
                protocol.set_mode(t.sdid, MODE_MANUAL, holiday),
                mode=MODE_MANUAL,
                **{key: self.away_temp},
            )
        await command(
            t,
            protocol.set_manual_temp(t.sdid, self.away_temp, t.new_firmware),
            **{key: self.away_temp},
        )
        self._updated()

    async def async_restore(self, uid: str) -> None:
        """Back to what was there before eco, unless it was changed by hand meanwhile."""
        saved = self.saved.pop(uid, None)
        await self._save()
        state = self._state(uid)
        if saved is None or not state:
            self._updated()
            return
        key = self._temp_key(uid)
        if state.get("mode") != MODE_MANUAL or state.get(key) != self.away_temp:
            _LOGGER.info("Thermostat changed while away, keeping it as it is")
            self._updated()
            return
        t = self.coordinator.thermostats[uid]
        scheduler = self.coordinator.scheduler
        if scheduler is not None and scheduler.is_active(uid):
            # The schedule decides the temperature now; only bring back a non-manual mode.
            _LOGGER.info("Someone is home: %s back to its schedule", t.name)
            if saved.get("mode") is not None and saved["mode"] != MODE_MANUAL:
                await self.coordinator.async_command(
                    t, protocol.set_mode(t.sdid, saved["mode"]), mode=saved["mode"]
                )
            await scheduler.async_resume(uid)
            self._updated()
            return
        _LOGGER.info("Someone is home: %s back to its previous setting", t.name)
        mode = saved.get("mode")
        back_to_mode = mode is not None and mode != MODE_MANUAL
        if saved.get("temp") is not None:
            # Show both at once; the mode follows a few seconds later.
            extra = {"mode": mode} if back_to_mode else {}
            await self.coordinator.async_command(
                t,
                protocol.set_manual_temp(t.sdid, saved["temp"], t.new_firmware),
                **{key: saved["temp"]},
                **extra,
            )
        if back_to_mode:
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
