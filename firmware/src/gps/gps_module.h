#pragma once

#include <Arduino.h>
#include <TinyGPS++.h>

// ── Shared GPS objects (defined in gps_module.cpp) ────────────────────────
extern TinyGPSPlus gps;
extern HardwareSerial GNSS;

// ── Lifecycle ─────────────────────────────────────────────────────────────
// Call once from setup()
void gpsInit();

// ── Loop duties ───────────────────────────────────────────────────────────
// Feed bytes from the GNSS serial port into the TinyGPS++ parser.
void gpsPoll();

// Snapshot the current GPS state into uploadQueue every UPLOAD_INTERVAL_MS.
void queuePosition();

// ── Reporting ─────────────────────────────────────────────────────────────
void printGPSReport(bool hasFreshFix);
