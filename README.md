# Study Mate — backend & integration (Member 5)

Reference implementation of the glue: MQTT, REST, database, session state machine,
device simulator, vision-feed simulator, and a reference dashboard.

**The contract is `CONTRACT.md`.** It is what unblocks the other five people. Read it first.

```
ESP32 (M1+M4)  ──MQTT──▶  backend  ◀──HTTP 1 Hz──  browser CV (M2) + model (M3)
   ▲  LED / eyes / sound    │  │
   └──── state + commands ──┘  └──REST + WebSocket──▶  dashboard (M6)
                                 └── SQLite ──▶ sessions, frames, events, commands
```

## What actually runs right now

Verified on 11 Dec, `python demo.py`: **10/10 checks pass** — broker, backend, device
simulator and vision feed in one process tree, with the real MQTT topics and the real
alert policy:

- device connects, publishes retained status, backend marks it online
- `session.start` command → device **acks** it (MQTT QoS 1, ack recorded in the DB)
- 1 660 vision frames over REST → state machine produces `focused → distracted → drowsy → away → focused`
- distracted 90 s → **alert level 1** (amber pulse + `sound.play nudge_01`, acked)
- drowsy 20 s → **alert level 2** (red breathe + `alarm_01`, acked)
- away 180 s → **session auto-paused**; face returns → auto-resumed
- `end` → per-state seconds, focus score **76.9**, 2 alerts, 1 recommendation
- device told `session_status: idle`

## Read this first

`HANDOVER.md` (Arabic) is the one-page list of what Mohamed personally does, in order,
with what "working" looks like at each step. Everything below is the detail behind it.

## 60-second start

Windows (Mohamed's machine):

```bat
start_windows.bat
```

Linux / macOS:

```bash
./run_demo.sh            # 20x speed, ~85 s
SPEED=60 ./run_demo.sh   # ~30 s
```

Then open `http://127.0.0.1:8090/` for the dashboard and `http://127.0.0.1:8090/docs`
for the generated API docs (that page *is* the REST contract, live).

Running the pieces separately (what you do on hardware day):

```bash
./run_server.sh          # or run_server.bat on Windows: broker + backend only, prints the LAN IP
python sim/device_sim.py --device-id esp32-a1b2c3 --broker 192.168.1.10
python sim/vision_sim.py --base-url http://127.0.0.1:8080 --speed 20
```

### Checking real hardware against the contract

```bash
python tools/check_device.py --broker 192.168.1.10                    # 13 checks, no backend needed
python tools/check_device.py --broker 192.168.1.10 --api http://192.168.1.10:8080
```

It listens to `status`/`telemetry`/`events`, validates the payload shapes and the 1 Hz
rate, then publishes one `display.message` command and waits for the device's `ack`.
Every FAIL names the contract clause the firmware breaks, so the board gets fixed
before the dashboard is wired to it.

## Where the ESP32 plugs in

Point the firmware at the same broker and these five topics (CONTRACT.md §3):

| firmware does | topic |
|---|---|
| publish retained `{"online":true,...}` on boot, LWT `{"online":false}` | `studymate/v1/dev/{id}/status` |
| publish PIR + light + button, 1 Hz | `studymate/v1/dev/{id}/telemetry` |
| subscribe — apply LED / eyes / sound / alert | `studymate/v1/dev/{id}/state` (retained) |
| subscribe — one-shot actions | `studymate/v1/dev/{id}/cmd` |
| publish `{"command_id":...,"status":"ok"}` after every cmd | `studymate/v1/dev/{id}/ack` |

`sim/device_sim.py` is the reference behaviour: if it works there, it works on the board.
The firmware never decides *what* state the student is in, and the backend never decides
*how* an eye looks — that split is the whole reason six people can work in parallel.

## Layout

```
CONTRACT.md            the frozen integration contract (v1.0)
HANDOVER.md            محمد: إيه اللي يعمله بالظبط، بالترتيب
README-AR.md           نفس اللي هنا بالعربي، أقصر
studymate/
  app.py               FastAPI routes + WebSocket  (CONTRACT §4)
  engine.py            session state machine, alert policy, MQTT publish  (§4.4)
  bus.py               paho MQTT client, topic parsing, retained state
  db.py                SQLite schema + helpers      (§5)
  analytics.py         daily/overview stats + rule-based recommendations
  schemas.py           request/response models → /docs and openapi.json
  config.py            every threshold, env-overridable (SM_*)
sim/device_sim.py      ESP32 simulator (reference firmware behaviour)
sim/vision_sim.py      1 Hz vision/ML feed simulator, scripted scenarios
sim/scenarios/         demo timeline (35 logical minutes)
web/index.html         reference dashboard (Member 6 owns the real one)
demo.py                end-to-end demo + integration test, prints PASS/FAIL
tests/test_api.py      15 tests: state machine, policy, idempotency, summary, stats
tools/run_broker.py    embedded MQTT broker for demos (Mosquitto on hardware day)
tools/check_device.py  conformance check for the real ESP32: topics, payloads, 1 Hz, cmd->ack
tools/bench.py         measured latency, throughput and 6-hour disk volume -> docs/bench.json
tools/bench_ws.py      dashboard push latency
tools/bootstrap.py     venv + install + run, the only logic behind the .bat files
tools/make_demo_video.py  renders docs/demo-transcript.txt into a 60 s fallback video
firmware/              reference ESP32 sketch that speaks the contract (compiles, never flashed)
run_server.bat / .sh   broker + backend only, prints the LAN IP to give the firmware
docs/demo-fallback.mp4 62-second recording of the whole chain, for when the live demo dies
docs/dashboard.png     screenshot of the running dashboard
```

## Configuration (env)

| var | default | meaning |
|---|---|---|
| `SM_PORT` | 8080 | HTTP port |
| `SM_DB` | studymate.db | SQLite file |
| `SM_MQTT_HOST` / `SM_MQTT_PORT` | 127.0.0.1 / 1883 | broker |
| `SM_MQTT` | 1 | 0 = REST-only, no broker |
| `SM_DISTRACTED_ALERT` / `SM_DROWSY_ALERT` | 90 / 20 | seconds before an alert |
| `SM_AWAY_PAUSE` | 180 | seconds away before auto-pause |
| `SM_FOCUS_BREAK` | 1500 | focus streak that triggers a break suggestion |
| `SM_MIN_CONF` | 0.5 | below this the frame is `unknown` |
| `SM_DEVICE_TIMEOUT` | 90 | device marked offline |

## The 37-feature seam (Member 2 -> Member 3 -> device)

`contracts/cv_features_v1.json` is the contract: 37 fields, Member 3's order and units.
`POST /api/v1/cv/features` validates every field and never shrinks the schema.

```bash
# with Member 3's service running on :8001
python tools/e2e_ml.py --ml-dir "/path/to/StudyMate (Member3)"   # 7/7 checks, real LightGBM
python tools/synth_features.py --speed 10                        # 220 synthetic vectors, 1 Hz
python -m pytest tests/ -q                                       # 42 collected: 33 pass, 8 skip without Member 3
```

Measured tonight with the real model: 220 synthetic 37-field vectors produced
focused -> distracted -> drowsy -> away through the device state machine, 4 transitions,
all six shipped fixtures return their expected granular state, and a frame sent in whole
degrees instead of degrees x 1e-3 is refused with 422 instead of being answered.

## Tests and measurements

CI runs `python -m pytest -q` on every push and pull request, and nothing else: the live-model
checks skip themselves when the model is not there. One of the tests regenerates
`docs/openapi.json` from the app and fails when the two disagree, because that file is what the
other members read as the API contract; `python tests/test_openapi_current.py --write` brings it
back in line.

```bash
python -m pytest tests/ -q          # 33 passed, 8 skipped (the skips need Member 3's model on :8001)
python demo.py --speed 60           # 10/10 checks
python tools/check_device.py --broker 127.0.0.1   # 13/13 against the simulator
python tools/bench.py --soak 100 --burst 6000     # writes docs/bench.json
python tools/bench_ws.py                          # dashboard push latency
```

Measured 14 Dec 2026 (loopback, one machine): 1 Hz frame POST p50 4.2 ms / p99 8.0 ms,
command → ack p50 40 ms, state → WebSocket p50 3.3 ms, batched ingestion 24k–50k
frames/s, and a full 6-hour session's 21 600 frames take 5.4–7.5 MB on disk. The one
number that still needs the real board is `state` published → device applied.

## If the live demo dies on the day

`docs/demo-fallback.mp4` is a 62-second recording of the real output of `demo.py`
(10/10 checks, session summary, score). Re-render it after any change:

```bash
python demo.py --speed 60 --transcript docs/demo-transcript.txt
python tools/make_demo_video.py
```

## Known limits (deliberate, not forgotten)

- **No auth.** Lab network only. Add a broker password and an API token before anything leaves the room.
- **One student per device.** The schema allows more; the runtime assumes one.
- **SQLite.** Fine for a 6-hour session; swap to Postgres if two backends ever run at once.
- **Recommendations are rules**, clearly marked, in `analytics.py`. Member 3 replaces them through `POST /api/v1/recommendations` — same table, same shape, no other change.
- **Voice commands**: the device sends text + optional `intent`; there is no NLU here. If `intent` is present the backend executes it, otherwise it just logs.
- **Demo time compression** (`--speed`) is honest: the state machine runs on frame timestamps, so alerts and counters match a real session. `started_at` stays wall clock, so the dashboard timer shows real elapsed time.
- **All measured numbers are loopback numbers** on one Linux box. The only path that needs the real board is `state` published → device applied; everything else is in CONTRACT.md §6 with its measurement.
- **The reference firmware has never run on hardware.** It compiles clean for `esp32:esp32 4.0.0`; that is the whole claim.
