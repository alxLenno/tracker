#include "gps_module.h"

#include <Arduino.h>
#include <TinyGPS++.h>
#include <math.h>
#include <time.h>

#include "../mpu/mpu_module.h"
#include "../uploader/uploader.h"

// ── Hardware ──────────────────────────────────────────────────────────────
constexpr int      GPS_RX_PIN = 19;  // ESP32 RX <- NEO-6M TX
constexpr int      GPS_TX_PIN = -1;  // RX-only (ESP32 does not transmit to NEO-6M)
constexpr uint32_t GPS_BAUD   = 9600;

HardwareSerial GNSS(2);
TinyGPSPlus    gps;

// ── Init ──────────────────────────────────────────────────────────────────
void gpsInit() {
  GNSS.setRxBufferSize(2048);
  GNSS.begin(GPS_BAUD, SERIAL_8N1, GPS_RX_PIN, GPS_TX_PIN);
}

// ── Loop duties ───────────────────────────────────────────────────────────
void gpsPoll() {
  while (GNSS.available() > 0) {
    gps.encode(static_cast<char>(GNSS.read()));
  }
}

void queuePosition() {
  static uint32_t lastUpload = 0;
  const uint32_t  now        = millis();
  if (now - lastUpload < getUploadIntervalMs()) return;

  // ── GPS fields ────────────────────────────────────────────────────────
  const bool fix =
      gps.location.isValid() && gps.location.age() < MAX_FIX_AGE_MS;

  const bool clockValid =
      gps.date.isValid() && gps.time.isValid() &&
      gps.date.age() < MAX_FIX_AGE_MS && gps.time.age() < MAX_FIX_AGE_MS;

  uint32_t epoch = 0;
  if (clockValid) {
    struct tm utc = {};
    utc.tm_year   = gps.date.year() - 1900;
    utc.tm_mon    = gps.date.month() - 1;
    utc.tm_mday   = gps.date.day();
    utc.tm_hour   = gps.time.hour();
    utc.tm_min    = gps.time.minute();
    utc.tm_sec    = gps.time.second();
    epoch = static_cast<uint32_t>(mktime(&utc));
  }

  const double speed =
      gps.speed.isValid() && gps.speed.age() < MAX_FIX_AGE_MS
          ? gps.speed.kmph() : 0.0;

  const double altitude =
      gps.altitude.isValid() && gps.altitude.age() < MAX_FIX_AGE_MS
          ? gps.altitude.meters() : NAN;

  const double course =
      gps.course.isValid() && gps.course.age() < MAX_FIX_AGE_MS
          ? gps.course.deg() : NAN;

  const double hdop =
      gps.hdop.isValid() && gps.hdop.age() < MAX_FIX_AGE_MS
          ? gps.hdop.hdop() : NAN;

  const uint8_t satellites =
      gps.satellites.isValid() && gps.satellites.age() < MAX_FIX_AGE_MS
          ? static_cast<uint8_t>(gps.satellites.value()) : 0;

  // ── MPU snapshot ──────────────────────────────────────────────────────
  const MpuSnapshot imu = mpuGetSnapshot();

  // ── Build and queue ───────────────────────────────────────────────────
  Position point = {};
  point.gpsFix       = fix;
  point.latitude     = gps.location.lat();
  point.longitude    = gps.location.lng();
  point.altitude     = altitude;
  point.speed        = speed;
  point.course       = course;
  point.hdop         = hdop;
  point.satellites   = satellites;
  point.epoch        = epoch;
  point.capturedAt   = now;

  point.mpuValid      = imu.valid;
  point.accelX        = imu.accelX;
  point.accelY        = imu.accelY;
  point.accelZ        = imu.accelZ;
  point.gyroX         = imu.gyroX;
  point.gyroY         = imu.gyroY;
  point.gyroZ         = imu.gyroZ;
  point.temperatureC  = imu.temperatureC;
  point.peakMagnitude = imu.peakMagnitude;
  point.rmsMovement   = imu.rmsMovement;
  point.mpuSamples    = imu.samples;

  if (xQueueSend(uploadQueue, &point, 0) != pdTRUE)
    Serial.println("[DATA] Sample queue full; sample dropped.");
  lastUpload = now;
}

// ── Reporting ─────────────────────────────────────────────────────────────
void printGPSReport(bool hasFreshFix) {
  Serial.println();
  Serial.println("========== GPS REPORT ==========");

  if (hasFreshFix) {
    Serial.println("GPS FIX: AVAILABLE");
    Serial.print("Latitude:   "); Serial.println(gps.location.lat(), 6);
    Serial.print("Longitude:  "); Serial.println(gps.location.lng(), 6);

    Serial.print("Satellites: ");
    if (gps.satellites.isValid() && gps.satellites.age() < MAX_FIX_AGE_MS)
      Serial.println(gps.satellites.value());
    else Serial.println("Unknown");

    Serial.print("Altitude:   ");
    if (gps.altitude.isValid() && gps.altitude.age() < MAX_FIX_AGE_MS) {
      Serial.print(gps.altitude.meters(), 2); Serial.println(" m");
    } else Serial.println("Unknown");

    Serial.print("Speed:      ");
    if (gps.speed.isValid() && gps.speed.age() < MAX_FIX_AGE_MS) {
      Serial.print(gps.speed.kmph(), 2); Serial.println(" km/h");
    } else Serial.println("Unknown");

    Serial.print("Course:     ");
    if (gps.course.isValid() && gps.course.age() < MAX_FIX_AGE_MS) {
      Serial.print(gps.course.deg(), 2); Serial.println("°");
    } else Serial.println("Unknown");

    Serial.print("HDOP:       ");
    if (gps.hdop.isValid() && gps.hdop.age() < MAX_FIX_AGE_MS)
      Serial.println(gps.hdop.hdop(), 2);
    else Serial.println("Unknown");
  } else {
    Serial.println("GPS FIX: NOT AVAILABLE");
  }

  Serial.print("Characters received: ");
  Serial.println(gps.charsProcessed());
  Serial.println("================================");
}
