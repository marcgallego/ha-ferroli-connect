"""Heating water temperature from the outside temperature (weather compensation).

A condensing boiler burns less gas the cooler the water coming back from the
radiators. So the heating water is only as hot as the weather needs:

- at 0 °C outside or colder: the highest temperature chosen (default 60 °C);
- at 16 °C outside or warmer: the lowest (default 40 °C);
- in between, a straight line.

When the house struggles to warm up (heating for a while and still well below
the target), the water goes to the highest temperature until it gets close.

The outside temperature is the one chosen in the options (Met.no or a sensor),
else the thermostat's.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from . import protocol
from .const import (
    CONF_WATER_AUTO,
    CONF_WATER_MAX,
    CONF_WATER_MIN,
    DEFAULT_WATER_MAX,
    DEFAULT_WATER_MIN,
    MODE_HOLIDAY,
    MODE_MANUAL,
    MODE_OFF,
)

_LOGGER = logging.getLogger(__name__)

TICK = timedelta(minutes=15)
COLD_OUTSIDE = 0.0  # °C: the highest water temperature from here down
MILD_OUTSIDE = 16.0  # °C: the lowest from here up
MIN_CHANGE = 2  # °C: smaller changes aren't worth a command
# Struggling: heating this long and still this far below the target...
STRUGGLE_AFTER = timedelta(minutes=45)
STRUGGLE_BELOW = 1.5
# ...until this close.
STRUGGLE_UNTIL = 0.5


def curve(outside: float, low: float, high: float) -> int:
    """Water temperature for an outside temperature."""
    if outside <= COLD_OUTSIDE:
        return round(high)
    if outside >= MILD_OUTSIDE:
        return round(low)
    share = (outside - COLD_OUTSIDE) / (MILD_OUTSIDE - COLD_OUTSIDE)
    return round(high - share * (high - low))


class WaterManager:
    """Keep each boiler's heating water target on the weather curve."""

    def __init__(self, hass: HomeAssistant, coordinator, options: dict[str, Any]) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.enabled: bool = bool(options.get(CONF_WATER_AUTO, False))
        self.low: float = options.get(CONF_WATER_MIN, DEFAULT_WATER_MIN)
        self.high: float = options.get(CONF_WATER_MAX, DEFAULT_WATER_MAX)
        if self.low > self.high:
            self.low, self.high = self.high, self.low
        self.struggling: set[str] = set()  # box slugs
        self._cold_since: dict[str, datetime] = {}  # thermostat uid -> heating and cold since
        self.wanted: dict[str, int] = {}  # box slug -> last worked out
        self._busy = False
        self._unsubs: list[CALLBACK_TYPE] = []

    async def async_start(self) -> None:
        if not self.enabled:
            return
        self._unsubs += [
            self.coordinator.async_add_listener(self._update),
            async_track_time_interval(self.hass, self._tick, TICK),
        ]
        await self.async_apply()

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    @callback
    def _update(self) -> None:
        if not self._busy:
            self.hass.async_create_task(self.async_apply())

    @callback
    def _tick(self, _now) -> None:
        self.hass.async_create_task(self.async_apply())

    # ------------------------------------------------------------- decisions
    @property
    def outside_temp(self) -> float | None:
        scheduler = self.coordinator.scheduler
        return scheduler.outside_temp if scheduler is not None else None

    def _target(self, uid: str, state: dict) -> float | None:
        if state.get("mode") == MODE_MANUAL:
            new = self.coordinator.thermostats[uid].new_firmware
            return state.get("manual_temp" if new else "comfort_temp")
        return state.get("target_temp")

    def _update_struggle(self, slug: str) -> None:
        """Heating for a while and still well below the target: needs hotter water."""
        data = self.coordinator.data
        now = dt_util.utcnow()
        struggling = slug in self.struggling
        any_cold, all_close = False, True
        for uid, t in self.coordinator.thermostats.items():
            if t.box_slug != slug:
                continue
            state = data.thermostats.get(uid) or {}
            room, target = state.get("current_temp"), self._target(uid, state)
            if (
                room is None
                or target is None
                or state.get("mode") in (MODE_OFF, MODE_HOLIDAY)
                or not state.get("heating")
            ):
                self._cold_since.pop(uid, None)
                continue
            if room < target - STRUGGLE_UNTIL:
                all_close = False
            if room <= target - STRUGGLE_BELOW:
                since = self._cold_since.setdefault(uid, now)
                any_cold |= now - since >= STRUGGLE_AFTER
            else:
                self._cold_since.pop(uid, None)
        if not struggling and any_cold:
            _LOGGER.info("The house is struggling to warm up: hottest water for now")
            self.struggling.add(slug)
        elif struggling and all_close:
            self.struggling.discard(slug)

    def wanted_temp(self, slug: str, boiler: dict) -> int | None:
        outside = self.outside_temp
        if outside is None:
            return None
        wanted = (
            round(self.high) if slug in self.struggling else curve(outside, self.low, self.high)
        )
        lowest = boiler.get("heating_water_min") or 0
        highest = boiler.get("heating_water_max") or 99
        return int(min(max(wanted, lowest), highest))

    # ------------------------------------------------------------- commands
    async def async_apply(self) -> None:
        data = self.coordinator.data
        if not self.enabled or data is None or self._busy:
            return
        self._busy = True
        try:
            for slug, box in self.coordinator.boxes.items():
                boiler = data.boilers.get(slug)
                if not boiler:
                    continue
                was_struggling = slug in self.struggling
                self._update_struggle(slug)
                wanted = self.wanted_temp(slug, boiler)
                if wanted is None:
                    continue
                self.wanted[slug] = wanted
                current = boiler.get("heating_water_target")
                big_enough = current is None or abs(current - wanted) >= MIN_CHANGE
                struggle_changed = was_struggling != (slug in self.struggling)
                if current == wanted or not (big_enough or struggle_changed):
                    continue
                _LOGGER.info(
                    "Heating water %s -> %s °C (outside %s °C%s)",
                    current,
                    wanted,
                    self.outside_temp,
                    ", warming up" if slug in self.struggling else "",
                )
                await self.coordinator.async_command(
                    box,
                    protocol.set_heating_water_temp(wanted),
                    boiler=True,
                    heating_water_target=float(wanted),
                )
        finally:
            self._busy = False
