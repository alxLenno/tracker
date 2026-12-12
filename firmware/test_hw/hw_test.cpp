#include <Arduino.h>
#include <Wire.h>
#include <TinyGPS++.h>

// ── Pin Configuration ──────────────────────────────────────────────────────
constexpr int GPS_RX_PIN = 19;   // ESP32 RX <- NEO-6M TX
constexpr int GPS_TX_PIN = -1;   // RX-only test (leave GPIO18 untouched!)
constexpr int I2C_SDA    = 14;   // MPU-6050 SDA
constexpr int I2C_SCL    = 27;   // MPU-6050 SCL
constexpr int SIM_RX_PIN = 16;   // ESP32 RX <- SIM800L TXD (RX2)
constexpr int SIM_TX_PIN = 4;    // ESP32 TX -> SIM800L RXD (D4)

HardwareSerial GNSS(2);
HardwareSerial SIM(1);
TinyGPSPlus gps;

static uint32_t gpsBytes = 0;
static String lastNmea, nmeaBuf;
static bool mpuOk = false;

static void checkMpu() {
  Wire.begin(I2C_SDA, I2C_SCL);
  Wire.setClock(100000UL);
  Serial.printf("\n[I2C] Scanning SDA=GPIO%d, SCL=GPIO%d...\n", I2C_SDA, I2C_SCL);
  int found = 0;
  for (uint8_t addr = 1; addr < 127; ++addr) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      Serial.printf("[I2C] Found device at 0x%02X\n", addr);
      ++found;
    }
  }
  if (!found) Serial.println("[I2C] No devices found.");

  Wire.beginTransmission(0x68);
  Wire.write(0x75);  // WHO_AM_I
  if (Wire.endTransmission(false) == 0 && Wire.requestFrom(0x68, 1) == 1) {
    uint8_t id = Wire.read();
    Serial.printf("[MPU] WHO_AM_I = 0x%02X (%s)\n", id, id == 0x68 ? "OK" : "unexpected");
    if (id == 0x68) {
      Wire.beginTransmission(0x68);
      Wire.write(0x6B); Wire.write(0x00);  // Wake up
      mpuOk = (Wire.endTransmission() == 0);
    }
  } else {
    Serial.println("[MPU] Not responding at 0x68.");
  }
}

static void printMpuAccel() {
  if (!mpuOk) { Serial.println("[MPU] Offline"); return; }
  Wire.beginTransmission(0x68);
  Wire.write(0x3B);
  if (Wire.endTransmission(false) == 0 && Wire.requestFrom(0x68, 6) == 6) {
    int16_t ax = (Wire.read() << 8) | Wire.read();
    int16_t ay = (Wire.read() << 8) | Wire.read();
    int16_t az = (Wire.read() << 8) | Wire.read();
    Serial.printf("[MPU] Accel: X=%.2fg Y=%.2fg Z=%.2fg\n", ax / 16384.0f, ay / 16384.0f, az / 16384.0f);
  }
}

static void sendSimAt(const char *cmd, uint32_t waitMs = 1000) {
  while (SIM.available()) SIM.read();
  Serial.printf("[SIM>>] %s\n", cmd);
  SIM.print(cmd); SIM.print("\r\n");
  uint32_t end = millis() + waitMs;
  String reply;
  while (int32_t(end - millis()) > 0) {
    while (SIM.available()) reply += char(SIM.read());
    delay(5);
  }
  reply.trim();
  if (reply.length()) Serial.printf("[SIM<<] %s\n", reply.c_str());
  else Serial.println("[SIM<<] (no reply)");
}

void setup() {
  Serial.begin(115200);
  delay(800);
  Serial.println("\n=== ESP32 Hardware Test (GPS 19/18 · MPU 14/27 · SIM 16/4) ===");
  Serial.flush();

  // 1. MPU-6050
  checkMpu();
  Serial.flush();

  // 2. NEO-6M GPS
  Serial.printf("[GPS] Starting UART2 (ESP32 RX=GPIO%d <- TX, TX=GPIO%d -> RX)...\n", GPS_RX_PIN, GPS_TX_PIN);
  Serial.flush();
  GNSS.begin(9600, SERIAL_8N1, GPS_RX_PIN, GPS_TX_PIN);
  Serial.println("[GPS] UART2 ready.");
  Serial.flush();

  // 3. SIM800L
  Serial.printf("[SIM] Starting UART1 (ESP32 RX=GPIO%d <- TXD, TX=GPIO%d -> RXD)...\n", SIM_RX_PIN, SIM_TX_PIN);
  Serial.flush();
  SIM.begin(9600, SERIAL_8N1, SIM_RX_PIN, SIM_TX_PIN);
  sendSimAt("AT", 800);
  sendSimAt("AT+CBC", 800);
  sendSimAt("AT+CSQ", 800);
  sendSimAt("AT+CPIN?", 800);
  sendSimAt("AT+CREG?", 800);
  sendSimAt("AT+COPS?", 800);
  Serial.println("\nTip: Type any AT command (e.g. AT+CSQ) in Serial Monitor to send to SIM800L.\n");
}

void loop() {
  // Poll GPS
  while (GNSS.available()) {
    char c = char(GNSS.read());
    ++gpsBytes;
    gps.encode(c);
    if (c == '\n') {
      nmeaBuf.trim();
      if (nmeaBuf.startsWith("$GP") || nmeaBuf.startsWith("$GN")) lastNmea = nmeaBuf;
      nmeaBuf = "";
    } else if (c != '\r' && nmeaBuf.length() < 120) {
      nmeaBuf += c;
    }
  }

  // Transparent SIM800L AT passthrough from Serial Monitor
  static String cmdBuf;
  while (Serial.available()) {
    char c = char(Serial.read());
    if (c == '\n') {
      cmdBuf.trim();
      if (cmdBuf.length()) sendSimAt(cmdBuf.c_str(), 1500);
      cmdBuf = "";
    } else if (c != '\r' && cmdBuf.length() < 120) {
      cmdBuf += c;
    }
  }
  while (SIM.available()) Serial.write(SIM.read());

  // Periodic status every 2s
  static uint32_t lastPrint = 0;
  if (millis() - lastPrint >= 2000) {
    lastPrint = millis();
    Serial.printf("[GPS] bytes=%lu fix=%s sats=%lu lat=%.6f lon=%.6f | NMEA: %s\n",
                  (unsigned long)gpsBytes,
                  gps.location.isValid() ? "YES" : "NO",
                  (unsigned long)gps.satellites.value(),
                  gps.location.lat(), gps.location.lng(),
                  lastNmea.length() ? lastNmea.c_str() : "(none yet)");
    printMpuAccel();
  }
}
