"""Polling coordinator."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import FerroliApi, FerroliApiError, FerroliAuthError, Thermostat
from .const import DOMAIN, PUSH_SCAN_INTERVAL_SECONDS, SCAN_INTERVAL_SECONDS
from .protocol import parse_boiler, parse_packet, parse_thermostat
from .push import RECONNECT_AFTER_AUTH_FAILURE, FerroliPush

_LOGGER = logging.getLogger(__name__)


@dataclass
class FerroliData:
    """State of every thermostat (by unique id) and boiler (by WiFi box slug)."""

    thermostats: dict[str, dict] = field(default_factory=dict)
    boilers: dict[str, dict] = field(default_factory=dict)


class FerroliCoordinator(DataUpdateCoordinator[FerroliData]):
    """Fetch the state of every thermostat and boiler."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: FerroliApi) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=SCAN_INTERVAL_SECONDS),
        )
        self.api = api
        self.thermostats: dict[str, Thermostat] = {}
        self.push: FerroliPush | None = None
        self._restarting = False
        # Holiday end chosen in HA before holiday mode is switched on (thermostat uid -> date)
        self.pending_holiday_end: dict[str, date] = {}
        # Home/Away assist, set up right after the coordinator
        self.presence = None

    @property
    def boxes(self) -> dict[str, Thermostat]:
        """One thermostat per WiFi box (used to address the boiler behind it)."""
        return {t.box_slug: t for t in self.thermostats.values()}

    async def _async_update_data(self) -> FerroliData:
        pushing = self.push is not None and self.push.connected
        self.update_interval = timedelta(
            seconds=PUSH_SCAN_INTERVAL_SECONDS if pushing else SCAN_INTERVAL_SECONDS
        )
        try:
            await self.api.ensure_fresh_token()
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

    # ------------------------------------------------------------ push (MQTT)
    async def async_start_push(self) -> None:
        """Open the persistent MQTT connection (best effort: polling still works)."""
        if self.push is None:
            self.push = FerroliPush(
                self.api, self.hass.loop.call_soon_threadsafe, self.handle_packet
            )
            self.api.push = self.push
        try:
            info = await self.api.mqtt_info(refresh=True)
            await self.hass.async_add_executor_job(
                self.push.start, info, list(self.boxes.values()), self._push_auth_failed
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Push updates unavailable, polling only: %s", err)

    async def async_stop_push(self) -> None:
        if self.push is not None:
            await self.hass.async_add_executor_job(self.push.stop)
        self.api.push = None
        self.push = None

    @callback
    def _push_auth_failed(self) -> None:
        if self._restarting or self.push is None:
            return
        self._restarting = True

        async def restart() -> None:
            try:
                await self.hass.async_add_executor_job(self.push.stop)
                await asyncio.sleep(RECONNECT_AFTER_AUTH_FAILURE)
                if self.push is not None:
                    await self.async_start_push()
            finally:
                self._restarting = False

        self.config_entry.async_create_background_task(
            self.hass, restart(), "ferroli_connect push restart"
        )

    @callback
    def handle_packet(self, device_code: str, payload: bytes) -> None:
        """Merge a packet pushed by a WiFi box into the current state."""
        _LOGGER.debug("MQTT from %s: %s", device_code, payload.hex())
        parsed = parse_packet(payload)
        if parsed is None or self.data is None:
            return
        kind, ident, fields = parsed
        if not fields:
            return
        if kind == "thermostat":
            for uid, t in self.thermostats.items():
                if t.device_code == device_code and t.sdid.lower() == ident:
                    old = self.data.thermostats.get(uid) or {}
                    self.data.thermostats[uid] = parse_thermostat({**old.get("raw", {}), **fields})
                    break
            else:
                return
        elif kind == "boiler":
            slug = next((s for s, b in self.boxes.items() if b.device_code == device_code), None)
            if slug is None:
                return
            old = self.data.boilers.get(slug) or {}
            self.data.boilers[slug] = parse_boiler({**old.get("raw", {}), **fields})
        else:
            return
        self.async_set_updated_data(self.data)
