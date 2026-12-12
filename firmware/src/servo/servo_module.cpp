#include "servo_module.h"
#include "scanner_module.h"
#include "../uploader/uploader.h"
#include <Arduino.h>
#include <Preferences.h>
#include <stdlib.h>
#include <string.h>

// Conventional positional servo defaults; confirm against the actual model.
constexpr uint8_t SERVO_PIN = 25;
constexpr uint32_t SERVO_HZ = 50;
constexpr uint8_t SERVO_BITS = 16;
constexpr int MIN_ANGLE = 60, MAX_ANGLE = 120;
static bool enabled = false;
static int angle = 90;
static int minPulse = 1000, maxPulse = 2000;
static int pulseNow = 1500, pulseTarget = 1500;
static bool calibrating = false;
static Preferences settings;

static bool writePulse(int pulse) {
  if (!ledcWrite(SERVO_PIN, (pulse * 65535UL + 10000) / 20000))
    return false;
  pulseNow = pulse;
  return true;
}

static bool writeAngle(int degrees) {
  calibrating = false;
  const int pulse = minPulse + (degrees * (maxPulse - minPulse) + 90) / 180;
  return writePulse(pulse);
}

void servoInit() {
  pinMode(SERVO_PIN, OUTPUT);
  digitalWrite(SERVO_PIN, LOW);
  if (settings.begin("servo-cal", false)) {
    const int low = settings.getInt("min", 1000),
              high = settings.getInt("max", 2000);
    if (low >= 500 && high <= 2800 && high - low >= 500) {
      minPulse = low;
      maxPulse = high;
    }
  }
  scannerInit();
  Serial.println("[SERVO] GPIO25 disabled. Commands: SERVO ON, SERVO 60..120, "
                 "SERVO OFF, SERVO STATUS");
}

bool servoScanAngle(int degrees) {
  if (degrees < 0 || degrees > 180)
    return false;
  if (!enabled) {
    if (!ledcAttach(SERVO_PIN, SERVO_HZ, SERVO_BITS))
      return false;
    enabled = true;
  }
  if (!writeAngle(degrees))
    return false;
  angle = degrees;
  return true;
}

static void command(char *line) {
  if (strcmp(line, "SIM RAW ON") == 0) {
    setSimRawMode(true);
    Serial.println("[RAW] Direct SIM800L AT mode ON (MQTT paused). Send AT... commands; send SIM RAW OFF to resume.");
    return;
  }
  if (strcmp(line, "SIM RAW OFF") == 0) {
    setSimRawMode(false);
    Serial.println("[RAW] Direct SIM800L AT mode OFF (MQTT resumed).");
    return;
  }
  if (isSimRawMode() && (strncmp(line, "AT", 2) == 0 || strncmp(line, "at", 2) == 0)) {
    sendSimRawAt(line);
    return;
  }
  if (strcmp(line, "SIM DIAG") == 0) {
    requestLocalSimDiag(false);
    Serial.println("[DIAG] Local SIM800L diagnostics queued.");
    return;
  }
  if (strcmp(line, "SIM BALANCE") == 0) {
    requestLocalSimDiag(true);
    Serial.println("[DIAG] Local SIM800L diagnostics + USSD balance queued.");
    return;
  }
  if (strcmp(line, "SIM SMS CLEAR") == 0) {
    requestSimSmsSyncClear();
    Serial.println("[DIAG] SIM800L SMS archive & memory clear queued.");
    return;
  }
  if (strcmp(line, "SIM PINS") == 0) {
    int rx = 14, tx = 13;
    getSimUartPins(rx, tx);
    Serial.printf("[DIAG] Active SIM800L UART pins: RX=GPIO%d TX=GPIO%d.\n", rx, tx);
    return;
  }
  if (strncmp(line, "SIM PINS ", 9) == 0) {
    int rx = -1, tx = -1;
    char extra;
    if (sscanf(line + 9, "%d %d %c", &rx, &tx, &extra) != 2 ||
        !isValidSimUartPins(rx, tx)) {
      Serial.println("[DIAG] Invalid SIM800L pins (avoid 1/3/6-11, RX!=TX, TX cannot be 34-39).");
      return;
    }
    if (requestSimUartPins(rx, tx)) {
      Serial.printf("[DIAG] SIM800L UART switch queued: RX=GPIO%d TX=GPIO%d.\n", rx, tx);
    } else {
      Serial.println("[DIAG] SIM800L UART switch rejected.");
    }
    return;
  }
  if (scannerCommand(line))
    return;
  if (strncmp(line, "SERVO ", 6) == 0 && strcmp(line, "SERVO STATUS") != 0)
    scannerCommand("SCAN STOP");
  if (strncmp(line, "SERVO US ", 9) == 0) {
    char *end = nullptr;
    const long pulse = strtol(line + 9, &end, 10);
    if (end == line + 9 || *end || pulse < 500 || pulse > 2800) {
      Serial.println(
          "[SERVO] Pulse must be 500..2800 us; approach endpoints gradually.");
      return;
    }
    if (!enabled) {
      if (!ledcAttach(SERVO_PIN, SERVO_HZ, SERVO_BITS)) {
        Serial.println("[SERVO] PWM attach failed.");
        return;
      }
      enabled = true;
      if (!writePulse(1500)) {
        ledcDetach(SERVO_PIN);
        enabled = false;
        Serial.println("[SERVO] PWM write failed.");
        return;
      }
    }
    angle = -1;
    pulseTarget = pulse;
    calibrating = true;
    Serial.printf(
        "[SERVO] Calibration ramp to %ld us. Send SERVO OFF to release.\n",
        pulse);
  } else if (strncmp(line, "SERVO RANGE ", 12) == 0) {
    int low, high;
    char extra;
    if (sscanf(line + 12, "%d %d %c", &low, &high, &extra) != 2 || low < 500 ||
        high > 2800 || high - low < 500) {
      Serial.println("[SERVO] Invalid range; expected min/max us within "
                     "500..2800, span >=500.");
      return;
    }
    if (settings.putInt("min", low) != sizeof(int) ||
        settings.putInt("max", high) != sizeof(int)) {
      Serial.println("[SERVO] Could not save range.");
      return;
    }
    minPulse = low;
    maxPulse = high;
    Serial.printf(
        "[SERVO] Saved endpoint mapping %d..%d us; no movement commanded.\n",
        low, high);
  } else if (strcmp(line, "SERVO ON") == 0) {
    if (!enabled) {
      if (!ledcAttach(SERVO_PIN, SERVO_HZ, SERVO_BITS)) {
        Serial.println("[SERVO] PWM attach failed.");
        return;
      }
      enabled = true;
      angle = 90;
      if (!writeAngle(angle)) {
        ledcDetach(SERVO_PIN);
        enabled = false;
        digitalWrite(SERVO_PIN, LOW);
        Serial.println("[SERVO] PWM write failed; disabled.");
        return;
      }
    }
    Serial.printf("[SERVO] Enabled at commanded angle %d.\n", angle);
  } else if (strcmp(line, "SERVO OFF") == 0) {
    calibrating = false;
    if (enabled)
      ledcDetach(SERVO_PIN);
    enabled = false;
    pinMode(SERVO_PIN, OUTPUT);
    digitalWrite(SERVO_PIN, LOW);
    Serial.println("[SERVO] Disabled; holding torque may be lost.");
  } else if (strcmp(line, "SERVO STATUS") == 0) {
    Serial.printf("[SERVO] %s; angle command %d (-1=raw pulse); pulse %d us; "
                  "target %d us; range %d..%d us; no position feedback.\n",
                  enabled ? "enabled" : "disabled", angle, pulseNow,
                  pulseTarget, minPulse, maxPulse);
  } else if (strncmp(line, "SERVO ", 6) == 0) {
    char *end = nullptr;
    const long requested = strtol(line + 6, &end, 10);
    if (end == line + 6 || *end != '\0' || requested < MIN_ANGLE ||
        requested > MAX_ANGLE) {
      Serial.println("[SERVO] Expected an integer angle 60..120.");
      return;
    }
    if (!enabled) {
      Serial.println("[SERVO] Disabled; send SERVO ON first.");
      return;
    }
    if (writeAngle(requested)) {
      angle = requested;
      Serial.printf("[SERVO] Commanded angle %d.\n", angle);
    } else
      Serial.println("[SERVO] PWM write failed.");
  } else if (*line)
    Serial.println("[SERVO] Unknown command.");
}

void servoPoll() {
  scannerPoll();
  static uint32_t lastRamp = 0;
  if (calibrating && enabled && millis() - lastRamp >= 20) {
    lastRamp = millis();
    const int difference = pulseTarget - pulseNow;
    const int next = pulseNow + constrain(difference, -10, 10);
    if (!writePulse(next)) {
      calibrating = false;
      Serial.println("[SERVO] Calibration PWM failure.");
    } else if (pulseNow == pulseTarget) {
      calibrating = false;
      Serial.printf("[SERVO] Holding calibration pulse %d us.\n", pulseNow);
    }
  }
  static char line[128];
  static size_t used = 0;
  static bool overflow = false;
  // Bound work so serial input cannot starve MPU acquisition.
  for (int budget = 0; budget < 64 && Serial.available(); ++budget) {
    const char c = Serial.read();
    if (c == '\r')
      continue;
    if (c == '\n') {
      if (!overflow) {
        line[used] = '\0';
        command(line);
      } else
        Serial.println("[SERVO] Command too long; ignored.");
      used = 0;
      overflow = false;
    } else if (!overflow) {
      if (used < sizeof(line) - 1)
        line[used++] = c;
      else
        overflow = true;
    }
  }
}
