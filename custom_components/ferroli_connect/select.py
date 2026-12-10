"""Boiler season mode: summer (hot water only), winter (heating + hot water), off."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import FerroliBoilerEntity, boilers_with

OPTIONS = {
    "summer": protocol.SEASON_SUMMER,
    "winter": protocol.SEASON_WINTER,
    "off": protocol.SEASON_OFF,
}
BY_VALUE = {v: k for k, v in OPTIONS.items()}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        FerroliSeasonSelect(coordinator, box) for box in boilers_with(coordinator, "season")
    )


class FerroliSeasonSelect(FerroliBoilerEntity, SelectEntity):
    _attr_options = list(OPTIONS)
    _attr_icon = "mdi:sun-snowflake-variant"

    def __init__(self, coordinator, box) -> None:
        super().__init__(coordinator, box, "season")

    @property
    def current_option(self) -> str | None:
        return BY_VALUE.get(self._state.get("season"))

    async def async_select_option(self, option: str) -> None:
        await self._send(protocol.set_season(OPTIONS[option]), season=OPTIONS[option])
