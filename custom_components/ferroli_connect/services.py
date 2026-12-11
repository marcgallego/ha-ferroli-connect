"""Integration services (registered once, dispatched to climate entities)."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.core import HomeAssistant, SupportsResponse, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_platform_entity_service

from .const import DOMAIN
from .schedule import DAYS

SERVICE_SET_SCHEDULE = "set_schedule"
SERVICE_GET_SCHEDULE = "get_schedule"
SERVICE_SET_HOLIDAY = "set_holiday"


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_SCHEDULE,
        entity_domain=CLIMATE_DOMAIN,
        schema={
            vol.Required("days"): vol.All(cv.ensure_list, [vol.In(DAYS)]),
            vol.Required("schedule"): cv.string,
        },
        func="async_set_schedule",
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_GET_SCHEDULE,
        entity_domain=CLIMATE_DOMAIN,
        schema=None,
        func="async_get_schedule",
        supports_response=SupportsResponse.ONLY,
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_SET_HOLIDAY,
        entity_domain=CLIMATE_DOMAIN,
        schema={vol.Required("end_date"): cv.date},
        func="async_set_holiday",
    )
