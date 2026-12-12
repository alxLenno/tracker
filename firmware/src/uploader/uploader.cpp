#if __has_include("tracker_mqtt_config.h")
#include "tracker_mqtt_config.h"
#endif
#if !defined(TRACKER_MQTT_ENABLED) || !TRACKER_MQTT_ENABLED
#define ENABLE_ERROR_STRING
#define TINY_GSM_MODEM_SIM800
#define TINY_GSM_RX_BUFFER 1024
#include "uploader.h"
#include "batch_protocol.h"
#include <Arduino.h>
#include <Preferences.h>
#include <ESP_SSLClient.h>
#include <TinyGsmClient.h>
#include <time.h>
#include <stdlib.h>
#include <string.h>
#include "../../include/tracker_ca.h"
#include "../../include/tracker_config.h"

static HardwareSerial GSM(1);
QueueHandle_t uploadQueue = nullptr;
constexpr char HOST[] = "tracker-production-87a1f764.up.railway.app";
static volatile uint32_t activeIntervalMs = UPLOAD_INTERVAL_MS;
static int httpRxPin = 16, httpTxPin = 4;
void requestLocalSimDiag(bool) { Serial.println("[DIAG] Local SIM800L command requires MQTT firmware."); }
void requestSimSmsSyncClear() { Serial.println("[DIAG] Local SIM800L command requires MQTT firmware."); }
bool isValidSimUartPins(int rxPin, int txPin) {
  auto okRx = [](int p){ return p>=0 && p<=39 && p!=1 && p!=3 && !(p>=6 && p<=11) && p!=20 && p!=24 && !(p>=28 && p<=31) && p!=37 && p!=38; };
  return rxPin != txPin && okRx(rxPin) && okRx(txPin) && txPin < 34;
}
bool requestSimUartPins(int rxPin, int txPin) {
  if (!isValidSimUartPins(rxPin, txPin)) return false;
  httpRxPin = rxPin; httpTxPin = txPin;
  Preferences prefs;
  if (prefs.begin("trk-cfg", false)) { prefs.putInt("sim_rx", rxPin); prefs.putInt("sim_tx", txPin); prefs.end(); }
  return true;
}
void getSimUartPins(int &rxPin, int &txPin) { rxPin = httpRxPin; txPin = httpTxPin; }
void setSimRawMode(bool) {}
bool isSimRawMode() { return false; }
bool sendSimRawAt(const char *) { return false; }

uint32_t getUploadIntervalMs() { return activeIntervalMs; }
void setUploadIntervalMs(uint32_t ms) {
  if (ms < MIN_UPLOAD_INTERVAL_MS) ms = MIN_UPLOAD_INTERVAL_MS;
  if (ms > MAX_UPLOAD_INTERVAL_MS) ms = MAX_UPLOAD_INTERVAL_MS;
  if (ms == activeIntervalMs) return;
  activeIntervalMs = ms;
  Preferences prefs;
  if (prefs.begin("trk-cfg", false)) { prefs.putULong("interval_ms", ms); prefs.end(); }
  Serial.printf("[UPLOAD] Transmit interval updated to %lu ms.\n", (unsigned long)ms);
}

// Counts encrypted TCP bytes, including the TLS handshake. Carrier IP headers,
// retransmissions and billing rounding are not visible through this interface.
class MeteredClient : public TinyGsmClient {
 public:
  explicit MeteredClient(TinyGsm &modem) : TinyGsmClient(modem) {}
  unsigned sent=0, received=0;
  bool exhausted=false;
  void resetMeter() { sent=received=0; exhausted=false; }
  unsigned remaining() const { return MAX_EXCHANGE_BYTES-sent-received; }
  size_t write(const uint8_t *buf, size_t size) override {
    if (size > remaining()) { exhausted=true; return 0; }
    const size_t n=TinyGsmClient::write(buf,size); sent+=n; return n;
  }
  size_t write(uint8_t byte) override { return write(&byte,1); }
  int read(uint8_t *buf, size_t size) override {
    if (!remaining()) { exhausted=true; return -1; }
    const int n=TinyGsmClient::read(buf, size < remaining() ? size : remaining());
    if (n>0) received+=n;
    return n;
  }
  int read() override { uint8_t b; return read(&b,1)==1 ? b : -1; }
  uint8_t connected() override { return exhausted ? 0 : TinyGsmClient::connected(); }
};

class DataBudget {
  Preferences prefs;
  bool opened=false, reserved=false;
 public:
  bool reserve(uint32_t epoch) {
    if (!ENFORCE_DAILY_LIMITS) return true;
    if (!opened) opened=prefs.begin("trk-batch",false);
    if (!opened || epoch < 1735689600UL) return false;
    const uint32_t day=epoch/86400;
    if (day > prefs.getULong("day",0)) {
      // A partially completed rollover retains older usage, conservatively.
      if (prefs.putULong("day",day)!=4 || prefs.putUInt("used",0)!=4 ||
          prefs.putUInt("tries",0)!=4) return false;
    }
    const unsigned used=prefs.getUInt("used",0), tries=prefs.getUInt("tries",0);
    if (tries>=DAILY_ATTEMPTS || used>DAILY_TCP_BYTES-MAX_EXCHANGE_BYTES) {
      Serial.printf("[DATA] Budget pause: %u bytes reserved/used, %u attempts today.\n",used,tries);
      return false;
    }
    if (prefs.putUInt("tries",tries+1)!=4 || prefs.putUInt("used",used+MAX_EXCHANGE_BYTES)!=4) return false;
    reserved=true;
    return true;
  }
  void settle(unsigned actual) {
    if (!reserved) return;
    const unsigned used=prefs.getUInt("used",DAILY_TCP_BYTES);
    if (used>=MAX_EXCHANGE_BYTES) prefs.putUInt("used",used-MAX_EXCHANGE_BYTES+actual);
    reserved=false;
    Serial.printf("[DATA] Daily encrypted TCP: %u/%u bytes; attempts %u/%u.\n",
                  unsigned(prefs.getUInt("used",0)),DAILY_TCP_BYTES,unsigned(prefs.getUInt("tries",0)),DAILY_ATTEMPTS);
  }
};

// Auto-detect only the already wired UART pins; no modem settings are changed.
static bool discoverModemBaud() {
  const uint32_t rates[] = {9600,115200,19200,38400,57600,4800};
  for (uint32_t rate : rates) {
    GSM.updateBaudRate(rate); vTaskDelay(pdMS_TO_TICKS(150));
    for (unsigned attempt=0;attempt<3;++attempt) {
      while (GSM.available()) GSM.read();
      GSM.print("AT\r\n");
      String reply;
      const uint32_t start=millis();
      while (uint32_t(millis()-start)<1200) {
        while (GSM.available()) { int ch=GSM.read(); if (reply.length()<160) reply+=char(ch); }
        if (reply.indexOf("OK")>=0) {
          Serial.printf("[MODEM] AT communication confirmed on RX14/TX13 at %lu baud.\n",(unsigned long)rate);
          return true;
        }
        vTaskDelay(pdMS_TO_TICKS(10));
      }
      Serial.printf("[MODEM] AT probe %lu baud: %u reply bytes, no OK.\n",(unsigned long)rate,unsigned(reply.length()));
    }
  }
  GSM.updateBaudRate(9600);
  Serial.println("[MODEM] No UART response. Check modem power, ground and crossed TX/RX wiring.");
  return false;
}

static bool resolveEpoch(TinyGsm &modem, const CompactSample &last, uint32_t &epoch) {
  if (last.epoch>=1735689600UL) { epoch=last.epoch+uint32_t(millis()-last.capturedAt)/1000; return true; }
  int y,mo,d,h,mi,sec; float offset;
  if (!modem.getNetworkTime(&y,&mo,&d,&h,&mi,&sec,&offset) || y<2025 || y>2100 ||
      mo<1 || mo>12 || d<1 || d>31) return false;
  struct tm utc={}; utc.tm_year=y-1900; utc.tm_mon=mo-1; utc.tm_mday=d;
  utc.tm_hour=h; utc.tm_min=mi; utc.tm_sec=sec;
  epoch=uint32_t(mktime(&utc)-time_t(offset*3600));
  return true;
}

static void uploadTask(void *) {
  TinyGsm modem(GSM);
  MeteredClient transport(modem);
  ESP_SSLClient https;
  https.setClient(&transport); https.setCACert(TRACKER_CA);
  https.setTimeout(60); https.setHandshakeTimeout(90); https.setBufferSizes(16384,1024);
  DataBudget budget;
  discoverModemBaud();
  static CompactSample pending[BATCH_CAPACITY];
  static uint8_t packet[6+20*BATCH_CAPACITY];
  unsigned count=0, frozen=0;
  uint32_t lastAttempt=0, sequence=0;
  bool attempted=false, initialized=false;
  char batchId[40], bootId[17];
  snprintf(bootId,sizeof(bootId),"%08lx%08lx",(unsigned long)esp_random(),(unsigned long)esp_random());
  for (;;) {
    Position incoming;
    if (xQueueReceive(uploadQueue,&incoming,pdMS_TO_TICKS(1000))==pdTRUE) {
      if (count<BATCH_CAPACITY) pending[count++]=compactSample(incoming);
      else Serial.println("[DATA] Six-hour RAM backlog full; newest sample dropped.");
    }
    const uint32_t now=millis();
    const uint32_t intervalMs=getUploadIntervalMs();
    if (!count || (!attempted && now<intervalMs) ||
        (attempted && uint32_t(now-lastAttempt)<intervalMs)) continue;
    attempted=true; lastAttempt=now;
    if (!initialized) {
      if (!modem.init()) { Serial.println("[UPLOAD] Modem unavailable; retrying at the configured upload interval."); continue; }
      if (strlen(TRACKER_SIM_PIN)) modem.simUnlock(TRACKER_SIM_PIN);
      initialized=true;
    }
    if (!modem.isNetworkConnected() && !modem.waitForNetwork(60000L)) {
      Serial.println("[UPLOAD] No cellular registration; batch retained."); continue;
    }
    uint32_t epoch;
    if (!resolveEpoch(modem,pending[count-1],epoch)) {
      Serial.println("[UPLOAD] No verified clock; batch retained."); continue;
    }
    if (!budget.reserve(epoch)) continue;
    transport.resetMeter();
    bool acknowledged=false;
    do {
      if (!modem.isGprsConnected() && !modem.gprsConnect(TRACKER_APN,TRACKER_APN_USER,TRACKER_APN_PASSWORD)) {
        Serial.println("[UPLOAD] GPRS failed; batch retained."); break;
      }
      if (!frozen) {
        frozen=count;
        memcpy(packet,"TRK1",4); put16(packet+4,frozen);
        uint32_t previous=0;
        bool valid=true;
        for (unsigned i=0;i<frozen;++i) {
          uint32_t sampleEpoch=pending[i].epoch;
          if (!sampleEpoch) sampleEpoch=epoch-uint32_t(millis()-pending[i].capturedAt)/1000;
          if (sampleEpoch<1735689600UL || sampleEpoch>epoch+300 || sampleEpoch<previous) { valid=false; break; }
          encodeRecord(packet+6+20*i,pending[i],sampleEpoch); previous=sampleEpoch;
        }
        if (!valid) { frozen=0; Serial.println("[UPLOAD] Invalid sample clock; batch retained for inspection."); break; }
        snprintf(batchId,sizeof(batchId),"%s-%lu",bootId,(unsigned long)++sequence);
      }
      https.setX509Time(epoch);
      if (!https.connect(HOST,443)) { Serial.println("[UPLOAD] Verified TLS failed; batch retained."); break; }
      const unsigned bodyBytes=6+20*frozen;
      https.print("POST /api/tracker/batch HTTP/1.1\r\nHost: "); https.print(HOST);
      https.print("\r\nContent-Type: application/octet-stream\r\nX-API-Key: "); https.print(TRACKER_API_KEY);
      https.print("\r\nX-Device-ID: "); https.print(TRACKER_DEVICE_ID);
      https.print("\r\nX-Batch-ID: "); https.print(batchId);
      https.print("\r\nX-Report-Interval: "); https.print(BATCH_INTERVAL_MS/1000);
      https.print("\r\nConnection: close\r\nContent-Length: "); https.print(bodyBytes); https.print("\r\n\r\n");
      if (https.write(packet,bodyBytes)!=bodyBytes) { Serial.println("[UPLOAD] Incomplete batch write; retained."); break; }
      https.flush();
      String status;
      const uint32_t started=millis();
      while (uint32_t(millis()-started)<60000 && status.length()<160) {
        if (https.available()) {
          const int ch=https.read(); if (ch=='\n') break;
          if (ch>=0 && ch!='\r') status+=char(ch);
        } else { if (!https.connected()) break; vTaskDelay(pdMS_TO_TICKS(10)); }
      }
      acknowledged=status.startsWith("HTTP/1.1 201") || status.startsWith("HTTP/1.0 201") ||
                   status.startsWith("HTTP/1.1 204") || status.startsWith("HTTP/1.0 204");
      Serial.printf("[UPLOAD] %s; records=%u payload=%u bytes.\n",status.c_str(),frozen,bodyBytes);
      // Read response headers (also parses X-Transmit-Interval-Ms from server).
      String hdrLine;
      const uint32_t drainStarted=millis();
      while (uint32_t(millis()-drainStarted)<3000 && (https.connected() || https.available())) {
        while (https.available()) {
          const int ch=https.read();
          if (ch=='\n') {
            if (hdrLine.startsWith("X-Transmit-Interval-Ms:") || hdrLine.startsWith("x-transmit-interval-ms:")) {
              const long ms=hdrLine.substring(23).toInt();
              if (ms>=MIN_UPLOAD_INTERVAL_MS && ms<=MAX_UPLOAD_INTERVAL_MS) setUploadIntervalMs(static_cast<uint32_t>(ms));
            }
            hdrLine="";
          } else if (ch>=0 && ch!='\r' && hdrLine.length()<160) hdrLine+=char(ch);
        }
        vTaskDelay(pdMS_TO_TICKS(10));
      }
    } while (false);
    https.stop();
    const unsigned actual=transport.sent+transport.received;
    Serial.printf("[DATA] Exchange TX=%u RX=%u total=%u encrypted bytes%s.\n",transport.sent,transport.received,actual,
                  transport.exhausted ? " (limit reached)" : "");
    budget.settle(actual);
    if (acknowledged) {
      memmove(pending,pending+frozen,(count-frozen)*sizeof(CompactSample));
      count-=frozen; frozen=0;
      Serial.printf("[UPLOAD] Batch stored; next upload in %lu seconds.\n",(unsigned long)(BATCH_INTERVAL_MS/1000));
    }
  }
}

void uploaderInit() {
  Preferences prefs;
  if (prefs.begin("trk-cfg", true)) {
    const uint32_t saved = prefs.getULong("interval_ms", UPLOAD_INTERVAL_MS);
    prefs.end();
    if (saved >= MIN_UPLOAD_INTERVAL_MS && saved <= MAX_UPLOAD_INTERVAL_MS) activeIntervalMs = saved;
  }
  GSM.setRxBufferSize(8192);
  GSM.begin(9600,SERIAL_8N1,httpRxPin,httpTxPin);
  uploadQueue=xQueueCreate(8,sizeof(Position));
  if (!uploadQueue || xTaskCreate(uploadTask,"tracker-batch",24576,nullptr,0,nullptr)!=pdPASS) {
    Serial.println("[UPLOAD] Batch task allocation failed."); while(true) delay(1000);
  }
  Serial.printf("[DATA] 20-byte samples; upload every %lu ms; daily data limit %s.\n",(unsigned long)activeIntervalMs,ENFORCE_DAILY_LIMITS?"enabled":"disabled");
}

#endif
