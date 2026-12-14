"""Alerts: tell the household when something needs attention.

Each alert shows as a notification in Home Assistant, and is sent to the
phones chosen in the options. It is sent once when it starts and once when it
is over; what is active is stored, so a restart doesn't send it again.

- the boiler reports an error code;
- the heating water pressure is low;
- the thermostat battery is low;
- heating has been on for hours without the room getting warmer;
- the house got very cold (frost risk);
- no news from the boiler for a while (cloud or WiFi down).
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_NOTIFY, DOMAIN, MODE_MANUAL

_LOGGER = logging.getLogger(__name__)
STORAGE_VERSION = 1

TICK = timedelta(minutes=5)
LOW_PRESSURE = 0.8  # bar
COLD_ROOM = 10.0  # °C
NOT_WARMING_FOR = timedelta(hours=3)
NOT_WARMING_BELOW = 1.0  # °C under the target
NOT_WARMING_RISE = 0.5  # °C: less than this in NOT_WARMING_FOR is "not warming"
OFFLINE_FOR = timedelta(minutes=30)

TEXTS: dict[str, dict[str, tuple[str, str]]] = {
    "en": {
        "error": ("Boiler error", "{name} reports error code {code}. Check the boiler display."),
        "pressure": (
            "Low boiler pressure",
            "{name}: {pressure} bar. Top up the heating water to about 1.2–1.5 bar.",
        ),
        "battery": ("Thermostat battery low", "Change the batteries of {name}."),
        "not_warming": (
            "The house isn't warming up",
            "{name} has been heating for {hours} hours and it's still {room} °C (wanted "
            "{target} °C). Check the boiler, the radiators and the windows.",
        ),
        "cold": ("The house is very cold", "{name} reads {room} °C."),
        "offline": (
            "No news from the boiler",
            "Nothing from {name} for {minutes} minutes. Check the WiFi box and the internet.",
        ),
        "resolved": ("Solved", "{title}: back to normal."),
    },
    "ca": {
        "error": ("Error de la caldera", "{name} dona el codi d'error {code}. Mira la caldera."),
        "pressure": (
            "Pressió de la caldera baixa",
            "{name}: {pressure} bar. Omple l'aigua de la calefacció fins a 1,2–1,5 bar.",
        ),
        "battery": ("Pila del termòstat baixa", "Canvia les piles de {name}."),
        "not_warming": (
            "La casa no s'escalfa",
            "{name} fa {hours} hores que escalfa i encara és a {room} °C (es volia a "
            "{target} °C). Mira la caldera, els radiadors i les finestres.",
        ),
        "cold": ("La casa està molt freda", "{name} marca {room} °C."),
        "offline": (
            "No arriben dades de la caldera",
            "Fa {minutes} minuts que no arriba res de {name}. Mira el box WiFi i internet.",
        ),
        "resolved": ("Resolt", "{title}: tot torna a estar bé."),
    },
}


class AlertManager:
    """Work out which alerts are on, and tell people when that changes."""

    def __init__(self, hass: HomeAssistant, coordinator, options: dict[str, Any]) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self.targets: list[str] = list(options.get(CONF_NOTIFY) or [])
        entry_id = coordinator.config_entry.entry_id
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.alerts")
        self.active: dict[str, dict[str, Any]] = {}  # alert id -> {"kind": ..., params}
        self._warming: dict[str, tuple[datetime, float]] = {}  # uid -> since, room then
        self._offline_since: datetime | None = None
        self._unsubs: list[CALLBACK_TYPE] = []

    async def async_start(self) -> None:
        self.active = (await self._store.async_load() or {}).get("active", {})
        self._unsubs += [
            self.coordinator.async_add_listener(self._update),
            async_track_time_interval(self.hass, self._tick, TICK),
        ]
        await self.async_check()

    @callback
    def async_stop(self) -> None:
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()

    @callback
    def _update(self) -> None:
        self.hass.async_create_task(self.async_check())

    @callback
    def _tick(self, _now) -> None:
        self.hass.async_create_task(self.async_check())

    # -------------------------------------------------------------- checks
    def _texts(self) -> dict[str, tuple[str, str]]:
        return TEXTS.get((self.hass.config.language or "en").split("-")[0], TEXTS["en"])

    def wanted(self) -> dict[str, dict[str, Any]]:
        now = dt_util.utcnow()
        data = self.coordinator.data
        alerts: dict[str, dict[str, Any]] = {}

        if self.coordinator.last_update_success or data is None:
            self._offline_since = None
        elif self._offline_since is None:
            self._offline_since = now
        if self._offline_since is not None and now - self._offline_since >= OFFLINE_FOR:
            name = ", ".join(t.name for t in self.coordinator.thermostats.values()) or "Ferroli"
            minutes = int((now - self._offline_since).total_seconds() // 60)
            alerts["offline"] = {"kind": "offline", "name": name, "minutes": minutes}
        if data is None:
            return alerts

        for slug, box in self.coordinator.boxes.items():
            boiler = data.boilers.get(slug) or {}
            if boiler.get("error_code"):
                alerts[f"error_{slug}"] = {
                    "kind": "error",
                    "name": box.name,
                    "code": boiler["error_code"],
                }
            pressure = boiler.get("pressure")
            if pressure is not None and 0 < pressure < LOW_PRESSURE:
                alerts[f"pressure_{slug}"] = {
                    "kind": "pressure",
                    "name": box.name,
                    "pressure": pressure,
                }

        for uid, t in self.coordinator.thermostats.items():
            state = data.thermostats.get(uid) or {}
            if state.get("low_battery"):
                alerts[f"battery_{uid}"] = {"kind": "battery", "name": t.name}
            room = state.get("current_temp")
            if room is not None and room < COLD_ROOM:
                alerts[f"cold_{uid}"] = {"kind": "cold", "name": t.name, "room": room}
            if (alert := self._not_warming(uid, t.name, state, room, now)) is not None:
                alerts[f"not_warming_{uid}"] = alert
        return alerts

    def _not_warming(self, uid, name, state, room, now) -> dict[str, Any] | None:
        target = self._target(uid, state)
        struggling = (
            state.get("heating")
            and room is not None
            and target is not None
            and room <= target - NOT_WARMING_BELOW
        )
        if not struggling:
            self._warming.pop(uid, None)
            return None
        since, start = self._warming.setdefault(uid, (now, room))
        if now - since < NOT_WARMING_FOR:
            return None
        if room - start >= NOT_WARMING_RISE:
            self._warming[uid] = (now, room)  # it is getting there, slowly: start again
            return None
        hours = round((now - since).total_seconds() / 3600, 1)
        return {"kind": "not_warming", "name": name, "hours": hours, "room": room, "target": target}

    def _target(self, uid: str, state: dict) -> float | None:
        if state.get("mode") == MODE_MANUAL:
            new = self.coordinator.thermostats[uid].new_firmware
            return state.get("manual_temp" if new else "comfort_temp")
        return state.get("target_temp")

    # -------------------------------------------------------------- telling
    async def async_check(self) -> None:
        wanted = self.wanted()
        changed = False
        for alert_id in [a for a in self.active if a not in wanted]:
            await self._resolved(alert_id, self.active.pop(alert_id))
            changed = True
        for alert_id, alert in wanted.items():
            if alert_id not in self.active:
                self.active[alert_id] = alert
                await self._raise(alert_id, alert)
                changed = True
        if changed:
            await self._store.async_save({"active": self.active})

    def _message(self, alert: dict[str, Any]) -> tuple[str, str]:
        title, message = self._texts()[alert["kind"]]
        return title, message.format(**alert)

    async def _raise(self, alert_id: str, alert: dict[str, Any]) -> None:
        title, message = self._message(alert)
        _LOGGER.warning("%s: %s", title, message)
        persistent_notification.async_create(
            self.hass, message, title=title, notification_id=f"{DOMAIN}_{alert_id}"
        )
        await self._send(title, message, alert_id)

    async def _resolved(self, alert_id: str, alert: dict[str, Any]) -> None:
        persistent_notification.async_dismiss(self.hass, f"{DOMAIN}_{alert_id}")
        if alert.get("kind") not in self._texts():
            return
        title, _ = self._message(alert)
        done_title, done = self._texts()["resolved"]
        await self._send(done_title, done.format(title=title), alert_id)

    async def _send(self, title: str, message: str, alert_id: str) -> None:
        for target in self.targets:
            service = target.removeprefix("notify.")
            if not self.hass.services.has_service("notify", service):
                _LOGGER.warning("Notify service %s not found", target)
                continue
            try:
                await self.hass.services.async_call(
                    "notify",
                    service,
                    {"title": title, "message": message, "data": {"tag": f"ferroli_{alert_id}"}},
                    blocking=True,
                )
            except Exception:
                _LOGGER.exception("Could not send the alert to %s", target)
