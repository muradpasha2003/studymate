#!/usr/bin/env python3
"""End-to-end proof of the 37-feature seam with Member 3's real model.

    python tools/e2e_ml.py --ml-dir "/path/to/StudyMate (Member3)"

Starts Member 3's service (unless --ml-url points at one already running), the broker
and this backend, registers a device and a session, pushes the synthetic 37-field
vectors through POST /api/v1/cv/features, and checks that the model's answer reached
the device state. Exits non-zero if any check fails.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait(url: str, timeout: float, ok=None) -> dict:
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            r = httpx.get(url, timeout=3)
            if r.status_code == 200:
                body = r.json()
                if ok is None or ok(body):
                    return body
                last = body
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
        time.sleep(0.4)
    raise SystemExit(f"timeout waiting for {url}: {last}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ml-dir", default=None, help="Member 3 package directory")
    ap.add_argument("--ml-url", default="http://127.0.0.1:8001")
    ap.add_argument("--port", type=int, default=8106)
    ap.add_argument("--broker-port", type=int, default=1906)
    ap.add_argument("--speed", type=float, default=40.0)
    args = ap.parse_args()

    base = f"http://127.0.0.1:{args.port}"
    procs: list[tuple[str, subprocess.Popen]] = []
    results: list[tuple[bool, str, str]] = []
    db = os.path.join(tempfile.mkdtemp(prefix="studymate-e2e-"), "e2e.db")

    def check(ok: bool, label: str, detail: str = "") -> None:
        results.append((ok, label, detail))
        print(f"  [{'PASS' if ok else 'FAIL'}] {label}" + (f" — {detail}" if detail else ""),
              flush=True)

    try:
        if args.ml_dir and not port_open(8001):
            procs.append(("ml", subprocess.Popen(
                [PY, "-m", "uvicorn", "api.service:app", "--port", "8001", "--log-level", "warning"],
                cwd=args.ml_dir)))
        procs.append(("broker", subprocess.Popen([PY, "tools/run_broker.py", "--port",
                                                  str(args.broker_port)], cwd=str(ROOT),
                                                 stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL)))
        time.sleep(3)
        env = {**os.environ, "SM_DB": db, "SM_PORT": str(args.port),
               "SM_MQTT_PORT": str(args.broker_port), "SM_ML_URL": args.ml_url}
        procs.append(("backend", subprocess.Popen([PY, "-m", "studymate"], cwd=str(ROOT),
                                                  env=env, stdout=subprocess.DEVNULL,
                                                  stderr=subprocess.DEVNULL)))
        health = wait(f"{base}/api/v1/health", 90, lambda b: b["model"]["reachable"])
        check(True, "backend sees Member 3's model service", args.ml_url)

        with httpx.Client(base_url=base, timeout=20) as c:
            metrics = c.get("/api/v1/model/metrics")
            check(metrics.status_code == 200, "/api/v1/model/metrics answers",
                  str(metrics.json())[:80] if metrics.status_code == 200 else metrics.text[:80])

            student = c.post("/api/v1/students", json={"name": "e2e"}).json()
            c.post("/api/v1/devices", json={"device_id": "esp32-e2e",
                                            "student_id": student["id"], "name": "e2e"}).raise_for_status()
            session = c.post("/api/v1/sessions", json={"student_id": student["id"],
                                                       "device_id": "esp32-e2e"}).json()

            print("\n-- pushing the synthetic 37-field vectors through the backend --", flush=True)
            r = subprocess.run([PY, "tools/synth_features.py", "--base-url", base,
                                "--device-id", "esp32-e2e", "--session-id", session["id"],
                                "--speed", str(args.speed)], cwd=str(ROOT),
                               capture_output=True, text=True)
            tail = "\n".join(r.stdout.strip().splitlines()[-6:])
            print(tail, flush=True)
            check(r.returncode == 0, "synthetic feature feed completed")

            frames = c.get("/api/v1/events", params={"session_id": session["id"], "limit": 200}).json()
            changes = [e for e in frames if e["type"] == "state.changed"]
            seen = {e["payload"].get("to") for e in changes}
            check(len(changes) >= 2, "the model's answers moved the state machine",
                  f"{len(changes)} transitions, states seen: {sorted(s for s in seen if s)}")

            state = c.get("/api/v1/devices/esp32-e2e/state").json()
            check(state["student_state"] in ("focused", "distracted", "drowsy", "away", "unknown"),
                  "device state is published", state["student_state"])

            summary = c.post(f"/api/v1/sessions/{session['id']}/end").json()
            check(summary["session"]["status"] == "ended", "session closed with a summary",
                  f"tracked {int(summary['tracked_seconds'])}s")

            one = c.post("/api/v1/predict/frame", json={
                "session_id": "manual", "features": {}})
            check(one.status_code in (200, 422), "/api/v1/predict/frame reachable",
                  str(one.status_code))
    finally:
        failed = [r for r in results if not r[0]]
        print("\n" + "=" * 60)
        print(f"{len(results) - len(failed)}/{len(results)} checks passed")
        print("=" * 60, flush=True)
        for _, p in reversed(procs):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
