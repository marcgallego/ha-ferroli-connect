"""Boiler sensors: modulation, water temperatures, pressure…"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import FerroliCoordinator
from .entity import (
    FerroliBoilerEntity,
    FerroliThermostatEntity,
    boilers_with,
    thermostats_with,
)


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


THERMOSTAT_SENSORS: tuple[FerroliSensorDescription, ...] = (
    # Reported by the thermostat; without an outdoor probe it may come from
    # Ferroli's weather service.
    _temp("outside_temp"),
    FerroliSensorDescription(
        key="wifi_signal",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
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
    async_add_entities(
        FerroliThermostatSensor(coordinator, t, desc)
        for desc in THERMOSTAT_SENSORS
        for t in thermostats_with(coordinator, desc.key)
    )
    async_add_entities(
        FerroliHeatingToday(coordinator, t, "heating_today")
        for t in thermostats_with(coordinator, "heating")
    )
    if coordinator.scheduler is not None and coordinator.scheduler.has_schedule:
        async_add_entities(
            FerroliHeatRate(coordinator, t, "heat_rate") for t in coordinator.thermostats.values()
        )


class FerroliSensor(FerroliBoilerEntity, SensorEntity):
    entity_description: FerroliSensorDescription

    def __init__(self, coordinator, box, description: FerroliSensorDescription) -> None:
        super().__init__(coordinator, box, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self._state.get(self._key)


class FerroliThermostatSensor(FerroliThermostatEntity, SensorEntity):
    entity_description: FerroliSensorDescription

    def __init__(self, coordinator, thermostat, description: FerroliSensorDescription) -> None:
        super().__init__(coordinator, thermostat, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self._state.get(self._key)


# While heating, update the running total this often even without new data.
HEATING_TICK = timedelta(minutes=1)


class FerroliHeatingToday(FerroliThermostatEntity, RestoreSensor):
    """Hours the thermostat asked for heat today (resets at local midnight)."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.HOURS
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_suggested_display_precision = 1
    _attr_icon = "mdi:fire-circle"

    def __init__(self, coordinator, thermostat, key: str) -> None:
        super().__init__(coordinator, thermostat, key)
        self._seconds = 0.0
        self._day = dt_util.now().date()
        self._since: datetime | None = None  # heating since (last accounted moment)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        data = await self.async_get_last_sensor_data()
        if (
            last is not None
            and data is not None
            and data.native_value is not None
            and dt_util.as_local(last.last_updated).date() == self._day
        ):
            self._seconds = float(data.native_value) * 3600
        self._account()
        self.async_on_remove(async_track_time_interval(self.hass, self._tick, HEATING_TICK))

    def _account(self) -> None:
        """Add the time since the last call if it was heating, splitting at midnight."""
        now = dt_util.now()
        if now.date() != self._day:
            if self._since is not None:
                midnight = dt_util.start_of_local_day(now)
                self._since = max(self._since, midnight)
            self._seconds = 0.0
            self._day = now.date()
        if self._since is not None:
            self._seconds += max((now - self._since).total_seconds(), 0)
        self._since = now if self._state.get("heating") else None

    @callback
    def _tick(self, _now) -> None:
        if self._since is not None or dt_util.now().date() != self._day:
            self._account()
            self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._account()
        super()._handle_coordinator_update()

    @property
    def native_value(self) -> float:
        return round(self._seconds / 3600, 3)


class FerroliHeatRate(FerroliThermostatEntity, SensorEntity):
    """How fast the room warms up (learned), used to start heating early."""

    _attr_native_unit_of_measurement = "°C/h"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_suggested_display_precision = 2
    _attr_icon = "mdi:speedometer"

    @property
    def native_value(self) -> float:
        return self.coordinator.scheduler.heat_rate(self._thermostat.unique_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.scheduler.add_listener(self.async_write_ha_state))
