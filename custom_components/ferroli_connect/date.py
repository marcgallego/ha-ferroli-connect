"""Holiday end date of each thermostat."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from homeassistant.components.date import DateEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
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
    """Holiday until this day. Choosing a date starts holiday mode (from tomorrow)."""

    _attr_icon = "mdi:bag-suitcase"

    @property
    def native_value(self) -> date | None:
        holiday = self._state.get("holiday") or {}
        if self._state.get("mode") == MODE_HOLIDAY and holiday.get("end"):
            return datetime.fromtimestamp(holiday["end"], UTC).date()
        return None

    async def async_set_value(self, value: date) -> None:
        # Same as the app: the holiday starts tomorrow, dates at UTC midnight.
        tomorrow = datetime.now(UTC).date() + timedelta(days=1)
        if value < tomorrow:
            raise ServiceValidationError("The holiday must end tomorrow or later")
        end, start = _epoch(value), _epoch(tomorrow)
        holiday = {"end": end, "start": start, "enabled": True}
        sdid = self._thermostat.sdid
        if self._state.get("mode") == MODE_HOLIDAY:
            await self._send(protocol.set_holiday(sdid, end, start), holiday=holiday)
        else:
            await self._send(
                protocol.start_holiday(sdid, end, start), mode=MODE_HOLIDAY, holiday=holiday
            )
