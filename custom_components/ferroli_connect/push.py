"""Persistent MQTT connection: receive what the WiFi boxes push, and send commands.

The official app keeps one MQTT connection open and subscribes, per box, to
FROM_DEV (answers to its own commands) and DEV_REALT (status the box
broadcasts). Doing the same lets Home Assistant see changes within seconds
instead of waiting for the next poll. Polling keeps running as a fallback.
"""

from __future__ import annotations

import logging
import ssl
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .api import FerroliApi, Thermostat

_LOGGER = logging.getLogger(__name__)

RECONNECT_AFTER_AUTH_FAILURE = 60  # seconds


def _fill(template: str, box: Thermostat, client_id: str) -> str:
    return (
        template.replace("{product_code}", box.product_code)
        .replace("{produce_code}", box.product_code)
        .replace("{device_code}", box.device_code)
        .replace("{app_client_id}", client_id)
    )


class FerroliPush:
    """One paho client, run in paho's own thread; callbacks hop to the HA loop."""

    def __init__(
        self,
        api: FerroliApi,
        call_soon: Callable[..., Any],
        on_packet: Callable[[str, bytes], None],
    ) -> None:
        self._api = api
        self._call_soon = call_soon  # loop.call_soon_threadsafe
        self._on_packet = on_packet  # (device_code, payload), called in the HA loop
        self._client: Any = None
        self._client_id = ""
        self._to_dev = ""
        self._topics: dict[str, str] = {}  # topic -> device_code
        self._connected = threading.Event()
        self._auth_failed: Callable[[], None] | None = None

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def start(
        self, info: dict[str, Any], boxes: list[Thermostat], auth_failed: Callable[[], None]
    ) -> None:
        """Blocking (TLS context, socket): run in an executor."""
        import paho.mqtt.client as mqtt

        self.stop()
        token, config = info["token"], info["config"]
        topics = config.get("topic") or {}
        from_dev = (topics.get("1") or {}).get("FROM_DEV")
        realtime = (topics.get("1") or {}).get("DEV_REALT")
        self._to_dev = (topics.get("2") or {}).get("TO_DEV", "")
        if not (from_dev or realtime) or not self._to_dev:
            _LOGGER.info("MQTT topics not available, push updates disabled")
            return

        username = f"{token['user_slug']}$of${token['app_code']}"
        self._client_id = f"{int(time.time() * 1000)}_{username}"
        self._topics = {}
        for box in boxes:
            for template in (from_dev, realtime):
                if template:
                    self._topics[_fill(template, box, self._client_id)] = box.device_code
        self._auth_failed = auth_failed

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self._client_id)
        client.username_pw_set(username, token["token"])
        client.tls_set_context(ssl.create_default_context())
        client.reconnect_delay_set(min_delay=5, max_delay=300)
        client.on_connect = self._handle_connect
        client.on_disconnect = self._handle_disconnect
        client.on_message = self._handle_message
        host = config.get("domain") or config["host"]
        port = int(config.get("ssl_port") or 8883)
        client.connect_async(host, port, keepalive=60)
        client.loop_start()
        self._client = client

    def stop(self) -> None:
        client, self._client = self._client, None
        self._connected.clear()
        if client is not None:
            client.disconnect()
            client.loop_stop()

    def publish(self, box: Thermostat, payload: bytes) -> None:
        """Blocking: run in an executor. Raises if not published."""
        client = self._client
        if client is None or not self.connected:
            raise ConnectionError("MQTT push connection is down")
        topic = _fill(self._to_dev, box, self._client_id)
        _LOGGER.debug("MQTT publish %s -> %s", topic, payload.hex())
        msg = client.publish(topic, payload, qos=1)
        msg.wait_for_publish(timeout=10)
        if not msg.is_published():
            raise TimeoutError("MQTT publish timed out")

    # paho thread ---------------------------------------------------------
    def _handle_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        if reason_code.is_failure:
            _LOGGER.debug("MQTT connect refused: %s", reason_code)
            self._connected.clear()
            if self._auth_failed is not None:
                # Usually an expired MQTT token: let the owner fetch a new one.
                self._call_soon(self._auth_failed)
            return
        _LOGGER.debug("MQTT connected, subscribing to %s", list(self._topics))
        self._connected.set()
        for topic in self._topics:
            client.subscribe(topic, qos=1)

    def _handle_disconnect(self, client, userdata, flags, reason_code, properties=None) -> None:
        self._connected.clear()
        _LOGGER.debug("MQTT disconnected: %s", reason_code)

    def _handle_message(self, client, userdata, msg) -> None:
        device_code = self._topics.get(msg.topic)
        if device_code is not None:
            self._call_soon(self._on_packet, device_code, bytes(msg.payload))
