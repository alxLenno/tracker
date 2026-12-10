#pragma once
#include <stdint.h>
#include <math.h>
#include "uploader.h"

constexpr unsigned BATCH_CAPACITY = 360;
constexpr uint32_t BATCH_INTERVAL_MS = UPLOAD_INTERVAL_MS;
constexpr unsigned MAX_EXCHANGE_BYTES = 16000;
constexpr unsigned DAILY_TCP_BYTES = 90000;
constexpr unsigned DAILY_ATTEMPTS = 1440;
constexpr bool ENFORCE_DAILY_LIMITS = false;

struct CompactSample {
  uint32_t epoch, capturedAt;
  int32_t latitude, longitude;
  uint16_t speed, rms;
  uint8_t hdop, satellites, flags;
};
inline uint16_t quantize(float value, float scale) {
  return isfinite(value) && value >= 0 ? uint16_t(fminf(65534, roundf(value*scale))) : 65535;
}
inline CompactSample compactSample(const Position &p) {
  const bool fix = p.gpsFix && isfinite(p.latitude) && isfinite(p.longitude) &&
                   fabs(p.latitude) <= 90 && fabs(p.longitude) <= 180;
  CompactSample s = {};
  s.epoch = p.epoch; s.capturedAt = p.capturedAt;
  s.latitude = fix ? lround(p.latitude*1e6) : 0;
  s.longitude = fix ? lround(p.longitude*1e6) : 0;
  s.speed = quantize(p.speed, 10); s.rms = quantize(p.rmsMovement, 1000);
  s.hdop = isfinite(p.hdop) && p.hdop >= 0 ? uint8_t(fmin(254, round(p.hdop*10))) : 255;
  s.satellites = p.satellites; s.flags = (fix ? 1 : 0) | (p.mpuValid ? 2 : 0);
  return s;
}
inline void put16(uint8_t *out, uint16_t n) { out[0] = n; out[1] = n >> 8; }
inline void put32(uint8_t *out, uint32_t n) {
  for (unsigned i=0; i<4; ++i) out[i] = n >> (8*i);
}
inline void encodeRecord(uint8_t *out, const CompactSample &s, uint32_t epoch) {
  put32(out, epoch); put32(out+4, uint32_t(s.latitude)); put32(out+8, uint32_t(s.longitude));
  put16(out+12, s.speed); out[14]=s.hdop; out[15]=s.satellites;
  put16(out+16, s.rms); out[18]=s.flags | (s.epoch ? 0 : 4); out[19]=0;
}
