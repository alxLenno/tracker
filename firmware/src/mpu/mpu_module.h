#pragma once

#include <Arduino.h>

// ── Lifecycle ─────────────────────────────────────────────────────────────
// Call once from setup() after Wire.begin(); returns true if the sensor
// is detected and configured.
bool mpuInit();

// ── Loop duties ───────────────────────────────────────────────────────────
// Reads one burst sample if the 10 ms interval has elapsed.
void sampleMpu();

// ── Snapshot ──────────────────────────────────────────────────────────────
// Fills the caller's variables with the current window's stats, then resets
// the window. Returns false (and leaves outputs unchanged) if the IMU is not
// ready or produced no samples this window.
struct MpuSnapshot {
  bool     valid;
  float    accelX, accelY, accelZ;    // g  (last sample in window)
  float    gyroX,  gyroY,  gyroZ;     // deg/s (last sample)
  float    temperatureC;              // °C  die temperature (raw/340 + 36.53)
  float    peakMagnitude;             // g  (includes gravity)
  float    rmsMovement;               // g  (Welford variance, gravity-removed)
  uint32_t samples;
};
MpuSnapshot mpuGetSnapshot();

// ── Reporting ─────────────────────────────────────────────────────────────
// Print window stats to Serial, then reset the window.
// Pass the number of milliseconds since the last call.
void printMpuReport(uint32_t elapsedMs);
