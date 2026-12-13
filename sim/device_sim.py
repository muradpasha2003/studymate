#!/usr/bin/env python3
"""ESP32 simulator — the reference firmware behaviour, in Python.

It speaks exactly the MQTT in CONTRACT.md §3, so if the demo works here it works
on the board. Use it while the hardware does not exist yet, and as the checklist
for Member 1's firmware.

    python sim/device_sim.py --device-id esp32-a1b2c3 --broker 127.0.0.1
"""
from __future__ import annotations

import argparse
import json
import random
import signal
import sys
import time
from datetime import datetime, timedelta, timezone

import paho.mqtt.client as mqtt

BASE = "studymate/v1"
CLIP_NAMES = {"start_01": "starting", "nudge_01": "nudge chime",
              "alarm_01": "alarm", "break_01": "break reminder", "end_01": "session done"}


def iso(dt: datetime | None = None) -> str:
    return (dt or datetime.now(timezone.utc)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


class Device:
    def __init__(self, args):
        self.args = args
        self.dev = args.device_id
        self.last_state: dict | None = None
        self.boot = time.time()
        self.quiet = args.quiet
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=self.dev)
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message
        self.client.will_set(
            f"{BASE}/dev/{self.dev}/status",
            json.dumps({"v": 1, "online": False, "ts": None, "reason": "lwt"}), qos=1, retain=True)

    # ---------------------------------------------------------------- mqtt
    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "value", reason_code) != 0:
            self.say(f"connect refused: {reason_code}")
            return
        self.say(f"connected to {self.args.broker}:{self.args.port} as {self.dev}")
        client.subscribe([(f"{BASE}/dev/{self.dev}/state", 1),
                          (f"{BASE}/dev/{self.dev}/cmd", 1)])
        client.publish(f"{BASE}/dev/{self.dev}/status", json.dumps({
            "v": 1, "online": True, "ts": iso(), "firmware": "sim-1.0.0",
            "ip": "127.0.0.1", "rssi": -55}), qos=1, retain=True)

    def on_message(self, client, userdata, msg):
        try:
            payload = json.loads(msg.payload)
        except ValueError:
            return
        if msg.topic.endswith("/state"):
            self.apply_state(payload)
        elif msg.topic.endswith("/cmd"):
            self.run_command(payload)

    # -------------------------------------------------------------- output
    def say(self, text: str) -> None:
        if not self.quiet:
            print(f"[device {datetime.now().strftime('%H:%M:%S')}] {text}", flush=True)

    def apply_state(self, st: dict) -> None:
        prev = self.last_state
        self.last_state = st
        if prev is None:
            self.say(f"state <- session={st.get('session_status')} student={st.get('student_state')}")
            return
        changed = [(k, prev.get(k), st.get(k)) for k in ("session_status", "student_state")
                   if prev.get(k) != st.get(k)]
        led, eyes, alert = st.get("led", {}), st.get("eyes", {}), st.get("alert", {})
        if changed or prev.get("alert") != alert:
            bits = " ".join(f"{k}:{a}->{b}" for k, a, b in changed)
            self.say(f"state <- {bits or 'alert change'} | LED {led.get('color')} "
                     f"{led.get('effect')} | eyes {eyes.get('expression')} | "
                     f"alert {alert.get('level')} {alert.get('reason') or ''}".rstrip())
            if st.get("message"):
                self.say(f"   LCD: {st['message']}")

    def run_command(self, cmd: dict) -> None:
        cid, ctype, params = cmd.get("id"), cmd.get("type"), cmd.get("params") or {}
        expires = cmd.get("expires_at")
        expired = bool(expires) and parse(expires) < datetime.now(timezone.utc)
        error = None
        if expired:
            error = "expired"
        elif ctype == "sound.play":
            clip = params.get("clip")
            self.say(f"cmd sound.play -> 🔊 {CLIP_NAMES.get(clip, clip)} (vol {params.get('volume')})")
        elif ctype == "led.set":
            self.say(f"cmd led.set -> {params.get('color')} {params.get('effect')} "
                     f"{params.get('brightness')}%")
        elif ctype == "eyes.set":
            self.say(f"cmd eyes.set -> 👀 {params.get('expression')}")
        elif ctype == "display.message":
            self.say(f"cmd display.message -> '{params.get('text')}'")
        elif ctype in ("session.start", "session.end", "alert.stop", "device.reboot"):
            self.say(f"cmd {ctype} {params or ''}".rstrip())
        else:
            self.say(f"cmd {ctype} (unknown type)")
            error = "unknown_type"
        self.client.publish(f"{BASE}/dev/{self.dev}/ack", json.dumps({
            "v": 1, "command_id": cid, "status": "ok" if not error else "error",
            "error": error, "ts": iso()}), qos=1)

    # ------------------------------------------------------------ telemetry
    def telemetry_loop(self):
        n = 0
        while True:
            n += 1
            motion = random.random() < self.args.motion_ratio
            payload = {"v": 1, "ts": iso(), "motion": motion,
                       "light_lux": random.randint(180, 480),
                       "button": None, "uptime_s": int(time.time() - self.boot)}
            self.client.publish(f"{BASE}/dev/{self.dev}/telemetry", json.dumps(payload), qos=0)
            if self.args.button_every and n % self.args.button_every == 0:
                self.press_button()
            time.sleep(self.args.interval)

    def press_button(self) -> None:
        self.client.publish(f"{BASE}/dev/{self.dev}/events", json.dumps({
            "v": 1, "id": f"evt_sim_{int(time.time()*1000)}", "ts": iso(),
            "type": "button.press", "data": {"button": "short"}}), qos=1)
        self.say("button pressed (short) -> events")


def main() -> int:
    ap = argparse.ArgumentParser(description="Study Mate device simulator")
    ap.add_argument("--device-id", default="esp32-a1b2c3")
    ap.add_argument("--broker", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--interval", type=float, default=1.0, help="telemetry period, seconds")
    ap.add_argument("--motion-ratio", type=float, default=0.85)
    ap.add_argument("--button-every", type=int, default=0, help="0 = never press the button")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    dev = Device(args)
    for attempt in range(1, 6):
        try:
            dev.client.connect(args.broker, args.port, keepalive=30)
            break
        except OSError as exc:
            if attempt == 5:
                print(f"cannot reach broker {args.broker}:{args.port}: {exc}", file=sys.stderr)
                return 2
            print(f"broker not up yet ({exc}), retry {attempt}/4", file=sys.stderr)
            time.sleep(2)

    def bye(*_):
        dev.client.publish(f"{BASE}/dev/{dev.dev}/status",
                           json.dumps({"v": 1, "online": False, "ts": iso(),
                                       "reason": "shutdown"}), qos=1, retain=True)
        dev.client.disconnect()
        sys.exit(0)

    signal.signal(signal.SIGINT, bye)
    signal.signal(signal.SIGTERM, bye)
    dev.client.loop_start()
    try:
        dev.telemetry_loop()
    finally:
        dev.client.loop_stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
