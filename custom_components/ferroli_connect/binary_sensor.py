"""Boiler binary sensors: flame, heating, hot water."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import FerroliBoilerEntity, FerroliThermostatEntity, boilers_with, thermostats_with

BINARY_SENSORS = (
    BinarySensorEntityDescription(key="flame", icon="mdi:fire"),
    BinarySensorEntityDescription(key="heating_active", device_class=BinarySensorDeviceClass.HEAT),
    BinarySensorEntityDescription(key="dhw_active", icon="mdi:water-boiler"),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    # These come from the same message as modulation: only add them if the boiler reports it
    async_add_entities(
        FerroliBinarySensor(coordinator, box, desc)
        for desc in BINARY_SENSORS
        for box in boilers_with(coordinator, "modulation")
    )
    async_add_entities(
        FerroliLowBattery(coordinator, t, "low_battery")
        for t in thermostats_with(coordinator, "low_battery")
    )


class FerroliBinarySensor(FerroliBoilerEntity, BinarySensorEntity):
    def __init__(self, coordinator, box, description: BinarySensorEntityDescription) -> None:
        super().__init__(coordinator, box, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self._state.get(self._key)


class FerroliLowBattery(FerroliThermostatEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.BATTERY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def is_on(self) -> bool | None:
        return self._state.get(self._key)
