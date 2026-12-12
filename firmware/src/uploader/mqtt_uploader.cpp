#if __has_include("tracker_mqtt_config.h")
#include "tracker_mqtt_config.h"
#endif
#if defined(TRACKER_MQTT_ENABLED) && TRACKER_MQTT_ENABLED
#define ENABLE_ERROR_STRING
#define TINY_GSM_MODEM_SIM800
#define TINY_GSM_RX_BUFFER 1024
#include "uploader.h"
#include "batch_protocol.h"
#include <Arduino.h>
#include <Preferences.h>
#include "verified_mqtt_tls.h"
#include <TinyGsmClient.h>
#include <PubSubClient.h>
#include <stdlib.h>
#include <time.h>
#include <string.h>
#include "tracker_config.h"
#include "tracker_mqtt_ca.h"
#include "prepaid_balance.h"

static HardwareSerial uart(1);
QueueHandle_t uploadQueue=nullptr;
static char expectedAck[192]={};
static char cfgTopic[160]={};
static bool acknowledged=false;
static char balanceCommandTopic[160]={},balanceAckTopic[192]={};
static char balanceRequestId[33]={},balanceLastId[33]={};
static bool balanceRequested=false,balanceAcknowledged=false;
static String balanceResult;

static volatile uint32_t activeIntervalMs=UPLOAD_INTERVAL_MS;
static volatile bool localDiagRequested=false;
static volatile bool localBalRequested=false;
static volatile bool localSmsClearRequested=false;
static volatile bool localPinsRequested=false;
static volatile bool simRawMode=false;
static volatile bool simRawCmdPending=false;
static char simRawCmdBuf[128]={};
static volatile int activeRxPin=16,activeTxPin=4;
static volatile int pendingRxPin=16,pendingTxPin=4;

void setSimRawMode(bool enabled){
  simRawMode=enabled;
  if(!enabled)simRawCmdPending=false;
}
bool isSimRawMode(){return simRawMode;}
bool sendSimRawAt(const char *cmd){
  if(!simRawMode||!cmd||!cmd[0]||simRawCmdPending)return false;
  strncpy(simRawCmdBuf,cmd,sizeof(simRawCmdBuf)-1);
  simRawCmdBuf[sizeof(simRawCmdBuf)-1]='\0';
  simRawCmdPending=true;
  return true;
}

static bool isValidGpioRx(int p){
  if(p<0||p>39)return false;
  if(p==1||p==3||(p>=6&&p<=11)||p==20||p==24||(p>=28&&p<=31)||p==37||p==38)return false;
  return true;
}
static bool isValidGpioTx(int p){
  return isValidGpioRx(p)&&p<34;
}
bool isValidSimUartPins(int rxPin,int txPin){
  return rxPin!=txPin&&isValidGpioRx(rxPin)&&isValidGpioTx(txPin);
}
void getSimUartPins(int &rxPin,int &txPin){
  rxPin=activeRxPin;txPin=activeTxPin;
}
bool requestSimUartPins(int rxPin,int txPin){
  if(!isValidSimUartPins(rxPin,txPin))return false;
  pendingRxPin=rxPin;pendingTxPin=txPin;
  localPinsRequested=true;
  Preferences prefs;
  if(prefs.begin("trk-cfg",false)){
    prefs.putInt("sim_rx",rxPin);
    prefs.putInt("sim_tx",txPin);
    prefs.end();
  }
  return true;
}
void requestLocalSimDiag(bool withBalance){
  if(withBalance)localBalRequested=true;
  else localDiagRequested=true;
}
void requestSimSmsSyncClear(){
  localSmsClearRequested=true;
}

uint32_t getUploadIntervalMs(){return activeIntervalMs;}
void setUploadIntervalMs(uint32_t ms){
  if(ms<MIN_UPLOAD_INTERVAL_MS)ms=MIN_UPLOAD_INTERVAL_MS;
  if(ms>MAX_UPLOAD_INTERVAL_MS)ms=MAX_UPLOAD_INTERVAL_MS;
  if(ms==activeIntervalMs)return;
  activeIntervalMs=ms;
  Preferences prefs;
  if(prefs.begin("trk-cfg",false)){prefs.putULong("interval_ms",ms);prefs.end();}
  Serial.printf("[MQTT] Transmit interval updated to %lu ms.\n",(unsigned long)ms);
}

class CountingClient : public TinyGsmClient {
 public:
  explicit CountingClient(TinyGsm &modem):TinyGsmClient(modem){}
  uint32_t tx=0,rx=0;
  size_t write(const uint8_t *buf,size_t size) override {
    const size_t n=TinyGsmClient::write(buf,size);tx+=n;return n;
  }
  size_t write(uint8_t byte) override{return write(&byte,1);}
  int read(uint8_t *buf,size_t size) override {
    const int n=TinyGsmClient::read(buf,size);if(n>0)rx+=n;return n;
  }
  int read() override{uint8_t byte;return read(&byte,1)==1?byte:-1;}
};

static void receiveAck(char *topic,uint8_t *body,unsigned length){
  if(strcmp(topic,balanceAckTopic)==0&&length==2&&body[0]=='o'&&body[1]=='k'){balanceAcknowledged=true;return;}
  if(strcmp(topic,balanceCommandTopic)==0&&length==36&&memcmp(body,"bal:",4)==0){
    for(unsigned i=4;i<36;++i)if(!((body[i]>='0'&&body[i]<='9')||(body[i]>='a'&&body[i]<='f')))return;
    char id[33]={};memcpy(id,body+4,32);
    if(balanceRequested||balanceResult.length()||strcmp(id,balanceLastId)==0)return;
    memcpy(balanceRequestId,id,33);balanceRequested=true;return;
  }

  if(strcmp(topic,expectedAck)==0 && length==2 && body[0]=='o' && body[1]=='k'){acknowledged=true;return;}
  if(strcmp(topic,cfgTopic)==0 && length>4 && length<24 && memcmp(body,"cfg:",4)==0){
    char buf[24]={};memcpy(buf,body+4,length-4);
    char *end=nullptr;unsigned long ms=strtoul(buf,&end,10);
    if(end!=buf && *end=='\0' && ms>=MIN_UPLOAD_INTERVAL_MS && ms<=MAX_UPLOAD_INTERVAL_MS){
      setUploadIntervalMs(static_cast<uint32_t>(ms));
    }
  }
}
static uint32_t detectedBaud=9600;
static void detectBaud(){
  for(uint32_t rate:{9600UL,115200UL,19200UL,38400UL,57600UL,4800UL}){
    uart.updateBaudRate(rate);vTaskDelay(pdMS_TO_TICKS(150));
    for(unsigned attempt=0;attempt<3;++attempt){
      while(uart.available())uart.read();
      uart.print("AT\r\n");String reply;
      const uint32_t start=millis();
      while(uint32_t(millis()-start)<1200){
        while(uart.available()){const int ch=uart.read();if(reply.length()<160)reply+=char(ch);}
        if(reply.indexOf("OK")>=0){detectedBaud=rate;Serial.printf("[MODEM] MQTT UART ready at %lu baud (RX=GPIO%d, TX=GPIO%d).\n",(unsigned long)rate,int(activeRxPin),int(activeTxPin));return;}
        vTaskDelay(pdMS_TO_TICKS(10));
      }
    }
  }
  detectedBaud=9600;uart.updateBaudRate(9600);Serial.printf("[MODEM] No AT response on RX=GPIO%d TX=GPIO%d; check modem power and UART wiring.\n",int(activeRxPin),int(activeTxPin));
}
// Keep initialization stages visible without logging SIM/APN/MQTT secrets.
static bool initializeModem(TinyGsm &modem){
  Serial.println("[MODEM] Init: checking AT response.");
  if(!modem.testAT()){Serial.println("[MODEM] Init failed: no valid AT response.");return false;}
  Serial.println("[MODEM] AT response OK; disabling echo.");
  modem.sendAT("E0");
  if(modem.waitResponse()!=1){Serial.println("[MODEM] Init failed: ATE0 not acknowledged.");return false;}
  modem.sendAT("+CMEE=2");modem.waitResponse();
  Serial.println("[MODEM] Init: enabling network time updates.");
  modem.sendAT("+CLTS=1");
  if(modem.waitResponse(10000L)!=1){Serial.println("[MODEM] Init failed: AT+CLTS=1 not acknowledged.");return false;}
  modem.sendAT("+CBATCHK=1");modem.waitResponse();
  const SimStatus status=modem.getSimStatus();
  Serial.printf("[MODEM] SIM status=%d (ready=%d, locked=%d).\n",int(status),int(SIM_READY),int(SIM_LOCKED));
  return status==SIM_READY||status==SIM_LOCKED;
}
static bool clockEpoch(TinyGsm &modem,const CompactSample &sample,uint32_t &epoch){
  if(sample.epoch>=1735689600UL){epoch=sample.epoch+uint32_t(millis()-sample.capturedAt)/1000;return true;}
  int y,mo,d,h,mi,s;float offset;
  if(!modem.getNetworkTime(&y,&mo,&d,&h,&mi,&s,&offset)||y<2025||y>2100||mo<1||mo>12||d<1||d>31)return false;
  struct tm time={};time.tm_year=y-1900;time.tm_mon=mo-1;time.tm_mday=d;time.tm_hour=h;time.tm_min=mi;time.tm_sec=s;
  epoch=uint32_t(mktime(&time)-time_t(offset*3600));return true;
}
static void mqttTask(void *){
  constexpr unsigned MAX_MQTT_RECORDS=20;
  constexpr uint32_t ACK_RETRY_MS=15000;
  TinyGsm modem(uart);CountingClient tcp(modem);VerifiedMQTTTLS tls;
  tls.setClient(&tcp);tls.setCACert(TRACKER_MQTT_CA);tls.setTimeout(10);tls.setHandshakeTimeout(45);tls.setSessionTimeout(600);tls.setBufferSizes(16384,1024);
  PubSubClient mqtt(tls);mqtt.setServer(TRACKER_MQTT_HOST,TRACKER_MQTT_PORT);
  mqtt.setKeepAlive(180);mqtt.setSocketTimeout(5);mqtt.setCallback(receiveAck);
  if(!mqtt.setBufferSize(8192)){Serial.println("[MQTT] Packet buffer allocation failed.");while(true)vTaskDelay(pdMS_TO_TICKS(1000));}
  static CompactSample pending[BATCH_CAPACITY];static uint8_t packet[6+20*BATCH_CAPACITY];
  unsigned count=0,frozen=0;uint32_t sequence=0,lastConnect=0,lastPublish=0,session=0,lastUploadMs=0;
  uint32_t exchangeTx=0,exchangeRx=0,clockBase=0,clockAt=0;
  bool initialized=false,triedConnect=false,published=false;
  uint8_t ackRetries=0;
  uint32_t balanceLastPublish=0,lastAckAt=0;
  char lastErr[96]={};
  char bootId[17],batchId[40],publishTopic[192],subscription[160];
  snprintf(bootId,sizeof(bootId),"%08lx%08lx",(unsigned long)esp_random(),(unsigned long)esp_random());
  snprintf(subscription,sizeof(subscription),"t/%s/a/+",TRACKER_DEVICE_ID);
  detectBaud();
  for(;;){
    Position p;
    if(xQueueReceive(uploadQueue,&p,pdMS_TO_TICKS(20))==pdTRUE){
      do{
        if(count<BATCH_CAPACITY){
          pending[count++]=compactSample(p);
        }else if(frozen<count){
          memmove(pending+frozen,pending+frozen+1,(count-frozen-1)*sizeof(CompactSample));
          pending[count-1]=compactSample(p);
        }else{
          Serial.println("[MQTT] Backlog full; newest sample dropped.");
        }
        if(p.epoch>=1735689600UL){clockBase=p.epoch+uint32_t(millis()-p.capturedAt)/1000;clockAt=millis();}
      }while(xQueueReceive(uploadQueue,&p,0)==pdTRUE);
    }
    if(mqtt.connected())mqtt.loop();
    if(acknowledged&&frozen){
      lastAckAt=millis();lastErr[0]=0;ackRetries=0;
      Serial.printf("[MQTT] Stored batch: records=%u; TX=%lu RX=%lu encrypted bytes; session=%lu.\n",frozen,
                    (unsigned long)(tcp.tx-exchangeTx),(unsigned long)(tcp.rx-exchangeRx),(unsigned long)session);
      memmove(pending,pending+frozen,(count-frozen)*sizeof(CompactSample));count-=frozen;frozen=0;
      acknowledged=false;expectedAck[0]=0;
      if(count>0)published=false; // Immediately drain remaining backlog in small chunks.
    }

    auto emitLocalDiag=[&](){
      const bool ackOk=lastAckAt>0;
      const uint32_t ackAgeS=ackOk?uint32_t(millis()-lastAckAt)/1000:0;
      String d=prepaidDiagnostics(modem,detectedBaud,session,tcp.tx,tcp.rx,lastUploadMs,mqtt.connected(),lastErr,ackOk,ackAgeS,int(activeRxPin),int(activeTxPin));
      Serial.print("@SIMDIAG,");Serial.println(d);
    };

    static bool rawWasOn=false;
    if(simRawMode){
      if(!rawWasOn){
        if(mqtt.connected())mqtt.disconnect();
        tls.stop();
        rawWasOn=true;
      }
      if(simRawCmdPending){
        uart.print(simRawCmdBuf);
        uart.print("\r\n");
        Serial.printf("[AT>>] %s\n",simRawCmdBuf);
        simRawCmdPending=false;
      }
      static String rawLine;
      while(uart.available()){
        char c=char(uart.read());
        if(c=='\r')continue;
        if(c=='\n'){
          if(rawLine.length()){Serial.printf("[AT<<] %s\n",rawLine.c_str());rawLine="";}
        }else if(rawLine.length()<240){
          rawLine+=c;
        }
      }
      vTaskDelay(pdMS_TO_TICKS(10));
      continue;
    }
    rawWasOn=false;

    if(localPinsRequested){
      localPinsRequested=false;
      const int newRx=pendingRxPin,newTx=pendingTxPin;
      if(isValidSimUartPins(newRx,newTx)){
        if(mqtt.connected())mqtt.disconnect();
        tls.stop();
        uart.end();
        activeRxPin=newRx;activeTxPin=newTx;
        uart.setRxBufferSize(8192);
        uart.begin(9600,SERIAL_8N1,activeRxPin,activeTxPin);
        initialized=false;triedConnect=false;published=false;lastErr[0]=0;
        Serial.printf("[MODEM] Reconfigured SIM800L UART to RX=GPIO%d, TX=GPIO%d; probing baud...\n",int(activeRxPin),int(activeTxPin));
        detectBaud();
        emitLocalDiag();
      }
    }

    if(localSmsClearRequested){
      localSmsClearRequested=false;
      if(!mqtt.connected())tls.stop();
      if(!modem.testAT()){detectBaud();initialized=false;}
      prepaidSyncAndClearSms(modem);
    }
    if(localDiagRequested){
      localDiagRequested=false;
      emitLocalDiag();
    }
    if(localBalRequested){
      localBalRequested=false;
      if(!mqtt.connected())tls.stop();
      if(!modem.testAT()){detectBaud();initialized=false;}
      const bool ackOk=lastAckAt>0;
      const uint32_t ackAgeS=ackOk?uint32_t(millis()-lastAckAt)/1000:0;
      String b=prepaidQuery(modem,detectedBaud,session,tcp.tx,tcp.rx,lastUploadMs,mqtt.connected(),lastErr,ackOk,ackAgeS,int(activeRxPin),int(activeTxPin));
      Serial.print("@SIMBAL,");Serial.println(b);
    }

    if(balanceAcknowledged){
      balanceAcknowledged=false;balanceResult="";balanceLastPublish=0;
      Serial.println("[BALANCE] Result acknowledged by cloud storage.");
    }
    if(balanceRequested&&mqtt.connected()&&!frozen){
      balanceRequested=false;
      const bool ackOk=lastAckAt>0;
      const uint32_t ackAgeS=ackOk?uint32_t(millis()-lastAckAt)/1000:0;
      balanceResult=prepaidQuery(modem,detectedBaud,session,tcp.tx,tcp.rx,lastUploadMs,true,lastErr,ackOk,ackAgeS,int(activeRxPin),int(activeTxPin));
      Serial.print("@SIMBAL,");Serial.println(balanceResult);
      memcpy(balanceLastId,balanceRequestId,33);
      snprintf(balanceAckTopic,sizeof(balanceAckTopic),"t/%s/a/bal-%s",TRACKER_DEVICE_ID,balanceLastId);
      balanceLastPublish=0;
    }
    if(balanceResult.length()&&mqtt.connected()&&(!balanceLastPublish||uint32_t(millis()-balanceLastPublish)>=15000)){
      char resultTopic[192];snprintf(resultTopic,sizeof(resultTopic),"t/%s/b/%s",TRACKER_DEVICE_ID,balanceLastId);
      mqtt.publish(resultTopic,balanceResult.c_str(),false);balanceLastPublish=millis();
    }
    const uint32_t now=millis();
    if(!mqtt.connected()){
      if(triedConnect&&uint32_t(now-lastConnect)<30000)continue;
      triedConnect=true;lastConnect=now;tls.stop();
      if(initialized&&!modem.testAT()){
        Serial.println("[MODEM] Modem lost AT sync; re-detecting baud and re-initializing.");
        initialized=false;
        detectBaud();
      }
      if(!initialized){
        if(!initializeModem(modem)){snprintf(lastErr,sizeof(lastErr),"Modem AT init failed");Serial.println("[MQTT] Modem init failed; retry in 30 seconds.");emitLocalDiag();detectBaud();continue;}
        if(strlen(TRACKER_SIM_PIN))modem.simUnlock(TRACKER_SIM_PIN);
        initialized=true;
      }
      Serial.println("[MODEM] Checking cellular registration.");
      if(!modem.isNetworkConnected()&&!modem.waitForNetwork(60000L)){snprintf(lastErr,sizeof(lastErr),"Cellular registration failed");Serial.println("[MQTT] Waiting for cellular registration.");emitLocalDiag();continue;}
      Serial.println("[MODEM] Cellular registered; checking GPRS data connection.");
      if(!modem.isGprsConnected()&&!modem.gprsConnect(TRACKER_APN,TRACKER_APN_USER,TRACKER_APN_PASSWORD)){snprintf(lastErr,sizeof(lastErr),"GPRS connection failed");Serial.println("[MQTT] GPRS connection failed.");emitLocalDiag();continue;}
      Serial.println("[MODEM] GPRS data connected.");
      if(!count)continue; // Network setup can run before the first scheduled sample.
      if(!clockEpoch(modem,pending[count-1],clockBase)){snprintf(lastErr,sizeof(lastErr),"Valid clock required for TLS");Serial.println("[MQTT] Valid clock required for verified TLS.");emitLocalDiag();continue;}
      clockAt=millis();tls.setX509Time(clockBase);
      const uint32_t beforeTx=tcp.tx,beforeRx=tcp.rx;
      if(!tls.connect(TRACKER_MQTT_HOST,TRACKER_MQTT_PORT)){tls.stop();snprintf(lastErr,sizeof(lastErr),"Verified TLS handshake failed");Serial.println("[MQTT] Verified TLS connection failed.");emitLocalDiag();continue;}
      if(!mqtt.connect(TRACKER_DEVICE_ID,TRACKER_MQTT_USER,TRACKER_MQTT_PASSWORD)){
        snprintf(lastErr,sizeof(lastErr),"MQTT broker rejected (%d)",mqtt.state());
        Serial.printf("[MQTT] Broker connection rejected: %d.\n",mqtt.state());tls.stop();emitLocalDiag();continue;
      }
      if(!mqtt.subscribe(subscription,1)){snprintf(lastErr,sizeof(lastErr),"MQTT ACK subscription failed");Serial.println("[MQTT] Ack subscription failed.");mqtt.disconnect();tls.stop();emitLocalDiag();continue;}
      ++session;lastErr[0]=0;ackRetries=0;
      Serial.printf("[MQTT] Persistent session %lu connected; setup TX=%lu RX=%lu encrypted bytes.\n",(unsigned long)session,
                    (unsigned long)(tcp.tx-beforeTx),(unsigned long)(tcp.rx-beforeRx));
      emitLocalDiag();
      published=false;
    }
    if(!count)continue;
    const uint32_t intervalMs=getUploadIntervalMs();
    const uint32_t waitMs=frozen?(intervalMs>ACK_RETRY_MS?intervalMs:ACK_RETRY_MS):intervalMs;
    if(published&&uint32_t(millis()-lastPublish)<waitMs)continue;
    if(frozen&&published&&!acknowledged&&ackRetries>=3){
      Serial.println("[MQTT] No ACK after 3 attempts; reconnecting TLS/MQTT session.");
      snprintf(lastErr,sizeof(lastErr),"ACK timeout; reconnecting MQTT");
      mqtt.disconnect();tls.stop();
      ackRetries=0;published=false;triedConnect=false;
      continue;
    }
    if(!frozen){
      ackRetries=0;
      frozen=count<MAX_MQTT_RECORDS?count:MAX_MQTT_RECORDS;
      memcpy(packet,"TRK1",4);put16(packet+4,frozen);
      uint32_t previous=0;bool valid=true;
      const uint32_t currentEpoch=clockBase+uint32_t(millis()-clockAt)/1000;
      for(unsigned i=0;i<frozen;++i){
        const uint32_t epoch=pending[i].epoch?pending[i].epoch:currentEpoch-uint32_t(millis()-pending[i].capturedAt)/1000;
        if(epoch<1735689600UL||epoch>currentEpoch+300||epoch<previous){valid=false;break;}
        encodeRecord(packet+6+20*i,pending[i],epoch);previous=epoch;
      }
      if(!valid){frozen=0;Serial.println("[MQTT] Invalid sample clock; retaining backlog.");continue;}
      snprintf(batchId,sizeof(batchId),"%s-%lu",bootId,(unsigned long)++sequence);
      snprintf(publishTopic,sizeof(publishTopic),"t/%s/u/60/%s",TRACKER_DEVICE_ID,batchId);
      snprintf(expectedAck,sizeof(expectedAck),"t/%s/a/%s",TRACKER_DEVICE_ID,batchId);
    }
    exchangeTx=tcp.tx;exchangeRx=tcp.rx;acknowledged=false;
    const uint32_t txStart=millis();
    const bool ok=mqtt.publish(publishTopic,packet,6+20*frozen,false);
    lastPublish=millis();lastUploadMs=uint32_t(lastPublish-txStart);published=true;
    if(ackRetries<255)++ackRetries;
    if(ok)Serial.printf("[MQTT] Published %u records (%u payload bytes); waiting for storage acknowledgement.\n",frozen,6+20*frozen);
    else Serial.println("[MQTT] Publish failed; retaining batch for retry.");
  }
}
void uploaderInit(){
  Preferences prefs;
  if(prefs.begin("trk-cfg",true)){
    const uint32_t saved=prefs.getULong("interval_ms",UPLOAD_INTERVAL_MS);
    const int savedRx=prefs.getInt("sim_rx",16);
    const int savedTx=prefs.getInt("sim_tx",4);
    prefs.end();
    if(saved>=MIN_UPLOAD_INTERVAL_MS&&saved<=MAX_UPLOAD_INTERVAL_MS)activeIntervalMs=saved;
    if(isValidSimUartPins(savedRx,savedTx)){activeRxPin=savedRx;activeTxPin=savedTx;pendingRxPin=savedRx;pendingTxPin=savedTx;}
  }
  snprintf(cfgTopic,sizeof(cfgTopic),"t/%s/a/cfg",TRACKER_DEVICE_ID);
  snprintf(balanceCommandTopic,sizeof(balanceCommandTopic),"t/%s/a/balance",TRACKER_DEVICE_ID);
  uart.setRxBufferSize(8192);uart.begin(9600,SERIAL_8N1,activeRxPin,activeTxPin);
  uploadQueue=xQueueCreate(256,sizeof(Position));
  if(!uploadQueue||xTaskCreate(mqttTask,"tracker-mqtt",24576,nullptr,0,nullptr)!=pdPASS){
    Serial.println("[MQTT] Task allocation failed.");while(true)delay(1000);
  }
  Serial.printf("[MQTT] Compact reports every %lu ms over persistent verified TLS; SIM800L UART RX=GPIO%d TX=GPIO%d.\n",(unsigned long)activeIntervalMs,int(activeRxPin),int(activeTxPin));
}
#endif
