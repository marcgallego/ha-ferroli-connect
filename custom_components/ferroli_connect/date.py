"""Holiday end date of each thermostat."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from homeassistant.components.date import DateEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import DOMAIN, MODE_HOLIDAY
from .coordinator import FerroliCoordinator
from .entity import FerroliThermostatEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        FerroliHolidayEnd(coordinator, t, "holiday_end") for t in coordinator.thermostats.values()
    )


def _epoch(day: date) -> int:
    return int(datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp())


class FerroliHolidayEnd(FerroliThermostatEntity, DateEntity):
    """Last day of holiday mode. Choosing it before holiday mode just remembers it."""

    _attr_icon = "mdi:bag-suitcase"

    @property
    def native_value(self) -> date | None:
        holiday = self._state.get("holiday") or {}
        if self._state.get("mode") == MODE_HOLIDAY and holiday.get("end"):
            return datetime.fromtimestamp(holiday["end"], UTC).date()
        return self.coordinator.pending_holiday_end.get(self._thermostat.unique_id)

    async def async_set_value(self, value: date) -> None:
        self.coordinator.pending_holiday_end[self._thermostat.unique_id] = value
        if self._state.get("mode") != MODE_HOLIDAY:
            self.async_write_ha_state()
            return
        # Same as the app's SetHolidayDate: start is always tomorrow.
        start = _epoch(datetime.now(UTC).date() + timedelta(days=1))
        holiday = {"end": _epoch(value), "start": start, "enabled": True}
        await self._send(
            protocol.set_holiday(self._thermostat.sdid, _epoch(value), start), holiday=holiday
        )
