"""Request/response models. These ARE the contract for /docs and openapi.json."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

StudentState = Literal["focused", "distracted", "drowsy", "away", "unknown"]
SessionStatus = Literal["running", "paused", "ended", "idle"]
Expression = Literal["happy", "focused", "sleepy", "worried", "sleep"]
CommandType = Literal[
    "led.set", "eyes.set", "sound.play", "alert.stop",
    "session.start", "session.end", "display.message", "device.reboot",
]


class StudentIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    settings: dict[str, Any] = Field(default_factory=dict)


class Student(BaseModel):
    id: str
    name: str
    created_at: str
    settings: dict[str, Any] = Field(default_factory=dict)


class DeviceIn(BaseModel):
    device_id: str = Field(min_length=3, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    student_id: str
    name: str = "Study Mate device"


class Device(BaseModel):
    id: str
    student_id: str
    name: str
    firmware: str | None = None
    last_seen_at: str | None = None
    online: bool = False


class SessionIn(BaseModel):
    student_id: str
    device_id: str
    subject: str | None = None
    planned_minutes: int | None = Field(default=None, ge=1, le=600)


class Session(BaseModel):
    id: str
    student_id: str
    device_id: str
    subject: str | None = None
    planned_minutes: int | None = None
    status: SessionStatus
    started_at: str
    ended_at: str | None = None
    end_reason: str | None = None


class SessionSummary(BaseModel):
    session: Session
    totals: dict[str, float]
    tracked_seconds: float
    score: float | None
    alerts: int
    transitions: list[dict[str, Any]]


class Frame(BaseModel):
    ts: str
    face_present: bool = True
    face_count: int = 1
    head_yaw: float | None = None
    head_pitch: float | None = None
    state: StudentState | None = None
    granular: str | None = None
    # the model's gate: the contract names which track, the model decides whether it plays
    audio_ready: bool | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    source: str = "browser-cv"


class FramesIn(BaseModel):
    device_id: str
    session_id: str | None = None
    frames: list[Frame] = Field(min_length=1, max_length=300)


class FramesOut(BaseModel):
    accepted: int
    rejected: int
    session_id: str | None = None
    state: dict[str, Any]


class Alert(BaseModel):
    level: int = 0
    active: bool = False
    reason: str | None = None
    alert_id: str | None = None


class Eyes(BaseModel):
    # the contract's own expression name, e.g. FOCUSED_CALM_EYES (Expression stays the
    # vocabulary for eyes.set commands)
    expression: str = "sleep"
    blink: bool = True


class Led(BaseModel):
    color: str = "#37474F"
    brightness: int = 60
    effect: Literal["solid", "pulse", "breathe"] = "solid"


class Sound(BaseModel):
    enabled: bool = True
    volume: int = 12


class Actuators(BaseModel):
    """The contract's six presentation fields, as published on the actuator topic."""
    device_mode: str
    lcd_eye_expression: str
    rgb_led_color: str
    rgb_hex: str
    speaker_track: str
    alert_level: int


class DeviceState(BaseModel):
    v: int = 1
    ts: str
    session_id: str | None = None
    session_status: SessionStatus = "idle"
    student_state: StudentState = "unknown"
    student_state_since: str | None = None
    alert: Alert = Field(default_factory=Alert)
    eyes: Eyes = Field(default_factory=Eyes)
    led: Led = Field(default_factory=Led)
    sound: Sound = Field(default_factory=Sound)
    actuators: Actuators | None = None
    message: str | None = None


class CommandIn(BaseModel):
    type: CommandType
    params: dict[str, Any] = Field(default_factory=dict)
    session_id: str | None = None


class Command(BaseModel):
    id: str
    device_id: str
    session_id: str | None = None
    type: str
    params: dict[str, Any] = Field(default_factory=dict)
    status: str
    created_at: str
    acked_at: str | None = None
    error: str | None = None


class Event(BaseModel):
    id: str
    session_id: str | None = None
    device_id: str | None = None
    student_id: str | None = None
    ts: str
    type: str
    severity: str = "info"
    payload: dict[str, Any] = Field(default_factory=dict)


class RecommendationIn(BaseModel):
    student_id: str
    session_id: str | None = None
    kind: str = "general"
    text_ar: str
    text_en: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)


class FeedbackIn(BaseModel):
    accepted: bool


class CvFeaturesIn(BaseModel):
    """One CV feature row plus the 37-field vector Member 3's model consumes."""
    device_id: str
    session_id: str | None = None
    row: dict[str, Any]
    features: dict[str, Any]
    state: StudentState | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class CvFeaturesOut(BaseModel):
    accepted: bool
    duplicate: bool = False
    frame_id: int
    session_id: str | None = None
    contract_complete: bool
    vector_complete: bool
    missing_fields: list[str] = Field(default_factory=list)
    state: dict[str, Any] = Field(default_factory=dict)
