"""Climate entity for Ferroli CONNECT thermostats."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any

from homeassistant.components.climate import (
    PRESET_AWAY,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant, ServiceResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import protocol
from .api import Thermostat
from .const import DOMAIN, MODE_AUTO, MODE_HOLIDAY, MODE_MANUAL, MODE_OFF, MODE_PARTY
from .coordinator import FerroliCoordinator
from .entity import async_resume_schedule, thermostat_device
from .schedule import DAYS, ScheduleError, slots_to_text, text_to_slots

MODE_TO_HVAC = {
    MODE_AUTO: HVACMode.AUTO,
    MODE_MANUAL: HVACMode.HEAT,
    MODE_OFF: HVACMode.OFF,
    MODE_HOLIDAY: HVACMode.AUTO,
    MODE_PARTY: HVACMode.AUTO,
}
HVAC_TO_MODE = {HVACMode.AUTO: MODE_AUTO, HVACMode.HEAT: MODE_MANUAL, HVACMode.OFF: MODE_OFF}
MODE_NAMES = {0: "auto", 1: "manual", 2: "holiday", 3: "party", 4: "off", 5: "dhw"}

# Shown while a temperature changed in auto mode holds until the next schedule change.
PRESET_TEMPORARY = "temporary"

# The cloud needs a few seconds before thermostat_points reflects a command.
REFRESH_DELAY = 8


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(FerroliClimate(coordinator, t) for t in coordinator.thermostats.values())


class FerroliClimate(CoordinatorEntity[FerroliCoordinator], ClimateEntity):
    """A Ferroli room thermostat."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_translation_key = "thermostat"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_hvac_modes = [HVACMode.AUTO, HVACMode.HEAT, HVACMode.OFF]
    _attr_preset_modes = [PRESET_NONE, PRESET_TEMPORARY, PRESET_ECO, PRESET_AWAY]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: FerroliCoordinator, thermostat: Thermostat) -> None:
        super().__init__(coordinator)
        self._thermostat = thermostat
        self._attr_unique_id = thermostat.unique_id
        self._attr_device_info = thermostat_device(thermostat)

    # ----------------------------------------------------------------- state
    @property
    def _state(self) -> dict:
        data = self.coordinator.data
        return data.thermostats.get(self._thermostat.unique_id, {}) if data else {}

    @property
    def available(self) -> bool:
        return super().available and bool(self._state)

    @property
    def native_current_temperature(self) -> float | None:
        return self._state.get("current_temp")

    @property
    def hvac_mode(self) -> HVACMode | None:
        return MODE_TO_HVAC.get(self._state.get("mode"))

    @property
    def hvac_action(self) -> HVACAction | None:
        if self._state.get("mode") == MODE_OFF:
            return HVACAction.OFF
        return HVACAction.HEATING if self._state.get("heating") else HVACAction.IDLE

    @property
    def preset_mode(self) -> str | None:
        if self._state.get("mode") == MODE_HOLIDAY:
            return PRESET_AWAY
        if self.coordinator.presence and self.coordinator.presence.is_eco(self._uid):
            return PRESET_ECO
        if self._state.get("mode") == MODE_AUTO and self._state.get("override"):
            return PRESET_TEMPORARY
        return PRESET_NONE

    @property
    def _uid(self) -> str:
        return self._thermostat.unique_id

    @property
    def native_target_temperature(self) -> float | None:
        s = self._state
        mode = s.get("mode")
        if mode == MODE_MANUAL:
            if self._thermostat.new_firmware:
                return s.get("manual_temp")
            return s.get("comfort_temp")
        if mode == MODE_AUTO and s.get("override"):
            return s.get("override_temp")
        if mode == MODE_OFF:
            return s.get("frost_temp")
        return s.get("target_temp")

    @property
    def min_temp(self) -> float:
        value = self._state.get("target_temp_min")
        return value if value and 3 <= value <= 20 else 5.0

    @property
    def max_temp(self) -> float:
        value = self._state.get("target_temp_max")
        return value if value and 20 <= value <= 40 else 35.0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        s = self._state
        holiday = s.get("holiday") or {}
        return {
            "ferroli_mode": MODE_NAMES.get(s.get("mode"), s.get("mode")),
            "override": s.get("override"),
            "outside_temperature": s.get("outside_temp"),
            "low_battery": s.get("low_battery"),
            "holiday_end": _date(holiday.get("end")) if holiday.get("end") else None,
        }

    # -------------------------------------------------------------- commands
    async def _send(self, payload: bytes, **optimistic: Any) -> None:
        await self.coordinator.api.send(self._thermostat, payload)
        if optimistic and self.coordinator.data is not None:
            self._state.update(optimistic)
            self.coordinator.async_update_listeners()
        self.hass.async_create_task(self._delayed_refresh())

    async def _delayed_refresh(self) -> None:
        await asyncio.sleep(REFRESH_DELAY)
        await self.coordinator.async_request_refresh()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temp = kwargs.get(ATTR_TEMPERATURE)
        if temp is None:
            return
        sdid = self._thermostat.sdid
        mode = self._state.get("mode")
        if mode == MODE_MANUAL:
            key = "manual_temp" if self._thermostat.new_firmware else "comfort_temp"
            await self._send(
                protocol.set_manual_temp(sdid, temp, self._thermostat.new_firmware),
                **{key: temp},
            )
        elif mode == MODE_OFF:
            await self._send(protocol.set_frost_temp(sdid, temp), frost_temp=temp)
        else:
            # Auto (programme): temporary override, sent as two packets exactly
            # like the official app does.
            if not self._state.get("override"):
                await self.coordinator.api.send(
                    self._thermostat, protocol.set_override_state(sdid, True)
                )
            await self._send(
                protocol.set_override_temp(sdid, temp), override=True, override_temp=temp
            )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        mode = HVAC_TO_MODE[hvac_mode]
        holiday = self._state.get("holiday")
        if holiday and holiday.get("enabled"):
            # Leaving holiday mode: switch it off, or the thermostat goes back
            # into it by itself on the start date.
            await self._send(
                protocol.set_mode(self._thermostat.sdid, mode, holiday),
                mode=mode,
                holiday={**holiday, "enabled": False},
            )
            return
        await self._send(protocol.set_mode(self._thermostat.sdid, mode), mode=mode)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        presence = self.coordinator.presence
        if preset_mode == PRESET_ECO:
            if self._state.get("mode") == MODE_HOLIDAY:
                await self.async_set_hvac_mode(HVACMode.AUTO)
            await presence.async_eco(self._uid, by_hand=True)
        elif preset_mode == PRESET_NONE and presence and presence.is_eco(self._uid):
            await presence.async_restore(self._uid)
        elif preset_mode == PRESET_TEMPORARY:
            # Hold the current temperature until the next schedule change.
            if self._state.get("mode") != MODE_AUTO:
                raise ServiceValidationError("A temporary change only exists in auto mode")
            if not self._state.get("override"):
                await self.async_set_temperature(**{ATTR_TEMPERATURE: self.target_temperature})
        elif preset_mode == PRESET_AWAY:
            end = self.coordinator.pending_holiday_end.get(
                self._thermostat.unique_id
            ) or _today() + timedelta(days=2)
            await self.async_set_holiday(end)
        else:
            # None: back to the schedule (ends holiday and temporary changes too).
            await async_resume_schedule(self)

    async def async_set_holiday(self, end_date: date) -> None:
        """Holiday mode until end_date (like the app: from tomorrow, dates at UTC midnight)."""
        start = _today() + timedelta(days=1)
        if end_date < start:
            raise ServiceValidationError("The holiday must end tomorrow or later")
        await self._send(
            protocol.start_holiday(self._thermostat.sdid, _epoch(end_date), _epoch(start)),
            mode=MODE_HOLIDAY,
            holiday={"end": _epoch(end_date), "start": _epoch(start), "enabled": True},
        )

    def _program(self) -> list[list[int] | None]:
        return self._state.get("program") or [None] * 7

    async def async_get_schedule(self) -> ServiceResponse:
        program = self._program()
        return {
            day: slots_to_text(program[i]) if program[i] else None for i, day in enumerate(DAYS)
        }

    async def async_set_schedule(self, days: list[str], schedule: str) -> None:
        try:
            slots = text_to_slots(schedule)
        except ScheduleError as err:
            raise ServiceValidationError(str(err)) from err
        program = list(self._program())
        for day in days:
            program[DAYS.index(day)] = slots
        await self._send(
            protocol.set_program(self._thermostat.sdid, {DAYS.index(d): slots for d in days}),
            program=program,
        )

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.AUTO)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()


def _today() -> date:
    return datetime.now(UTC).date()


def _epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


def _date(epoch: int) -> date:
    return datetime.fromtimestamp(epoch, UTC).date()


# Home Assistant < 2026.12 has no native_* temperature members: expose the
# same values under the old names there. Newer versions read native_* directly
# and would flag the old names as deprecated, so only alias when needed.
if not hasattr(ClimateEntity, "native_current_temperature"):
    FerroliClimate._attr_temperature_unit = UnitOfTemperature.CELSIUS
    FerroliClimate.current_temperature = FerroliClimate.native_current_temperature
    FerroliClimate.target_temperature = FerroliClimate.native_target_temperature
