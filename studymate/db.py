"""SQLite store. One connection + a lock; WAL so a reader never blocks a writer."""
from __future__ import annotations

import json
import sqlite3
import threading
from typing import Any, Iterable

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS students (
  id TEXT PRIMARY KEY, name TEXT NOT NULL,
  created_at TEXT NOT NULL, settings_json TEXT NOT NULL DEFAULT '{}');

CREATE TABLE IF NOT EXISTS devices (
  id TEXT PRIMARY KEY, student_id TEXT NOT NULL REFERENCES students(id),
  name TEXT NOT NULL, firmware TEXT, last_seen_at TEXT,
  online INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, student_id TEXT NOT NULL REFERENCES students(id),
  device_id TEXT NOT NULL REFERENCES devices(id),
  subject TEXT, planned_minutes INTEGER,
  status TEXT NOT NULL,
  started_at TEXT NOT NULL, ended_at TEXT,
  end_reason TEXT,
  focused_s INTEGER NOT NULL DEFAULT 0, distracted_s INTEGER NOT NULL DEFAULT 0,
  drowsy_s INTEGER NOT NULL DEFAULT 0, away_s INTEGER NOT NULL DEFAULT 0,
  unknown_s INTEGER NOT NULL DEFAULT 0,
  alerts INTEGER NOT NULL DEFAULT 0, score REAL);

CREATE TABLE IF NOT EXISTS state_samples (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  ts TEXT NOT NULL, state TEXT, confidence REAL,
  face_present INTEGER NOT NULL, head_yaw REAL, head_pitch REAL, source TEXT);
CREATE INDEX IF NOT EXISTS idx_samples_session_ts ON state_samples(session_id, ts);

CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, session_id TEXT, device_id TEXT, student_id TEXT,
  ts TEXT NOT NULL, type TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'info',
  payload_json TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);

CREATE TABLE IF NOT EXISTS commands (
  id TEXT PRIMARY KEY, device_id TEXT NOT NULL, session_id TEXT,
  type TEXT NOT NULL, params_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL, created_at TEXT NOT NULL, acked_at TEXT, error TEXT);

CREATE TABLE IF NOT EXISTS cv_features (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT, device_id TEXT, student_id TEXT,
  stream_id TEXT NOT NULL, frame_id INTEGER NOT NULL,
  ts TEXT NOT NULL, source TEXT, tracking_quality TEXT,
  state TEXT, confidence REAL,
  complete INTEGER NOT NULL, missing_json TEXT NOT NULL DEFAULT '[]',
  features_json TEXT NOT NULL, raw_json TEXT NOT NULL,
  UNIQUE(stream_id, frame_id));
CREATE INDEX IF NOT EXISTS idx_cv_session_ts ON cv_features(session_id, ts);

CREATE TABLE IF NOT EXISTS recommendations (
  id TEXT PRIMARY KEY, student_id TEXT NOT NULL, session_id TEXT,
  created_at TEXT NOT NULL, kind TEXT NOT NULL,
  text_ar TEXT NOT NULL, text_en TEXT,
  evidence_json TEXT NOT NULL DEFAULT '{}', accepted INTEGER);
"""


class Store:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    # -- primitives ---------------------------------------------------------
    def all(self, sql: str, params: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [dict(r) for r in rows]

    def one(self, sql: str, params: Iterable[Any] = ()) -> dict | None:
        rows = self.all(sql, params)
        return rows[0] if rows else None

    def scalar(self, sql: str, params: Iterable[Any] = ()):
        row = self.one(sql, params)
        return next(iter(row.values())) if row else None

    def run(self, sql: str, params: Iterable[Any] = ()) -> None:
        with self._lock:
            self._conn.execute(sql, tuple(params))
            self._conn.commit()

    def runmany(self, sql: str, rows: list[tuple]) -> None:
        with self._lock:
            self._conn.executemany(sql, rows)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def jloads(raw: str | None, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def jdumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
