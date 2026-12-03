#include <Arduino.h>
#include <Wire.h>

#include "gps/gps_module.h"
#include "mpu/mpu_module.h"
#include "oled/oled_module.h"
#include "uploader/uploader.h"
#include "servo/servo_module.h"

constexpr int     I2C_SDA_PIN   = 21;
constexpr int     I2C_SCL_PIN   = 22;
constexpr uint32_t SERIAL_BAUD  = 115200;
constexpr uint32_t REPORT_INTERVAL_MS = 2000;

static uint32_t lastReport = 0;

void setup() {
  Serial.begin(SERIAL_BAUD);
  servoInit();

  // GPS serial
  gpsInit();

  // I2C bus – shared by OLED and MPU
  if (Wire.begin(I2C_SDA_PIN, I2C_SCL_PIN)) {
    oledInit();
    mpuInit();
  } else {
    Serial.println("[I2C] Bus initialization failed.");
  }

  // GSM + FreeRTOS upload task (must be before loop)
  setenv("TZ", "UTC0", 1);
  tzset();
  uploaderInit();

  updateOLED(false);
  Serial.println("Tracker ready. Heartbeats require cellular service and a valid clock.");
}

void loop() {
  servoPoll();
  gpsPoll();
  sampleMpu();
  queuePosition();

  const uint32_t now       = millis();
  const uint32_t elapsedMs = now - lastReport;

  if (elapsedMs >= REPORT_INTERVAL_MS) {
    lastReport = now;

    const bool hasFreshFix =
        gps.location.isValid() && gps.location.age() < MAX_FIX_AGE_MS;

    updateOLED(hasFreshFix);
    printGPSReport(hasFreshFix);
    printMpuReport(elapsedMs);
  }

  delay(1);
}
