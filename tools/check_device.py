#!/usr/bin/env python3
"""Contract conformance check for the real ESP32 (or the simulator).

Run this the moment the board is in your hands. It talks to the broker directly,
so it works with or without the backend running, and it tells you in one screen
which part of CONTRACT.md the firmware does not honour yet.

    python tools/check_device.py --broker 192.168.1.10
    python tools/check_device.py --broker 192.168.1.10 --device-id esp32-a1b2c3
    python tools/check_device.py --broker 127.0.0.1 --api http://127.0.0.1:8080

Exit code 0 = every required check passed.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone

import paho.mqtt.client as mqtt

BASE = "studymate/v1"
REQUIRED_STATUS = ("online",)
REQUIRED_TELEMETRY = ("ts", "motion")


def iso(dt: datetime | None = None) -> str:
    return (dt or datetime.now(timezone.utc)).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_ts(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class Checker:
    def __init__(self, args):
        self.args = args
        self.results: list[tuple[bool, str, str]] = []
        self.status: dict[str, dict] = {}
        self.telemetry: dict[str, list[dict]] = {}
        self.events: list[dict] = []
        self.acks: dict[str, dict] = {}
        self.connected = False
        self.error = ""
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=f"studymate-check-{int(time.time())}")
        self.client.on_connect = self.on_connect
        self.client.on_message = self.on_message

    # ------------------------------------------------------------------ mqtt
    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "value", reason_code) == 0:
            self.connected = True
            client.subscribe([(f"{BASE}/dev/+/status", 1), (f"{BASE}/dev/+/telemetry", 0),
                              (f"{BASE}/dev/+/events", 1), (f"{BASE}/dev/+/ack", 1)])
        else:
            self.error = f"connect refused: {reason_code}"

    def on_message(self, client, userdata, msg):
        parts = msg.topic.split("/")
        if len(parts) != 5:
            return
        device_id, leaf = parts[3], parts[4]
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            payload = {"__bad_json__": msg.payload[:80].decode("utf-8", "replace")}
        if self.args.device_id and device_id != self.args.device_id:
            return
        if leaf == "status":
            self.status[device_id] = payload
        elif leaf == "telemetry":
            self.telemetry.setdefault(device_id, []).append(payload)
        elif leaf == "events":
            self.events.append({"device_id": device_id, **payload})
        elif leaf == "ack" and payload.get("command_id"):
            self.acks[payload["command_id"]] = payload

    # --------------------------------------------------------------- checks
    def check(self, ok: bool, label: str, detail: str = "") -> None:
        self.results.append((ok, label, detail))
        mark = "PASS" if ok else "FAIL"
        print(f"  [{mark}] {label}" + (f" — {detail}" if detail else ""), flush=True)

    def info(self, label: str, detail: str = "") -> None:
        print(f"  [ .. ] {label}" + (f" — {detail}" if detail else ""), flush=True)

    def run(self) -> int:
        print(f"\nStudy Mate — device conformance check against CONTRACT.md v1.0")
        print(f"broker {self.args.broker}:{self.args.port}, waiting {self.args.wait}s\n")
        try:
            self.client.connect(self.args.broker, self.args.port, keepalive=20)
        except OSError as exc:
            print(f"  [FAIL] broker not reachable at {self.args.broker}:{self.args.port} — {exc}")
            return 2
        self.client.loop_start()
        # listen for the whole window: telemetry is judged on the frame count and the gaps
        time.sleep(self.args.wait)

        self.check(self.connected, "broker connection")
        devices = sorted(set(self.status) | set(self.telemetry))
        self.check(bool(devices), "a device is publishing on the contract topics",
                   ", ".join(devices) if devices else "nothing heard on studymate/v1/dev/+/...")
        if not devices:
            self.summary()
            self.client.loop_stop()
            return 1
        device_id = self.args.device_id or devices[0]
        if len(devices) > 1:
            self.info("several devices seen", ", ".join(devices))

        self.check_status(device_id)
        self.check_telemetry(device_id)
        self.check_events(device_id)
        if not self.args.no_command:
            self.check_command(device_id)
        if self.args.api:
            self.check_backend(device_id)

        self.summary()
        self.client.loop_stop()
        return 0 if all(r[0] for r in self.results) else 1

    def check_status(self, device_id: str) -> None:
        st = self.status.get(device_id)
        if not st:
            self.check(False, "status topic (retained)",
                       f"no message on {BASE}/dev/{device_id}/status — publish one on boot")
            return
        bad = [k for k in REQUIRED_STATUS if k not in st]
        self.check(not bad and st.get("online") is True,
                   "status payload is online and valid",
                   "missing " + ",".join(bad) if bad else f"firmware={st.get('firmware')!r}")

    def check_telemetry(self, device_id: str) -> None:
        frames = self.telemetry.get(device_id, [])
        if not frames:
            self.check(False, "telemetry topic",
                       f"no message on {BASE}/dev/{device_id}/telemetry in {self.args.wait}s")
            return
        self.check(len(frames) >= 3, "telemetry is streaming at ~1 Hz",
                   f"{len(frames)} frame(s) in the window")
        last = frames[-1]
        missing = [k for k in REQUIRED_TELEMETRY if k not in last]
        self.check(not missing, "telemetry has the required fields",
                   "missing " + ",".join(missing) if missing else "ts + motion present")
        ts = parse_ts(last.get("ts"))
        self.check(ts is not None, "telemetry ts is ISO-8601 UTC",
                   str(last.get("ts"))[:32])
        if ts:
            skew = abs((datetime.now(timezone.utc) - ts).total_seconds())
            self.check(skew < 300, "device clock is close to now",
                       f"{int(skew)}s off" + (" (set SNTP on the ESP32)" if skew >= 300 else ""))
        self.check(isinstance(last.get("motion"), bool), "motion is a JSON boolean",
                   repr(last.get("motion")))
        stamps = [parse_ts(f.get("ts")) for f in frames if parse_ts(f.get("ts"))]
        if len(stamps) >= 3:
            gaps = [(b - a).total_seconds() for a, b in zip(stamps, stamps[1:])]
            self.check(max(gaps) <= 3.0, "no telemetry gap over 3 s",
                       f"max gap {max(gaps):.1f}s")

    def check_events(self, device_id: str) -> None:
        if self.events:
            self.info("events topic", f"{len(self.events)} message(s), e.g. {self.events[-1].get('type')}")
        else:
            self.info("events topic", "nothing yet (only fires on button / voice / alert ack)")

    def check_command(self, device_id: str) -> None:
        cid = f"chk_{int(time.time() * 1000)}"
        created = datetime.now(timezone.utc)
        payload = {"v": 1, "id": cid, "ts": iso(created), "type": "display.message",
                   "params": {"text": "فحص الاتصال", "seconds": 3},
                   "expires_at": iso(created + timedelta(seconds=30))}
        self.client.publish(f"{BASE}/dev/{device_id}/cmd", json.dumps(payload, ensure_ascii=False),
                            qos=1)
        end = time.time() + self.args.ack_wait
        while time.time() < end and cid not in self.acks:
            time.sleep(0.1)
        ack = self.acks.get(cid)
        if not ack:
            self.check(False, "device acknowledges a command (cmd -> ack)",
                       f"no ack on {BASE}/dev/{device_id}/ack within {self.args.ack_wait}s")
            return
        latency = (datetime.now(timezone.utc) - created).total_seconds()
        self.check(ack.get("status") == "ok", "device acknowledges a command (cmd -> ack)",
                   f"{ack.get('status')} in {latency * 1000:.0f} ms")
        self.check("ts" in ack and parse_ts(ack.get("ts")) is not None,
                   "ack carries command_id + ts", f"command_id={ack.get('command_id')}")

    def check_backend(self, device_id: str) -> None:
        try:
            import httpx
        except ImportError:
            self.info("backend check skipped", "httpx not installed")
            return
        try:
            health = httpx.get(f"{self.args.api}/health", timeout=3).json()
            self.check(health.get("status") == "ok", "backend is up",
                       f"mqtt connected={health.get('mqtt', {}).get('connected')}")
            devices = httpx.get(f"{self.args.api}/api/v1/devices", timeout=3).json()
            mine = [d for d in devices if d["id"] == device_id]
            self.check(bool(mine) and mine[0]["online"], "backend sees this device online",
                       f"registered={bool(mine)}, online={mine[0]['online'] if mine else None}"
                       + ("" if mine else " — POST /api/v1/devices first"))
        except Exception as exc:  # noqa: BLE001
            self.check(False, "backend reachable", str(exc)[:80])

    def summary(self) -> None:
        failed = [r for r in self.results if not r[0]]
        print("\n" + "=" * 62)
        print(f"{len(self.results) - len(failed)}/{len(self.results)} checks passed"
              + ("" if not failed else " — failed: " + "; ".join(f[1] for f in failed)))
        if failed:
            print("Fix these on the firmware side before wiring the dashboard.")
        print("=" * 62, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Study Mate device conformance check")
    ap.add_argument("--broker", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=1883)
    ap.add_argument("--device-id", default=None)
    ap.add_argument("--wait", type=float, default=8.0, help="seconds to listen before judging")
    ap.add_argument("--ack-wait", type=float, default=8.0)
    ap.add_argument("--no-command", action="store_true", help="do not send a test command")
    ap.add_argument("--api", default=None, help="backend base URL, e.g. http://127.0.0.1:8080")
    args = ap.parse_args()
    return Checker(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
