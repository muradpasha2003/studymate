"""HTTP + WebSocket surface. Everything here is in CONTRACT.md §4."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from . import analytics
from .bus import MqttBridge
from .config import SETTINGS, Settings
from .db import Store, jdumps, jloads
from .engine import Engine, iso, new_id, now
from .cv_contract import contract
from .hub import LiveHub
from .ml_client import MlClient, MlUnavailable
from .schemas import (
    Command, CommandIn, CvFeaturesIn, CvFeaturesOut, Device, DeviceIn, DeviceState, Event,
    FeedbackIn, Frame, FramesIn, FramesOut, RecommendationIn, Session, SessionIn,
    SessionSummary, Student, StudentIn,
)

log = logging.getLogger("studymate.api")
VERSION = "1.0.0"
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def fail(status: int, code: str, message: str, details: dict | None = None):
    raise HTTPException(status_code=status, detail={"code": code, "message": message,
                                                    "details": details or {}})


def _state_from_row(row: dict) -> str:
    """Fallback used ONLY when Member 3's service is unreachable.

    A geometric heuristic, not the model; the response reports model_state=unavailable.
    """
    if not row.get("face_detected"):
        return "away"
    if not row.get("pose_valid", True):
        return "unknown"
    pitch = row.get("pitch") or 0.0
    yaw = row.get("yaw") or 0.0
    if pitch > 25:
        return "drowsy"
    if abs(yaw) > 20:
        return "distracted"
    return "focused"


def create_app(cfg: Settings | None = None) -> FastAPI:
    cfg = cfg or SETTINGS

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store = Store(cfg.db_path)
        hub = LiveHub()
        bus = MqttBridge(cfg)
        engine = Engine(store, bus, hub, cfg)
        app.state.store, app.state.hub, app.state.bus, app.state.engine = store, hub, bus, engine
        app.state.cfg = cfg
        app.state.ml = MlClient(cfg.ml_url, cfg.ml_timeout_s)

        async def dispatch(leaf: str, device_id: str, payload: dict) -> None:
            try:
                if leaf == "status":
                    engine.on_status(device_id, payload)
                elif leaf == "telemetry":
                    engine.on_telemetry(device_id, payload)
                elif leaf == "events":
                    engine.on_device_event(device_id, payload)
                elif leaf == "ack":
                    engine.on_ack(device_id, payload)
                elif leaf == "vision":
                    body = FramesIn(device_id=device_id,
                                    session_id=payload.get("session_id"),
                                    frames=payload.get("frames") or [payload])
                    engine.push_frames(body)
            except KeyError:
                log.warning("message from unregistered device %s on %s", device_id, leaf)

        bus.start(asyncio.get_running_loop(), dispatch)

        async def sweeper():
            while True:
                await asyncio.sleep(cfg.sweep_s)
                try:
                    engine.sweep()
                except Exception:  # noqa: BLE001
                    log.exception("sweep failed")

        task = asyncio.create_task(sweeper())
        log.info("studymate %s up: db=%s mqtt=%s:%s", VERSION, cfg.db_path,
                 cfg.mqtt_host, cfg.mqtt_port)
        try:
            yield
        finally:
            task.cancel()
            bus.stop()
            store.close()

    app = FastAPI(title="Study Mate API", version=VERSION,
                  description="Backend and integration layer. Contract: CONTRACT.md v1.0",
                  lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                       allow_headers=["*"])

    # ------------------------------------------------------------- errors
    @app.exception_handler(HTTPException)
    async def http_err(_: Request, exc: HTTPException):
        d = exc.detail if isinstance(exc.detail, dict) else {
            "code": "http_error", "message": str(exc.detail), "details": {}}
        return JSONResponse(status_code=exc.status_code, content={"error": d})

    @app.exception_handler(RequestValidationError)
    async def val_err(_: Request, exc: RequestValidationError):
        return JSONResponse(status_code=422, content={"error": {
            "code": "unprocessable", "message": "Request body failed validation",
            "details": {"errors": exc.errors()}}})

    # -------------------------------------------------------------- meta
    @app.get("/health")
    def health():
        st: Store = app.state.store
        st.scalar("SELECT 1")
        return {"status": "ok", "version": VERSION, "time": iso(now()),
                "db": "ok", "mqtt": {"enabled": cfg.mqtt_enabled,
                                     "connected": app.state.bus.connected,
                                     "host": f"{cfg.mqtt_host}:{cfg.mqtt_port}",
                                     "last_error": app.state.bus.last_error},
                "ws_clients": app.state.hub.count}

    @app.get("/api/v1/config")
    def config():
        return {
            "smoothing_window": cfg.smoothing_window, "min_confidence": cfg.min_confidence,
            "away_after_s": cfg.away_after_s,
            "policy": {
                "distracted_alert_s": cfg.distracted_alert_s,
                "drowsy_alert_s": cfg.drowsy_alert_s,
                "away_pause_s": cfg.away_pause_s,
                "focus_break_s": cfg.focus_break_s,
                "cooldowns_s": {"nudge": cfg.cooldown_nudge_s,
                                "alert": cfg.cooldown_alert_s,
                                "break": cfg.cooldown_break_s},
            },
            "device_timeout_s": cfg.device_timeout_s,
            "idle_end_s": cfg.idle_end_s,
        }

    @app.get("/", include_in_schema=False)
    def index():
        f = WEB_DIR / "index.html"
        if not f.exists():
            return JSONResponse({"message": "Study Mate API", "docs": "/docs"})
        return FileResponse(f)

    # ---------------------------------------------------------- students
    @app.post("/api/v1/students", response_model=Student, status_code=201)
    def create_student(body: StudentIn):
        st: Store = app.state.store
        sid = new_id("stu")
        st.run("INSERT INTO students (id,name,created_at,settings_json) VALUES (?,?,?,?)",
               (sid, body.name, iso(now()), jdumps(body.settings)))
        return {"id": sid, "name": body.name, "created_at": iso(now()),
                "settings": body.settings}

    @app.get("/api/v1/students/{student_id}", response_model=Student)
    def get_student(student_id: str):
        row = app.state.store.one("SELECT * FROM students WHERE id=?", (student_id,))
        if not row:
            fail(404, "not_found", f"Student {student_id} does not exist")
        return {"id": row["id"], "name": row["name"], "created_at": row["created_at"],
                "settings": jloads(row["settings_json"], {})}

    # ----------------------------------------------------------- devices
    @app.post("/api/v1/devices", response_model=Device, status_code=201)
    def register_device(body: DeviceIn):
        st: Store = app.state.store
        if not st.one("SELECT id FROM students WHERE id=?", (body.student_id,)):
            fail(404, "not_found", f"Student {body.student_id} does not exist")
        existing = st.one("SELECT * FROM devices WHERE id=?", (body.device_id,))
        if existing:
            st.run("UPDATE devices SET student_id=?, name=? WHERE id=?",
                   (body.student_id, body.name, body.device_id))
        else:
            st.run("INSERT INTO devices (id,student_id,name) VALUES (?,?,?)",
                   (body.device_id, body.student_id, body.name))
        app.state.engine.runtimes.pop(body.device_id, None)
        row = st.one("SELECT * FROM devices WHERE id=?", (body.device_id,))
        return {"id": row["id"], "student_id": row["student_id"], "name": row["name"],
                "firmware": row["firmware"], "last_seen_at": row["last_seen_at"],
                "online": bool(row["online"])}

    @app.get("/api/v1/devices", response_model=list[Device])
    def list_devices(student_id: str | None = None):
        sql = "SELECT * FROM devices"
        params: tuple = ()
        if student_id:
            sql += " WHERE student_id=?"
            params = (student_id,)
        return [{"id": r["id"], "student_id": r["student_id"], "name": r["name"],
                 "firmware": r["firmware"], "last_seen_at": r["last_seen_at"],
                 "online": bool(r["online"])}
                for r in app.state.store.all(sql + " ORDER BY name", params)]

    @app.get("/api/v1/devices/{device_id}/state", response_model=DeviceState)
    def device_state(device_id: str):
        if not app.state.store.one("SELECT id FROM devices WHERE id=?", (device_id,)):
            fail(404, "not_found", f"Device {device_id} does not exist")
        return app.state.engine.device_state(device_id)

    # ---------------------------------------------------------- sessions
    @app.post("/api/v1/sessions", response_model=Session, status_code=201)
    def start_session(body: SessionIn):
        try:
            return app.state.engine.start_session(body)
        except LookupError:
            fail(404, "not_found", f"Device {body.device_id} does not exist")
        except ValueError:
            fail(409, "session_conflict", "A session is already running on this device")

    @app.get("/api/v1/sessions", response_model=list[Session])
    def list_sessions(student_id: str, from_: str | None = Query(None, alias="from"),
                      to: str | None = None, limit: int = Query(50, le=200)):
        sql = "SELECT * FROM sessions WHERE student_id=?"
        params: list = [student_id]
        if from_:
            sql += " AND started_at>=?"
            params.append(from_)
        if to:
            sql += " AND started_at<=?"
            params.append(to)
        rows = app.state.store.all(sql + " ORDER BY started_at DESC LIMIT ?", params + [limit])
        return [Engine._session_out(r) for r in rows]

    @app.get("/api/v1/sessions/{session_id}", response_model=Session)
    def get_session(session_id: str):
        try:
            return app.state.engine.session_row(session_id)
        except LookupError:
            fail(404, "not_found", f"Session {session_id} does not exist")

    @app.post("/api/v1/sessions/{session_id}/pause", response_model=Session)
    def pause(session_id: str):
        try:
            return app.state.engine.set_status(session_id, "paused", "user")
        except LookupError:
            fail(404, "not_found", f"Session {session_id} does not exist")
        except ValueError:
            fail(409, "conflict", "Session already ended")

    @app.post("/api/v1/sessions/{session_id}/resume", response_model=Session)
    def resume(session_id: str):
        try:
            return app.state.engine.set_status(session_id, "running", "user")
        except LookupError:
            fail(404, "not_found", f"Session {session_id} does not exist")
        except ValueError:
            fail(409, "conflict", "Session already ended")

    @app.post("/api/v1/sessions/{session_id}/end", response_model=SessionSummary)
    def end(session_id: str, reason: str = "user"):
        try:
            summary = app.state.engine.end_session(session_id, reason)
        except LookupError:
            fail(404, "not_found", f"Session {session_id} does not exist")
        try:
            items = analytics.rules(app.state.store, summary["session"]["student_id"])
            analytics.store_recommendations(app.state.store,
                                            summary["session"]["student_id"], items)
        except Exception:  # noqa: BLE001 - recommendations are a bonus, never block the end
            log.exception("recommendation generation failed")
        return summary

    @app.get("/api/v1/sessions/{session_id}/summary", response_model=SessionSummary)
    def summary(session_id: str):
        try:
            return app.state.engine.summary(session_id)
        except LookupError:
            fail(404, "not_found", f"Session {session_id} does not exist")

    # ------------------------------------------------------------ vision
    @app.post("/api/v1/vision/frames", response_model=FramesOut)
    def vision(body: FramesIn):
        try:
            return app.state.engine.push_frames(body)
        except LookupError:
            fail(404, "not_found", f"Device {body.device_id} does not exist")
        except ValueError as exc:
            fail(409, "session_mismatch", str(exc))

    # ---------------------------------------------------------- commands
    @app.post("/api/v1/devices/{device_id}/commands", response_model=Command, status_code=201)
    def send_command(device_id: str, body: CommandIn):
        st: Store = app.state.store
        if not st.one("SELECT id FROM devices WHERE id=?", (device_id,)):
            fail(404, "not_found", f"Device {device_id} does not exist")
        try:
            return app.state.engine.command(device_id, body.type, body.params, body.session_id)
        except KeyError:
            fail(404, "not_found", f"Device {device_id} is not initialised")

    @app.get("/api/v1/commands", response_model=list[Command])
    def list_commands(device_id: str | None = None, limit: int = Query(50, le=200)):
        sql = "SELECT * FROM commands"
        params: list = []
        if device_id:
            sql += " WHERE device_id=?"
            params.append(device_id)
        rows = app.state.store.all(sql + " ORDER BY created_at DESC LIMIT ?", params + [limit])
        return [app.state.engine.command_row(r["id"]) for r in rows]

    @app.get("/api/v1/commands/{command_id}", response_model=Command)
    def get_command(command_id: str):
        try:
            return app.state.engine.command_row(command_id)
        except LookupError:
            fail(404, "not_found", f"Command {command_id} does not exist")

    # ------------------------------------------------------------ events
    @app.get("/api/v1/events", response_model=list[Event])
    def list_events(session_id: str | None = None, since: str | None = None,
                    limit: int = Query(100, le=500)):
        sql = "SELECT * FROM events WHERE 1=1"
        params: list = []
        if session_id:
            sql += " AND session_id=?"
            params.append(session_id)
        if since:
            sql += " AND ts>=?"
            params.append(since)
        rows = app.state.store.all(sql + " ORDER BY ts DESC LIMIT ?", params + [limit])
        return [{"id": r["id"], "session_id": r["session_id"], "device_id": r["device_id"],
                 "student_id": r["student_id"], "ts": r["ts"], "type": r["type"],
                 "severity": r["severity"], "payload": jloads(r["payload_json"], {})}
                for r in rows]

    # ------------------------------------------------------------- stats
    @app.get("/api/v1/stats/daily")
    def stats_daily(student_id: str, date: str | None = None):
        return analytics.daily(app.state.store, student_id, date)

    @app.get("/api/v1/stats/overview")
    def stats_overview(student_id: str, days: int = Query(7, ge=1, le=60)):
        return analytics.overview(app.state.store, student_id, days)

    # ----------------------------------------------------- recommendations
    @app.get("/api/v1/recommendations")
    def list_recommendations(student_id: str):
        rows = app.state.store.all(
            "SELECT * FROM recommendations WHERE student_id=? ORDER BY created_at DESC LIMIT 20",
            (student_id,))
        return [{"id": r["id"], "student_id": r["student_id"], "session_id": r["session_id"],
                 "created_at": r["created_at"], "kind": r["kind"], "text_ar": r["text_ar"],
                 "text_en": r["text_en"], "evidence": jloads(r["evidence_json"], {}),
                 "accepted": r["accepted"]} for r in rows]

    @app.post("/api/v1/recommendations", status_code=201)
    def add_recommendation(body: RecommendationIn):
        rid = new_id("rec")
        app.state.store.run(
            "INSERT INTO recommendations (id,student_id,session_id,created_at,kind,text_ar,"
            "text_en,evidence_json,accepted) VALUES (?,?,?,?,?,?,?,?,NULL)",
            (rid, body.student_id, body.session_id, iso(now()), body.kind, body.text_ar,
             body.text_en, jdumps(body.evidence)))
        return {"id": rid}

    @app.post("/api/v1/recommendations/{rec_id}/feedback")
    def feedback(rec_id: str, body: FeedbackIn):
        st: Store = app.state.store
        if not st.one("SELECT id FROM recommendations WHERE id=?", (rec_id,)):
            fail(404, "not_found", f"Recommendation {rec_id} does not exist")
        st.run("UPDATE recommendations SET accepted=? WHERE id=?",
               (1 if body.accepted else 0, rec_id))
        return {"id": rec_id, "accepted": body.accepted}

    # ------------------------------------------------- Member 3 contract
    # The contract names these seven endpoints on the backend; the model work happens
    # in Member 3's service. Anything unavailable is reported as unavailable.

    @app.get("/api/v1/health")
    def api_health():
        st: Store = app.state.store
        st.scalar("SELECT 1")
        ml = app.state.ml.status()
        return {"status": "ok", "version": VERSION, "time": iso(now()),
                "db": "ok",
                "mqtt": {"enabled": cfg.mqtt_enabled,
                         "connected": app.state.bus.connected,
                         "host": f"{cfg.mqtt_host}:{cfg.mqtt_port}"},
                "model": {"service": cfg.ml_url, "reachable": ml["reachable"],
                          **({"reason": ml["reason"]} if not ml["reachable"] else {})},
                "cv_contract": contract().describe()}

    @app.get("/api/v1/model/metrics")
    def model_metrics():
        try:
            return app.state.ml.metrics()
        except MlUnavailable as exc:
            fail(503, "model_unavailable", str(exc.reason))

    @app.post("/api/v1/predict/frame")
    def predict_frame(payload: dict):
        rep = contract().check_features(payload.get("features") or {}, require_all=False)
        if not rep.ok:
            fail(422, "contract_violation", "Feature payload does not match the contract",
                 {"vector": rep.as_dict()})
        try:
            return app.state.ml.predict_frame(
                payload.get("session_id", "LIVE_SESSION"),
                payload.get("features") or {},
                payload.get("pir_motion"),
                payload.get("use_temporal_smoothing", True))
        except MlUnavailable as exc:
            fail(503, "model_unavailable", str(exc.reason))

    @app.post("/api/v1/predict/batch")
    def predict_batch(payload: dict):
        frames = payload.get("frames") or []
        if not frames:
            fail(422, "unprocessable", "frames is required")
        bad = []
        for i, fr in enumerate(frames):
            rep = contract().check_features(fr if isinstance(fr, dict) else {},
                                            require_all=False)
            if not rep.ok:
                bad.append({"index": i, "vector": rep.as_dict()})
        if bad:
            fail(422, "contract_violation",
                 f"{len(bad)} frame(s) do not match the contract", {"frames": bad[:5]})
        try:
            return app.state.ml.predict_batch(payload.get("session_id", "BATCH_SESSION"),
                                              frames,
                                              payload.get("use_temporal_smoothing", True))
        except MlUnavailable as exc:
            fail(503, "model_unavailable", str(exc.reason))

    @app.post("/api/v1/analyze/session")
    def analyze_session(payload: dict):
        frames = payload.get("frames") or []
        if not frames:
            fail(422, "unprocessable", "frames is required")
        try:
            return app.state.ml.analyze_session(payload.get("session_id", "STUDY_SESSION"),
                                                frames,
                                                float(payload.get("frame_interval_sec", 0.5)))
        except MlUnavailable as exc:
            fail(503, "model_unavailable", str(exc.reason))

    # ------------------------------------------------- CV feature ingestion
    @app.post("/api/v1/cv/features", response_model=CvFeaturesOut)
    def cv_features(body: CvFeaturesIn):
        """One CV row plus the 37-field vector. Validated against the contract, never shrunk."""
        con = contract()
        row_rep = con.check_row(body.row)
        feat_rep = con.check_features(body.features, require_all=False)
        if not row_rep.ok or not feat_rep.ok:
            fail(422, "contract_violation",
                 "Feature payload does not match contracts/cv_features_v1.json",
                 {"row": row_rep.as_dict(), "vector": feat_rep.as_dict()})

        engine: Engine = app.state.engine
        store: Store = app.state.store
        if not store.one("SELECT id FROM devices WHERE id=?", (body.device_id,)):
            fail(404, "not_found", f"Device {body.device_id} does not exist")
        rt = engine.runtime(body.device_id)
        if body.session_id and body.session_id != rt.session_id:
            fail(409, "session_mismatch", "session_id does not match the running session")

        stream_id = str(body.row.get("stream_id"))
        frame_id = int(body.row.get("frame_id") or 0)
        dup = store.one("SELECT id FROM cv_features WHERE stream_id=? AND frame_id=?",
                        (stream_id, frame_id))
        if dup:
            return {"accepted": False, "duplicate": True, "frame_id": frame_id,
                    "session_id": rt.session_id, "contract_complete": con.complete,
                    "vector_complete": feat_rep.complete, "missing_fields": feat_rep.missing,
                    "state": {"student_state": rt.state, "since": rt.state_since,
                              "alert_level": rt.alert_level, "alert_active": rt.alert_active}}

        prediction = None
        model_state = "unavailable"
        # Absent fields are OMITTED, never zeroed: a zero for phone_present is a claim that
        # there is no phone, and it would stop PHONE_DISTRACTION from ever firing. The model's
        # own pipeline fills what it needs, the way its training data has it.
        model_features = {k: v for k, v in body.features.items() if v is not None}
        # Storage keeps all 37 keys so a reader never has to guess between "absent" and
        # "forgot to send it": what was not sent is stored as null.
        stored_features = {n: body.features.get(n) for n in con.names}
        try:
            prediction = app.state.ml.predict_frame(rt.session_id or "LIVE_SESSION",
                                                    model_features, None, True)
            model_state = "ok"
        except MlUnavailable as exc:
            log.warning("model unavailable, ingesting without a prediction: %s", exc.reason)

        # Which sound belongs to the state is the contract's call; whether it plays now is
        # Member 3's. Their speaker_track stays NONE until their gate opens, and that is the
        # gate doing its job, not a disagreement with the contract.
        m4 = (prediction or {}).get("member4_state_machine") or {}
        gate = m4.get("should_trigger_audio_alert")
        audio_ready = None if gate is None else bool(gate)

        granular = None
        if body.state:
            student_state = body.state
            confidence = body.confidence or 0.0
        elif prediction:
            granular = (prediction.get("prediction") or {}).get("granular_state", "UNCERTAIN")
            student_state = con.states.get(granular, {}).get("student_state", "unknown")
            confidence = float((prediction.get("prediction") or {}).get("confidence") or 0.0)
        else:
            student_state = _state_from_row(body.row)
            confidence = float(body.row.get("face_confidence") or 0.0)

        ts = str(body.row.get("timestamp") or iso(now()))
        engine.push_frames(FramesIn(
            device_id=body.device_id, session_id=rt.session_id,
            frames=[Frame(ts=ts,
                          face_present=bool(body.row.get("face_detected", True)),
                          face_count=int(body.row.get("face_count") or 1),
                          head_yaw=body.row.get("yaw"),
                          head_pitch=body.row.get("pitch"),
                          state=student_state, granular=granular, audio_ready=audio_ready,
                          confidence=max(0.0, min(1.0, confidence)),
                          source=str(body.row.get("source") or "webcam"))]))

        store.run(
            "INSERT INTO cv_features (session_id,device_id,student_id,stream_id,frame_id,ts,source,"
            "tracking_quality,state,confidence,complete,missing_json,features_json,raw_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rt.session_id, body.device_id, rt.student_id, stream_id, frame_id, ts,
             body.row.get("source"), body.row.get("tracking_quality"), student_state,
             confidence, 1 if feat_rep.complete else 0, jdumps(feat_rep.missing),
             jdumps(stored_features), jdumps(body.row)))

        if cfg.publish_member4_topic and app.state.bus and app.state.bus.cfg.mqtt_enabled:
            # One presentation, taken from the contract's states map, so the two topics can
            # never disagree and device_mode is never null. The model decides which granular
            # state we are in; its own member4_state_machine is kept only as a cross-check,
            # because it and the contract do differ on speaker_track once the gate opens.
            presentation = con.presentation(granular or student_state)
            if not audio_ready:
                presentation["speaker_track"] = "NONE"
            checked = [k for k in con.PRESENTATION_FIELDS
                       if not (k == "speaker_track" and not audio_ready)]
            disagrees = sorted(k for k in checked
                               if m4.get(k) is not None and m4.get(k) != presentation[k])
            if disagrees:
                log.warning("member4_state_machine disagrees with the contract on %s: %s vs %s",
                            disagrees, {k: m4.get(k) for k in disagrees},
                            {k: presentation[k] for k in disagrees})
            app.state.bus.publish_member4(body.device_id, {
                "device_id": body.device_id, "ts": ts, "session_id": rt.session_id,
                "student_state": student_state, "model_state": model_state,
                "presentation_source": "contract",
                "model_disagrees_on": disagrees,
                **presentation})

        return {"accepted": True, "duplicate": False, "frame_id": frame_id,
                "session_id": rt.session_id, "contract_complete": con.complete,
                "vector_complete": feat_rep.complete, "missing_fields": feat_rep.missing,
                "state": {"student_state": student_state, "since": rt.state_since,
                          "alert_level": rt.alert_level, "alert_active": rt.alert_active,
                          "model_state": model_state,
                          "granular_state": ((prediction or {}).get("prediction") or {}).get("granular_state"),
                          "sent_to_model": len(model_features),
                          "omitted_from_model": feat_rep.missing}}

    # ---------------------------------------------------------- websocket
    @app.websocket("/api/v1/live")
    async def live(ws: WebSocket, student_id: str | None = None):
        hub: LiveHub = app.state.hub
        engine: Engine = app.state.engine
        await ws.accept()
        q = hub.register(student_id)
        await ws.send_json({"type": "hello", "data": {"server_time": iso(now()),
                                                      "version": VERSION}})
        # prime the client with current truth
        for dev in app.state.store.all(
                "SELECT id FROM devices WHERE (? IS NULL OR student_id=?)", (student_id, student_id)):
            try:
                await ws.send_json({"type": "state", "data": engine.device_state(dev["id"])})
            except KeyError:
                continue

        async def pump():
            while True:
                msg = await q.get()
                await ws.send_json(msg)

        sender = asyncio.create_task(pump())
        try:
            while True:
                raw = await ws.receive_text()
                if raw and '"ping"' in raw:
                    await ws.send_json({"type": "pong", "data": {"t": iso(now())}})
        except WebSocketDisconnect:
            pass
        except Exception:  # noqa: BLE001
            log.debug("ws closed unexpectedly", exc_info=True)
        finally:
            sender.cancel()
            hub.unregister(student_id, q)

    return app


app = create_app()
