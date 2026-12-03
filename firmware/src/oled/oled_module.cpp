#include "oled_module.h"

#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <Wire.h>

#include "../gps/gps_module.h"

// ── Hardware ──────────────────────────────────────────────────────────────
constexpr uint8_t OLED_ADDRESS = 0x3C;

// Keep both display transfers and subsequent MPU reads at 100 kHz.
static Adafruit_SSD1306 oled(128, 64, &Wire, -1, 100000UL, 100000UL);
static bool             oledReady = false;

// ── Lifecycle ─────────────────────────────────────────────────────────────
bool oledInit() {
  Wire.setClock(100000UL);
  for (uint8_t address : {uint8_t(0x3C), uint8_t(0x3D), uint8_t(0x68)}) {
    Wire.beginTransmission(address);
    const uint8_t error = Wire.endTransmission();
    Serial.printf("[I2C] Probe 0x%02X: %s (code %u) at 100 kHz\n",
                  address, error == 0 ? "ACK" : "no ACK", error);
  }
  Wire.beginTransmission(OLED_ADDRESS);
  oledReady = Wire.endTransmission() == 0 &&
              oled.begin(SSD1306_SWITCHCAPVCC, OLED_ADDRESS, true, false);
  if (!oledReady)
    Serial.println("[OLED] Setup failed. Check wiring and I2C address.");
  else
    Serial.println("[OLED] Initialized 128x64 SSD1306 at 0x3C, transfers 100 kHz.");
  return oledReady;
}

// ── Rendering ─────────────────────────────────────────────────────────────
void updateOLED(bool hasFreshFix) {
  if (!oledReady) return;
  Wire.beginTransmission(OLED_ADDRESS);
  const uint8_t error = Wire.endTransmission();
  if (error != 0) {
    Serial.printf("[OLED] Address probe failed before refresh: code %u\n", error);
    return;
  }

  oled.clearDisplay();
  oled.setTextColor(SSD1306_WHITE);
  oled.setTextWrap(false);

  oled.setTextSize(1);
  oled.setCursor(0, 4);
  oled.print(hasFreshFix ? "GPS FIX" : "GPS STATUS");

  if (hasFreshFix) {
    oled.setCursor(0, 16); oled.print("LAT");
    oled.setTextSize(2);
    oled.setCursor(0, 24); oled.print(gps.location.lat(), 5);

    oled.setTextSize(1);
    oled.setCursor(0, 40); oled.print("LON");
    oled.setTextSize(2);
    oled.setCursor(0, 48); oled.print(gps.location.lng(), 5);
  } else {
    oled.setTextSize(2);
    oled.setCursor(0, 20); oled.print("Waiting");
    oled.setCursor(0, 40); oled.print("for fix");
  }

  oled.display();
  static uint32_t lastDiagnostic = 0;
  if (millis() - lastDiagnostic >= 10000) {
    lastDiagnostic = millis();
    Wire.beginTransmission(OLED_ADDRESS);
    const uint8_t after = Wire.endTransmission();
    Serial.printf("[OLED] Refresh attempted at 100 kHz; address probe after refresh: %s (code %u).\n",
                  after == 0 ? "ACK" : "no ACK", after);
  }
}
