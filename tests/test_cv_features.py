"""The 37-field seam: shape, contract violations, idempotency, degraded mode."""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from studymate.app import create_app
from studymate.config import Settings

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = json.loads((ROOT / "contracts" / "cv_features_v1.json").read_text())
NAMES = [f["name"] for f in CONTRACT["feature_vector"]["fields"]]


@pytest.fixture()
def client(tmp_path):
    # a dead ML port on purpose: this file tests the backend without Member 3's service
    cfg = Settings(db_path=str(tmp_path / "cv.db"), mqtt_enabled=False,
                   ml_url="http://127.0.0.1:9", ml_timeout_s=0.5)
    app = create_app(cfg)
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def setup(client):
    s = client.post("/api/v1/students", json={"name": "cv"}).json()
    d = client.post("/api/v1/devices", json={"device_id": "esp32-cv", "student_id": s["id"],
                                             "name": "desk"}).json()
    ses = client.post("/api/v1/sessions", json={"student_id": s["id"], "device_id": d["id"]}).json()
    return {"student": s, "device": d, "session": ses}


def vector(**over):
    """A valid frame in the contract's real value space (see the shipped fixtures)."""
    v = {name: 0.0 for name in NAMES}
    v.update({"face_present": 1, "no_of_face": 1, "face_x": 230.0, "face_y": 126.0,
              "face_w": 165.0, "face_h": 188.0, "face_conf": 95.0,
              "head_pitch": 0.005, "head_yaw": -0.003, "head_roll": 0.0001,
              "head_pose": "forward", "gaze_direction": "center",
              "gaze_on_screen": 1, "phone_present": 0, "hand_count": 0,
              "hand_obj_interaction": 0, "phone_conf": 0.0,
              "gazePoint_x": 640.0, "gazePoint_y": 360.0})
    v.update(over)
    return v


def row(stream: str, frame_id: int, ts: datetime, face=True, yaw=-3.0, pitch=5.0):
    return {"schema_version": "1.0", "timestamp": ts.isoformat().replace("+00:00", "Z"),
            "stream_id": stream, "source": "synthetic", "frame_id": frame_id,
            "frame_width": 640, "frame_height": 480, "face_detected": face,
            "face_count": 1 if face else 0, "pose_valid": face,
            "yaw": yaw if face else None, "pitch": pitch if face else None, "roll": 0.0,
            "relative_yaw": 0.0, "relative_pitch": 0.0, "relative_roll": 0.0,
            "face_bbox": [230, 126, 165, 188] if face else None,
            "face_confidence": 0.95 if face else None,
            "tracking_quality": "good" if face else "no_face", "fps": 24.0}


def test_contract_file_is_the_models_order():
    assert len(NAMES) == 37
    assert NAMES[0] == "face_present"
    assert NAMES[-1] == "pupil_right_y"
    assert NAMES.index("hand_obj_interaction") == 20
    assert NAMES.index("head_pose") == 21
    assert NAMES.index("phone_present") == 25


def test_health_reports_model_and_contract(client):
    body = client.get("/api/v1/health").json()
    assert body["status"] == "ok"
    assert body["model"]["reachable"] is False
    assert body["cv_contract"]["count"] == 37
    assert body["cv_contract"]["complete"] is True


def test_predict_endpoints_say_unavailable_instead_of_guessing(client):
    r = client.post("/api/v1/predict/frame", json={"session_id": "s", "features": vector()})
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "model_unavailable"
    assert client.get("/api/v1/model/metrics").status_code == 503


def test_full_vector_is_accepted_and_drives_state(client, setup):
    d, ses = setup["device"], setup["session"]
    t0 = datetime(2026, 12, 16, 20, 0, tzinfo=timezone.utc)
    out = None
    for i in range(6):
        out = client.post("/api/v1/cv/features", json={
            "device_id": d["id"], "session_id": ses["id"],
            "row": row("stream-a", i + 1, t0 + timedelta(seconds=i)),
            "features": vector()}).json()
    assert out["accepted"] is True
    assert out["vector_complete"] is True
    assert out["contract_complete"] is True
    assert out["state"]["model_state"] == "unavailable"
    assert out["state"]["student_state"] == "focused"


def test_missing_field_is_accepted_and_named(client, setup):
    """A field the camera cannot compute yet is absence, not an error."""
    d, ses = setup["device"], setup["session"]
    v = vector()
    del v["gaze_direction"]
    r = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-b", 1, datetime.now(timezone.utc)), "features": v})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] is True
    assert body["vector_complete"] is False
    assert "gaze_direction" in body["missing_fields"]


def test_extra_field_is_rejected(client, setup):
    d, ses = setup["device"], setup["session"]
    v = vector()
    v["something_new"] = 1.0
    r = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-c", 1, datetime.now(timezone.utc)), "features": v})
    assert r.status_code == 422
    assert "something_new" in r.json()["error"]["details"]["vector"]["unknown"]


def test_27_field_camera_vector_is_accepted_with_ten_missing(client, setup):
    """The real camera emits 27 of 37 today; the backend must ingest it and say what is absent."""
    d, ses = setup["device"], setup["session"]
    ten = {"hand_count", "left_hand_x", "left_hand_y", "right_hand_x", "right_hand_y",
           "hand_obj_interaction", "phone_present", "phone_loc_x", "phone_loc_y", "phone_conf"}
    partial = {k: v for k, v in vector().items() if k not in ten}
    assert len(partial) == 27
    r = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-d", 1, datetime.now(timezone.utc)), "features": partial})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["accepted"] is True
    assert body["vector_complete"] is False
    assert set(body["missing_fields"]) == ten
    assert body["state"]["omitted_from_model"] == sorted(ten) or set(body["state"]["omitted_from_model"]) == ten


def test_absent_phone_is_not_zero_filled(client, setup):
    """phone_present absent must not become 0 — that would be a claim there is no phone."""
    d, ses = setup["device"], setup["session"]
    v = vector()
    del v["phone_present"]
    body = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-z", 1, datetime.now(timezone.utc)), "features": v}).json()
    assert "phone_present" in body["missing_fields"]
    assert "phone_present" in body["state"]["omitted_from_model"]


def test_same_stream_and_frame_is_idempotent(client, setup):
    d, ses = setup["device"], setup["session"]
    body = {"device_id": d["id"], "session_id": ses["id"],
            "row": row("stream-e", 7, datetime.now(timezone.utc)), "features": vector()}
    first = client.post("/api/v1/cv/features", json=body).json()
    second = client.post("/api/v1/cv/features", json=body).json()
    assert first["accepted"] is True and first["duplicate"] is False
    assert second["accepted"] is False and second["duplicate"] is True


def test_null_value_is_absence_and_is_reported(client, setup):
    d, ses = setup["device"], setup["session"]
    ok = vector(phone_loc_x=None, phone_loc_y=None, phone_conf=None)
    r = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-f", 1, datetime.now(timezone.utc)), "features": ok})
    assert r.status_code == 200, r.text
    nulled = vector(face_conf=None)
    r2 = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-g", 1, datetime.now(timezone.utc)), "features": nulled})
    assert r2.status_code == 200, r2.text
    assert "face_conf" in r2.json()["missing_fields"]


def test_wrong_unit_is_still_rejected(client, setup):
    """Degrees instead of degrees x 1e-3 stays a hard error even in partial mode."""
    d, ses = setup["device"], setup["session"]
    v = vector(head_yaw=8.791)
    r = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-u", 1, datetime.now(timezone.utc)), "features": v})
    assert r.status_code == 422
    assert any("degrees" in d for d in r.json()["error"]["details"]["vector"]["out_of_range"])


def test_no_face_row_becomes_away(client, setup):
    d, ses = setup["device"], setup["session"]
    t0 = datetime(2026, 12, 16, 21, 0, tzinfo=timezone.utc)
    v = vector(face_present=0.0, no_of_face=0.0, face_conf=0.0)
    for i in range(4):
        client.post("/api/v1/cv/features", json={
            "device_id": d["id"], "session_id": ses["id"],
            "row": row("stream-h", i + 1, t0 + timedelta(seconds=i), face=False),
            "features": v})
    state = client.get(f"/api/v1/devices/{d['id']}/state").json()
    assert state["student_state"] in ("away", "unknown")


def test_absent_field_is_stored_as_null_not_missing(client, setup):
    """A stored row keeps all 37 keys, with null for what the camera did not send."""
    d, ses = setup["device"], setup["session"]
    v = vector()
    del v["phone_present"]
    del v["hand_count"]
    r = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-n", 1, datetime.now(timezone.utc)), "features": v})
    assert r.status_code == 200, r.text
    stored = json.loads(client.app.state.store.one(
        "SELECT features_json FROM cv_features WHERE stream_id=?", ("stream-n",))["features_json"])
    assert len(stored) == 37
    assert stored["phone_present"] is None
    assert stored["hand_count"] is None
    assert stored["face_present"] == 1


class _Recorder:
    """Stands in for the MQTT bridge so the actuator topic can be inspected."""

    class cfg:
        mqtt_enabled = True

    def __init__(self):
        self.member4 = []

    def publish_member4(self, device_id, payload):
        self.member4.append((device_id, payload))
        return True


def test_contract_presentation_is_never_null():
    from studymate.cv_contract import contract
    con = contract()
    for state in list(con.states) + ["focused", "distracted", "drowsy", "away", "unknown", None]:
        p = con.presentation(state)
        assert set(p) == set(con.PRESENTATION_FIELDS)
        assert all(v is not None for v in p.values()), (state, p)


def test_actuator_topic_falls_back_to_the_contract_when_the_model_is_down(client, setup):
    """Model service dead: the firmware must still read a real device_mode, not null."""
    d, ses = setup["device"], setup["session"]
    rec = _Recorder()
    client.app.state.bus = rec
    r = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row("stream-m", 1, datetime.now(timezone.utc)), "features": vector()})
    assert r.status_code == 200, r.text
    device_id, payload = rec.member4[-1]
    assert device_id == d["id"]
    assert payload["presentation_source"] == "contract"
    assert payload["device_mode"] == "STUDY_FLOW"
    assert payload["rgb_hex"] == "#22C55E"
    assert payload["speaker_track"] == "NONE"
    assert all(payload[k] is not None for k in
               ("device_mode", "lcd_eye_expression", "rgb_led_color", "rgb_hex",
                "speaker_track", "alert_level"))
    # the v1 state topic must show the same presentation, not a second palette
    state = client.get(f"/api/v1/devices/{d['id']}/state").json()
    assert state["led"]["color"] == payload["rgb_hex"]
    assert state["eyes"]["expression"] == payload["lcd_eye_expression"]
    assert state["actuators"]["device_mode"] == payload["device_mode"]


class _FakeMl:
    """Member 3's answer, without needing the service."""

    def __init__(self, granular, m4):
        self.granular, self.m4 = granular, m4

    def predict_frame(self, session_id, features, pir_motion=None, smoothing=True):
        return {"prediction": {"granular_state": self.granular, "confidence": 0.9},
                "member4_state_machine": self.m4}


def _post_phone(client, setup, stream, gate, speaker):
    d, ses = setup["device"], setup["session"]
    rec = _Recorder()
    client.app.state.bus = rec
    client.app.state.ml = _FakeMl("PHONE_DISTRACTION", {
        "device_mode": "PHONE_ALERT", "lcd_eye_expression": "STERN_GLARE_EYES",
        "rgb_led_color": "RED", "rgb_hex": "#EF4444",
        "speaker_track": speaker, "alert_level": 3,
        "should_trigger_audio_alert": gate})
    r = client.post("/api/v1/cv/features", json={
        "device_id": d["id"], "session_id": ses["id"],
        "row": row(stream, 1, datetime.now(timezone.utc)), "features": vector()})
    assert r.status_code == 200, r.text
    payload = rec.member4[-1][1]
    state = client.get(f"/api/v1/devices/{d['id']}/state").json()
    return payload, state


def test_audio_gate_closed_means_nothing_to_play(client, setup):
    """Member 3 keeps speaker_track NONE until its gate opens. That is not a disagreement:
    the contract says which track, the model says whether it plays now."""
    payload, state = _post_phone(client, setup, "stream-p1", gate=False, speaker="NONE")
    assert payload["speaker_track"] == "NONE"
    assert payload["model_disagrees_on"] == []
    assert payload["device_mode"] == "PHONE_ALERT"
    assert state["actuators"]["speaker_track"] == "NONE"
    assert state["actuators"]["device_mode"] == "PHONE_ALERT"


def test_audio_gate_open_plays_the_contracts_track(client, setup):
    payload, state = _post_phone(client, setup, "stream-p2", gate=True,
                                 speaker="PUT_PHONE_AWAY_PROMPT")
    assert payload["speaker_track"] == "PUT_PHONE_AWAY_PROMPT"
    assert payload["model_disagrees_on"] == []
    assert state["actuators"]["speaker_track"] == "PUT_PHONE_AWAY_PROMPT"


def test_a_real_disagreement_is_visible_not_silent(client, setup):
    """Gate open but the model names no track: the contract's track is published and the
    gap is named in the payload."""
    payload, state = _post_phone(client, setup, "stream-p3", gate=True, speaker="NONE")
    assert payload["speaker_track"] == "PUT_PHONE_AWAY_PROMPT"
    assert payload["model_disagrees_on"] == ["speaker_track"]
    assert state["led"]["color"] == "#EF4444"
    assert state["actuators"] == {k: payload[k] for k in
                                  ("device_mode", "lcd_eye_expression", "rgb_led_color",
                                   "rgb_hex", "speaker_track", "alert_level")}
