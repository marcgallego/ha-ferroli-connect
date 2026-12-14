"""Base entity for the boiler behind a WiFi box."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import protocol
from .api import Thermostat
from .const import DOMAIN, MODE_AUTO
from .coordinator import FerroliCoordinator

# The cloud needs a few seconds before boiler_points reflects a command.
REFRESH_DELAY = 8


class FerroliBoilerEntity(CoordinatorEntity[FerroliCoordinator]):
    """An entity that reads/writes the boiler of one WiFi box."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: FerroliCoordinator, box: Thermostat, key: str) -> None:
        super().__init__(coordinator)
        self._box = box
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{box.device_code}_boiler_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{box.device_code}_boiler")},
            name="Ferroli boiler",
            manufacturer="Ferroli",
            model="Boiler (CONNECT WiFi box)",
        )

    @property
    def _state(self) -> dict:
        data = self.coordinator.data
        return data.boilers.get(self._box.box_slug, {}) if data else {}

    @property
    def available(self) -> bool:
        return super().available and self._state.get(self._key) is not None

    async def _send(self, payload: bytes, **optimistic: Any) -> None:
        await self.coordinator.api.send(self._box, payload)
        if self._state:
            self._state.update(optimistic)
            self.coordinator.async_update_listeners()
        self.hass.async_create_task(self._delayed_refresh())

    async def _delayed_refresh(self) -> None:
        await asyncio.sleep(REFRESH_DELAY)
        await self.coordinator.async_request_refresh()


def boilers_with(coordinator: FerroliCoordinator, key: str) -> list[Thermostat]:
    """WiFi boxes whose boiler reports `key` (skip what the boiler doesn't support)."""
    data = coordinator.data
    return [
        box
        for slug, box in coordinator.boxes.items()
        if data and data.boilers.get(slug, {}).get(key) is not None
    ]


def thermostat_device(thermostat: Thermostat) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, thermostat.unique_id)},
        name=thermostat.name,
        manufacturer="Ferroli",
        model="CONNECT thermostat",
        sw_version=thermostat.version,
    )


class FerroliThermostatEntity(CoordinatorEntity[FerroliCoordinator]):
    """An extra entity (not the climate one) on a thermostat device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: FerroliCoordinator, thermostat: Thermostat, key: str) -> None:
        super().__init__(coordinator)
        self._thermostat = thermostat
        self._key = key
        self._attr_translation_key = key
        self._attr_unique_id = f"{thermostat.unique_id}_{key}"
        self._attr_device_info = thermostat_device(thermostat)

    @property
    def _state(self) -> dict:
        data = self.coordinator.data
        return data.thermostats.get(self._thermostat.unique_id, {}) if data else {}

    @property
    def available(self) -> bool:
        return super().available and bool(self._state)

    async def _send(self, payload: bytes, **optimistic: Any) -> None:
        await self.coordinator.api.send(self._thermostat, payload)
        if self._state:
            self._state.update(optimistic)
            self.coordinator.async_update_listeners()
        self.hass.async_create_task(self._delayed_refresh())

    async def _delayed_refresh(self) -> None:
        await asyncio.sleep(REFRESH_DELAY)
        await self.coordinator.async_request_refresh()


def thermostats_with(coordinator: FerroliCoordinator, key: str) -> list[Thermostat]:
    """Thermostats whose state reports `key`."""
    data = coordinator.data
    return [
        t
        for uid, t in coordinator.thermostats.items()
        if data and data.thermostats.get(uid, {}).get(key) is not None
    ]


async def async_resume_schedule(entity) -> None:
    """Back to the weekly schedule: auto mode, without a temporary change.

    `entity` is any thermostat entity with `_thermostat`, `_state` and `_send`.
    Leaving holiday mode also switches the holiday off (see protocol.set_mode).
    """
    state, sdid = entity._state, entity._thermostat.sdid
    if state.get("mode") != MODE_AUTO:
        holiday = state.get("holiday")
        optimistic: dict[str, Any] = {"mode": MODE_AUTO}
        if holiday and holiday.get("enabled"):
            optimistic["holiday"] = {**holiday, "enabled": False}
        await entity._send(protocol.set_mode(sdid, MODE_AUTO, holiday), **optimistic)
    elif state.get("override"):
        await entity._send(protocol.set_override_state(sdid, False), override=False)
