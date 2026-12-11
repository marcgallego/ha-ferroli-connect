"""Ferroli CONNECT integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import FerroliApi
from .const import CONF_TOKEN, DOMAIN
from .coordinator import FerroliCoordinator
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.DATE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.TEXT,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    username = entry.data[CONF_USERNAME]

    def store_token(token: str) -> None:
        # The password stays only if the user chose to remember it.
        if entry.data.get(CONF_TOKEN) != token:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: token})

    api = FerroliApi(
        async_get_clientsession(hass),
        username,
        password=entry.data.get(CONF_PASSWORD),
        token=entry.data.get(CONF_TOKEN),
        on_token=store_token,
    )
    coordinator = FerroliCoordinator(hass, entry, api)
    await coordinator.async_config_entry_first_refresh()
    if api.token:
        store_token(api.token)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await coordinator.async_start_push()
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        coordinator: FerroliCoordinator = hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_stop_push()
    return unloaded
