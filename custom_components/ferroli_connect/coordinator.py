"""Polling coordinator."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import FerroliApi, FerroliApiError, FerroliAuthError, Thermostat
from .const import DOMAIN, SCAN_INTERVAL_SECONDS

_LOGGER = logging.getLogger(__name__)


class FerroliCoordinator(DataUpdateCoordinator[dict[str, dict]]):
    """Fetch the state of every thermostat."""

    def __init__(self, hass: HomeAssistant, api: FerroliApi) -> None:
        super().__init__(
            hass, _LOGGER, name=DOMAIN, update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS)
        )
        self.api = api
        self.thermostats: dict[str, Thermostat] = {}

    async def _async_update_data(self) -> dict[str, dict]:
        try:
            if not self.thermostats:
                self.thermostats = {t.unique_id: t for t in await self.api.get_thermostats()}
            return {
                uid: await self.api.get_thermostat_state(t) for uid, t in self.thermostats.items()
            }
        except FerroliAuthError as err:
            raise ConfigEntryAuthFailed from err
        except (FerroliApiError, OSError) as err:
            raise UpdateFailed(str(err)) from err
