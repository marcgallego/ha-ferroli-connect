"""Diagnostics download (Settings → Devices & services → Ferroli CONNECT → ⋮)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .coordinator import FerroliCoordinator

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    "token",
    "device_code",
    "box_slug",
    "sdid",
    "name",
    "0017",
    "0003",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    coordinator: FerroliCoordinator = hass.data[DOMAIN][entry.entry_id]
    data = coordinator.data
    # Keys of the state dicts are identifiers too: replace them with indexes.
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "push_connected": bool(coordinator.push and coordinator.push.connected),
        "thermostats": [
            {
                "device": async_redact_data(asdict(t), TO_REDACT),
                "state": async_redact_data(data.thermostats.get(uid, {}), TO_REDACT)
                if data
                else None,
            }
            for uid, t in coordinator.thermostats.items()
        ],
        "boilers": [
            async_redact_data(state, TO_REDACT) for state in (data.boilers.values() if data else [])
        ],
    }
