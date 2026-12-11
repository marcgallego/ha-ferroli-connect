"""Config flow: ask for the Ferroli CONNECT app credentials."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import FerroliApi, FerroliAuthError
from .const import DOMAIN

SCHEMA = vol.Schema({vol.Required(CONF_USERNAME): str, vol.Required(CONF_PASSWORD): str})
REAUTH_SCHEMA = vol.Schema({vol.Required(CONF_PASSWORD): str})


class FerroliConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def _check(self, username: str, password: str, errors: dict[str, str]) -> bool:
        api = FerroliApi(async_get_clientsession(self.hass), username, password)
        try:
            await api.login()
            thermostats = await api.get_thermostats()
        except FerroliAuthError:
            errors["base"] = "invalid_auth"
        except Exception:  # noqa: BLE001
            errors["base"] = "cannot_connect"
        else:
            if thermostats:
                return True
            errors["base"] = "no_devices"
        return False

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_USERNAME].lower())
            self._abort_if_unique_id_configured()
            if await self._check(user_input[CONF_USERNAME], user_input[CONF_PASSWORD], errors):
                return self.async_create_entry(title=user_input[CONF_USERNAME], data=user_input)
        return self.async_show_form(step_id="user", data_schema=SCHEMA, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        username = entry.data[CONF_USERNAME]
        errors: dict[str, str] = {}
        if user_input is not None and await self._check(
            username, user_input[CONF_PASSWORD], errors
        ):
            return self.async_update_reload_and_abort(
                entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
            )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"username": username},
        )
