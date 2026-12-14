/*
 * Study Mate — reference ESP32 firmware (CONTRACT.md v1.0)
 * --------------------------------------------------------
 * This is the firmware side of the contract, written so the demo survives if the
 * real firmware is late. It speaks exactly the topics and payloads in CONTRACT.md §3:
 *
 *   out: dev/{id}/status    (retained, LWT)      dev/{id}/telemetry (1 Hz)
 *        dev/{id}/events    (button)             dev/{id}/ack     (after every cmd)
 *   in : dev/{id}/state     (retained)           dev/{id}/cmd
 *
 * What it does NOT do: draw the animated eyes on the LCD (Member 4), or the
 * voice-command recognition. Both are hooks marked TODO below.
 *
 * Libraries: PubSubClient, ArduinoJson (v7).
 * Board: "ESP32 Dev Module" (esp32:esp32:esp32).
 *
 * Compiled clean against esp32:esp32 4.0.0. Never run on a real board — see
 * firmware/README.md for what that means.
 */

#include <WiFi.h>
#include <PubSubClient.h>
#include <ArduinoJson.h>
#include <time.h>

// ---------------------------------------------------------------- configure me
static const char *WIFI_SSID   = "YOUR_WIFI";
static const char *WIFI_PASS   = "YOUR_PASSWORD";
static const char *BROKER_HOST = "192.168.1.10";   // the laptop running the backend
static const uint16_t BROKER_PORT = 1883;
static const char *DEVICE_ID   = "esp32-a1b2c3";   // must match POST /api/v1/devices

// pins (change to match the wiring sheet in firmware/README.md)
static const int PIN_PIR     = 27;
static const int PIN_LED_R   = 25;
static const int PIN_LED_G   = 26;
static const int PIN_LED_B   = 32;
static const int PIN_BUTTON  = 33;
static const int PIN_LIGHT   = 34;   // optional LDR, -1 if absent
static const int PIN_DFPLAYER_TX = 17;
static const int PIN_DFPLAYER_RX = 16;

// ---------------------------------------------------------------- constants
static const char *TOPIC_STATUS;
static const char *TOPIC_TELEMETRY;
static const char *TOPIC_EVENTS;
static const char *TOPIC_ACK;
static const char *TOPIC_STATE;
static const char *TOPIC_CMD;

WiFiClient net;
PubSubClient mqtt(net);
unsigned long bootMs = 0;
unsigned long lastTelemetry = 0;
unsigned long lastWifiTry = 0;
bool lastMotion = false;
int lastButton = HIGH;
unsigned long lastButtonMs = 0;

// ------------------------------------------------------------------ helpers
// ISO-8601 UTC with milliseconds, e.g. 2026-12-17T18:04:11.250Z (contract §1).
void isoNow(char *buf, size_t n) {
  struct timeval tv;
  gettimeofday(&tv, nullptr);
  struct tm tmUtc;
  gmtime_r(&tv.tv_sec, &tmUtc);
  snprintf(buf, n, "%04d-%02d-%02dT%02d:%02d:%02d.%03dZ",
           tmUtc.tm_year + 1900, tmUtc.tm_mon + 1, tmUtc.tm_mday,
           tmUtc.tm_hour, tmUtc.tm_min, tmUtc.tm_sec, (int)(tv.tv_usec / 1000));
}

// Parse "YYYY-MM-DDTHH:MM:SS.sssZ" to epoch seconds; 0 if unparseable.
time_t parseIso(const char *s) {
  if (!s || strlen(s) < 19) return 0;
  struct tm tm{};
  tm.tm_year = atoi(s) - 1900;
  tm.tm_mon  = atoi(s + 5) - 1;
  tm.tm_mday = atoi(s + 8);
  tm.tm_hour = atoi(s + 11);
  tm.tm_min  = atoi(s + 14);
  tm.tm_sec  = atoi(s + 17);
  // newlib on ESP32 has no timegm; configTime(0, 0, ...) keeps the local zone at UTC,
  // so mktime() is the UTC conversion here.
  return mktime(&tm);
}

void setLed(uint8_t r, uint8_t g, uint8_t b) {
  analogWrite(PIN_LED_R, r);
  analogWrite(PIN_LED_G, g);
  analogWrite(PIN_LED_B, b);
}

void hexToRgb(const char *hex, uint8_t *r, uint8_t *g, uint8_t *b) {
  if (!hex || hex[0] != '#' || strlen(hex) < 7) { *r = *g = *b = 0; return; }
  long v = strtol(hex + 1, nullptr, 16);
  *r = (v >> 16) & 0xFF;
  *g = (v >> 8) & 0xFF;
  *b = v & 0xFF;
}

void playClip(const char *clip) {
  // DFPlayer Mini: 7-byte command frame on Serial2. Clip files are 0001..0005 on the SD card.
  int track = 0;
  if (!strcmp(clip, "start_01")) track = 1;
  else if (!strcmp(clip, "nudge_01")) track = 2;
  else if (!strcmp(clip, "alarm_01")) track = 3;
  else if (!strcmp(clip, "break_01")) track = 4;
  else if (!strcmp(clip, "end_01"))   track = 5;
  if (!track) return;
  uint8_t frame[10] = {0x7E, 0xFF, 0x06, 0x03, 0x00, 0x00,
                       (uint8_t)(track >> 8), (uint8_t)(track & 0xFF), 0xEF, 0x00};
  uint16_t sum = 0;
  for (int i = 1; i <= 6; i++) sum += frame[i];
  frame[7] = (uint8_t)((-sum) >> 8);
  frame[8] = 0xEF;
  Serial2.write(frame, 9);
}

// Member 4 owns this: draw the expression on the LCD, then return.
void renderEyes(const char *expression) {
  // TODO(Member 4): happy / focused / sleepy / worried / sleep
  Serial.printf("[eyes] %s\n", expression);
}

// ------------------------------------------------------------------ publish
void publishStatus(bool online) {
  char ts[32];
  isoNow(ts, sizeof(ts));
  char payload[192];
  if (online) {
    snprintf(payload, sizeof(payload),
             "{\"v\":1,\"online\":true,\"ts\":\"%s\",\"firmware\":\"ref-1.0.0\","
             "\"ip\":\"%s\",\"rssi\":%d}", ts, WiFi.localIP().toString().c_str(), WiFi.RSSI());
  } else {
    snprintf(payload, sizeof(payload), "{\"v\":1,\"online\":false,\"ts\":null,\"reason\":\"lwt\"}");
  }
  mqtt.publish(TOPIC_STATUS, payload, true);
}

void publishTelemetry() {
  char ts[32];
  isoNow(ts, sizeof(ts));
  int lux = PIN_LIGHT >= 0 ? analogRead(PIN_LIGHT) : -1;
  char payload[200];
  snprintf(payload, sizeof(payload),
           "{\"v\":1,\"ts\":\"%s\",\"motion\":%s,\"light_lux\":%d,\"button\":null,"
           "\"uptime_s\":%lu}", ts, lastMotion ? "true" : "false", lux,
           (millis() - bootMs) / 1000UL);
  mqtt.publish(TOPIC_TELEMETRY, payload, false);
}

void publishEvent(const char *type, const char *dataJson) {
  char ts[32];
  isoNow(ts, sizeof(ts));
  char payload[256];
  snprintf(payload, sizeof(payload),
           "{\"v\":1,\"id\":\"evt_%lu\",\"ts\":\"%s\",\"type\":\"%s\",\"data\":%s}",
           millis(), ts, type, dataJson);
  mqtt.publish(TOPIC_EVENTS, payload, false);
}

void publishAck(const char *commandId, bool ok, const char *err) {
  char ts[32];
  isoNow(ts, sizeof(ts));
  char payload[256];
  if (err) {
    snprintf(payload, sizeof(payload),
             "{\"v\":1,\"command_id\":\"%s\",\"status\":\"%s\",\"error\":\"%s\",\"ts\":\"%s\"}",
             commandId, ok ? "ok" : "error", err, ts);
  } else {
    snprintf(payload, sizeof(payload),
             "{\"v\":1,\"command_id\":\"%s\",\"status\":\"%s\",\"error\":null,\"ts\":\"%s\"}",
             commandId, ok ? "ok" : "error", ts);
  }
  mqtt.publish(TOPIC_ACK, payload, false);
}

// -------------------------------------------------------------------- apply
void applyState(JsonDocument &doc) {
  JsonObject led = doc["led"];
  if (!led.isNull()) {
    uint8_t r, g, b;
    hexToRgb(led["color"] | "#37474F", &r, &g, &b);
    int brightness = led["brightness"] | 60;
    setLed(r * brightness / 100, g * brightness / 100, b * brightness / 100);
  }
  JsonObject eyes = doc["eyes"];
  if (!eyes.isNull()) {
    renderEyes(eyes["expression"] | "sleep");
  }
  JsonObject alert = doc["alert"];
  if (!alert.isNull() && (alert["active"] | false)) {
    // the backend already sent sound.play; this is only the local indication
    Serial.printf("[alert] level %d (%s)\n", alert["level"] | 0, (const char *)(alert["reason"] | ""));
  }
  const char *message = doc["message"] | (const char *)nullptr;
  if (message) {
    Serial.printf("[lcd] %s\n", message);   // TODO(Member 4): draw on the LCD
  }
}

void onCommand(char *topic, byte *payload, unsigned int len) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload, len);
  if (err) {
    Serial.printf("[cmd] bad json: %s\n", err.c_str());
    return;
  }
  const char *id = doc["id"] | "";
  const char *type = doc["type"] | "";
  const char *expires = doc["expires_at"] | (const char *)nullptr;
  if (expires && parseIso(expires) < time(nullptr)) {
    publishAck(id, true, "expired");      // contract §3.7: ack, do not execute
    return;
  }
  bool ok = true;
  const char *error = nullptr;

  if (!strcmp(type, "led.set")) {
    uint8_t r, g, b;
    hexToRgb(doc["params"]["color"] | "#37474F", &r, &g, &b);
    int brightness = doc["params"]["brightness"] | 60;
    setLed(r * brightness / 100, g * brightness / 100, b * brightness / 100);
  } else if (!strcmp(type, "eyes.set")) {
    renderEyes(doc["params"]["expression"] | "focused");
  } else if (!strcmp(type, "sound.play")) {
    playClip(doc["params"]["clip"] | "");
  } else if (!strcmp(type, "alert.stop")) {
    setLed(0, 0, 0);
  } else if (!strcmp(type, "session.start")) {
    playClip("start_01");
  } else if (!strcmp(type, "session.end")) {
    playClip("end_01");
    setLed(0, 0, 0);
  } else if (!strcmp(type, "display.message")) {
    Serial.printf("[lcd] %s\n", (const char *)(doc["params"]["text"] | ""));
  } else if (!strcmp(type, "device.reboot")) {
    publishAck(id, true, nullptr);
    delay(200);
    ESP.restart();
  } else {
    ok = false;
    error = "unknown_type";
  }
  publishAck(id, ok, error);
}

void onState(char *topic, byte *payload, unsigned int len) {
  JsonDocument doc;
  DeserializationError err = deserializeJson(doc, payload, len);
  if (err) {
    Serial.printf("[state] bad json: %s\n", err.c_str());
    return;
  }
  applyState(doc);
}

// --------------------------------------------------------------------- wifi
void ensureWifi() {
  if (WiFi.status() == WL_CONNECTED) return;
  if (millis() - lastWifiTry < 5000) return;
  lastWifiTry = millis();
  Serial.printf("[wifi] connecting to %s\n", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
}

void ensureMqtt() {
  if (mqtt.connected()) return;
  if (WiFi.status() != WL_CONNECTED) return;
  char clientId[48];
  snprintf(clientId, sizeof(clientId), "%s", DEVICE_ID);
  // LWT: the backend marks us offline within 90 s if this fires
  if (mqtt.connect(clientId, nullptr, nullptr, TOPIC_STATUS, 1, true,
                   "{\"v\":1,\"online\":false,\"ts\":null,\"reason\":\"lwt\"}")) {
    Serial.println("[mqtt] connected");
    publishStatus(true);
    mqtt.subscribe(TOPIC_STATE, 1);
    mqtt.subscribe(TOPIC_CMD, 1);
  } else {
    Serial.printf("[mqtt] connect failed rc=%d\n", mqtt.state());
    delay(1000);
  }
}

// --------------------------------------------------------------------- main
void setup() {
  Serial.begin(115200);
  Serial2.begin(9600, SERIAL_8N1, PIN_DFPLAYER_RX, PIN_DFPLAYER_TX);   // DFPlayer
  pinMode(PIN_PIR, INPUT);
  pinMode(PIN_BUTTON, INPUT_PULLUP);
  pinMode(PIN_LED_R, OUTPUT);
  pinMode(PIN_LED_G, OUTPUT);
  pinMode(PIN_LED_B, OUTPUT);
  setLed(0, 0, 0);
  bootMs = millis();

  static char tStatus[64], tTelemetry[64], tEvents[64], tAck[64], tState[64], tCmd[64];
  snprintf(tStatus, sizeof(tStatus), "studymate/v1/dev/%s/status", DEVICE_ID);
  snprintf(tTelemetry, sizeof(tTelemetry), "studymate/v1/dev/%s/telemetry", DEVICE_ID);
  snprintf(tEvents, sizeof(tEvents), "studymate/v1/dev/%s/events", DEVICE_ID);
  snprintf(tAck, sizeof(tAck), "studymate/v1/dev/%s/ack", DEVICE_ID);
  snprintf(tState, sizeof(tState), "studymate/v1/dev/%s/state", DEVICE_ID);
  snprintf(tCmd, sizeof(tCmd), "studymate/v1/dev/%s/cmd", DEVICE_ID);
  TOPIC_STATUS = tStatus;
  TOPIC_TELEMETRY = tTelemetry;
  TOPIC_EVENTS = tEvents;
  TOPIC_ACK = tAck;
  TOPIC_STATE = tState;
  TOPIC_CMD = tCmd;

  configTime(0, 0, "pool.ntp.org", "time.google.com");   // UTC clock for ISO timestamps
  ensureWifi();
  mqtt.setServer(BROKER_HOST, BROKER_PORT);
  mqtt.setCallback([](char *topic, byte *payload, unsigned int len) {
    if (!strcmp(topic, TOPIC_CMD)) onCommand(topic, payload, len);
    else onState(topic, payload, len);
  });
  mqtt.setBufferSize(1024);
  mqtt.setKeepAlive(30);
}

void loop() {
  ensureWifi();
  ensureMqtt();
  mqtt.loop();

  unsigned long now = millis();
  if (now - lastTelemetry >= 1000) {
    lastTelemetry = now;
    lastMotion = digitalRead(PIN_PIR) == HIGH;
    publishTelemetry();
  }

  int button = digitalRead(PIN_BUTTON);
  if (button == LOW && lastButton == HIGH && now - lastButtonMs > 250) {
    lastButtonMs = now;
    publishEvent("button.press", "{\"button\":\"short\"}");
  }
  lastButton = button;
}
