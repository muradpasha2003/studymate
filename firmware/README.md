# Reference firmware (insurance, not the deliverable)

`studymate_esp32/studymate_esp32.ino` speaks CONTRACT.md v1.0 exactly: retained
`status` with an LWT, 1 Hz `telemetry`, `events` on the button, an `ack` after every
`cmd`, and it applies the retained `state` (LED colour, eyes expression, alert,
LCD message).

**What is verified:** it compiles clean against `esp32:esp32 4.0.0` —
1 010 053 bytes of flash (77 %), 51 220 bytes of RAM (15 %), libraries PubSubClient
2.8 and ArduinoJson 7.4.3.

**What is not verified:** it has never run on a board. No pin has been checked against
real hardware, the DFPlayer frame is from the datasheet, and the WiFi/Broker values are
placeholders. Treat it as a known-good starting point for Member 1, not as a working
device.

## Change these four lines before flashing

```cpp
static const char *WIFI_SSID   = "YOUR_WIFI";
static const char *WIFI_PASS   = "YOUR_PASSWORD";
static const char *BROKER_HOST = "192.168.1.10";   // the laptop running run_server
static const char *DEVICE_ID   = "esp32-a1b2c3";   // must match POST /api/v1/devices
```

Then register the same `DEVICE_ID` in the backend, and run:

```bash
python tools/check_device.py --broker 192.168.1.10
```

Thirteen checks. Every failure names the contract clause the firmware breaks.

## Wiring (the sketch's defaults)

| signal | ESP32 pin | note |
|---|---|---|
| PIR data | GPIO 27 | digital, HIGH = motion |
| RGB LED R / G / B | GPIO 25 / 26 / 32 | PWM through 220 Ω resistors |
| push button | GPIO 33 | to GND, internal pull-up |
| LDR (optional) | GPIO 34 | analog; set `PIN_LIGHT = -1` if absent |
| DFPlayer RX / TX | GPIO 16 / 17 | Serial2 at 9600 baud, 1 kΩ in series on RX |

Do not use GPIO 19/20 (USB) or the strapping pins for anything here.

## Flash

```bash
arduino-cli lib install PubSubClient ArduinoJson
arduino-cli compile --fqbn esp32:esp32:esp32 firmware/studymate_esp32
arduino-cli upload  --fqbn esp32:esp32:esp32 -p /dev/ttyUSB0 firmware/studymate_esp32
```

On Windows the port is `COM4` or similar; the Arduino IDE does the same job.

## What is deliberately left out

| piece | owner | where |
|---|---|---|
| animated eyes on the LCD | Member 4 | `renderEyes()` — currently a `Serial.printf` |
| voice commands | Member 4 (if time allows) | publish `voice.command` on `events` with an optional `intent` |
| the actual face detection | Member 2 | runs in the browser, not on the ESP32 |
| the classifier | Member 3 | sends `state` + `confidence` inside each vision frame |

The backend never tells the board *how* to look; it says `focused` or `alert.level = 2`
and the board decides. That split is why this file is short.
