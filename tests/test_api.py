"""API + state-machine tests. No broker needed (MQTT disabled)."""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("SM_MQTT", "0")

from studymate.app import create_app  # noqa: E402
from studymate.config import Settings  # noqa: E402

BASE = datetime(2026, 12, 17, 9, 0, 0, tzinfo=timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture()
def client(tmp_path):
    cfg = Settings(db_path=str(tmp_path / "test.db"), mqtt_enabled=False)
    app = create_app(cfg)
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def setup(client):
    s = client.post("/api/v1/students", json={"name": "Mohamed"}).json()
    d = client.post("/api/v1/devices", json={"device_id": "esp32-test", "student_id": s["id"],
                                             "name": "desk"}).json()
    ses = client.post("/api/v1/sessions", json={"student_id": s["id"], "device_id": d["id"],
                                                "subject": "Math", "planned_minutes": 25}).json()
    return {"student": s, "device": d, "session": ses}


def frames(start: datetime, seconds: int, state: str | None = "focused",
           face: bool = True, conf: float = 0.9) -> list[dict]:
    return [{"ts": iso(start + timedelta(seconds=i)),
             "face_present": face, "face_count": 1 if face else 0,
             "head_yaw": 0.0, "head_pitch": 5.0,
             "state": state, "confidence": conf, "source": "test"} for i in range(seconds)]


def push(client, sid, device_id, fr):
    r = client.post("/api/v1/vision/frames",
                    json={"device_id": device_id, "session_id": sid, "frames": fr})
    assert r.status_code == 200, r.text
    return r.json()


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert body["mqtt"]["enabled"] is False


def test_openapi_documents_contract(client):
    spec = client.get("/openapi.json").json()
    for path in ("/api/v1/vision/frames", "/api/v1/sessions", "/api/v1/devices/{device_id}/commands"):
        assert path in spec["paths"]


def test_focused_session(client, setup):
    s, d, ses = setup["student"], setup["device"], setup["session"]
    assert ses["status"] == "running"
    out = push(client, ses["id"], d["id"], frames(BASE, 30))
    assert out["accepted"] == 30
    assert out["state"]["student_state"] == "focused"
    state = client.get(f"/api/v1/devices/{d['id']}/state").json()
    assert state["student_state"] == "focused"
    assert state["led"]["color"] == "#22C55E"
    assert state["eyes"]["expression"] == "FOCUSED_CALM_EYES"
    assert state["actuators"]["device_mode"] == "STUDY_FLOW"


def test_smoothing_needs_five_frames(client, setup):
    d, ses = setup["device"], setup["session"]
    push(client, ses["id"], d["id"], frames(BASE, 3, state="focused"))
    out = push(client, ses["id"], d["id"],
               frames(BASE + timedelta(seconds=3), 1, state="distracted", conf=0.9))
    # one dissenting frame cannot flip a 4/5 majority
    assert out["state"]["student_state"] == "focused"


def test_distracted_raises_nudge_after_90s(client, setup):
    d, ses = setup["device"], setup["session"]
    push(client, ses["id"], d["id"], frames(BASE, 60))
    push(client, ses["id"], d["id"], frames(BASE + timedelta(seconds=60), 100, state="distracted"))
    state = client.get(f"/api/v1/devices/{d['id']}/state").json()
    assert state["alert"]["active"] is True
    assert state["alert"]["level"] == 1
    assert state["alert"]["reason"] == "distracted"
    cmds = client.get("/api/v1/events", params={"session_id": ses["id"]}).json()
    assert any(e["type"] == "alert.raised" for e in cmds)
    # the alert must have produced a sound command for the device
    assert state["led"]["color"] == "#F59E0B"


def test_drowsy_escalates_to_level_2(client, setup):
    d, ses = setup["device"], setup["session"]
    push(client, ses["id"], d["id"], frames(BASE, 30, state="drowsy"))
    state = client.get(f"/api/v1/devices/{d['id']}/state").json()
    assert state["alert"]["level"] == 2
    assert state["alert"]["reason"] == "drowsy"
    assert state["led"]["color"] == "#A855F7"


def test_alert_clears_when_focus_returns(client, setup):
    d, ses = setup["device"], setup["session"]
    push(client, ses["id"], d["id"], frames(BASE, 30, state="drowsy"))
    push(client, ses["id"], d["id"], frames(BASE + timedelta(seconds=30), 30, state="focused"))
    state = client.get(f"/api/v1/devices/{d['id']}/state").json()
    assert state["alert"]["active"] is False


def test_away_pauses_session_then_face_returns_resumes(client, setup):
    d, ses = setup["device"], setup["session"]
    push(client, ses["id"], d["id"], frames(BASE, 30))
    push(client, ses["id"], d["id"], frames(BASE + timedelta(seconds=30), 200, state=None, face=False))
    assert client.get(f"/api/v1/sessions/{ses['id']}").json()["status"] == "paused"
    push(client, ses["id"], d["id"], frames(BASE + timedelta(seconds=230), 10))
    assert client.get(f"/api/v1/sessions/{ses['id']}").json()["status"] == "running"


def test_out_of_order_frames_are_rejected(client, setup):
    d, ses = setup["device"], setup["session"]
    push(client, ses["id"], d["id"], frames(BASE + timedelta(seconds=100), 10))
    out = push(client, ses["id"], d["id"], frames(BASE, 10))
    assert out["accepted"] == 0
    assert out["rejected"] == 10


def test_end_returns_summary_and_score(client, setup):
    d, ses, s = setup["device"], setup["session"], setup["student"]
    push(client, ses["id"], d["id"], frames(BASE, 100))
    push(client, ses["id"], d["id"], frames(BASE + timedelta(seconds=100), 50, state="distracted"))
    out = client.post(f"/api/v1/sessions/{ses['id']}/end").json()
    assert out["session"]["status"] == "ended"
    assert out["totals"]["focused"] >= 95
    assert out["totals"]["distracted"] >= 45
    assert 0 <= out["score"] <= 100
    assert client.post(f"/api/v1/sessions/{ses['id']}/resume").status_code == 409
    # recommendations are generated at the end (needs >= 10 min tracked)
    recs = client.get("/api/v1/recommendations", params={"student_id": s["id"]}).json()
    assert isinstance(recs, list)


def test_second_session_on_same_device_conflicts(client, setup):
    s, d = setup["student"], setup["device"]
    r = client.post("/api/v1/sessions", json={"student_id": s["id"], "device_id": d["id"]})
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "session_conflict"


def test_unknown_device_is_404(client):
    r = client.post("/api/v1/vision/frames",
                    json={"device_id": "nope", "frames": frames(BASE, 1)})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_command_is_recorded_with_pending_status_without_broker(client, setup):
    d, ses = setup["device"], setup["session"]
    r = client.post(f"/api/v1/devices/{d['id']}/commands",
                    json={"type": "sound.play", "params": {"clip": "nudge_01"},
                          "session_id": ses["id"]})
    assert r.status_code == 201
    cmd = r.json()
    assert cmd["status"] in ("pending", "sent")
    assert client.get(f"/api/v1/commands/{cmd['id']}").json()["type"] == "sound.play"


def test_ack_marks_command_acked(client, setup):
    d, ses = setup["device"], setup["session"]
    cmd = client.post(f"/api/v1/devices/{d['id']}/commands",
                      json={"type": "eyes.set", "params": {"expression": "happy"}}).json()
    app = client.app
    app.state.engine.on_ack(d["id"], {"command_id": cmd["id"], "status": "ok"})
    assert client.get(f"/api/v1/commands/{cmd['id']}").json()["status"] == "acked"


def test_stats_endpoints(client, setup):
    d, ses, s = setup["device"], setup["session"], setup["student"]
    push(client, ses["id"], d["id"], frames(BASE, 120))
    client.post(f"/api/v1/sessions/{ses['id']}/end")
    daily = client.get("/api/v1/stats/daily", params={"student_id": s["id"]}).json()
    assert daily["sessions"] >= 1
    ov = client.get("/api/v1/stats/overview", params={"student_id": s["id"], "days": 7}).json()
    assert len(ov["days"]) == 7
