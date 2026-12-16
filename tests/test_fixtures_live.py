"""The six shipped fixtures, through this backend, against Member 3's real model.

These need the model service running (SM_ML_URL, default http://127.0.0.1:8001).
Without it they skip rather than fail, and the rest of the suite still proves the
contract shape, the 422s and the degrees trap.

    python tools/e2e_ml.py --ml-dir "/path/to/StudyMate (Member3)"   # starts everything
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from studymate.app import create_app
from studymate.config import Settings

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = json.loads((ROOT / "contracts" / "cv_fixtures_v3.json").read_text())
ML_URL = os.getenv("SM_ML_URL", "http://127.0.0.1:8001")


def _ml_up() -> bool:
    try:
        r = httpx.get(f"{ML_URL}/api/v1/health", timeout=2)
        return r.status_code == 200
    except Exception:  # noqa: BLE001
        return False


pytestmark = pytest.mark.skipif(not _ml_up(), reason=f"model service not running at {ML_URL}")


@pytest.fixture()
def client(tmp_path):
    cfg = Settings(db_path=str(tmp_path / "live.db"), mqtt_enabled=False, ml_url=ML_URL)
    with TestClient(create_app(cfg)) as c:
        yield c


@pytest.mark.parametrize("name", list(FIXTURES["fixtures"]))
def test_each_fixture_returns_its_expected_granular_state(client, name):
    payload = FIXTURES["fixtures"][name]
    expected = FIXTURES["expected"][name]
    r = client.post("/api/v1/predict/frame",
                    json={"session_id": f"fixture-{name}", "features": payload})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["prediction"]["granular_state"] == expected["granular_state"], body["prediction"]
    assert body["member4_state_machine"]["device_mode"] == expected["device_mode"]
    assert body["member4_state_machine"]["rgb_led_color"] == expected["rgb"]


def test_fixture_reaches_the_device_state_machine(client):
    """The same frame through the ingestion route, not just the predict route."""
    c = client
    s = c.post("/api/v1/students", json={"name": "live"}).json()
    c.post("/api/v1/devices", json={"device_id": "esp32-live", "student_id": s["id"],
                                    "name": "desk"}).raise_for_status()
    ses = c.post("/api/v1/sessions", json={"student_id": s["id"],
                                           "device_id": "esp32-live"}).json()
    fx = FIXTURES["fixtures"]["focused"]
    row = {"schema_version": "1.0",
           "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
           "stream_id": "live-stream", "source": "synthetic", "frame_id": 1,
           "frame_width": 640, "frame_height": 480,
           "face_detected": bool(fx["face_present"]), "face_count": int(fx["no_of_face"]),
           "pose_valid": True, "yaw": -3.0, "pitch": 5.0, "roll": 0.0,
           "relative_yaw": 0.0, "relative_pitch": 0.0, "relative_roll": 0.0,
           "face_bbox": [230, 126, 165, 188], "face_confidence": 0.95,
           "tracking_quality": "good", "fps": 24.0}
    out = c.post("/api/v1/cv/features", json={"device_id": "esp32-live",
                                              "session_id": ses["id"],
                                              "row": row, "features": fx}).json()
    assert out["state"]["model_state"] == "ok"
    assert out["state"]["granular_state"] == "FOCUSED"
    assert out["state"]["student_state"] == "focused"


def test_degrees_instead_of_thousandths_is_rejected(client):
    fx = dict(FIXTURES["fixtures"]["focused"])
    fx["head_yaw"] = 8.791        # what a CV app sends if it forgets the x 1e-3
    r = client.post("/api/v1/predict/frame", json={"session_id": "trap", "features": fx})
    # the model service would happily answer; the backend is the gate that refuses
    cfg_client = client
    s = cfg_client.post("/api/v1/students", json={"name": "trap"}).json()
    cfg_client.post("/api/v1/devices", json={"device_id": "esp32-trap", "student_id": s["id"],
                                             "name": "d"}).raise_for_status()
    ses = cfg_client.post("/api/v1/sessions", json={"student_id": s["id"],
                                                    "device_id": "esp32-trap"}).json()
    row = {"schema_version": "1.0",
           "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
           "stream_id": "trap", "source": "synthetic", "frame_id": 1,
           "frame_width": 640, "frame_height": 480, "face_detected": True, "face_count": 1,
           "pose_valid": True, "yaw": 8.791, "pitch": 5.0, "roll": 0.0,
           "relative_yaw": 0.0, "relative_pitch": 0.0, "relative_roll": 0.0,
           "face_bbox": [230, 126, 165, 188], "face_confidence": 0.95,
           "tracking_quality": "good", "fps": 24.0}
    out = cfg_client.post("/api/v1/cv/features", json={"device_id": "esp32-trap",
                                                       "session_id": ses["id"],
                                                       "row": row, "features": fx})
    assert out.status_code == 422, out.text
    detail = out.json()["error"]["details"]["vector"]["out_of_range"]
    assert any("head_yaw" in d and "degrees" in d for d in detail), detail
