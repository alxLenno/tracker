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
#include "verified_mqtt_tls.h"
#include <TinyGsmClient.h>
#include <PubSubClient.h>
#include <time.h>
#include <string.h>
#include "tracker_config.h"
#include "tracker_mqtt_ca.h"

static HardwareSerial uart(1);
QueueHandle_t uploadQueue=nullptr;
static char expectedAck[192]={};
static bool acknowledged=false;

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
  if(strcmp(topic,expectedAck)==0 && length==2 && body[0]=='o' && body[1]=='k')acknowledged=true;
}
static void detectBaud(){
  for(uint32_t rate:{9600UL,115200UL,19200UL,38400UL,57600UL,4800UL}){
    uart.updateBaudRate(rate);vTaskDelay(pdMS_TO_TICKS(150));
    for(unsigned attempt=0;attempt<3;++attempt){
      while(uart.available())uart.read();
      uart.print("AT\r\n");String reply;
      const uint32_t start=millis();
      while(uint32_t(millis()-start)<1200){
        while(uart.available()){const int ch=uart.read();if(reply.length()<160)reply+=char(ch);}
        if(reply.indexOf("OK")>=0){Serial.printf("[MODEM] MQTT UART ready at %lu baud.\n",(unsigned long)rate);return;}
        vTaskDelay(pdMS_TO_TICKS(10));
      }
    }
  }
  uart.updateBaudRate(9600);Serial.println("[MODEM] No AT response; check modem power and UART wiring.");
}
static bool clockEpoch(TinyGsm &modem,const CompactSample &sample,uint32_t &epoch){
  if(sample.epoch>=1735689600UL){epoch=sample.epoch+uint32_t(millis()-sample.capturedAt)/1000;return true;}
  int y,mo,d,h,mi,s;float offset;
  if(!modem.getNetworkTime(&y,&mo,&d,&h,&mi,&s,&offset)||y<2025||y>2100||mo<1||mo>12||d<1||d>31)return false;
  struct tm time={};time.tm_year=y-1900;time.tm_mon=mo-1;time.tm_mday=d;time.tm_hour=h;time.tm_min=mi;time.tm_sec=s;
  epoch=uint32_t(mktime(&time)-time_t(offset*3600));return true;
}
static void mqttTask(void *){
  TinyGsm modem(uart);CountingClient tcp(modem);VerifiedMQTTTLS tls;
  tls.setClient(&tcp);tls.setCACert(TRACKER_MQTT_CA);tls.setTimeout(10);tls.setHandshakeTimeout(90);tls.setSessionTimeout(600);tls.setBufferSizes(16384,1024);
  PubSubClient mqtt(tls);mqtt.setServer(TRACKER_MQTT_HOST,TRACKER_MQTT_PORT);
  mqtt.setKeepAlive(180);mqtt.setSocketTimeout(5);mqtt.setCallback(receiveAck);
  if(!mqtt.setBufferSize(8192)){Serial.println("[MQTT] Packet buffer allocation failed.");while(true)vTaskDelay(pdMS_TO_TICKS(1000));}
  static CompactSample pending[BATCH_CAPACITY];static uint8_t packet[6+20*BATCH_CAPACITY];
  unsigned count=0,frozen=0;uint32_t sequence=0,lastConnect=0,lastPublish=0,session=0;
  uint32_t exchangeTx=0,exchangeRx=0,clockBase=0,clockAt=0;
  bool initialized=false,triedConnect=false,published=false;
  char bootId[17],batchId[40],publishTopic[192],subscription[160];
  snprintf(bootId,sizeof(bootId),"%08lx%08lx",(unsigned long)esp_random(),(unsigned long)esp_random());
  snprintf(subscription,sizeof(subscription),"t/%s/a/+",TRACKER_DEVICE_ID);
  detectBaud();
  for(;;){
    Position p;
    if(xQueueReceive(uploadQueue,&p,pdMS_TO_TICKS(50))==pdTRUE){
      if(count<BATCH_CAPACITY)pending[count++]=compactSample(p);else Serial.println("[MQTT] Backlog full; newest sample dropped.");
      if(p.epoch>=1735689600UL){clockBase=p.epoch+uint32_t(millis()-p.capturedAt)/1000;clockAt=millis();}
    }
    if(mqtt.connected())mqtt.loop();
    if(acknowledged&&frozen){
      Serial.printf("[MQTT] Stored batch: records=%u; TX=%lu RX=%lu encrypted bytes; session=%lu.\n",frozen,
                    (unsigned long)(tcp.tx-exchangeTx),(unsigned long)(tcp.rx-exchangeRx),(unsigned long)session);
      memmove(pending,pending+frozen,(count-frozen)*sizeof(CompactSample));count-=frozen;frozen=0;
      acknowledged=false;expectedAck[0]=0;
    }
    if(!count)continue;
    const uint32_t now=millis();
    if(!mqtt.connected()){
      if(triedConnect&&uint32_t(now-lastConnect)<30000)continue;
      triedConnect=true;lastConnect=now;tls.stop();
      if(!initialized){
        if(!modem.init()){Serial.println("[MQTT] Modem init failed; retry in 30 seconds.");continue;}
        if(strlen(TRACKER_SIM_PIN))modem.simUnlock(TRACKER_SIM_PIN);
        initialized=true;
      }
      if(!modem.isNetworkConnected()&&!modem.waitForNetwork(60000L)){Serial.println("[MQTT] Waiting for cellular registration.");continue;}
      if(!modem.isGprsConnected()&&!modem.gprsConnect(TRACKER_APN,TRACKER_APN_USER,TRACKER_APN_PASSWORD)){Serial.println("[MQTT] GPRS connection failed.");continue;}
      if(!clockEpoch(modem,pending[count-1],clockBase)){Serial.println("[MQTT] Valid clock required for verified TLS.");continue;}
      clockAt=millis();tls.setX509Time(clockBase);
      const uint32_t beforeTx=tcp.tx,beforeRx=tcp.rx;
      if(!tls.connect(TRACKER_MQTT_HOST,TRACKER_MQTT_PORT)){Serial.println("[MQTT] Verified TLS connection failed.");continue;}
      if(!mqtt.connect(TRACKER_DEVICE_ID,TRACKER_MQTT_USER,TRACKER_MQTT_PASSWORD)){
        Serial.printf("[MQTT] Broker connection rejected: %d.\n",mqtt.state());tls.stop();continue;
      }
      if(!mqtt.subscribe(subscription,1)){Serial.println("[MQTT] Ack subscription failed.");mqtt.disconnect();tls.stop();continue;}
      ++session;
      Serial.printf("[MQTT] Persistent session %lu connected; setup TX=%lu RX=%lu encrypted bytes.\n",(unsigned long)session,
                    (unsigned long)(tcp.tx-beforeTx),(unsigned long)(tcp.rx-beforeRx));
      published=false;
    }
    if(published&&uint32_t(millis()-lastPublish)<UPLOAD_INTERVAL_MS)continue;
    if(!frozen){
      frozen=count;memcpy(packet,"TRK1",4);put16(packet+4,frozen);
      uint32_t previous=0;bool valid=true;
      const uint32_t currentEpoch=clockBase+uint32_t(millis()-clockAt)/1000;
      for(unsigned i=0;i<frozen;++i){
        const uint32_t epoch=pending[i].epoch?pending[i].epoch:currentEpoch-uint32_t(millis()-pending[i].capturedAt)/1000;
        if(epoch<1735689600UL||epoch>currentEpoch+300||epoch<=previous){valid=false;break;}
        encodeRecord(packet+6+20*i,pending[i],epoch);previous=epoch;
      }
      if(!valid){frozen=0;Serial.println("[MQTT] Invalid sample clock; retaining backlog.");continue;}
      snprintf(batchId,sizeof(batchId),"%s-%lu",bootId,(unsigned long)++sequence);
      snprintf(publishTopic,sizeof(publishTopic),"t/%s/u/%lu/%s",TRACKER_DEVICE_ID,(unsigned long)(UPLOAD_INTERVAL_MS/1000),batchId);
      snprintf(expectedAck,sizeof(expectedAck),"t/%s/a/%s",TRACKER_DEVICE_ID,batchId);
    }
    exchangeTx=tcp.tx;exchangeRx=tcp.rx;lastPublish=millis();published=true;acknowledged=false;
    if(mqtt.publish(publishTopic,packet,6+20*frozen,false))
      Serial.printf("[MQTT] Published %u records (%u payload bytes); waiting for storage acknowledgement.\n",frozen,6+20*frozen);
    else Serial.println("[MQTT] Publish failed; retaining batch for retry.");
  }
}
void uploaderInit(){
  uart.setRxBufferSize(8192);uart.begin(9600,SERIAL_8N1,14,13);
  uploadQueue=xQueueCreate(8,sizeof(Position));
  if(!uploadQueue||xTaskCreate(mqttTask,"tracker-mqtt",24576,nullptr,0,nullptr)!=pdPASS){
    Serial.println("[MQTT] Task allocation failed.");while(true)delay(1000);
  }
  Serial.println("[MQTT] Three-minute compact reports over persistent verified TLS; daily cap disabled.");
}
#endif
