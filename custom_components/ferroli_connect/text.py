"""Weekly programme, one editable text entity per day."""

from __future__ import annotations

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import FerroliThermostatEntity
from .schedule import DAYS, MAX_TEXT, ScheduleError, slots_to_text, text_to_slots

# Monday first, as people read a week
ORDER = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data
    async_add_entities(
        FerroliScheduleDay(coordinator, t, day)
        for uid, t in coordinator.thermostats.items()
        if data and any(data.thermostats.get(uid, {}).get("program") or [])
        for day in ORDER
    )


class FerroliScheduleDay(FerroliThermostatEntity, TextEntity):
    """'00:00 eco, 06:30 comfort, 08:30 frost, …' for one day.

    The thermostat's own programme. Home Assistant runs the schedule instead, so
    these are disabled by default (enable them to edit the programme anyway).
    """

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_icon = "mdi:calendar-clock"
    _attr_native_max = MAX_TEXT

    def __init__(self, coordinator, thermostat, day: str) -> None:
        super().__init__(coordinator, thermostat, f"schedule_{day}")
        self._day = DAYS.index(day)

    @property
    def _slots(self) -> list[int] | None:
        program = self._state.get("program") or []
        return program[self._day] if len(program) > self._day else None

    @property
    def available(self) -> bool:
        return super().available and self._slots is not None

    @property
    def native_value(self) -> str | None:
        slots = self._slots
        return slots_to_text(slots) if slots else None

    async def async_set_value(self, value: str) -> None:
        try:
            slots = text_to_slots(value)
        except ScheduleError as err:
            raise ServiceValidationError(str(err)) from err
        program = list(self._state.get("program") or [None] * 7)
        program[self._day] = slots
        await self._send(
            protocol.set_program(self._thermostat.sdid, {self._day: slots}), program=program
        )
