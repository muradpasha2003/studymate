"""Client for Member 3's ML & analytics service.

The contract names these endpoints on the backend, so the backend exposes them and
delegates to the model service over HTTP. If the service is down the backend says so
with a 503 and a reason — it never invents a prediction.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

log = logging.getLogger("studymate.ml")


class MlUnavailable(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class MlClient:
    def __init__(self, base_url: str, timeout: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _call(self, method: str, path: str, **kwargs) -> Any:
        try:
            with httpx.Client(base_url=self.base_url, timeout=self.timeout) as c:
                r = c.request(method, path, **kwargs)
        except Exception as exc:  # noqa: BLE001 - connection refused, DNS, timeout
            raise MlUnavailable(f"model service unreachable at {self.base_url}: {exc}") from exc
        if r.status_code >= 400:
            detail = r.text[:300]
            raise MlUnavailable(f"model service returned {r.status_code}: {detail}")
        return r.json()

    # ------------------------------------------------------------------ ops
    def health(self) -> dict:
        return self._call("GET", "/api/v1/health")

    def metrics(self) -> dict:
        return self._call("GET", "/api/v1/model/metrics")

    def predict_frame(self, session_id: str, features: dict, pir_motion: bool | None = None,
                      smoothing: bool = True) -> dict:
        return self._call("POST", "/api/v1/predict/frame", json={
            "session_id": session_id, "features": features,
            "pir_motion": pir_motion, "use_temporal_smoothing": smoothing})

    def predict_batch(self, session_id: str, frames: list[dict], smoothing: bool = True) -> dict:
        return self._call("POST", "/api/v1/predict/batch", json={
            "session_id": session_id, "frames": frames,
            "use_temporal_smoothing": smoothing})

    def analyze_session(self, session_id: str, frames: list[dict],
                        frame_interval_sec: float = 0.5) -> dict:
        return self._call("POST", "/api/v1/analyze/session", json={
            "session_id": session_id, "frames": frames,
            "frame_interval_sec": frame_interval_sec})

    def status(self) -> dict:
        try:
            h = self.health()
            return {"reachable": True, "health": h}
        except MlUnavailable as exc:
            return {"reachable": False, "reason": exc.reason}
