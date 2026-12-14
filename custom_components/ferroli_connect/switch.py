"""Home/Away assist switch, one per thermostat (only when people are configured)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import FerroliThermostatEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    if coordinator.presence is None or not coordinator.presence.enabled:
        return
    async_add_entities(
        FerroliAwayAssist(coordinator, t, "away_assist") for t in coordinator.thermostats.values()
    )


class FerroliAwayAssist(FerroliThermostatEntity, SwitchEntity):
    """On: heating off when nobody is home, and back on when someone returns."""

    _attr_entity_category = EntityCategory.CONFIG

    @property
    def _uid(self) -> str:
        return self._thermostat.unique_id

    @property
    def is_on(self) -> bool:
        return not self.coordinator.presence.is_paused(self._uid)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        presence = self.coordinator.presence
        return {
            "someone_home": presence.home,
            "off_while_away": presence.is_away(self._uid),
            "coming_home": presence.coming_home,
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.presence.add_listener(self.async_write_ha_state))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.presence.async_set_paused(self._uid, False)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.presence.async_set_paused(self._uid, True)
