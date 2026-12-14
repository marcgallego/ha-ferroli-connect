"""Config flow: ask for the Ferroli CONNECT app credentials."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, UnitOfTemperature, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import FerroliApi, FerroliAuthError
from .const import (
    CONF_AWAY_DELAY,
    CONF_NIGHT_TEMP,
    CONF_NOTIFY,
    CONF_OUTSIDE,
    CONF_PRESENCE,
    CONF_SCHEDULE,
    CONF_SLEEP,
    CONF_SLEEP_AFTER,
    CONF_TOKEN,
    CONF_WATER_AUTO,
    CONF_WATER_MAX,
    CONF_WATER_MIN,
    DEFAULT_AWAY_DELAY,
    DEFAULT_NIGHT_TEMP,
    DEFAULT_SLEEP_AFTER,
    DEFAULT_WATER_MAX,
    DEFAULT_WATER_MIN,
    DOMAIN,
)

CONF_REMEMBER = "remember_password"
SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_REMEMBER, default=False): bool,
    }
)
REAUTH_SCHEMA = vol.Schema(
    {vol.Required(CONF_PASSWORD): str, vol.Optional(CONF_REMEMBER, default=False): bool}
)


def _entry_data(username: str, token: str, user_input: dict[str, Any]) -> dict[str, Any]:
    """Always the token (renewed automatically); the password only if asked to remember it."""
    data = {CONF_USERNAME: username, CONF_TOKEN: token}
    if user_input.get(CONF_REMEMBER):
        data[CONF_PASSWORD] = user_input[CONF_PASSWORD]
    return data


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_SCHEDULE): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="schedule")
        ),
        vol.Optional(CONF_OUTSIDE): selector.EntitySelector(
            selector.EntitySelectorConfig(domain=["weather", "sensor"])
        ),
        vol.Optional(CONF_PRESENCE, default=[]): selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain=["person", "device_tracker", "binary_sensor"], multiple=True
            )
        ),
        vol.Optional(CONF_SLEEP, default=[]): selector.EntitySelector(
            selector.EntitySelectorConfig(
                domain=["binary_sensor", "sensor", "input_boolean", "switch"], multiple=True
            )
        ),
        vol.Required(CONF_SLEEP_AFTER, default=DEFAULT_SLEEP_AFTER): selector.TimeSelector(),
        vol.Required(CONF_NIGHT_TEMP, default=DEFAULT_NIGHT_TEMP): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=5,
                max=25,
                step=0.5,
                unit_of_measurement=UnitOfTemperature.CELSIUS,
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_WATER_AUTO, default=False): selector.BooleanSelector(),
        vol.Required(CONF_WATER_MIN, default=DEFAULT_WATER_MIN): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=25,
                max=80,
                step=1,
                unit_of_measurement=UnitOfTemperature.CELSIUS,
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_WATER_MAX, default=DEFAULT_WATER_MAX): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=30,
                max=85,
                step=1,
                unit_of_measurement=UnitOfTemperature.CELSIUS,
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
        vol.Required(CONF_AWAY_DELAY, default=DEFAULT_AWAY_DELAY): selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=0,
                max=120,
                step=1,
                unit_of_measurement=UnitOfTime.MINUTES,
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
    }
)


# Phone sensors from the Home Assistant app that mean "gone to sleep" (or airplane mode).
SLEEP_SENSOR_ENDINGS = ("_focus", "_do_not_disturb_sensor", "_do_not_disturb", "_airplane_mode")


def suggested_options(hass) -> dict[str, Any]:
    """What can be filled in already: everyone, the weather forecast, the phones' sleep modes."""
    suggested: dict[str, Any] = {}
    if people := sorted(hass.states.async_entity_ids("person")):
        suggested[CONF_PRESENCE] = people
    weather = sorted(hass.states.async_entity_ids("weather"))
    if weather:
        suggested[CONF_OUTSIDE] = (
            "weather.forecast_home" if "weather.forecast_home" in weather else weather[0]
        )
    sleep = sorted(
        entry.entity_id
        for entry in er.async_get(hass).entities.values()
        if entry.platform == "mobile_app"
        and entry.domain in ("binary_sensor", "sensor")
        and entry.disabled_by is None
        and entry.entity_id.endswith(SLEEP_SENSOR_ENDINGS)
    )
    if sleep:
        suggested[CONF_SLEEP] = sleep
    if phones := [s for s in _notify_services(hass) if s.startswith("notify.mobile_app_")]:
        suggested[CONF_NOTIFY] = phones
    return suggested


def _notify_services(hass) -> list[str]:
    return sorted(f"notify.{name}" for name in hass.services.async_services_for_domain("notify"))


def options_schema(hass) -> vol.Schema:
    """The options, with the notify services there are now to choose from."""
    return OPTIONS_SCHEMA.extend(
        {
            vol.Optional(CONF_NOTIFY, default=[]): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=_notify_services(hass),
                    multiple=True,
                    custom_value=True,
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
        }
    )


class FerroliOptionsFlow(OptionsFlow):
    """Schedule, presence and sleep: pre-filled with what was found, to check and save."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        # Only suggest what was never set, so a field left empty on purpose stays empty.
        values = {**suggested_options(self.hass), **self.config_entry.options}
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(options_schema(self.hass), values),
        )


class FerroliConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> FerroliOptionsFlow:
        return FerroliOptionsFlow()

    async def _check(self, username: str, password: str, errors: dict[str, str]) -> str | None:
        """Log in and return the token (only the token is stored, not the password)."""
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
                return api.token
            errors["base"] = "no_devices"
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            await self.async_set_unique_id(user_input[CONF_USERNAME].lower())
            self._abort_if_unique_id_configured()
            username = user_input[CONF_USERNAME]
            if token := await self._check(username, user_input[CONF_PASSWORD], errors):
                return self.async_create_entry(
                    title=username, data=_entry_data(username, token, user_input)
                )
        return self.async_show_form(step_id="user", data_schema=SCHEMA, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        username = entry.data[CONF_USERNAME]
        errors: dict[str, str] = {}
        if user_input is not None and (
            token := await self._check(username, user_input[CONF_PASSWORD], errors)
        ):
            return self.async_update_reload_and_abort(
                entry, data=_entry_data(username, token, user_input)
            )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                REAUTH_SCHEMA, {CONF_REMEMBER: CONF_PASSWORD in entry.data}
            ),
            errors=errors,
            description_placeholders={"username": username},
        )
