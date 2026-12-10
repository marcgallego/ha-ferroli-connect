"""Water temperature setpoints: central heating flow and domestic hot water."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import FerroliBoilerEntity, boilers_with


@dataclass(frozen=True, kw_only=True)
class FerroliNumberDescription(NumberEntityDescription):
    min_key: str
    max_key: str
    command: Callable[[float], bytes]


NUMBERS = (
    FerroliNumberDescription(
        key="heating_water_target",
        min_key="heating_water_min",
        max_key="heating_water_max",
        command=protocol.set_heating_water_temp,
        icon="mdi:radiator",
    ),
    FerroliNumberDescription(
        key="dhw_target",
        min_key="dhw_min",
        max_key="dhw_max",
        command=protocol.set_dhw_temp,
        icon="mdi:water-thermometer",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        FerroliNumber(coordinator, box, desc)
        for desc in NUMBERS
        for box in boilers_with(coordinator, desc.key)
    )


class FerroliNumber(FerroliBoilerEntity, NumberEntity):
    entity_description: FerroliNumberDescription
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_step = 1.0
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator, box, description: FerroliNumberDescription) -> None:
        super().__init__(coordinator, box, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        return self._state.get(self._key)

    @property
    def native_min_value(self) -> float:
        return self._state.get(self.entity_description.min_key) or 0

    @property
    def native_max_value(self) -> float:
        return self._state.get(self.entity_description.max_key) or 100

    async def async_set_native_value(self, value: float) -> None:
        value = round(value)  # the app only sends whole degrees
        await self._send(self.entity_description.command(value), **{self._key: float(value)})
