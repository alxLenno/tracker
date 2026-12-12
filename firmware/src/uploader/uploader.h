#pragma once

#include <Arduino.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>

// ── Full telemetry snapshot queued for every upload ───────────────────────
struct Position {
  // ── GPS ──────────────────────────────────────────────────────────────────
  bool     gpsFix;           // true when location.isValid() && age < 5 s
  double   latitude;         // degrees
  double   longitude;        // degrees
  double   altitude;         // metres  (NaN if invalid)
  double   speed;            // km/h    (0 if invalid)
  double   course;           // degrees true north (NaN if invalid)
  double   hdop;             // dilution of precision (NaN if invalid)
  uint8_t  satellites;       // 0 if invalid
  uint32_t epoch;            // UTC unix epoch from GPS/network clock (0 = unknown)
  uint32_t capturedAt;       // millis() when the snapshot was taken

  // ── MPU-6050 ─────────────────────────────────────────────────────────────
  bool     mpuValid;         // true when the IMU produced samples this window
  float    accelX;           // g
  float    accelY;           // g
  float    accelZ;           // g
  float    gyroX;            // deg/s
  float    gyroY;            // deg/s
  float    gyroZ;            // deg/s
  float    temperatureC;     // °C  die temperature (raw/340 + 36.53)
  float    peakMagnitude;    // g  (includes gravity)
  float    rmsMovement;      // g  (variance-derived, gravity-removed per-axis)
  uint32_t mpuSamples;       // number of IMU samples in this window
};

// ── FreeRTOS queue (defined in uploader.cpp; used by gps_module.cpp) ──────
extern QueueHandle_t uploadQueue;

// ── Shared timing constants ───────────────────────────────────────────────
constexpr uint32_t MAX_FIX_AGE_MS         = 5000;
constexpr uint32_t UPLOAD_INTERVAL_MS     = 60000;
constexpr uint32_t MIN_UPLOAD_INTERVAL_MS = 200;  // Matches u-blox NEO-6M 5 Hz max
constexpr uint32_t MAX_UPLOAD_INTERVAL_MS = 60000;
constexpr uint32_t MAX_UPLOAD_AGE_MS      = 60000;

uint32_t getUploadIntervalMs();
void setUploadIntervalMs(uint32_t ms);
void requestLocalSimDiag(bool withBalance);
void requestSimSmsSyncClear();
bool isValidSimUartPins(int rxPin, int txPin);
bool requestSimUartPins(int rxPin, int txPin);
void getSimUartPins(int &rxPin, int &txPin);
void setSimRawMode(bool enabled);
bool isSimRawMode();
bool sendSimRawAt(const char *cmd);

// ── Lifecycle ─────────────────────────────────────────────────────────────
// Creates the FreeRTOS queue and spawns the upload task.
// Call from setup(); halts on allocation failure.
void uploaderInit();
