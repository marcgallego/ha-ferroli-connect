"""Boiler sensors: modulation, water temperatures, pressure…"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPressure, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import FerroliBoilerEntity, boilers_with


@dataclass(frozen=True, kw_only=True)
class FerroliSensorDescription(SensorEntityDescription):
    pass


def _temp(key: str, enabled: bool = True) -> FerroliSensorDescription:
    return FerroliSensorDescription(
        key=key,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=enabled,
    )


SENSORS: tuple[FerroliSensorDescription, ...] = (
    FerroliSensorDescription(
        key="modulation",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:fire-circle",
    ),
    _temp("heating_water_temp"),
    _temp("dhw_temp"),
    _temp("flow_temp"),
    _temp("return_temp"),
    _temp("flue_temp", enabled=False),
    FerroliSensorDescription(
        key="pressure",
        device_class=SensorDeviceClass.PRESSURE,
        native_unit_of_measurement=UnitOfPressure.BAR,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    FerroliSensorDescription(
        key="error_code",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:alert-circle-outline",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        FerroliSensor(coordinator, box, desc)
        for desc in SENSORS
        for box in boilers_with(coordinator, desc.key)
    )


class FerroliSensor(FerroliBoilerEntity, SensorEntity):
    entity_description: FerroliSensorDescription

    def __init__(self, coordinator, box, description: FerroliSensorDescription) -> None:
        super().__init__(coordinator, box, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self._state.get(self._key)
