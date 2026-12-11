#!/usr/bin/env python3
"""Computer-vision feed simulator (Member 2's side, without a camera).

Posts 1 Hz vision frames to POST /api/v1/vision/frames, following a scripted
session. `--speed 20` plays a 35-minute session in under two minutes; the backend
runs its whole state machine on frame time, so the alerts are the real ones.

    python sim/vision_sim.py --speed 20
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def bootstrap(client: httpx.Client, device_id: str, student_name: str) -> str:
    r = client.post("/api/v1/students", json={"name": student_name})
    r.raise_for_status()
    student_id = r.json()["id"]
    client.post("/api/v1/devices", json={"device_id": device_id, "student_id": student_id,
                                        "name": "Study Mate (sim)"}).raise_for_status()
    return student_id


def main() -> int:
    ap = argparse.ArgumentParser(description="Vision/ML feed simulator")
    ap.add_argument("--base-url", default="http://127.0.0.1:8080")
    ap.add_argument("--device-id", default="esp32-a1b2c3")
    ap.add_argument("--student-name", default="Mohamed")
    ap.add_argument("--student-id", default=None, help="reuse an existing student")
    ap.add_argument("--scenario", default=str(HERE / "scenarios" / "demo.json"))
    ap.add_argument("--speed", type=float, default=20.0, help="logical seconds per real second")
    ap.add_argument("--flush", type=int, default=5, help="frames per HTTP request")
    ap.add_argument("--session-id", default=None, help="attach to an already running session")
    ap.add_argument("--no-session", action="store_true", help="do not start/end a session")
    ap.add_argument("--end-session", action="store_true", default=True)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    scenario = json.loads(Path(args.scenario).read_text(encoding="utf-8"))
    phases = scenario["phases"]

    with httpx.Client(base_url=args.base_url, timeout=10.0) as client:
        health = client.get("/health")
        health.raise_for_status()
        student_id = args.student_id or bootstrap(client, args.device_id, args.student_name)

        session_id = args.session_id
        created = False
        if not args.no_session and not session_id:
            r = client.post("/api/v1/sessions", json={
                "student_id": student_id, "device_id": args.device_id,
                "subject": scenario.get("subject", "Math"), "planned_minutes": 30})
            r.raise_for_status()
            session_id = r.json()["id"]
            created = True
            print(f"session {session_id} started for student {student_id}", flush=True)

        t = datetime.now(timezone.utc)
        batch: list[dict] = []
        sent = 0
        last_state = None
        for phase in phases:
            if not args.quiet:
                print(f"\n== {phase['name']:<22} {phase['seconds']:>4}s  state={phase['state']}"
                      f"  (logical {t.strftime('%H:%M:%S')})", flush=True)
            for _ in range(int(phase["seconds"])):
                t += timedelta(seconds=1)
                jitter = random.uniform(-3, 3)
                batch.append({
                    "ts": iso(t),
                    "face_present": phase.get("face_present", True),
                    "face_count": 1 if phase.get("face_present", True) else 0,
                    "head_yaw": round((phase.get("yaw", 0) or 0) + jitter, 1),
                    "head_pitch": round((phase.get("pitch", 0) or 0) + jitter, 1),
                    "state": phase["state"] if phase.get("face_present", True) else None,
                    "confidence": round(min(0.99, max(0.0, phase.get("confidence", 0.85)
                                                     + random.uniform(-0.06, 0.06))), 3),
                    "source": "sim-cv",
                })
                if len(batch) >= args.flush:
                    last_state = flush(client, args.device_id, session_id, batch, last_state, args)
                    sent += len(batch)
                    batch = []
                time.sleep(1.0 / args.speed)
        if batch:
            last_state = flush(client, args.device_id, session_id, batch, last_state, args)
            sent += len(batch)

        print(f"\nposted {sent} frames", flush=True)
        if session_id and args.end_session and created:
            r = client.post(f"/api/v1/sessions/{session_id}/end", params={"reason": "demo_end"})
            r.raise_for_status()
            s = r.json()
            totals = s["totals"]
            print("\n=== session summary ===")
            for k in ("focused", "distracted", "drowsy", "away", "unknown"):
                v = totals.get(k, 0)
                print(f"  {k:<11} {int(v)//60:>3}m {int(v)%60:02d}s  {bar(v, s['tracked_seconds'])}")
            print(f"  score        {s['score']}   alerts {s['alerts']}   "
                  f"tracked {int(s['tracked_seconds'])}s")
            recs = client.get("/api/v1/recommendations", params={"student_id": student_id}).json()
            if recs:
                print("\n=== recommendations (rule-based placeholder) ===")
                for rec in recs[:4]:
                    print(f"  - {rec['text_ar']}")
    return 0


def bar(value: float, total: float, width: int = 24) -> str:
    if not total:
        return ""
    n = int(round(width * value / total))
    return "#" * n + "." * (width - n)


def flush(client: httpx.Client, device_id: str, session_id: str | None,
          frames: list[dict], last_state, args) -> dict | None:
    payload = {"device_id": device_id, "frames": frames}
    if session_id:
        payload["session_id"] = session_id
    r = client.post("/api/v1/vision/frames", json=payload)
    if r.status_code >= 400:
        print(f"  !! {r.status_code} {r.text[:200]}", file=sys.stderr)
        return last_state
    body = r.json()
    st = body["state"]
    key = (st["student_state"], st["alert_level"], st["alert_active"])
    if key != last_state and not args.quiet:
        alert = f"  ALERT L{st['alert_level']}" if st["alert_active"] else ""
        print(f"  [{frames[-1]['ts'][11:19]}] accepted={body['accepted']} "
              f"state={st['student_state']}{alert}", flush=True)
    return key


if __name__ == "__main__":
    raise SystemExit(main())
