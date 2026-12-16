#!/usr/bin/env python3
"""Synthetic 37-feature CV feed, in the contract's exact order.

This is the seam test: it posts vectors of exactly the shape Member 3's model
consumes, through the backend, at 1 Hz, before the camera half exists.

    python tools/synth_features.py --speed 10          # 10x, one vector per 0.1 s
    python tools/synth_features.py --frames 60 --partial   # only the 11 derivable fields
    python tools/synth_features.py --out sample.jsonl  # just write rows, do not post

Scenario order is FOCUSED -> LOOKING_AWAY -> PHONE_DISTRACTION -> DROWSY -> ABSENT,
so the whole device state machine can be demonstrated in one run.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contracts" / "cv_features_v1.json"


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


PHASES = [
    # name, seconds, face, yaw, pitch, hands, phone, gaze_on, gaze_dir
    ("focused", 60, True, -3, 6, 0, 0, 1, 4),
    ("looking away", 40, True, 38, 4, 0, 0, 0, 2),
    ("phone distraction", 45, True, 22, 28, 2, 1, 0, 5),
    ("drowsy head down", 30, True, -5, 42, 0, 0, 0, 6),
    ("absent", 45, False, 0, 0, 0, 0, 0, 0),
]


RANGES: dict[str, tuple[float, float]] = {}


def build_vector(names: list[str], phase, rng: random.Random) -> dict:
    """A vector in the contract's real value space (see contracts/cv_fixtures_v3.json)."""
    _, _, face, yaw, pitch, hands, phone, gaze_on, gaze_dir = phase
    v: dict[str, float] = {name: 0.0 for name in names}
    head_pose = ("MISSING" if not face else
                 "down" if pitch > 25 else
                 "left" if yaw < -15 else
                 "right" if yaw > 15 else "forward")
    gaze_dir_name = ("MISSING" if not face else
                     "center" if gaze_on else
                     "bottom_left" if pitch > 25 else "left")
    v.update({
        "face_present": 1 if face else 0,
        "no_of_face": 1 if face else 0,
        "face_x": 230.0 if face else 0.0,
        "face_y": 126.0 if face else 0.0,
        "face_w": 165.0 if face else 0.0,
        "face_h": 188.0 if face else 0.0,
        "face_conf": 95.0 if face else 0.0,
        "head_pose": head_pose,
        "head_pitch": round(pitch * 1e-3, 6),
        "head_yaw": round(yaw * 1e-3, 6),
        "head_roll": 0.0001 if face else 0.0,
        "hand_count": int(hands),
        "left_hand_x": 300.0 if hands else 0.0,
        "left_hand_y": 300.0 if hands else 0.0,
        "right_hand_x": 420.0 if hands > 1 else 0.0,
        "right_hand_y": 320.0 if hands > 1 else 0.0,
        "hand_obj_interaction": 1 if (hands and phone) else 0,
        "phone_present": int(phone),
        "phone_loc_x": 400.0 if phone else 0.0,
        "phone_loc_y": 330.0 if phone else 0.0,
        "phone_conf": 0.88 if phone else 0.0,
        "gaze_on_screen": int(gaze_on),
        "gaze_direction": gaze_dir_name,
        "gazePoint_x": 640.0 if gaze_on else 0.0,
        "gazePoint_y": 360.0 if gaze_on else 0.0,
    })
    if face:
        eye_y = 200.0 + pitch
        v.update({
            "left_eye_x": 300.0, "left_eye_y": eye_y,
            "right_eye_x": 360.0, "right_eye_y": eye_y,
            "nose_tip_x": 330.0, "nose_tip_y": 240.0 + pitch,
            "mouth_x": 330.0, "mouth_y": 280.0 + pitch,
            "pupil_left_x": 302.0, "pupil_left_y": eye_y,
            "pupil_right_x": 358.0, "pupil_right_y": eye_y,
        })
    # small jitter on continuous fields, clamped to the contract's range
    for k, val in list(v.items()):
        if isinstance(val, float) and k not in ("face_conf", "phone_conf", "head_pitch",
                                                "head_yaw", "head_roll", "gazePoint_x",
                                                "gazePoint_y"):
            jittered = val + rng.uniform(-0.8, 0.8)
            lo, hi = RANGES.get(k, (None, None))
            if lo is not None:
                jittered = max(lo, min(hi, jittered))
            v[k] = round(jittered, 2)
    return v


def build_row(stream_id: str, frame_id: int, ts: datetime, phase, rng) -> dict:
    name, _, face, yaw, pitch, _, _, _, _ = phase
    return {
        "schema_version": "1.0",
        "timestamp": iso(ts),
        "stream_id": stream_id,
        "source": "synthetic",
        "frame_id": frame_id,
        "frame_width": 640,
        "frame_height": 480,
        "face_detected": bool(face),
        "face_count": 1 if face else 0,
        "pose_valid": bool(face),
        "yaw": round(yaw + rng.uniform(-1.5, 1.5), 2) if face else None,
        "pitch": round(pitch + rng.uniform(-1.5, 1.5), 2) if face else None,
        "roll": round(rng.uniform(-2, 2), 2) if face else None,
        "relative_yaw": 0.0 if face else None,
        "relative_pitch": 0.0 if face else None,
        "relative_roll": 0.0 if face else None,
        "face_bbox": [230, 126, 165, 188] if face else None,
        "face_confidence": 0.95 if face else None,
        "tracking_quality": "good" if face else "no_face",
        "fps": 24.0,
    }


DERIVABLE = ["face_present", "no_of_face", "face_x", "face_y", "face_w", "face_h",
             "face_conf", "head_pose", "head_pitch", "head_yaw", "head_roll"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8080")
    ap.add_argument("--device-id", default=None, help="default: the only registered device")
    ap.add_argument("--session-id", default=None)
    ap.add_argument("--speed", type=float, default=10.0)
    ap.add_argument("--frames", type=int, default=0, help="0 = one full pass of the scenario")
    ap.add_argument("--partial", action="store_true", help="send only the 11 derivable fields")
    ap.add_argument("--out", default=None, help="write rows as JSONL instead of posting")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--send-nulls", action="store_true",
                    help="send JSON null for nullable fields (Member 3 service 500s on nulls today)")
    args = ap.parse_args()

    con = json.loads(CONTRACT.read_text(encoding="utf-8"))
    names = [f["name"] for f in con["feature_vector"]["fields"]]
    for f in con["feature_vector"]["fields"]:
        RANGES[f["name"]] = (f.get("min"), f.get("max"))
    if args.partial:
        names = [n for n in names if n in DERIVABLE]
    rng = random.Random(args.seed)

    rows: list[dict] = []
    stream_id = str(uuid.uuid4())
    t = datetime.now(timezone.utc)
    frame_id = 0
    planned = args.frames or sum(p[1] for p in PHASES)
    print(f"contract: {len(con['feature_vector']['fields'])} fields, "
          f"sending {len(names)} per vector, {planned} frames at {args.speed}x", flush=True)

    if args.out:
        for phase in PHASES:
            for _ in range(int(phase[1] * planned / sum(p[1] for p in PHASES))):
                frame_id += 1
                t += timedelta(seconds=1)
                rows.append({"row": build_row(stream_id, frame_id, t, phase, rng),
                             "features": build_vector(names, phase, rng)})
        Path(args.out).write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows),
                                  encoding="utf-8")
        print(f"wrote {len(rows)} rows to {args.out}")
        return 0

    with httpx.Client(base_url=args.base_url, timeout=10.0) as c:
        devs = c.get("/api/v1/devices").json()
        device_id = args.device_id or (devs[0]["id"] if devs else None)
        if not device_id:
            print("no device registered: POST /api/v1/devices first", file=sys.stderr)
            return 2
        student_id = next((d["student_id"] for d in devs if d["id"] == device_id),
                          devs[0]["student_id"] if devs else None)
        session_id = args.session_id
        if not session_id and student_id:
            active = c.get("/api/v1/sessions", params={"student_id": student_id}).json()
            running = [s for s in active if s["status"] in ("running", "paused")]
            session_id = running[0]["id"] if running else None
        print(f"device {device_id}, session {session_id or 'none'}", flush=True)

        sent = 0
        for phase in PHASES:
            n = max(1, int(round(phase[1] * planned / sum(p[1] for p in PHASES))))
            print(f"\n== {phase[0]:<18} {n} frames", flush=True)
            for _ in range(n):
                frame_id += 1
                t += timedelta(seconds=1)
                features = build_vector(names, phase, rng)
                if not args.send_nulls:
                    features = {k: (0.0 if v is None else v) for k, v in features.items()}
                payload = {"device_id": device_id, "session_id": session_id,
                           "row": build_row(stream_id, frame_id, t, phase, rng),
                           "features": features}
                r = c.post("/api/v1/cv/features", json=payload)
                if r.status_code >= 400:
                    print(f"  !! {r.status_code} {r.text[:300]}", file=sys.stderr)
                    return 1
                body = r.json()
                st = body.get("state", {})
                print(f"  [{frame_id:>3}] {st.get('student_state'):<10} "
                      f"model={st.get('model_state')} "
                      f"vector_complete={body.get('vector_complete')}", flush=True)
                sent += 1
                time.sleep(1.0 / args.speed)
        print(f"\nposted {sent} frames")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
