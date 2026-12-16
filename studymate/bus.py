"""MQTT bridge: one paho client in its own thread, dispatching into the asyncio loop.

Topics are exactly the ones in CONTRACT.md §3.1.
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Awaitable, Callable

import paho.mqtt.client as mqtt

from .config import Settings

log = logging.getLogger("studymate.mqtt")

BASE = "studymate/v1"
SUB_TOPICS = [
    (f"{BASE}/dev/+/status", 1),
    (f"{BASE}/dev/+/telemetry", 0),
    (f"{BASE}/dev/+/events", 1),
    (f"{BASE}/dev/+/ack", 1),
    (f"{BASE}/dev/+/vision", 0),
]

Dispatch = Callable[[str, str, dict], Awaitable[None]]


class MqttBridge:
    def __init__(self, cfg: Settings):
        self.cfg = cfg
        self.connected = False
        self.last_error: str | None = None
        self.dispatch: Dispatch | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="backend")
        if cfg.mqtt_username:
            self.client.username_pw_set(cfg.mqtt_username, cfg.mqtt_password)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=15)
        self._thread: threading.Thread | None = None

    # ---------------------------------------------------------------- life
    def start(self, loop: asyncio.AbstractEventLoop, dispatch: Dispatch) -> None:
        self.loop = loop
        self.dispatch = dispatch
        if not self.cfg.mqtt_enabled:
            log.warning("MQTT disabled by settings; REST-only mode")
            return
        self._thread = threading.Thread(target=self._run, name="mqtt", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        # connect_async + loop_forever(retry_first_connection) is the pattern that
        # survives the broker starting after us, without opening a stray socket.
        self.client.connect_async(self.cfg.mqtt_host, self.cfg.mqtt_port, keepalive=30)
        self.client.loop_forever(retry_first_connection=True)

    def stop(self) -> None:
        try:
            self.client.disconnect()
        except Exception:  # noqa: BLE001 - shutdown must never raise
            pass

    # ------------------------------------------------------------- paho cb
    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        ok = getattr(reason_code, "value", reason_code) == 0
        self.connected = ok
        if ok:
            log.info("mqtt connected to %s:%s", self.cfg.mqtt_host, self.cfg.mqtt_port)
            client.subscribe(SUB_TOPICS)
        else:
            self.last_error = f"connect refused: {reason_code}"
            log.error("mqtt connect refused: %s", reason_code)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = False
        log.warning("mqtt disconnected: %s", reason_code)

    def _on_message(self, client, userdata, msg):
        parts = msg.topic.split("/")
        # studymate / v1 / dev / {device_id} / {leaf}
        if len(parts) != 5 or parts[0] != "studymate" or parts[1] != "v1" or parts[2] != "dev":
            return
        device_id, leaf = parts[3], parts[4]
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            log.warning("bad payload on %s", msg.topic)
            return
        if self.loop and self.dispatch:
            asyncio.run_coroutine_threadsafe(self._safe_dispatch(leaf, device_id, payload), self.loop)

    async def _safe_dispatch(self, leaf: str, device_id: str, payload: dict) -> None:
        try:
            await self.dispatch(leaf, device_id, payload)  # type: ignore[misc]
        except Exception:  # noqa: BLE001 - one bad message must not kill the loop
            log.exception("dispatch failed for %s/%s", device_id, leaf)

    # ------------------------------------------------------------- publish
    def _pub(self, topic: str, payload: dict, qos: int, retain: bool) -> bool:
        if not self.cfg.mqtt_enabled:
            return False
        info = self.client.publish(topic, json.dumps(payload, ensure_ascii=False),
                                   qos=qos, retain=retain)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def publish_state(self, device_id: str, state: dict) -> bool:
        return self._pub(f"{BASE}/dev/{device_id}/state", state, 1, True)

    def publish_dash(self, student_id: str, state: dict) -> bool:
        return self._pub(f"{BASE}/dash/{student_id}/state", state, 1, True)

    def publish_cmd(self, device_id: str, cmd: dict) -> bool:
        return self._pub(f"{BASE}/dev/{device_id}/cmd", cmd, 1, False)

    def publish_member4(self, device_id: str, payload: dict) -> bool:
        """Member 4's own contract topic (studymate/{device_id}/actuators/state).

        Published alongside our v1 topic so whichever one the device firmware
        implemented, it gets the state.
        """
        return self._pub(f"studymate/{device_id}/actuators/state", payload, 1, True)
