#!/usr/bin/env python3
"""Measure what CONTRACT.md §6 only promised.

Three things, on one machine, with the real stack (broker + backend + device sim):

  --soak    frames posted at exactly 1 Hz for N seconds; API latency percentiles,
            backend memory before/after, and whether anything drifts.
  --burst   frames posted as fast as the API takes them; frames/sec.
  --db      a full 6-hour session's worth of rows (21 600 at 1 Hz) written through
            the API, so the disk number is measured, not extrapolated.

    python tools/bench.py --soak 300 --burst 6000 --port 8095
    python tools/bench.py --quick            # 60 s soak, small burst

Writes docs/bench.json and prints a table. Exit code 0 if the run completed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def rss_mb(pid: int) -> float | None:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    except OSError:
        return None
    return None


def db_bytes(db_path: str) -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(db_path + suffix)
        if p.exists():
            total += p.stat().st_size
    return total


def pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = min(len(s) - 1, int(round((q / 100) * (len(s) - 1))))
    return s[k]


def wait_health(base: str, timeout: float = 40) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        try:
            r = httpx.get(f"{base}/health", timeout=2)
            if r.status_code == 200 and r.json().get("mqtt", {}).get("connected"):
                return r.json()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.3)
    raise SystemExit("backend did not come up")


def frames(start: datetime, n: int, state: str = "focused") -> list[dict]:
    return [{"ts": iso(start + timedelta(seconds=i)), "face_present": True, "face_count": 1,
             "head_yaw": 0.0, "head_pitch": 6.0, "state": state, "confidence": 0.9,
             "source": "bench"} for i in range(n)]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--soak", type=int, default=300, help="seconds at 1 Hz")
    ap.add_argument("--burst", type=int, default=6000, help="frames in the burst phase")
    ap.add_argument("--port", type=int, default=8095)
    ap.add_argument("--broker-port", type=int, default=1899)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default="docs/bench.json")
    args = ap.parse_args()
    if args.quick:
        args.soak, args.burst = 60, 1200

    workdir = tempfile.mkdtemp(prefix="studymate-bench-")
    db_path = os.path.join(workdir, "bench.db")
    base = f"http://127.0.0.1:{args.port}"
    procs: list[subprocess.Popen] = []
    out: dict = {"started_at": iso(datetime.now(timezone.utc)), "host": "same machine",
                 "python": sys.version.split()[0]}

    try:
        procs.append(subprocess.Popen([PY, "tools/run_broker.py", "--port", str(args.broker_port)],
                                      cwd=str(ROOT), stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL))
        time.sleep(3)
        env = {**os.environ, "SM_DB": db_path, "SM_PORT": str(args.port),
               "SM_MQTT_PORT": str(args.broker_port), "SM_MQTT": "1"}
        backend = subprocess.Popen([PY, "-m", "studymate"], cwd=str(ROOT), env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(backend)
        health = wait_health(base)
        procs.append(subprocess.Popen([PY, "sim/device_sim.py", "--device-id", "esp32-bench",
                                       "--broker", "127.0.0.1", "--port", str(args.broker_port),
                                       "--quiet"], cwd=str(ROOT), stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL))
        time.sleep(2)

        with httpx.Client(base_url=base, timeout=30) as c:
            student = c.post("/api/v1/students", json={"name": "bench"}).json()
            device_id = "esp32-bench"
            c.post("/api/v1/devices", json={"device_id": device_id,
                                            "student_id": student["id"], "name": "bench"}).raise_for_status()
            session = c.post("/api/v1/sessions", json={"student_id": student["id"],
                                                       "device_id": device_id,
                                                       "planned_minutes": 360}).json()
            sid = session["id"]

            # ---------------------------------------------------------- soak
            print(f"\n[1/4] soak: 1 frame/s for {args.soak}s (real time)", flush=True)
            rss_start = rss_mb(backend.pid)
            lat: list[float] = []
            t0 = datetime.now(timezone.utc)
            errors = 0
            slow = 0
            for i in range(args.soak):
                tick = time.time()
                try:
                    r = c.post("/api/v1/vision/frames",
                               json={"device_id": device_id, "session_id": sid,
                                     "frames": frames(t0 + timedelta(seconds=i), 1)})
                    dt = (time.time() - tick) * 1000
                    lat.append(dt)
                    if r.status_code != 200:
                        errors += 1
                    if dt > 200:
                        slow += 1
                except Exception:  # noqa: BLE001
                    errors += 1
                time.sleep(max(0.0, 1.0 - (time.time() - tick)))
            rss_end = rss_mb(backend.pid)
            soak = {
                "seconds": args.soak, "frames": args.soak, "errors": errors,
                "over_200ms": slow,
                "api_p50_ms": round(pct(lat, 50), 1), "api_p95_ms": round(pct(lat, 95), 1),
                "api_p99_ms": round(pct(lat, 99), 1), "api_max_ms": round(max(lat), 1) if lat else 0,
                "rss_start_mb": round(rss_start, 1) if rss_start else None,
                "rss_end_mb": round(rss_end, 1) if rss_end else None,
            }
            out["soak"] = soak
            print(f"      p50 {soak['api_p50_ms']}ms  p95 {soak['api_p95_ms']}ms  "
                  f"p99 {soak['api_p99_ms']}ms  errors {errors}  "
                  f"rss {soak['rss_start_mb']}->{soak['rss_end_mb']} MB", flush=True)

            # --------------------------------------------------------- burst
            print(f"[2/4] burst: {args.burst} frames, batches of 300", flush=True)
            sent = 0
            tb = time.time()
            burst_start = datetime.now(timezone.utc) + timedelta(hours=2)
            while sent < args.burst:
                n = min(300, args.burst - sent)
                batch = frames(burst_start + timedelta(seconds=sent), n)
                r = c.post("/api/v1/vision/frames",
                           json={"device_id": device_id, "session_id": sid, "frames": batch})
                r.raise_for_status()
                sent += n
            burst_s = time.time() - tb
            out["burst"] = {"frames": sent, "seconds": round(burst_s, 2),
                            "frames_per_second": round(sent / burst_s, 1)}
            print(f"      {out['burst']['frames_per_second']} frames/s "
                  f"({sent} frames in {burst_s:.1f}s)", flush=True)

            # ---------------------------------------------- 6-hour row volume
            print("[3/4] 6-hour volume: 21 600 frames (1 Hz x 6 h) through the API", flush=True)
            before = db_bytes(db_path)
            target = 21600 - (args.soak + args.burst)
            sent2 = 0
            vol_start = datetime.now(timezone.utc) + timedelta(hours=4)
            while sent2 < max(0, target):
                n = min(300, target - sent2)
                batch = frames(vol_start + timedelta(seconds=sent2), n)
                c.post("/api/v1/vision/frames",
                       json={"device_id": device_id, "session_id": sid, "frames": batch}
                       ).raise_for_status()
                sent2 += n
            after = db_bytes(db_path)
            growth = after - before
            rows_now = args.soak + args.burst + sent2
            per_frame = growth / sent2 if sent2 else 0
            out["db"] = {
                "frames_written": rows_now,
                "bytes_for_6h": after,
                "bytes_per_frame": round(per_frame, 2),
                "projected_6h_bytes": int(per_frame * 21600) if per_frame else None,
                "projected_6h_mb": round(per_frame * 21600 / 1e6, 1) if per_frame else None,
            }
            print(f"      {after / 1e6:.1f} MB on disk for {rows_now} frames "
                  f"({per_frame:.1f} B/frame)", flush=True)

            # --------------------------------------------------- command ack
            print("[4/4] command -> ack round trip (backend -> MQTT -> device -> ack -> backend)",
                  flush=True)
            ack_lat: list[float] = []
            for _ in range(10):
                t = time.time()
                cmd = c.post(f"/api/v1/devices/{device_id}/commands",
                             json={"type": "eyes.set", "params": {"expression": "happy"}}).json()
                for _ in range(200):
                    st = c.get(f"/api/v1/commands/{cmd['id']}").json()
                    if st["status"] in ("acked", "failed"):
                        break
                    time.sleep(0.01)
                ack_lat.append((time.time() - t) * 1000)
            out["command_ack_ms"] = {"p50": round(pct(ack_lat, 50), 1),
                                     "max": round(max(ack_lat), 1)}
            print(f"      p50 {out['command_ack_ms']['p50']}ms  max "
                  f"{out['command_ack_ms']['max']}ms", flush=True)

            summary = c.post(f"/api/v1/sessions/{sid}/end").json()
            out["session_end"] = {"tracked_seconds": summary["tracked_seconds"],
                                  "score": summary["score"], "alerts": summary["alerts"]}
            out["health_at_end"] = c.get("/health").json()

        out["finished_at"] = iso(datetime.now(timezone.utc))
        target = ROOT / args.out
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(out, indent=2), encoding="utf-8")
        print(f"\nwrote {target}", flush=True)
    finally:
        for p in reversed(procs):
            if p.poll() is None:
                p.terminate()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    p.kill()
        shutil.rmtree(workdir, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
