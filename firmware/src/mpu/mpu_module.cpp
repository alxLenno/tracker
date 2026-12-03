#include "mpu_module.h"

#include <Arduino.h>
#include <Wire.h>
#include <math.h>

// ── Register map ──────────────────────────────────────────────────────────
constexpr uint8_t  MPU_ADDRESS            = 0x68;
constexpr uint8_t  MPU_WHO_AM_I           = 0x75;
constexpr uint8_t  MPU_PWR_MGMT_1         = 0x6B;
constexpr uint8_t  MPU_SAMPLE_RATE_DIV    = 0x19;
constexpr uint8_t  MPU_FILTER_CONFIG      = 0x1A;
constexpr uint8_t  MPU_GYRO_CONFIG        = 0x1B;
constexpr uint8_t  MPU_ACCEL_CONFIG       = 0x1C;
constexpr uint8_t  MPU_ACCEL_XOUT_H       = 0x3B;
constexpr uint8_t  MPU_RANGE_16G          = 0x18;
constexpr float    MPU_COUNTS_PER_G       = 2048.0f;
constexpr float    MPU_COUNTS_PER_DPS     = 131.0f;
constexpr uint32_t MPU_SAMPLE_INTERVAL_US = 10000;

// ── Module state ──────────────────────────────────────────────────────────
static bool mpuReady = false;

struct MpuReportWindow {
  uint32_t samples         = 0;
  uint32_t readErrors      = 0;
  float    acceleration[3] = {};
  float    gyro[3]         = {};
  float    temperatureC    = 0.0f;   // most recent die temperature reading
  double   mean[3]         = {};
  double   squaredDev[3]   = {};
  float    peakSquared     = 0.0f;
  bool     atLimit         = false;
};

static MpuReportWindow window;

// ── I2C helpers ───────────────────────────────────────────────────────────
static bool readRegisters(uint8_t reg, uint8_t *buf, uint8_t len) {
  Wire.beginTransmission(MPU_ADDRESS);
  Wire.write(reg);
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(MPU_ADDRESS, len) != len) return false;
  for (uint8_t i = 0; i < len; ++i) buf[i] = static_cast<uint8_t>(Wire.read());
  return true;
}

static bool writeRegister(uint8_t reg, uint8_t val) {
  Wire.beginTransmission(MPU_ADDRESS);
  Wire.write(reg);
  Wire.write(val);
  return Wire.endTransmission() == 0;
}

static int16_t decodeAxis(const uint8_t *b) {
  return static_cast<int16_t>((static_cast<uint16_t>(b[0]) << 8) | b[1]);
}

// ── Lifecycle ─────────────────────────────────────────────────────────────
bool mpuInit() {
  uint8_t id = 0;
  if (!readRegisters(MPU_WHO_AM_I, &id, 1)) {
    Serial.println("[MPU] No response at 0x68. Check power, wiring, and AD0.");
    return false;
  }
  Serial.printf("[MPU] WHO_AM_I = 0x%02X\n", static_cast<unsigned>(id));
  if (id != 0x68) { Serial.println("[MPU] Unexpected device ID."); return false; }
  if (!writeRegister(MPU_PWR_MGMT_1, 0x01)) {
    Serial.println("[MPU] Could not wake sensor."); return false;
  }
  delay(100);
  uint8_t cfg = 0;
  if (!writeRegister(MPU_ACCEL_CONFIG, MPU_RANGE_16G) ||
      !readRegisters(MPU_ACCEL_CONFIG, &cfg, 1) ||
      (cfg & 0x18) != MPU_RANGE_16G) {
    Serial.println("[MPU] Could not verify +/-16 g range."); return false;
  }
  // DLPF 3 → ~44 Hz bandwidth; divide 1 kHz clock by 10 → 100 Hz samples.
  if (!writeRegister(MPU_FILTER_CONFIG, 0x03) ||
      !writeRegister(MPU_SAMPLE_RATE_DIV, 9) ||
      !writeRegister(MPU_GYRO_CONFIG, 0x00)) {
    Serial.println("[MPU] Could not configure sample rate or gyro range.");
    return false;
  }
  Serial.println("[MPU] Ready at +/-16 g, +/-250 deg/s, nominal 100 Hz.");
  mpuReady = true;
  return true;
}

// ── Loop duties ───────────────────────────────────────────────────────────
void sampleMpu() {
  if (!mpuReady) return;
  static uint32_t lastSample = 0;
  const uint32_t  now        = micros();
  if (now - lastSample < MPU_SAMPLE_INTERVAL_US) return;
  lastSample = now;

  uint8_t data[14]; // accel(6) + temp(2) + gyro(6)
  if (!readRegisters(MPU_ACCEL_XOUT_H, data, sizeof(data))) {
    ++window.readErrors; return;
  }

  ++window.samples;
  float magSq = 0.0f;
  for (size_t axis = 0; axis < 3; ++axis) {
    const int16_t raw   = decodeAxis(&data[axis * 2]);
    const float   accel = raw / MPU_COUNTS_PER_G;

    window.acceleration[axis] = accel;
    window.gyro[axis] = decodeAxis(&data[8 + axis * 2]) / MPU_COUNTS_PER_DPS;

    // Welford online variance
    const double delta = accel - window.mean[axis];
    window.mean[axis]       += delta / window.samples;
    window.squaredDev[axis] += delta * (accel - window.mean[axis]);

    magSq += accel * accel;
    if (raw == INT16_MIN || raw == INT16_MAX) window.atLimit = true;
  }
  if (magSq > window.peakSquared) window.peakSquared = magSq;

  // Bytes 6–7: temperature register  →  °C = raw / 340.0 + 36.53
  const int16_t rawTemp = decodeAxis(&data[6]);
  window.temperatureC   = rawTemp / 340.0f + 36.53f;

  // Timestamped USB stream at up to 50 Hz. Human-readable logs remain intact.
  // Drop a packet instead of blocking acquisition if the serial buffer is full.
  static uint32_t lastUsbSample = 0;
  static uint32_t usbSequence = 0;
  if (now - lastUsbSample >= 20000) {
    lastUsbSample = now;
    const uint32_t sequence = ++usbSequence;
    char packet[160];
    const int length = snprintf(packet, sizeof(packet),
        "@IMU,%lu,%lu,%.4f,%.4f,%.4f,%.3f,%.3f,%.3f\n",
        static_cast<unsigned long>(sequence), static_cast<unsigned long>(millis()),
        window.acceleration[0], window.acceleration[1], window.acceleration[2],
        window.gyro[0], window.gyro[1], window.gyro[2]);
    if (length > 0 && length < static_cast<int>(sizeof(packet)) &&
        Serial.availableForWrite() >= length)
      Serial.write(reinterpret_cast<const uint8_t *>(packet), length);
  }

}

// ── Snapshot (called by queuePosition) ───────────────────────────────────
MpuSnapshot mpuGetSnapshot() {
  MpuSnapshot snap = {};
  if (!mpuReady || window.samples == 0) {
    snap.valid = false;
    return snap;
  }
  const double totalVar =
      (window.squaredDev[0] + window.squaredDev[1] + window.squaredDev[2]) /
      window.samples;

  snap.valid         = true;
  snap.accelX        = window.acceleration[0];
  snap.accelY        = window.acceleration[1];
  snap.accelZ        = window.acceleration[2];
  snap.gyroX         = window.gyro[0];
  snap.gyroY         = window.gyro[1];
  snap.gyroZ         = window.gyro[2];
  snap.temperatureC  = window.temperatureC;
  snap.peakMagnitude = sqrtf(window.peakSquared);
  snap.rmsMovement   = static_cast<float>(sqrt(fmax(0.0, totalVar)));
  snap.samples       = window.samples;
  // Note: we do NOT reset the window here; printMpuReport() does that.
  return snap;
}

// ── Reporting ─────────────────────────────────────────────────────────────
void printMpuReport(uint32_t elapsedMs) {
  if (!mpuReady) return;

  if (window.samples == 0) {
    Serial.printf("[MPU] No samples. Read errors: %lu\n",
                  static_cast<unsigned long>(window.readErrors));
  } else {
    Serial.printf("[MPU] Accel: X=%+.3f g  Y=%+.3f g  Z=%+.3f g\n",
                  window.acceleration[0], window.acceleration[1],
                  window.acceleration[2]);
    Serial.printf("[MPU] Gyro:  X=%+.2f  Y=%+.2f  Z=%+.2f deg/s\n",
                  window.gyro[0], window.gyro[1], window.gyro[2]);

    Serial.printf("[MPU] Temperature: %.2f C\n", window.temperatureC);

    const double totalVar =
        (window.squaredDev[0] + window.squaredDev[1] + window.squaredDev[2]) /
        window.samples;
    if (window.samples > 1)
      Serial.printf("[MPU] Window RMS movement: %.3f g\n",
                    sqrt(fmax(0.0, totalVar)));

    Serial.printf("[MPU] Peak magnitude: %.3f g (includes gravity)%s\n",
                  sqrtf(window.peakSquared),
                  window.atLimit ? " [axis at limit]" : "");
    Serial.printf("[MPU] %lu samples (%.1f Hz), %lu read errors\n",
                  static_cast<unsigned long>(window.samples),
                  1000.0 * window.samples / elapsedMs,
                  static_cast<unsigned long>(window.readErrors));
  }
  window = MpuReportWindow{};
}
