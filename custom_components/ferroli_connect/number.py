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
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import protocol
from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import FerroliBoilerEntity, FerroliThermostatEntity, boilers_with, thermostats_with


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


# Temperatures of the three programme levels (T3 comfort, T2 eco, T1 frost)
LEVELS = {
    "comfort_temp": protocol.LEVEL_COMFORT,
    "econ_temp": protocol.LEVEL_ECO,
    "level_frost_temp": protocol.LEVEL_FROST,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        FerroliNumber(coordinator, box, desc)
        for desc in NUMBERS
        for box in boilers_with(coordinator, desc.key)
    )
    async_add_entities(
        FerroliLevelTemp(coordinator, t, key, level)
        for key, level in LEVELS.items()
        for t in thermostats_with(coordinator, key)
        # the app only sends the frost level to newer WiFi firmware
        if key != "level_frost_temp" or t.new_firmware
    )
    if coordinator.scheduler is not None and coordinator.scheduler.has_schedule:
        async_add_entities(
            cls(coordinator, t, key)
            for t in coordinator.thermostats.values()
            for cls, key in (
                (FerroliScheduleComfort, "schedule_comfort"),
                (FerroliScheduleNight, "schedule_night"),
            )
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


class FerroliLevelTemp(FerroliThermostatEntity, NumberEntity):
    """Temperature used by one level of the thermostat's own programme (disabled by default)."""

    _attr_entity_registry_enabled_default = False

    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_step = 0.5
    _attr_native_min_value = 3.0
    _attr_native_max_value = 35.0
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, thermostat, key: str, level: int) -> None:
        super().__init__(coordinator, thermostat, key)
        self._level = level

    @property
    def native_value(self) -> float | None:
        return self._state.get(self._key)

    async def async_set_native_value(self, value: float) -> None:
        await self._send(
            protocol.set_level_temp(self._thermostat.sdid, self._level, value), **{self._key: value}
        )


class FerroliScheduleComfort(FerroliThermostatEntity, NumberEntity):
    """Day temperature: inside the blocks of the Home Assistant schedule."""

    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_step = 0.5
    _attr_native_min_value = 5.0
    _attr_native_max_value = 30.0
    _attr_mode = NumberMode.BOX
    _attr_icon = "mdi:home-thermometer"

    @property
    def native_value(self) -> float:
        return self.coordinator.scheduler.comfort_temp(self._thermostat.unique_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.scheduler.add_listener(self.async_write_ha_state))

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.scheduler.async_set_comfort(self._thermostat.unique_id, value)


class FerroliScheduleNight(FerroliScheduleComfort):
    """Night temperature: outside the blocks of the Home Assistant schedule."""

    _attr_icon = "mdi:weather-night"

    @property
    def native_value(self) -> float:
        return self.coordinator.scheduler.night_temp(self._thermostat.unique_id)

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.scheduler.async_set_night(self._thermostat.unique_id, value)
