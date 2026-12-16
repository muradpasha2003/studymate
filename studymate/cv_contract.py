"""The CV feature contract, loaded from contracts/cv_features_v1.json.

One rule: the backend's schema is the contract's, never the camera's. If the CV app
emits fewer fields today, the missing ones are recorded as null and named in the
response — they are never dropped and the schema never shrinks.

The shape (37 numeric keys) is enforced now. The names tighten the moment Member 3's
field list is pasted into the contract file: no code change.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CONTRACT_PATH = Path(__file__).resolve().parent.parent / "contracts" / "cv_features_v1.json"

# Types accepted for one feature value.
NUM = (int, float)


class FeatureReport:
    def __init__(self) -> None:
        self.ok = True
        self.missing: list[str] = []
        self.unknown: list[str] = []
        self.bad_type: list[str] = []
        self.out_of_range: list[str] = []

    @property
    def complete(self) -> bool:
        return not (self.missing or self.unknown or self.bad_type or self.out_of_range)

    def as_dict(self) -> dict:
        return {"ok": self.ok, "complete": self.complete, "missing": self.missing,
                "unknown": self.unknown, "bad_type": self.bad_type,
                "out_of_range": self.out_of_range}

    def reason(self) -> str:
        parts = []
        if self.missing:
            parts.append("missing: " + ", ".join(self.missing[:8]))
        if self.unknown:
            parts.append("unknown: " + ", ".join(self.unknown[:8]))
        if self.bad_type:
            parts.append("not numeric: " + ", ".join(self.bad_type[:8]))
        if self.out_of_range:
            parts.append("out of range: " + ", ".join(self.out_of_range[:8]))
        return "; ".join(parts)


class CvContract:
    def __init__(self, path: Path = CONTRACT_PATH):
        self.path = path
        data = json.loads(path.read_text(encoding="utf-8"))
        self.schema_version: str = data["schema_version"]
        self.row_required: list[str] = data["row"]["required"]
        self.row_fields: dict[str, str] = data["row"]["fields"]
        fv = data["feature_vector"]
        self.count: int = int(fv["count"])
        self.fields: list[dict] = fv.get("fields") or []
        self.names: list[str] = [f["name"] for f in self.fields]
        self.complete: bool = bool(fv.get("complete")) and len(self.names) == self.count
        self.states: dict[str, dict] = data.get("states") or {}

    # ------------------------------------------------------------------ row
    def check_row(self, row: dict[str, Any]) -> FeatureReport:
        rep = FeatureReport()
        for key in self.row_required:
            if row.get(key) in (None, ""):
                rep.missing.append(key)
        if row.get("face_bbox") is not None:
            bbox = row["face_bbox"]
            if not (isinstance(bbox, list) and len(bbox) == 4
                    and all(isinstance(v, int) for v in bbox)):
                rep.bad_type.append("face_bbox")
        for key in ("face_detected", "pose_valid"):
            if key in row and not isinstance(row[key], bool):
                rep.bad_type.append(key)
        rep.ok = not (rep.missing or rep.bad_type)
        return rep

    # --------------------------------------------------------------- vector
    def check_features(self, features: dict[str, Any], require_all: bool = True) -> FeatureReport:
        """Validate a feature vector against the contract.

        require_all=False is the real-camera mode: a field the CV side cannot compute yet
        is reported in `missing` but is NOT an error. Unknown names, wrong types and wrong
        units are always errors — absence is not a claim, a wrong value is.

        With names loaded: every name checked. Without names: exactly `count` numeric keys,
        so the shape cannot silently shrink before Member 3's list arrives.
        """
        rep = FeatureReport()
        if not isinstance(features, dict):
            rep.bad_type.append("<features is not an object>")
            rep.ok = False
            return rep

        if not self.complete:
            for name, value in features.items():
                if value is None:
                    rep.missing.append(name)
                elif isinstance(value, bool) or not isinstance(value, NUM):
                    rep.bad_type.append(name)
            if len(features) != self.count:
                delta = self.count - len(features)
                if delta > 0:
                    rep.missing.append(f"<{delta} field(s) short of {self.count}>")
                else:
                    rep.unknown.append(f"<{-delta} field(s) over {self.count}>")
            rep.ok = not (rep.unknown or rep.bad_type) and (not rep.missing or not require_all)
            return rep

        for name in features:
            if name not in self.names:
                rep.unknown.append(name)

        for field in self.fields:
            name = field["name"]
            if name not in features:
                rep.missing.append(name)
                continue
            value = features[name]
            if value is None:
                if not field.get("nullable", False):
                    rep.missing.append(name)
                continue
            ftype = field.get("type", "number")
            if ftype == "enum":
                if not isinstance(value, str) or value not in field.get("values", []):
                    rep.bad_type.append(name)
                continue
            if isinstance(value, bool) or not isinstance(value, NUM):
                rep.bad_type.append(name)
                continue
            if ftype == "int" and float(value) != int(value):
                rep.bad_type.append(name)
                continue
            lo, hi = field.get("min"), field.get("max")
            if (lo is not None and value < lo) or (hi is not None and value > hi):
                if name.startswith("head_") and abs(float(value)) > 1.0:
                    # the failure that never crashes: degrees instead of degrees x 1e-3
                    rep.out_of_range.append(f"{name} (looks like degrees; the contract unit is degrees x 1e-3)")
                else:
                    rep.out_of_range.append(name)

        hard_fail = bool(rep.unknown or rep.bad_type or rep.out_of_range)
        rep.ok = not hard_fail and (not rep.missing or not require_all)
        return rep

    # The states map is the authority for what the device shows. A fallback that
    # leaves device_mode null is an LED that does nothing, so every lookup here
    # returns all six fields, or the UNCERTAIN row.
    STUDENT_TO_GRANULAR = {"focused": "FOCUSED", "distracted": "LOOKING_AWAY",
                           "drowsy": "DROWSY_HEAD_DOWN", "away": "ABSENT_NO_FACE",
                           "unknown": "UNCERTAIN"}
    PRESENTATION_FIELDS = ("device_mode", "lcd_eye_expression", "rgb_led_color",
                           "rgb_hex", "speaker_track", "alert_level")

    def presentation(self, state: str | None) -> dict[str, Any]:
        """Contract presentation for a granular state, or for a student state."""
        key = state if state in self.states else self.STUDENT_TO_GRANULAR.get(state or "", "UNCERTAIN")
        row = self.states.get(key) or self.states.get("UNCERTAIN") or {}
        return {k: row.get(k) for k in self.PRESENTATION_FIELDS}

    def describe(self) -> dict:
        return {"schema_version": self.schema_version, "count": self.count,
                "names_loaded": len(self.names), "complete": self.complete,
                "path": str(self.path)}


_CONTRACT: CvContract | None = None


def contract() -> CvContract:
    global _CONTRACT
    if _CONTRACT is None:
        _CONTRACT = CvContract()
    return _CONTRACT


def reload_contract() -> CvContract:
    global _CONTRACT
    _CONTRACT = CvContract()
    return _CONTRACT
