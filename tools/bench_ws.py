#!/usr/bin/env python3
"""Measure the dashboard push path: state change -> WebSocket message.

Contract §6 promises <=100 ms from a state change to the dashboard. This measures
it on the real stack (broker + backend + WebSocket client).

    python tools/bench_ws.py
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import websockets

ROOT = Path(__file__).resolve().parent.parent
PYTHON = sys.executable


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def main() -> int:
    port, bport = 8097, 1897
    db = os.path.join(tempfile.mkdtemp(prefix="studymate-ws-"), "ws.db")
    base = f"http://127.0.0.1:{port}"
    procs = [subprocess.Popen([PYTHON, "tools/run_broker.py", "--port", str(bport)],
                              cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)]
    time.sleep(3)
    env = {**os.environ, "SM_DB": db, "SM_PORT": str(port), "SM_MQTT_PORT": str(bport)}
    procs.append(subprocess.Popen([PYTHON, "-m", "studymate"], cwd=str(ROOT), env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    for _ in range(120):
        try:
            if httpx.get(f"{base}/health", timeout=2).json()["mqtt"]["connected"]:
                break
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)
    lat: list[float] = []
    try:
        c = httpx.Client(base_url=base, timeout=10)
        student = c.post("/api/v1/students", json={"name": "ws"}).json()
        c.post("/api/v1/devices", json={"device_id": "esp32-ws", "student_id": student["id"],
                                        "name": "ws"}).raise_for_status()
        url = f"ws://127.0.0.1:{port}/api/v1/live?student_id={student['id']}"
        async with websockets.connect(url) as ws:
            await ws.recv()  # hello
            session = c.post("/api/v1/sessions", json={"student_id": student["id"],
                                                       "device_id": "esp32-ws"}).json()
            await ws.recv()  # the state message for the new session
            t0 = datetime.now(timezone.utc)
            for i in range(40):
                frames = [{"ts": iso(t0 + timedelta(seconds=i * 5 + k)), "face_present": True,
                           "face_count": 1, "head_yaw": 0.0, "head_pitch": 5.0,
                           "state": "focused" if i % 2 == 0 else "distracted",
                           "confidence": 0.95, "source": "bench"} for k in range(5)]
                started = time.time()
                c.post("/api/v1/vision/frames", json={"device_id": "esp32-ws",
                                                      "session_id": session["id"],
                                                      "frames": frames})
                try:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3))
                    while msg.get("type") != "state":
                        msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=3))
                except asyncio.TimeoutError:
                    continue
                lat.append((time.time() - started) * 1000)
        lat.sort()
        out = {"samples": len(lat), "p50_ms": round(lat[len(lat) // 2], 1),
               "p95_ms": round(lat[int(len(lat) * 0.95)], 1), "max_ms": round(lat[-1], 1)}
        print(json.dumps(out))
        (ROOT / "docs" / "bench-ws.json").write_text(json.dumps(out, indent=2))
    finally:
        for p in reversed(procs):
            if p.poll() is None:
                p.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
