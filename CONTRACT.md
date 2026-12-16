# Study Mate — Integration Contract v1.0

Owner: **Member 5 (Backend & System Integration)**
Status: **frozen for the 17 Dec delivery**. Anything not written here is free; anything written here is a promise.
Base namespace: `studymate/v1` (MQTT) and `/api/v1` (HTTP).

Read this before writing code. If a field you need is missing, message Member 5 — do not invent a second shape.

---

## 0. Who owns what

| Part | Owner | Talks to the rest through |
|---|---|---|
| ESP32 firmware: PIR, RGB LED, DFPlayer, LCD eyes | Member 1 + Member 4 | MQTT: `dev/{id}/state`, `dev/{id}/cmd` in; `telemetry`, `events`, `ack`, `status` out |
| Face detection / head pose in the browser | Member 2 | HTTP `POST /api/v1/vision/frames` (MQTT alternative on the same topic) |
| State classification + session analysis | Member 3 | Sends per-window labels inside vision frames; reads `GET /sessions/{id}/summary` and `GET /stats/*`; may `POST /recommendations` |
| Animated eyes, expressions, alert behaviour on the device | Member 4 | Consumes `student_state` and `alert` from `dev/{id}/state`; firmware decides *how* to express it |
| Backend, DB, APIs, MQTT bridge, glue | Member 5 | everything |
| Web dashboard | Member 6 | REST + WebSocket `/api/v1/live` |

**The one rule that keeps us unblocked:** the backend never sends pixels, never sends model weights, and never decides how an eye looks. It sends *meaning* (`focused`, `alert.level = 2`). Firmware turns meaning into light and sound.

---

## 1. Conventions

- **Time**: ISO-8601 UTC with milliseconds and `Z`, e.g. `2026-12-17T18:04:11.250Z`. Never local time. Never epoch seconds in JSON.
- **IDs**: opaque strings, max 64 chars. Sessions look like `ses_01J...`, devices are chosen by the firmware (`esp32-a1b2c3`), commands `cmd_01J...`, events `evt_01J...`.
- **JSON only**, UTF-8, no BOM. Field names `snake_case`. Unknown fields are ignored on both sides — that is how we ship v1.1 without breaking anyone.
- **Numbers**: `confidence` and `score` are `0.0–1.0` unless stated. `brightness`, `volume` are `0–100`. `level` is `0|1|2`.
- **Errors (HTTP)**: non-2xx always returns
  ```json
  {"error": {"code": "session_not_running", "message": "Session ses_01J... is not running", "details": {}}}
  ```
  Codes: `bad_request` (400), `not_found` (404), `conflict` (409), `unprocessable` (422), `internal` (500).
- **Versioning**: the `v1` path segment is frozen. Additive fields are allowed inside v1. Removing or renaming a field means `v2`.

---

## 2. Enums (frozen — do not add values without telling everyone)

**`student_state`** — what the student is doing, per frame window:
`focused` · `distracted` · `drowsy` · `away` · `unknown`

**`session_status`**:
`running` · `paused` · `ended`

**`alert_level`**: `0` none · `1` nudge (soft) · `2` alert (strong)

**`eyes.expression`**: `happy` · `focused` · `sleepy` · `worried` · `sleep`

**`sound.clip`** (files on the DFPlayer SD card, `/mp3/0001.mp3` …):
`start_01` · `nudge_01` · `alarm_01` · `break_01` · `end_01`

**`command.type`**: `led.set` · `eyes.set` · `sound.play` · `alert.stop` · `session.start` · `session.end` · `display.message` · `device.reboot`

**`event.type`** (device → backend): `button.press` · `voice.command` · `alert.ack` · `session.request` · `device.error`

---

## 3. MQTT

Broker: anything standard (Mosquitto on a laptop / Raspberry Pi, or the embedded broker we ship for demos). **No auth in v1** — we are on a lab network. Client IDs must be unique per client (`esp32-a1b2c3`, `backend`, `sim-device`).

### 3.1 Topic map

| Direction | Topic | QoS | Retain | Purpose |
|---|---|---|---|---|
| device → backend | `studymate/v1/dev/{device_id}/status` | 1 | **yes** | online/offline + firmware info (LWT sets offline) |
| device → backend | `studymate/v1/dev/{device_id}/telemetry` | 0 | no | 1 Hz sensor snapshot |
| device → backend | `studymate/v1/dev/{device_id}/events` | 1 | no | button, voice command, alert ack, errors |
| device → backend | `studymate/v1/dev/{device_id}/ack` | 1 | no | command acknowledgement |
| device → backend | `studymate/v1/dev/{device_id}/vision` | 0 | no | *optional* alternative to the HTTP vision endpoint |
| backend → device | `studymate/v1/dev/{device_id}/state` | 1 | **yes** | desired presentation state (full snapshot) |
| backend → device | `studymate/v1/dev/{device_id}/cmd` | 1 | no | one-shot command |
| backend → dashboard | `studymate/v1/dash/{student_id}/state` | 1 | yes | mirror of live state for debugging (optional consumer) |

`{device_id}` is the exact string registered with `POST /api/v1/devices`. Subscribe with `studymate/v1/dev/+/state` etc. Do not subscribe to `#` in firmware.

### 3.2 `status` (device → backend, retained)

On connect:
```json
{"v": 1, "online": true, "ts": "2026-12-17T18:00:00.000Z",
 "firmware": "1.0.0", "ip": "192.168.1.42", "rssi": -58}
```
Last will (set at CONNECT time, topic `.../status`, retain true, QoS 1):
```json
{"v": 1, "online": false, "ts": null, "reason": "lwt"}
```
The backend marks a device `offline` after **90 s** with no `status`, `telemetry` or `events` message, whichever comes first.

### 3.3 `telemetry` (device → backend, QoS 0, ~1 Hz)

```json
{"v": 1, "ts": "2026-12-17T18:04:11.250Z",
 "motion": true, "light_lux": 320, "button": null, "uptime_s": 412}
```
- `motion` — PIR state at send time (`true` = movement in the last sample window). Required.
- `light_lux` — optional, integer, `null` if the sensor is absent.
- `button` — `null` normally; `"short"` / `"long"` on the sample where it was pressed.
- `uptime_s` — integer seconds since boot.

### 3.4 `events` (device → backend, QoS 1)

```json
{"v": 1, "id": "evt_01JG7K2Q9V", "ts": "2026-12-17T18:04:11.250Z",
 "type": "button.press", "data": {"button": "short"}}
```
```json
{"v": 1, "id": "evt_01JG7K2R1A", "ts": "2026-12-17T18:04:12.000Z",
 "type": "voice.command", "data": {"text": "ابدأ المذاكرة", "intent": "session.start"}}
```
```json
{"v": 1, "id": "evt_01JG7K2S4C", "ts": "2026-12-17T18:05:00.000Z",
 "type": "alert.ack", "data": {"alert_id": "alt_01JG7K1"}}
```
`data.intent` is optional; if present it must be one of the `command.type` values and the backend will execute it. If absent the backend only records the event.

### 3.5 `ack` (device → backend, QoS 1)

```json
{"v": 1, "command_id": "cmd_01JG7K3", "status": "ok", "error": null,
 "ts": "2026-12-17T18:04:13.100Z"}
```
`status` is `ok` or `error`. `error` is a short string when `status` is `error`. The backend marks the command `acked` or `failed`, and retries an unacked command **once** after 5 s.

### 3.6 `state` (backend → device, retained, QoS 1) — the main input to firmware

Full snapshot every time anything changes. Firmware keeps the last one and applies it idempotently.

```json
{
  "v": 1,
  "ts": "2026-12-17T18:04:11.250Z",
  "session_id": "ses_01JG7K0",
  "session_status": "running",
  "student_state": "focused",
  "student_state_since": "2026-12-17T18:01:00.000Z",
  "alert": {"level": 0, "active": false, "reason": null, "alert_id": null},
  "eyes": {"expression": "FOCUSED_CALM_EYES", "blink": true},
  "led": {"color": "#22C55E", "brightness": 60, "effect": "solid"},
  "sound": {"enabled": true, "volume": 12},
  "actuators": {"device_mode": "STUDY_FLOW", "lcd_eye_expression": "FOCUSED_CALM_EYES",
                "rgb_led_color": "GREEN", "rgb_hex": "#22C55E",
                "speaker_track": "NONE", "alert_level": 0},
  "message": null
}
```
- `session_status: "ended"` or `"idle"` means "no session" — device goes to idle eyes.
- `message` is a short Arabic string for the LCD (`"خد بريك ٥ دقايق"`) or `null`.
- The presentation is the team contract's own states map
  (`contracts/cv_features_v1.json` → `states`, copied verbatim from Member 3's
  `member4_state_machine_contract.states`). There is no second palette: the same state
  publishes the same `rgb_hex` on this topic and on `studymate/{device_id}/actuators/state`.
  Only the LED animation (`effect`) is ours; the contract has no field for it.

| granular state | student_state | device_mode | rgb_hex | effect | lcd_eye_expression | speaker_track |
|---|---|---|---|---|---|---|
| FOCUSED | focused | STUDY_FLOW | `#22C55E` | solid | FOCUSED_CALM_EYES | NONE |
| PHONE_DISTRACTION | distracted | PHONE_ALERT | `#EF4444` | pulse | STERN_GLARE_EYES | PUT_PHONE_AWAY_PROMPT |
| LOOKING_AWAY | distracted | GENTLE_NUDGE | `#F59E0B` | pulse | CURIOUS_SIDE_GLANCE | GENTLE_FOCUS_CHIME |
| DROWSY_HEAD_DOWN | drowsy | FATIGUE_WARNING | `#A855F7` | breathe | SLEEPY_BLINK_EYES | TAKE_A_BREAK_CHIME |
| ABSENT_NO_FACE | away | AWAY_STANDBY | `#3B82F6` | solid | SEARCHING_IDLE_EYES | NONE |
| UNCERTAIN | unknown | TRACKING_RECOVERY | `#EAB308` | solid | NEUTRAL_BLINK_EYES | NONE |

- `distracted` covers two granular states. When the model says which one, both topics carry
  that one; when nothing says, the milder `LOOKING_AWAY` presentation is used.
- `speaker_track` is the contract's track for the state, but it is published as `NONE` until
  Member 3's model opens its audio gate (`should_trigger_audio_alert` in
  `member4_state_machine`). The contract names which sound belongs to the state; the model
  decides whether it plays now. Without that gate a single-frame head turn would chirp.
- If the model service is down or answers without `member4_state_machine`, the same six
  fields are filled from the contract's states map and `presentation_source` is `"contract"`
  instead of `"model"`. A null `device_mode` is never published.

### 3.7 `cmd` (backend → device, QoS 1)

```json
{"v": 1, "id": "cmd_01JG7K3", "ts": "2026-12-17T18:04:12.000Z",
 "type": "sound.play", "params": {"clip": "nudge_01", "volume": 12},
 "expires_at": "2026-12-17T18:04:42.000Z"}
```
Firmware: execute, then publish `ack`. If `expires_at` has passed, do not execute — ack with `status: "ok"` and `error: "expired"`.

`params` per type:
| type | params |
|---|---|
| `led.set` | `{"color": "#RRGGBB", "brightness": 0-100, "effect": "solid\|pulse\|breathe"}` |
| `eyes.set` | `{"expression": "<eyes.expression>", "blink": bool}` |
| `sound.play` | `{"clip": "<sound.clip>", "volume": 0-100}` |
| `alert.stop` | `{}` |
| `session.start` | `{"session_id": "...", "planned_minutes": 25}` |
| `session.end` | `{"session_id": "...", "reason": "user"}` |
| `display.message` | `{"text": "…", "seconds": 5}` |
| `device.reboot` | `{}` |

### 3.8 Retained-state warning

`state` and `status` are retained, so a device that reconnects immediately gets the last truth without asking. Never publish `state` from the firmware. Never publish `status` from the backend.

---

## 4. HTTP API

Base: `http://<host>:8080/api/v1`. Interactive docs: `GET /docs`, machine-readable: `GET /openapi.json`.

### 4.1 Endpoints

| Method | Path | Who calls it | Purpose |
|---|---|---|---|
| GET | `/health` | all | liveness + MQTT/DB status |
| GET | `/config` | dashboard, team | the live thresholds (so nobody hardcodes 90 s twice) |
| POST | `/students` | dashboard | create student |
| GET | `/students/{student_id}` | dashboard | read student |
| POST | `/devices` | dashboard / backend setup | register or re-pair a device |
| GET | `/devices?student_id=` | dashboard | list devices + online state |
| POST | `/sessions` | dashboard, device | start a session |
| GET | `/sessions/{session_id}` | all | one session |
| GET | `/sessions?student_id=&from=&to=&limit=` | dashboard | session list |
| POST | `/sessions/{session_id}/pause` | dashboard | pause |
| POST | `/sessions/{session_id}/resume` | dashboard | resume |
| POST | `/sessions/{session_id}/end` | dashboard, device | end + return summary |
| GET | `/sessions/{session_id}/summary` | Member 3, dashboard | totals, per-state seconds, score, alerts |
| POST | `/vision/frames` | Member 2 | push vision frames (batch) |
| GET | `/devices/{device_id}/state` | dashboard | current live state |
| POST | `/devices/{device_id}/commands` | dashboard | remote control |
| GET | `/commands?device_id=&limit=` | dashboard | recent commands + their ack status |
| GET | `/commands/{command_id}` | dashboard | one command's status |
| GET | `/events?session_id=&since=&limit=` | dashboard | event log |
| GET | `/stats/daily?student_id=&date=` | dashboard | one day |
| GET | `/stats/overview?student_id=&days=7` | dashboard | trend |
| GET | `/recommendations?student_id=` | dashboard | recommendations |
| POST | `/recommendations` | Member 3 | publish a recommendation |
| POST | `/recommendations/{id}/feedback` | dashboard | accepted / rejected |
| WS | `/live?student_id=` | dashboard | live push |

### 4.2 `POST /vision/frames` — the contract with Member 2 and Member 3

Member 2 posts frames at **1 Hz** (batch up to 300 frames, e.g. one flush every 5 s). The label comes from Member 3's model — Member 2 fills whatever the model returned; if the model is not wired yet, send `"state": null` and the backend will keep the previous state and only count presence.

Request:
```json
{
  "device_id": "esp32-a1b2c3",
  "session_id": "ses_01JG7K0",
  "frames": [
    {"ts": "2026-12-17T18:04:11.000Z",
     "face_present": true, "face_count": 1,
     "head_yaw": -4.2, "head_pitch": 7.8,
     "state": "focused", "confidence": 0.87,
     "source": "browser-cv"}
  ]
}
```
- `ts` — capture time on the laptop, not send time. The backend orders by it.
- `head_yaw` degrees, negative = left, positive = right; `head_pitch` positive = looking down. Range `-90..90`.
- `state` — one of `student_state`, or `null` if the classifier did not run this frame.
- `confidence` — model confidence for `state`, `0..1`.
- `session_id` optional: if omitted the backend attaches the frame to the running session of that device.

Response:
```json
{"accepted": 5, "rejected": 0,
 "session_id": "ses_01JG7K0",
 "state": {"student_state": "focused", "since": "2026-12-17T18:01:00.000Z",
           "alert_level": 0, "alert_active": false}}
```
Idempotency: frames with a `ts` older than the last accepted frame of the session are **dropped** (counted in `rejected`), so a retry cannot double-count time. A batch is capped at **300 frames** (5 minutes at 1 Hz) — a bigger one is rejected with `422`.

If the device has no running or paused session, frames are **dropped** and the response is `{"accepted": 0, "rejected": <n>, "session_id": null, ...}` with HTTP 200 — not an error. The browser must not treat that as a failure; it just keeps posting.

### 4.3 Session lifecycle

```
POST /sessions            -> running
  POST /pause             -> paused   (auto-pause also happens after 180 s of "away")
  POST /resume            -> running
  POST /end               -> ended    (terminal; cannot be resumed)
```
Rules:
- Only one `running` or `paused` session per device at a time → `409 conflict`.
- `end` computes the summary and publishes `session_status: "ended"` state.
- A session that receives no frames and no telemetry for 30 min is auto-ended by the backend with `reason: "idle_timeout"`.

### 4.4 State machine inside the backend (Member 5 owns this; Member 3 supplies labels)

1. **Smoothing**: the last `5` frames' labels are majority-voted. If the winning confidence `< 0.5`, the state becomes `unknown`.
2. **Presence overrides**: `face_present = false` for `60 s` → `away`. Face back → back to the smoothed label.
3. **Alert policy** (timers are on frame time, so a compressed demo behaves the same as a real session):

| Condition | Alert | Action |
|---|---|---|
| `distracted` continuously ≥ 90 s | level 1 | `led` amber pulse, `sound.play nudge_01`, cooldown 300 s |
| `drowsy` continuously ≥ 20 s | level 2 | `led` red breathe, `sound.play alarm_01`, cooldown 120 s |
| `away` continuously ≥ 180 s | level 0 | auto-pause the session, eyes sleep |
| `focused` streak ≥ 25 min | level 1 | suggest a break: `message`, `sound.play break_01`, cooldown 600 s |
| `alert.ack` event or dashboard `alert.stop` | — | alert cleared, cooldown applies |

4. **Unknown frames** (`state: null`, low confidence, or the 5-frame window has no majority) count as `unknown_s`: tracked time, zero score, no alert. That keeps the denominator honest instead of pretending the student was focused.
5. **Score** at end: `100 * (focus + 0.5*distracted + 0.2*drowsy) / total_tracked_seconds`, clamped `0..100`. `away` counts as tracked but scores 0. This formula is the one the report uses — if Member 3 wants a different one, it has to be agreed, not silently changed.

### 4.5 Remote control

`POST /devices/{device_id}/commands`
```json
{"type": "sound.play", "params": {"clip": "nudge_01"}, "session_id": "ses_01JG7K0"}
```
Response:
```json
{"id": "cmd_01JG7K3", "device_id": "esp32-a1b2c3", "type": "sound.play",
 "status": "sent", "created_at": "2026-12-17T18:04:12.000Z", "acked_at": null}
```
`status`: `pending` → `sent` → `acked` | `failed`. Poll `GET /commands/{id}` or listen on the WebSocket.

### 4.6 WebSocket `/live`

Connect: `ws://<host>:8080/api/v1/live?student_id=stu_01J...`. Server sends JSON messages, no client messages required (a client `{"type":"ping"}` gets `{"type":"pong"}`):

```json
{"type": "hello", "data": {"server_time": "2026-12-17T18:00:00.000Z", "version": "1.0.0"}}
{"type": "state", "data": { /* the same object as dev/{id}/state */ }}
{"type": "event", "data": {"id": "evt_...", "session_id": "ses_...", "ts": "...", "type": "alert.raised", "severity": "warn", "payload": {}}}
{"type": "session", "data": {"id": "ses_...", "status": "running", "started_at": "...", "planned_minutes": 25}}
{"type": "command", "data": {"id": "cmd_...", "status": "acked"}}
```
A `state` message is pushed at most 1/s per student. This is what Member 6's dashboard binds to.

---

## 5. Database schema (SQLite; Postgres-compatible SQL)

Written by the backend, read by nobody else. Listed here so Member 3 can query it directly for analysis and so the team knows where data lives.

```sql
CREATE TABLE students (
  id TEXT PRIMARY KEY, name TEXT NOT NULL,
  created_at TEXT NOT NULL, settings_json TEXT NOT NULL DEFAULT '{}');

CREATE TABLE devices (
  id TEXT PRIMARY KEY, student_id TEXT NOT NULL REFERENCES students(id),
  name TEXT NOT NULL, firmware TEXT, last_seen_at TEXT, online INTEGER NOT NULL DEFAULT 0);

CREATE TABLE sessions (
  id TEXT PRIMARY KEY, student_id TEXT NOT NULL REFERENCES students(id),
  device_id TEXT NOT NULL REFERENCES devices(id),
  subject TEXT, planned_minutes INTEGER,
  status TEXT NOT NULL,              -- running | paused | ended
  started_at TEXT NOT NULL, ended_at TEXT,
  end_reason TEXT,
  focused_s INTEGER NOT NULL DEFAULT 0, distracted_s INTEGER NOT NULL DEFAULT 0,
  drowsy_s INTEGER NOT NULL DEFAULT 0, away_s INTEGER NOT NULL DEFAULT 0,
  unknown_s INTEGER NOT NULL DEFAULT 0,   -- tracked but unclassified; counts in the denominator
  alerts INTEGER NOT NULL DEFAULT 0, score REAL);

CREATE TABLE state_samples (       -- one row per vision frame
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL REFERENCES sessions(id),
  ts TEXT NOT NULL, state TEXT, confidence REAL,
  face_present INTEGER NOT NULL, head_yaw REAL, head_pitch REAL, source TEXT);
CREATE INDEX idx_samples_session_ts ON state_samples(session_id, ts);

CREATE TABLE events (
  id TEXT PRIMARY KEY, session_id TEXT, device_id TEXT, student_id TEXT,
  ts TEXT NOT NULL, type TEXT NOT NULL, severity TEXT NOT NULL DEFAULT 'info',
  payload_json TEXT NOT NULL DEFAULT '{}');

CREATE TABLE commands (
  id TEXT PRIMARY KEY, device_id TEXT NOT NULL, session_id TEXT,
  type TEXT NOT NULL, params_json TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL, created_at TEXT NOT NULL, acked_at TEXT, error TEXT);

CREATE TABLE recommendations (
  id TEXT PRIMARY KEY, student_id TEXT NOT NULL, session_id TEXT,
  created_at TEXT NOT NULL, kind TEXT NOT NULL,
  text_ar TEXT NOT NULL, text_en TEXT,
  evidence_json TEXT NOT NULL DEFAULT '{}', accepted INTEGER);
```

`state_samples` is the raw record (Member 3's ground truth for offline analysis). `sessions` holds the rolled-up counters so the dashboard does not scan frames.

---

## 5b. The CV feature seam (Member 2 -> Member 3 -> backend)

Source of truth: `contracts/cv_features_v1.json`, which is Member 3's
`team_integration_contracts.json -> upstream_inputs.member2_cv_full_v3_schema.required_fields`,
verbatim and in order, with the value space taken from the shipped fixtures
(`contracts/cv_fixtures_v3.json`).

- **37 fields, fixed order.** The order is the model's input order, not a schema detail.
- `POST /api/v1/cv/features` takes `{device_id, session_id?, row, features}`: `row` is the CV
  row Hagar's app emits today, `features` is the 37-field vector.
- Validation is strict: a missing field, an unknown field, a wrong type or an out-of-range
  value is a **422 that names the field**. Nothing is dropped silently, and the schema never
  shrinks to what the camera happens to emit.
- `GET /api/v1/health` reports `cv_contract.count = 37` and whether the names are loaded.

Two traps, both of which fail *quietly* if the backend does not guard them:

1. **`head_pitch`, `head_yaw`, `head_roll` are degrees x 1e-3, not degrees.** A frame sent in
   whole degrees (8.791 instead of 0.008791) is rejected with a message saying so. The model
   would otherwise accept it and return confident nonsense.
2. **`head_pose` is categorical** (`forward|down|left|right|up|MISSING`) and exists *alongside*
   the numeric `head_pitch/yaw/roll`. Both are required; do not derive one from the other and
   do not default it when the pose is invalid. `MISSING` is a literal string, not null.
   Same for `gaze_direction`.

Other unit facts that are easy to get wrong: `face_conf` is 0-100 (not 0-1), `gazePoint_x/y`
are screen pixels (Member 3 divides by 1280/720), and `hand_obj_interaction` is only
meaningful when both the hand and phone models ran.

### The seven endpoints the contract names on the backend

`GET /`, `GET /docs`, `GET /api/v1/health`, `GET /api/v1/model/metrics`,
`POST /api/v1/predict/frame`, `POST /api/v1/predict/batch`, `POST /api/v1/analyze/session`.

The three prediction routes delegate to Member 3's model service (`SM_ML_URL`, default
`http://127.0.0.1:8001`) and validate the payload first. If that service is down the backend
returns **503 `model_unavailable`** with the reason — it never invents a prediction.

Known limitation in Member 3's service today: it returns **500 on JSON `null`** in a nullable
field, because its preprocessing hits an object-dtype column. The backend keeps the truth
(`null`) in the database, fills `0.0` only for the model call, and reports the filled field
names in `nulls_filled_for_model`. Their fix, not ours.

## 6. Timing budget (what "works" means) — and what was measured

Measured 14 Dec 2026 with `tools/bench.py` and `tools/bench_ws.py`, broker + backend +
device simulator + HTTP client all on one Linux machine over loopback, SQLite in WAL
mode, no TLS. Raw numbers: `docs/bench.json`. These are the floor, not the lab-WiFi number.

| Path | Budget | Measured | Notes |
|---|---|---|---|
| vision frame → state recomputed (POST returns) | ≤ 200 ms | **p50 4.2 ms, p99 7.1–8.0 ms** over 190 s at exactly 1 Hz, 0 errors, 0 requests over 200 ms | one frame per request, which is how the browser sends it |
| state change → MQTT `state` published | ≤ 100 ms | not separated: the publish happens inside the same request, so it is inside the p99 above | retained, QoS 1 |
| `state` published → device applied | ≤ 300 ms on the lab WiFi | **not measured** — the device is a simulator on loopback | the only number here that needs the real board |
| command created → ack recorded | ≤ 2 s | **p50 40 ms, max 56 ms** (10 round trips) | backend → broker → device → ack → backend |
| dashboard WS push after a state change | ≤ 100 ms | **p50 3.3 ms, p95 3.6 ms** (40 samples) | includes the POST that caused it |
| frame ingestion, batched | — | **24 000–50 000 frames/s** (300 frames/request) | 6 000 frames in 0.12 s; the two runs differ by cache warmth |
| 1 Hz × 6 h session on disk | ≤ ~150 MB | **5.4–7.5 MB for 21 600 frames** (150–228 B/frame) | all 21 600 rows written through the API, then the sqlite file measured |
| backend memory at 1 Hz | — | **48.7 MB steady, +0.1 MB over 100 s** | RSS, 100 frames |

---

## 7. Open decisions (need the team, not code)

1. **Broker host.** Whose laptop / Pi runs Mosquitto, and what is its IP? Firmware needs one constant.
2. **Device ID scheme.** Proposal: `esp32-` + last 3 bytes of the MAC. Member 1 confirms.
3. **Who writes the classifier labels into the frames** — Member 2's browser code or Member 3's service? The contract assumes the browser calls a local JS model (or a localhost Python service) and fills `state` + `confidence`. Either is fine; it must be decided so nobody waits.
4. **Sound files.** Five mp3s on the SD card, numbered `0001..0005`. Someone has to record them.
5. **Language of the LCD messages.** Contract allows Arabic; the LCD font must have Arabic glyphs. Member 4 confirms.
