"""Polling coordinator."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import FerroliApi, FerroliApiError, FerroliAuthError, Thermostat
from .const import DOMAIN, SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)


@dataclass
class FerroliData:
    """State of every thermostat (by unique id) and boiler (by WiFi box slug)."""

    thermostats: dict[str, dict] = field(default_factory=dict)
    boilers: dict[str, dict] = field(default_factory=dict)


class FerroliCoordinator(DataUpdateCoordinator[FerroliData]):
    """Fetch the state of every thermostat and boiler."""

    def __init__(self, hass: HomeAssistant, api: FerroliApi) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN, update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS)
        )
        self.api = api
        self.thermostats: dict[str, Thermostat] = {}

    @property
    def boxes(self) -> dict[str, Thermostat]:
        """One thermostat per WiFi box (used to address the boiler behind it)."""
        return {t.box_slug: t for t in self.thermostats.values()}

    async def _async_update_data(self) -> FerroliData:
        try:
            if not self.thermostats:
                self.thermostats = {t.unique_id: t for t in await self.api.get_thermostats()}
            data = FerroliData()
            for uid, t in self.thermostats.items():
                data.thermostats[uid] = await self.api.get_thermostat_state(t)
            for slug in self.boxes:
                try:
                    data.boilers[slug] = await self.api.get_boiler_state(slug)
                except FerroliApiError as err:  # thermostat keeps working without boiler data
                    _LOGGER.debug("No boiler data for %s: %s", slug, err)
            return data
        except FerroliAuthError as err:
            raise ConfigEntryAuthFailed from err
        except (FerroliApiError, OSError) as err:
            raise UpdateFailed(str(err)) from err
