"""Runtime settings. Every threshold in the contract lives here, not in firmware."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _env(name: str, default):
    v = os.getenv(name)
    if v is None:
        return default
    if isinstance(default, bool):
        return v.lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        return int(v)
    if isinstance(default, float):
        return float(v)
    return v


@dataclass
class Settings:
    # server
    host: str = _env("SM_HOST", "0.0.0.0")
    port: int = _env("SM_PORT", 8080)
    db_path: str = _env("SM_DB", "studymate.db")
    # mqtt
    mqtt_host: str = _env("SM_MQTT_HOST", "127.0.0.1")
    mqtt_port: int = _env("SM_MQTT_PORT", 1883)
    mqtt_enabled: bool = _env("SM_MQTT", True)
    mqtt_username: str | None = _env("SM_MQTT_USER", None)
    mqtt_password: str | None = _env("SM_MQTT_PASS", None)
    # presence / smoothing
    device_timeout_s: int = _env("SM_DEVICE_TIMEOUT", 90)
    smoothing_window: int = _env("SM_SMOOTH_WINDOW", 5)
    min_confidence: float = _env("SM_MIN_CONF", 0.5)
    away_after_s: int = _env("SM_AWAY_AFTER", 60)
    max_frame_gap_s: float = _env("SM_MAX_FRAME_GAP", 5.0)
    # alert policy (frame-time seconds)
    distracted_alert_s: int = _env("SM_DISTRACTED_ALERT", 90)
    drowsy_alert_s: int = _env("SM_DROWSY_ALERT", 20)
    away_pause_s: int = _env("SM_AWAY_PAUSE", 180)
    focus_break_s: int = _env("SM_FOCUS_BREAK", 1500)
    cooldown_nudge_s: int = _env("SM_COOLDOWN_NUDGE", 300)
    cooldown_alert_s: int = _env("SM_COOLDOWN_ALERT", 120)
    cooldown_break_s: int = _env("SM_COOLDOWN_BREAK", 600)
    # member 3 model service (contract: member5_backend_rest_endpoints delegate here)
    ml_url: str = _env("SM_ML_URL", "http://127.0.0.1:8001")
    ml_timeout_s: float = _env("SM_ML_TIMEOUT", 5.0)
    # compatibility publish for Member 4's contract topic
    publish_member4_topic: bool = _env("SM_PUBLISH_M4", True)
    # housekeeping
    idle_end_s: int = _env("SM_IDLE_END", 1800)
    sweep_s: int = _env("SM_SWEEP", 30)


SETTINGS = Settings()
