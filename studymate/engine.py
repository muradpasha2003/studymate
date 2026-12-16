"""The session state machine and alert policy: frames in, meaning out.

Everything here runs on *frame time*, not wall clock, so a compressed demo
(30x) produces the same alerts and counters as a real 40-minute session.
"""
from __future__ import annotations

import json
import logging
import uuid
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any

from .config import Settings
from .cv_contract import contract
from .db import Store, jdumps, jloads
from .schemas import FramesIn, Session, SessionIn

log = logging.getLogger("studymate.engine")

STATE_KEYS = ("focused", "distracted", "drowsy", "away", "unknown")


# ---------------------------------------------------------------- helpers
def now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_ts(value: str) -> datetime:
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def new_id(prefix: str) -> str:
    # ULID-ish: time-ordered enough for our purpose, opaque to everyone else.
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


# Presentation comes from the contract's states map, never from a second table kept by
# hand: the same state must not mean #00C853 on one topic and #22C55E on the other.
# Only the LED animation is ours; the contract has no effect field.
LED_EFFECT = {"focused": "solid", "distracted": "pulse", "drowsy": "breathe",
              "away": "solid", "unknown": "solid"}
DEFAULT_GRANULAR = {"focused": "FOCUSED", "distracted": "LOOKING_AWAY",
                    "drowsy": "DROWSY_HEAD_DOWN", "away": "ABSENT_NO_FACE",
                    "unknown": "UNCERTAIN"}

ALERT_MESSAGES = {
    "distracted": "ركز يا بطل، رجعنا للمذاكرة",
    "drowsy": "إنت تعبان، خد بريك ٥ دقايق",
    "focus_streak": "٢٥ دقيقة تركيز، خد بريك قصير",
}


class Runtime:
    """Live state for one device (one student)."""

    def __init__(self, device_id: str, student_id: str):
        self.device_id = device_id
        self.student_id = student_id
        self.session_id: str | None = None
        self.session_status: str = "idle"
        self.state: str = "unknown"
        self.granular: str | None = None
        self.audio_ready: bool = False
        self.state_since: str | None = None
        self.window: deque[tuple[str | None, float]] = deque(maxlen=5)
        self.last_frame_ts: datetime | None = None
        self.absent_since: datetime | None = None
        self.alert_level: int = 0
        self.alert_active: bool = False
        self.alert_id: str | None = None
        self.alert_reason: str | None = None
        self.last_alert_at: dict[str, datetime] = {}
        self.counters: dict[str, float] = {k: 0.0 for k in STATE_KEYS}
        self.alerts: int = 0
        self.message: str | None = None
        self.last_publish: float = 0.0
        self.auto_paused: bool = False


class Engine:
    def __init__(self, store: Store, bus, hub, cfg: Settings):
        self.store = store
        self.bus = bus          # MqttBridge or None
        self.hub = hub          # LiveHub
        self.cfg = cfg
        self.runtimes: dict[str, Runtime] = {}

    # ------------------------------------------------------------ plumbing
    def runtime(self, device_id: str) -> Runtime:
        rt = self.runtimes.get(device_id)
        if rt:
            return rt
        dev = self.store.one("SELECT * FROM devices WHERE id=?", (device_id,))
        if not dev:
            raise KeyError(device_id)
        rt = Runtime(device_id, dev["student_id"])
        rt.window = deque(maxlen=self.cfg.smoothing_window)
        row = self.store.one(
            "SELECT * FROM sessions WHERE device_id=? AND status IN ('running','paused') "
            "ORDER BY started_at DESC LIMIT 1", (device_id,))
        if row:
            rt.session_id = row["id"]
            rt.session_status = row["status"]
            rt.counters = {k: float(row[f"{k}_s"]) for k in STATE_KEYS}
            rt.alerts = int(row["alerts"])
            last = self.store.one(
                "SELECT ts FROM state_samples WHERE session_id=? ORDER BY ts DESC LIMIT 1",
                (row["id"],))
            if last:
                rt.last_frame_ts = parse_ts(last["ts"])
        self.runtimes[device_id] = rt
        return rt

    def _event(self, *, type_: str, severity: str = "info", device_id: str | None = None,
               student_id: str | None = None, session_id: str | None = None,
               payload: dict | None = None, ts: datetime | None = None) -> dict:
        ev = {
            "id": new_id("evt"), "session_id": session_id, "device_id": device_id,
            "student_id": student_id, "ts": iso(ts or now()), "type": type_,
            "severity": severity, "payload": payload or {},
        }
        self.store.run(
            "INSERT INTO events (id,session_id,device_id,student_id,ts,type,severity,payload_json)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (ev["id"], session_id, device_id, student_id, ev["ts"], type_, severity,
             jdumps(ev["payload"])))
        self.hub.broadcast(student_id, {"type": "event", "data": ev})
        return ev

    # ------------------------------------------------------------ state out
    def device_state(self, device_id: str) -> dict:
        rt = self.runtime(device_id)
        p = contract().presentation(rt.granular or rt.state)
        # The contract says which track belongs to the state; it does not say when it plays.
        # Until the model's gate opens the firmware is told there is nothing to play, so a
        # single-frame head turn does not chirp.
        if not rt.audio_ready:
            p["speaker_track"] = "NONE"
        return {
            "v": 1, "ts": iso(now()), "session_id": rt.session_id,
            "session_status": rt.session_status, "student_state": rt.state,
            "student_state_since": rt.state_since,
            "alert": {"level": rt.alert_level, "active": rt.alert_active,
                      "reason": rt.alert_reason, "alert_id": rt.alert_id},
            "eyes": {"expression": p["lcd_eye_expression"], "blink": True},
            "led": {"color": p["rgb_hex"], "brightness": 60,
                    "effect": LED_EFFECT.get(rt.state, "solid")},
            "sound": {"enabled": rt.alert_active, "volume": 12},
            # the contract's own six fields, identical to the actuator topic's
            "actuators": dict(p),
            "message": rt.message,
        }

    def publish_state(self, device_id: str) -> dict:
        st = self.device_state(device_id)
        rt = self.runtimes[device_id]
        if self.bus and self.bus.cfg.mqtt_enabled:
            self.bus.publish_state(device_id, st)
            self.bus.publish_dash(rt.student_id, st)
        self.hub.broadcast(rt.student_id, {"type": "state", "data": st})
        return st

    # ------------------------------------------------------------ sessions
    def start_session(self, body: SessionIn) -> dict:
        dev = self.store.one("SELECT * FROM devices WHERE id=?", (body.device_id,))
        if not dev:
            raise LookupError("device_not_found")
        busy = self.store.one(
            "SELECT id FROM sessions WHERE device_id=? AND status IN ('running','paused')",
            (body.device_id,))
        if busy:
            raise ValueError("session_conflict")
        sid = new_id("ses")
        started = iso(now())
        self.store.run(
            "INSERT INTO sessions (id,student_id,device_id,subject,planned_minutes,status,started_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (sid, body.student_id, body.device_id, body.subject,
             body.planned_minutes, "running", started))
        rt = self.runtime(body.device_id)
        rt.session_id = sid
        rt.session_status = "running"
        rt.state = "unknown"
        rt.state_since = started
        rt.counters = {k: 0.0 for k in STATE_KEYS}
        rt.alerts = 0
        rt.alert_active, rt.alert_level, rt.alert_id, rt.alert_reason = False, 0, None, None
        rt.message = None
        rt.auto_paused = False
        self._event(type_="session.started", device_id=body.device_id,
                    student_id=body.student_id, session_id=sid,
                    payload={"planned_minutes": body.planned_minutes, "subject": body.subject})
        self.command(body.device_id, "session.start",
                     {"session_id": sid, "planned_minutes": body.planned_minutes}, sid)
        self.publish_state(body.device_id)
        self.hub.broadcast(body.student_id, {"type": "session", "data": {
            "id": sid, "status": "running", "started_at": started,
            "planned_minutes": body.planned_minutes}})
        return self.session_row(sid)

    def session_row(self, session_id: str) -> dict:
        row = self.store.one("SELECT * FROM sessions WHERE id=?", (session_id,))
        if not row:
            raise LookupError("session_not_found")
        return self._session_out(row)

    @staticmethod
    def _session_out(row: dict) -> dict:
        return {
            "id": row["id"], "student_id": row["student_id"], "device_id": row["device_id"],
            "subject": row["subject"], "planned_minutes": row["planned_minutes"],
            "status": row["status"], "started_at": row["started_at"],
            "ended_at": row["ended_at"], "end_reason": row["end_reason"],
        }

    def _persist_counters(self, rt: Runtime) -> None:
        if not rt.session_id:
            return
        self.store.run(
            "UPDATE sessions SET focused_s=?,distracted_s=?,drowsy_s=?,away_s=?,unknown_s=?,alerts=?"
            " WHERE id=?",
            (int(rt.counters["focused"]), int(rt.counters["distracted"]),
             int(rt.counters["drowsy"]), int(rt.counters["away"]),
             int(rt.counters["unknown"]), rt.alerts, rt.session_id))

    def set_status(self, session_id: str, status: str, reason: str | None = None) -> dict:
        row = self.store.one("SELECT * FROM sessions WHERE id=?", (session_id,))
        if not row:
            raise LookupError("session_not_found")
        if row["status"] == "ended":
            raise ValueError("session_ended")
        rt = self.runtime(row["device_id"])
        rt.session_status = status
        if status == "running":
            rt.auto_paused = False
        self.store.run("UPDATE sessions SET status=? WHERE id=?", (status, session_id))
        self._event(type_=f"session.{status}", device_id=row["device_id"],
                    student_id=row["student_id"], session_id=session_id,
                    payload={"reason": reason})
        self.publish_state(row["device_id"])
        self.hub.broadcast(row["student_id"], {"type": "session", "data": {
            "id": session_id, "status": status, "started_at": row["started_at"],
            "planned_minutes": row["planned_minutes"]}})
        return self.session_row(session_id)

    def end_session(self, session_id: str, reason: str = "user") -> dict:
        row = self.store.one("SELECT * FROM sessions WHERE id=?", (session_id,))
        if not row:
            raise LookupError("session_not_found")
        rt = self.runtime(row["device_id"])
        if row["status"] != "ended":
            self._persist_counters(rt)
            tracked = sum(rt.counters.values())
            score = None
            if tracked > 0:
                score = round(100 * (rt.counters["focused"]
                                     + 0.5 * rt.counters["distracted"]
                                     + 0.2 * rt.counters["drowsy"]) / tracked, 1)
                score = max(0.0, min(100.0, score))
            ended = iso(now())
            self.store.run(
                "UPDATE sessions SET status='ended', ended_at=?, end_reason=?, score=?"
                " WHERE id=?", (ended, reason, score, session_id))
            self._event(type_="session.ended", device_id=row["device_id"],
                        student_id=row["student_id"], session_id=session_id,
                        payload={"reason": reason, "score": score})
            self.command(row["device_id"], "session.end",
                         {"session_id": session_id, "reason": reason}, session_id)
            rt.session_id = None
            rt.session_status = "idle"
            rt.state = "unknown"
            rt.alert_active, rt.alert_level, rt.alert_id, rt.alert_reason = False, 0, None, None
            rt.message = None
            self.publish_state(row["device_id"])
            self.hub.broadcast(row["student_id"], {"type": "session", "data": {
                "id": session_id, "status": "ended", "started_at": row["started_at"],
                "planned_minutes": row["planned_minutes"]}})
        return self.summary(session_id)

    def summary(self, session_id: str) -> dict:
        row = self.store.one("SELECT * FROM sessions WHERE id=?", (session_id,))
        if not row:
            raise LookupError("session_not_found")
        rt = self.runtimes.get(row["device_id"])
        if row["status"] != "ended" and rt and rt.session_id == session_id:
            self._persist_counters(rt)
            row = self.store.one("SELECT * FROM sessions WHERE id=?", (session_id,))
        totals = {k: float(row[f"{k}_s"]) for k in STATE_KEYS}
        transitions = self.store.all(
            "SELECT ts, type, severity, payload_json FROM events WHERE session_id=? "
            "AND type IN ('state.changed','alert.raised','alert.cleared','session.auto_paused') "
            "ORDER BY ts LIMIT 500", (session_id,))
        return {
            "session": self._session_out(row),
            "totals": totals,
            "tracked_seconds": round(sum(totals.values()), 1),
            "score": row["score"],
            "alerts": int(row["alerts"]),
            "transitions": [
                {"ts": t["ts"], "type": t["type"], "severity": t["severity"],
                 "payload": jloads(t["payload_json"], {})} for t in transitions],
        }

    # ------------------------------------------------------------ commands
    def command(self, device_id: str, type_: str, params: dict, session_id: str | None = None) -> dict:
        cid = new_id("cmd")
        created = now()
        self.store.run(
            "INSERT INTO commands (id,device_id,session_id,type,params_json,status,created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (cid, device_id, session_id, type_, jdumps(params), "pending", iso(created)))
        status = "pending"
        if self.bus and self.bus.cfg.mqtt_enabled:
            ok = self.bus.publish_cmd(device_id, {
                "v": 1, "id": cid, "ts": iso(created), "type": type_, "params": params,
                "expires_at": iso(created + timedelta(seconds=30)),
            })
            status = "sent" if ok else "failed"
            self.store.run("UPDATE commands SET status=? WHERE id=?", (status, cid))
        self.hub.broadcast(self.runtimes[device_id].student_id,
                           {"type": "command", "data": {"id": cid, "status": status,
                                                        "type": type_}})
        return self.command_row(cid)

    def command_row(self, command_id: str) -> dict:
        row = self.store.one("SELECT * FROM commands WHERE id=?", (command_id,))
        if not row:
            raise LookupError("command_not_found")
        return {"id": row["id"], "device_id": row["device_id"], "session_id": row["session_id"],
                "type": row["type"], "params": jloads(row["params_json"], {}),
                "status": row["status"], "created_at": row["created_at"],
                "acked_at": row["acked_at"], "error": row["error"]}

    def on_ack(self, device_id: str, msg: dict) -> None:
        cid = msg.get("command_id")
        row = self.store.one("SELECT * FROM commands WHERE id=?", (cid,))
        if not row:
            return
        ok = msg.get("status") == "ok"
        self.store.run(
            "UPDATE commands SET status=?, acked_at=?, error=? WHERE id=?",
            ("acked" if ok else "failed", iso(now()), msg.get("error"), cid))
        self.hub.broadcast(self.runtimes[device_id].student_id if device_id in self.runtimes else None,
                           {"type": "command", "data": {"id": cid,
                                                        "status": "acked" if ok else "failed"}})
        if row["type"] == "alert.stop" or (not ok and "expired" not in str(msg.get("error"))):
            pass

    def on_device_event(self, device_id: str, msg: dict) -> None:
        rt = self.runtime(device_id)
        etype = msg.get("type", "device.error")
        data = msg.get("data") or {}
        self._event(type_=etype, severity="info" if etype != "device.error" else "error",
                    device_id=device_id, student_id=rt.student_id, session_id=rt.session_id,
                    payload=data, ts=parse_ts(msg["ts"]) if msg.get("ts") else None)
        if etype == "alert.ack":
            rt.alert_active = False
            rt.alert_level = 0
            self._event(type_="alert.cleared", device_id=device_id, student_id=rt.student_id,
                        session_id=rt.session_id, payload={"by": "device"})
            self.publish_state(device_id)
        intent = data.get("intent")
        if intent in ("session.start", "session.end") and rt.session_id:
            if intent == "session.end":
                self.end_session(rt.session_id, reason="voice")
            elif rt.session_status == "paused":
                self.set_status(rt.session_id, "running", "voice")

    # ------------------------------------------------------------ frames in
    def push_frames(self, body: FramesIn) -> dict:
        dev = self.store.one("SELECT * FROM devices WHERE id=?", (body.device_id,))
        if not dev:
            raise LookupError("device_not_found")
        rt = self.runtime(body.device_id)
        if body.session_id and body.session_id != rt.session_id:
            raise ValueError("session_mismatch")
        if not rt.session_id or rt.session_status == "ended":
            return {"accepted": 0, "rejected": len(body.frames), "session_id": None,
                    "state": {"student_state": rt.state, "since": rt.state_since,
                              "alert_level": 0, "alert_active": False}}
        accepted = rejected = 0
        rows = []
        for f in sorted(body.frames, key=lambda f: parse_ts(f.ts)):
            ts = parse_ts(f.ts)
            if rt.last_frame_ts and ts <= rt.last_frame_ts:
                rejected += 1
                continue
            self._step(rt, f, ts)
            rows.append((rt.session_id, f.ts, f.state, f.confidence,
                         1 if f.face_present else 0, f.head_yaw, f.head_pitch, f.source))
            accepted += 1
        if rows:
            self.store.runmany(
                "INSERT INTO state_samples (session_id,ts,state,confidence,face_present,"
                "head_yaw,head_pitch,source) VALUES (?,?,?,?,?,?,?,?)", rows)
            self._persist_counters(rt)
        return {"accepted": accepted, "rejected": rejected, "session_id": rt.session_id,
                "state": {"student_state": rt.state, "since": rt.state_since,
                          "alert_level": rt.alert_level, "alert_active": rt.alert_active}}

    def _step(self, rt: Runtime, frame, ts: datetime) -> None:
        cfg = self.cfg
        prev = rt.state
        delta = 0.0
        if rt.last_frame_ts:
            delta = min(max((ts - rt.last_frame_ts).total_seconds(), 0.0), cfg.max_frame_gap_s)
            rt.counters[prev] += delta
        rt.last_frame_ts = ts

        # presence tracking
        if not frame.face_present:
            if rt.absent_since is None:
                rt.absent_since = ts
        else:
            rt.absent_since = None

        # smoothing window
        rt.window.append((frame.state, frame.confidence if frame.confidence is not None else 0.0))
        smoothed = self._smooth(rt)

        new_state = smoothed
        if rt.absent_since and (ts - rt.absent_since).total_seconds() >= cfg.away_after_s:
            new_state = "away"
        if frame.face_present and rt.session_status == "paused" and rt.auto_paused:
            self.set_status(rt.session_id, "running", "auto_return")
        if new_state != prev:
            rt.state = new_state
            rt.granular = frame.granular or DEFAULT_GRANULAR.get(new_state, "UNCERTAIN")
            rt.audio_ready = bool(frame.audio_ready)
            rt.state_since = iso(ts)
            if new_state in ("focused",) and rt.alert_active:
                rt.alert_active, rt.alert_level, rt.alert_reason, rt.alert_id = False, 0, None, None
                self._event(type_="alert.cleared", device_id=rt.device_id,
                            student_id=rt.student_id, session_id=rt.session_id,
                            payload={"by": "focus"}, ts=ts)
            self._event(type_="state.changed", device_id=rt.device_id,
                        student_id=rt.student_id, session_id=rt.session_id,
                        payload={"from": prev, "to": new_state,
                                 "confidence": frame.confidence}, ts=ts)
            self.publish_state(rt.device_id)

        if rt.state_since:
            streak = (ts - parse_ts(rt.state_since)).total_seconds()
            self._check_alerts(rt, streak, ts)

    def _smooth(self, rt: Runtime) -> str:
        if not rt.window:
            return "unknown"
        votes: dict[str, float] = {}
        for label, conf in rt.window:
            if label is None:
                continue
            votes[label] = votes.get(label, 0.0) + (conf or 0.0)
        if not votes:
            return "unknown"
        best = max(votes, key=votes.get)
        # average confidence of frames voting for the winner
        n = sum(1 for label, _ in rt.window if label == best) or 1
        if votes[best] / n < self.cfg.min_confidence:
            return "unknown"
        return best

    def _check_alerts(self, rt: Runtime, streak: float, ts: datetime) -> None:
        cfg = self.cfg
        if rt.session_status != "running":
            return
        if rt.state == "distracted" and streak >= cfg.distracted_alert_s:
            self._raise(rt, 1, "distracted", "nudge_01", cfg.cooldown_nudge_s, ts)
        elif rt.state == "drowsy" and streak >= cfg.drowsy_alert_s:
            self._raise(rt, 2, "drowsy", "alarm_01", cfg.cooldown_alert_s, ts)
        elif rt.state == "focused" and streak >= cfg.focus_break_s:
            self._raise(rt, 1, "focus_streak", "break_01", cfg.cooldown_break_s, ts)
        elif rt.state == "away" and not rt.auto_paused:
            # "away" already includes the 60 s grace, so measure from when the face left
            away_streak = (ts - rt.absent_since).total_seconds() if rt.absent_since else streak
            if away_streak < cfg.away_pause_s:
                return
            rt.auto_paused = True
            self._event(type_="session.auto_paused", severity="warn", device_id=rt.device_id,
                        student_id=rt.student_id, session_id=rt.session_id,
                        payload={"away_seconds": round(away_streak)}, ts=ts)
            self.set_status(rt.session_id, "paused", "auto_away")

    def _raise(self, rt: Runtime, level: int, reason: str, clip: str,
               cooldown_s: int, ts: datetime) -> None:
        last = rt.last_alert_at.get(reason)
        if rt.alert_active and rt.alert_reason == reason:
            return
        if last and (ts - last).total_seconds() < cooldown_s:
            return
        rt.last_alert_at[reason] = ts
        rt.alert_active, rt.alert_level, rt.alert_reason = True, level, reason
        rt.alert_id = new_id("alt")
        rt.alerts += 1
        rt.message = ALERT_MESSAGES.get(reason)
        self._event(type_="alert.raised", severity="warn" if level == 1 else "error",
                    device_id=rt.device_id, student_id=rt.student_id,
                    session_id=rt.session_id,
                    payload={"alert_id": rt.alert_id, "level": level, "reason": reason,
                             "clip": clip}, ts=ts)
        self.command(rt.device_id, "sound.play", {"clip": clip, "volume": 12}, rt.session_id)
        self.publish_state(rt.device_id)

    # ------------------------------------------------------------ telemetry
    def on_telemetry(self, device_id: str, msg: dict) -> None:
        ts = iso(parse_ts(msg["ts"])) if msg.get("ts") else iso(now())
        self.store.run("UPDATE devices SET last_seen_at=?, online=1 WHERE id=?", (ts, device_id))
        if msg.get("button"):
            rt = self.runtime(device_id)
            self._event(type_="button.press", device_id=device_id, student_id=rt.student_id,
                        session_id=rt.session_id, payload={"button": msg["button"]})
        self.hub.broadcast(self.runtimes[device_id].student_id if device_id in self.runtimes else None,
                           {"type": "telemetry", "data": {"device_id": device_id,
                                                          "ts": ts,
                                                          "motion": msg.get("motion"),
                                                          "light_lux": msg.get("light_lux")}})

    def on_status(self, device_id: str, msg: dict) -> None:
        online = bool(msg.get("online"))
        self.store.run(
            "UPDATE devices SET online=?, firmware=COALESCE(?,firmware), last_seen_at=? WHERE id=?",
            (1 if online else 0, msg.get("firmware"), iso(now()), device_id))
        if device_id in self.runtimes:
            rt = self.runtimes[device_id]
            self._event(type_="device.online" if online else "device.offline",
                        device_id=device_id, student_id=rt.student_id,
                        session_id=rt.session_id, payload=msg)
            if online:
                # device just booted: give it the truth immediately (state is retained anyway)
                self.publish_state(device_id)

    # ------------------------------------------------------------ sweeps
    def sweep(self) -> None:
        """Auto-end sessions that have gone quiet; mark devices offline."""
        cutoff = now() - timedelta(seconds=self.cfg.device_timeout_s)
        self.store.run("UPDATE devices SET online=0 WHERE last_seen_at IS NOT NULL AND last_seen_at<?",
                       (iso(cutoff),))
        idle_cut = now() - timedelta(seconds=self.cfg.idle_end_s)
        for row in self.store.all(
                "SELECT id, device_id, student_id, started_at FROM sessions WHERE status IN ('running','paused')"):
            last = self.store.scalar(
                "SELECT MAX(ts) FROM state_samples WHERE session_id=?", (row["id"],)) or row["started_at"]
            if parse_ts(last) < idle_cut:
                log.info("auto-ending idle session %s", row["id"])
                self.end_session(row["id"], reason="idle_timeout")
