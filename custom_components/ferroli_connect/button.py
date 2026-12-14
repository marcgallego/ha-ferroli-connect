"""Resume schedule button, one per thermostat."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import FerroliThermostatEntity, async_resume_schedule


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        FerroliResumeSchedule(coordinator, t, "resume_schedule")
        for t in coordinator.thermostats.values()
    )


class FerroliResumeSchedule(FerroliThermostatEntity, ButtonEntity):
    """Auto mode, dropping any temporary change, holiday or other mode."""

    _attr_icon = "mdi:calendar-sync"

    async def async_press(self) -> None:
        await async_resume_schedule(self)
