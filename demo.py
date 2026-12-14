#!/usr/bin/env python3
"""One-command end-to-end demo: broker + backend + device simulator + vision feed.

    python demo.py                 # ~85 s, plays a 35-minute session at 20x
    python demo.py --speed 60      # ~30 s
    python demo.py --keep          # leave everything running, open http://127.0.0.1:8080

Exits non-zero if any link in the chain fails, so it doubles as the integration test.
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
PY = sys.executable


def port_open(host: str, port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex((host, port)) == 0


def wait_http(url: str, timeout: float, predicate=None) -> dict:
    end = time.time() + timeout
    last = None
    while time.time() < end:
        try:
            r = httpx.get(url, timeout=2.0)
            if r.status_code == 200:
                body = r.json()
                if predicate is None or predicate(body):
                    return body
                last = body
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
        time.sleep(0.3)
    raise SystemExit(f"timeout waiting for {url}: {last}")


class Procs:
    def __init__(self, keep: bool):
        self.items: list[tuple[str, subprocess.Popen]] = []
        self.keep = keep

    def spawn(self, name: str, cmd: list[str], **kwargs) -> subprocess.Popen:
        p = subprocess.Popen(cmd, cwd=str(ROOT), **kwargs)
        self.items.append((name, p))
        return p

    def stop(self) -> None:
        if self.keep:
            print("\n--keep: leaving processes running. Ctrl-C to stop them.")
            return
        for name, p in reversed(self.items):
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()


def check(results: list[tuple[bool, str, str]], ok: bool, label: str, detail: str = "") -> None:
    results.append((ok, label, detail))
    print(f"  [{'PASS' if ok else 'FAIL'}] {label}{(' — ' + detail) if detail else ''}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--speed", type=float, default=20.0)
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--broker-port", type=int, default=1883)
    ap.add_argument("--device-id", default="esp32-a1b2c3")
    ap.add_argument("--db", default=None, help="sqlite path (default: temp file)")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--quiet-device", action="store_true")
    ap.add_argument("--transcript", default=None,
                    help="also write a clean transcript (no child-process noise) to this file")
    args = ap.parse_args()

    if args.transcript:
        class Tee:
            def __init__(self, *streams):
                self.streams = streams

            def write(self, data):
                for st in self.streams:
                    st.write(data)

            def flush(self):
                for st in self.streams:
                    st.flush()

        _tf = open(args.transcript, "w", encoding="utf-8")
        sys.stdout = Tee(sys.stdout, _tf)
        args.quiet_device = True

    child_out = subprocess.DEVNULL if args.transcript else None
    db_path = args.db or os.path.join(tempfile.mkdtemp(prefix="studymate-"), "demo.db")
    base = f"http://127.0.0.1:{args.port}"
    procs = Procs(args.keep)
    results: list[tuple[bool, str, str]] = []
    started_broker = False

    try:
        # 1. broker ---------------------------------------------------------
        if not port_open("127.0.0.1", args.broker_port):
            procs.spawn("broker", [PY, "tools/run_broker.py", "--port", str(args.broker_port)],
                        stdout=child_out, stderr=child_out)
            started_broker = True
            end = time.time() + 20
            while time.time() < end and not port_open("127.0.0.1", args.broker_port):
                time.sleep(0.2)
        print(f"\n[1/5] broker on :{args.broker_port} "
              f"({'started' if started_broker else 'already running'})", flush=True)

        # 2. backend --------------------------------------------------------
        env = {**os.environ, "SM_DB": db_path, "SM_PORT": str(args.port),
               "SM_MQTT_HOST": "127.0.0.1", "SM_MQTT_PORT": str(args.broker_port),
               "SM_MQTT": "1"}
        procs.spawn("backend", [PY, "-m", "studymate"], env=env,
                    stdout=child_out, stderr=child_out)
        health = wait_http(f"{base}/health", 30, lambda b: b["mqtt"]["connected"])
        print(f"[2/5] backend up, mqtt connected, db {db_path}", flush=True)
        check(results, health["mqtt"]["connected"], "backend reaches the broker")

        # 3. device ---------------------------------------------------------
        cmd = [PY, "sim/device_sim.py", "--device-id", args.device_id,
               "--broker", "127.0.0.1", "--port", str(args.broker_port)]
        if args.quiet_device:
            cmd.append("--quiet")
        procs.spawn("device", cmd, stdout=child_out, stderr=child_out)
        print("[3/5] device simulator started", flush=True)

        with httpx.Client(base_url=base, timeout=10.0) as client:
            student = client.post("/api/v1/students", json={"name": "Mohamed"}).json()
            client.post("/api/v1/devices", json={"device_id": args.device_id,
                                                 "student_id": student["id"],
                                                 "name": "Desk device"}).raise_for_status()
            # wait for the retained status message to land
            end = time.time() + 15
            online = False
            while time.time() < end:
                devs = client.get("/api/v1/devices", params={"student_id": student["id"]}).json()
                if devs and devs[0]["online"]:
                    online = True
                    break
                time.sleep(0.3)
            check(results, online, "device online over MQTT",
                  f"firmware {devs[0]['firmware'] if devs else '?'}")

            # 4. session + vision feed -------------------------------------
            session = client.post("/api/v1/sessions", json={
                "student_id": student["id"], "device_id": args.device_id,
                "subject": "Math", "planned_minutes": 30}).json()
            print(f"[4/5] session {session['id']} started; playing {args.speed}x", flush=True)
            time.sleep(1.0)
            start_cmd = [c for c in client.get("/api/v1/commands",
                                               params={"device_id": args.device_id}).json()
                         if c["type"] == "session.start"]
            check(results, bool(start_cmd), "session.start command sent to the device")
            time.sleep(0.5)
            start_cmd = [c for c in client.get("/api/v1/commands",
                                               params={"device_id": args.device_id}).json()
                         if c["type"] == "session.start"]
            check(results, bool(start_cmd and start_cmd[0]["status"] == "acked"),
                  "device acknowledged session.start",
                  start_cmd[0]["status"] if start_cmd else "missing")

            r = subprocess.run([PY, "sim/vision_sim.py", "--base-url", base,
                                "--device-id", args.device_id, "--student-id", student["id"],
                                "--session-id", session["id"], "--speed", str(args.speed),
                                "--no-session"], cwd=str(ROOT),
                               capture_output=bool(args.transcript), text=True)
            if args.transcript and r.stdout:
                print(r.stdout.rstrip(), flush=True)
            check(results, r.returncode == 0, "vision feed finished")

            # 5. what the chain produced -----------------------------------
            print("[5/5] checking the chain", flush=True)
            events = client.get("/api/v1/events", params={"session_id": session["id"],
                                                          "limit": 200}).json()
            kinds = [e["type"] for e in events]
            check(results, "alert.raised" in kinds, "an alert was raised from vision data",
                  f"{kinds.count('alert.raised')} alert(s)")
            check(results, "session.auto_paused" in kinds, "session auto-paused when he left")
            cmds = client.get("/api/v1/commands", params={"device_id": args.device_id,
                                                          "limit": 100}).json()
            sounds = [c for c in cmds if c["type"] == "sound.play"]
            check(results, bool(sounds) and all(c["status"] == "acked" for c in sounds),
                  "every sound command was acknowledged by the device",
                  f"{len(sounds)} sound command(s), "
                  f"{sum(1 for c in sounds if c['status'] == 'acked')} acked")

            summary = client.post(f"/api/v1/sessions/{session['id']}/end").json()
            totals = summary["totals"]
            print("\n  session summary")
            for k in ("focused", "distracted", "drowsy", "away", "unknown"):
                print(f"    {k:<11} {int(totals[k])//60:>3}m {int(totals[k])%60:02d}s")
            print(f"    score {summary['score']}   alerts {summary['alerts']}")
            check(results, summary["session"]["status"] == "ended" and summary["score"] is not None,
                  "summary and focus score computed", f"score {summary['score']}")

            state = client.get(f"/api/v1/devices/{args.device_id}/state").json()
            check(results, state["session_status"] in ("idle", "ended"),
                  "device told the session ended", f"state {state['session_status']}")

            recs = client.get("/api/v1/recommendations", params={"student_id": student["id"]}).json()
            print(f"\n  recommendations: {len(recs)}")
            for rec in recs[:3]:
                print(f"    - {rec['text_ar']}")
            if args.keep:
                print(f"\n  dashboard: {base}/   docs: {base}/docs")
                procs.keep = True
    finally:
        failed = [r for r in results if not r[0]]
        print("\n" + ("=" * 60))
        print(f"{len(results) - len(failed)}/{len(results)} checks passed"
              + ("" if not failed else f" — FAILED: {', '.join(f[1] for f in failed)}"))
        print("=" * 60, flush=True)
        procs.stop()

    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
