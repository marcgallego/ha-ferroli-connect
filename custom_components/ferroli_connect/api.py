"""Client for the Topband cloud used by the Ferroli CONNECT app."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp

from .const import (
    APP_PREFIX,
    APP_SLUG,
    BASE_URL,
    MIN_SEND_INTERVAL,
    NEW_WIFI_VERSION,
    TOKEN_REFRESH_MARGIN,
)
from .protocol import parse_boiler, parse_thermostat

if TYPE_CHECKING:
    from .push import FerroliPush

_LOGGER = logging.getLogger(__name__)


class FerroliAuthError(Exception):
    """Invalid credentials."""


class FerroliApiError(Exception):
    """Any other API failure."""


@dataclass
class Thermostat:
    """A thermostat (child device) behind a WiFi box."""

    product_code: str
    device_code: str  # WiFi box code
    box_slug: str
    sdid: str
    name: str
    version: str | None
    online: bool

    @property
    def unique_id(self) -> str:
        return f"{self.device_code}_{self.sdid}"

    @property
    def new_firmware(self) -> bool:
        try:
            return int(self.version or "0", 16) >= NEW_WIFI_VERSION
        except ValueError:
            return False


class FerroliApi:
    """Talks HTTP for reading state and MQTT for sending commands."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        username: str,
        password: str | None = None,
        token: str | None = None,
        on_token: Callable[[str], None] | None = None,
    ) -> None:
        """Log in with the password, or reuse a stored token (refreshed automatically).

        on_token is called with every new token, so the owner can store it.
        """
        self._session = session
        self._username = username
        self._password = password
        self._token: str | None = token
        self._on_token = on_token
        self._mqtt: dict[str, Any] | None = None
        self._user_slug: str | None = None
        self._send_lock = asyncio.Lock()
        self._last_send = 0.0
        self.push: FerroliPush | None = None

    # ------------------------------------------------------------------ HTTP
    @property
    def _auth(self) -> str:
        return f"JWT {self._token}"

    @property
    def token(self) -> str | None:
        return self._token

    def _set_token(self, token: str) -> None:
        self._token = token
        self._mqtt = None
        if self._on_token is not None:
            self._on_token(token)

    async def login(self) -> None:
        if not self._password:
            # Only a token was stored and the cloud rejected it: a new password is needed.
            raise FerroliAuthError("token expired")
        async with self._session.post(
            BASE_URL + "api/token",
            headers={"APPSLUG": APP_SLUG},
            data={"username": self._username, "password": self._password},
        ) as resp:
            body = await resp.json(content_type=None)
            if resp.status in (400, 401, 403):
                raise FerroliAuthError(body)
            if resp.status >= 300 or "token" not in body:
                raise FerroliApiError(f"Login failed ({resp.status}): {body}")
        self._set_token(body["token"])

    async def ensure_fresh_token(self) -> None:
        """Renew the token when it has less than TOKEN_REFRESH_MARGIN left.

        Tokens last 30 days and the refresh endpoint hands out a new 30-day one
        (checked on a real account), so a stored token never has to expire.
        """
        if self._token is None:
            await self.login()
            return
        exp = _token_expiry(self._token)
        if exp is None or exp - time.time() > TOKEN_REFRESH_MARGIN:
            return
        async with self._session.post(
            BASE_URL + "api/token/refashion",
            headers={"APPSLUG": APP_SLUG},
            data={"token": self._token},
        ) as resp:
            body = await resp.json(content_type=None)
            if resp.status in (400, 401, 403):
                if exp > time.time():
                    _LOGGER.warning("Token refresh refused (%s), will retry later", resp.status)
                    return
                await self.login()  # raises FerroliAuthError without a password
                return
            if resp.status >= 300 or "token" not in body:
                raise FerroliApiError(f"Token refresh failed ({resp.status}): {body}")
        self._set_token(body["token"])

    async def _get(self, path: str, params: dict | None = None, retry: bool = True) -> Any:
        if self._token is None:
            await self.login()
        async with self._session.get(
            BASE_URL + path,
            headers={"Authorization": self._auth, "APPSLUG": APP_SLUG},
            params=params,
        ) as resp:
            if resp.status == 401 and retry:
                await self.login()
                return await self._get(path, params, retry=False)
            if resp.status == 401:
                raise FerroliAuthError(f"GET {path} -> 401")
            if resp.status >= 300:
                raise FerroliApiError(f"GET {path} -> {resp.status}: {await resp.text()}")
            return await resp.json(content_type=None)

    async def mqtt_info(self, refresh: bool = False) -> dict[str, Any]:
        if refresh:
            self._mqtt = None
        return await self._mqtt_info()

    async def _mqtt_info(self) -> dict[str, Any]:
        if self._mqtt is None:
            params = {"app_slug": APP_SLUG}
            token = await self._get("api/mqtt/token", params)
            config = await self._get("api/mqtt/app", params)
            self._mqtt = {"token": token, "config": config}
            self._user_slug = token["user_slug"]
        return self._mqtt

    async def get_thermostats(self) -> list[Thermostat]:
        await self._mqtt_info()
        data = await self._get(
            f"api/users/{self._user_slug}/devices",
            {"page_size": "50", "page": "1", "app_slug": APP_SLUG},
        )
        result: list[Thermostat] = []
        for box in data.get("results", []):
            for child in box.get("child_devices") or []:
                if not child.get("sdid"):
                    continue
                result.append(
                    Thermostat(
                        product_code=box["product_code"],
                        device_code=box["device_code"],
                        box_slug=box["slug"],
                        sdid=child["sdid"],
                        name=child.get("name") or box.get("name") or "Ferroli",
                        version=child.get("version"),
                        online=bool(child.get("online", box.get("online"))),
                    )
                )
        return result

    async def get_thermostat_state(self, thermostat: Thermostat) -> dict:
        raw = await self._get(
            f"{APP_PREFIX}/thermostat_points/{thermostat.device_code}/{thermostat.sdid}"
        )
        return parse_thermostat(raw or {})

    async def get_boiler_state(self, box_slug: str) -> dict:
        raw = await self._get(f"{APP_PREFIX}/boiler_points/{box_slug}")
        return parse_boiler(raw or {})

    # ------------------------------------------------------------------ MQTT
    async def send(self, thermostat: Thermostat, payload: bytes) -> None:
        """Publish a binary command to the WiFi box.

        The box drops a packet that arrives too soon after the previous one
        (seen on a real device: the second of two back-to-back commands is
        lost), so commands are serialised and spaced by MIN_SEND_INTERVAL.
        """
        async with self._send_lock:
            loop = asyncio.get_running_loop()
            wait = self._last_send + MIN_SEND_INTERVAL - loop.time()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                for attempt in range(2):
                    push = self.push
                    try:
                        if attempt == 0 and push is not None and push.connected:
                            await loop.run_in_executor(None, push.publish, thermostat, payload)
                        else:
                            info = await self._mqtt_info()
                            await loop.run_in_executor(None, _publish, info, thermostat, payload)
                        return
                    except Exception as err:
                        # Token may have expired, or the broker timed out (seen in
                        # practice): fetch fresh MQTT credentials and retry once.
                        self._mqtt = None
                        if attempt:
                            raise
                        _LOGGER.debug("MQTT publish failed (%r), retrying", err)
                        await asyncio.sleep(2)
            finally:
                self._last_send = loop.time()


def _token_expiry(token: str) -> float | None:
    """'exp' claim of the JWT (not verified: only used to know when to renew)."""
    try:
        body = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return float(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def _publish(info: dict[str, Any], thermostat: Thermostat, payload: bytes) -> None:
    import paho.mqtt.client as mqtt  # imported lazily, blocking lib

    token = info["token"]
    config = info["config"]
    username = f"{token['user_slug']}$of${token['app_code']}"
    client_id = f"{int(time.time() * 1000)}_{username}"
    topic = (
        config["topic"]["2"]["TO_DEV"]
        .replace("{product_code}", thermostat.product_code)
        .replace("{device_code}", thermostat.device_code)
        .replace("{app_client_id}", client_id)
    )

    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    except AttributeError:  # paho-mqtt < 2
        client = mqtt.Client(client_id=client_id)
    client.username_pw_set(username, token["token"])
    client.tls_set_context(ssl.create_default_context())

    host = config.get("domain") or config["host"]
    port = int(config.get("ssl_port") or 8883)
    _LOGGER.debug("MQTT %s:%s publish %s -> %s", host, port, topic, payload.hex())
    if client.connect(host, port, keepalive=30) != 0:
        raise FerroliApiError("MQTT connect failed")
    client.loop_start()
    try:
        msg = client.publish(topic, payload, qos=1)
        msg.wait_for_publish(timeout=10)
        if not msg.is_published():
            raise FerroliApiError("MQTT publish timed out")
    finally:
        client.disconnect()
        client.loop_stop()
