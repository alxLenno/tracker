#include "scanner_module.h"
#include "servo_module.h"
#include <Arduino.h>
#include <math.h>
#include <stdlib.h>
#include <string.h>

constexpr uint8_t TRIG[2]={26,32}, ECHO[2]={34,35};
// TIMEOUT_US: maximum listening window (35 ms = ~6.0 meters).
// Even if a close echo is received at 1 ms, the scanner now waits out the FULL
// timeout window so the furthest signals and late reverberations have dissipated
// before the servo moves or the next sensor fires.
// QUIET_US: 70 ms acoustic dead-time to prevent room reverberation crosstalk.
constexpr uint32_t QUIET_US=70000, TIMEOUT_US=35000, SETTLE_US=220000;
// Minimum echo arrival time: 2 cm round-trip at 343 m/s ≈ 116 µs.
// Rising edges arriving before this after a trigger are physically impossible
// and must be stale echoes from a previous measurement — reject them.
constexpr uint32_t MIN_ECHO_US=116;
// Number of pings per angle/sensor for median outlier rejection.
constexpr uint8_t MEDIAN_PINGS=3;
// 1000–2000 us is a starting calibration, not proof of actual 180-degree travel.
static int angle=0, direction=1;
static unsigned targetSweeps=0, completedSweeps=0;
static uint8_t sensor=0;
static uint32_t scanId=0, deadline=0;
static float ambientTempC=20.0f;
static uint8_t pingIndex=0, sampleCount=0, outOfRangeCount=0;
static uint32_t pingSamples[MEDIAN_PINGS]={};
// volatile: read by ISR to gate stale echoes; set by main loop just before trigger pulse.
static volatile uint32_t lastTrigger=0;
enum Phase {IDLE, SETTLE, READY, LISTEN};
static Phase phase=IDLE;
static portMUX_TYPE mux=portMUX_INITIALIZER_UNLOCKED;
static volatile uint8_t listening=255;
static volatile uint32_t rise=0, width=0;
static volatile bool rose=false, complete=false;

static void ARDUINO_ISR_ATTR echoEdge(uint8_t index) {
  portENTER_CRITICAL_ISR(&mux);
  if(listening==index){
    // Temporal gate: reject any rising edge that arrives before the minimum
    // round-trip time for the closest detectable target (MIN_ECHO_US).
    // This discards late echoes from the previous trigger that slipped through
    // the QUIET_US gap — they cannot physically belong to this trigger.
    const uint32_t elapsed=micros()-lastTrigger;
    if(digitalRead(ECHO[index])){
      if(elapsed>=MIN_ECHO_US){rise=micros();rose=true;}
    } else if(rose){width=micros()-rise;complete=true;listening=255;}
  }
  portEXIT_CRITICAL_ISR(&mux);
}
static void ARDUINO_ISR_ATTR echo0(){echoEdge(0);}
static void ARDUINO_ISR_ATTR echo1(){echoEdge(1);}

void scannerInit(){
  for(int i=0;i<2;i++){pinMode(TRIG[i],OUTPUT);digitalWrite(TRIG[i],LOW);pinMode(ECHO[i],INPUT);}
  attachInterrupt(ECHO[0],echo0,CHANGE);attachInterrupt(ECHO[1],echo1,CHANGE);
  Serial.println("[SCAN] Ready: GPIO26/34 and GPIO27/35. SCAN START repeats 0..180..0 degrees; SCAN STOP holds current position.");
}
static float speedOfSoundMps(){return 331.3f+0.606f*ambientTempC;}
static float pulseToCm(uint32_t pulseUs){return (static_cast<float>(pulseUs)*speedOfSoundMps())/20000.0f;}
static uint32_t medianPulse(){
  if(sampleCount==3){
    uint32_t a=pingSamples[0],b=pingSamples[1],c=pingSamples[2];
    if(a>b){uint32_t t=a;a=b;b=t;}
    if(b>c){uint32_t t=b;b=c;c=t;}
    if(a>b){uint32_t t=a;a=b;b=t;}
    return b;
  }
  if(sampleCount==2)return (pingSamples[0]+pingSamples[1])/2;
  return 0;
}
static void resetPings(){pingIndex=0;sampleCount=0;outOfRangeCount=0;}
static void stop(){
  phase=IDLE;
  resetPings();
  portENTER_CRITICAL(&mux);listening=255;portEXIT_CRITICAL(&mux);
  digitalWrite(TRIG[0],LOW);digitalWrite(TRIG[1],LOW);
}
bool scannerCommand(const char *command){
  if(strcmp(command,"SCAN STOP")==0){stop();Serial.println("[SCAN] Stopped; servo holds its last command.");return true;}
  if(strncmp(command,"SCAN TEMP ",10)==0){
    char *end=nullptr;
    const float t=strtof(command+10,&end);
    if(end==command+10||*end!='\0'||!isfinite(t)||t<-20.0f||t>60.0f){
      Serial.println("[SCAN] Ambient temp must be -20..60 C.");return true;
    }
    ambientTempC=t;
    Serial.printf("[SCAN] Ambient temp %.2f C (speed %.2f m/s).\n",ambientTempC,speedOfSoundMps());
    return true;
  }
  unsigned cycles=0;char extra;
  const bool finite=strncmp(command,"SCAN TEST ",10)==0;
  if(finite){
    if(sscanf(command+10,"%u %c",&cycles,&extra)!=1||cycles<1||cycles>20){Serial.println("[SCAN] Test cycles must be 1..20.");return true;}
  }else if(strcmp(command,"SCAN START")!=0)return false;
  if(phase!=IDLE){Serial.println("[SCAN] Already scanning.");return true;}
  angle=0;sensor=0;direction=1;targetSweeps=finite?cycles*2:0;completedSweeps=0;
  resetPings();
  if(!servoScanAngle(angle)){Serial.println("[SCAN] Servo PWM failed; scan not started.");return true;}
  ++scanId;
  if(finite)Serial.printf("[SCAN] Device test: %u cycles; automatic stop after %u sweeps.\n",cycles,targetSweeps);
  // Allow the initial move from an arbitrary prior position to settle.
  deadline=micros()+800000;phase=SETTLE;
  Serial.printf("[SCAN] Started scan %lu, continuous forward/reverse, 1-degree steps; bearings are estimated.\n",static_cast<unsigned long>(scanId));
  return true;
}
void scannerPoll(){
  const uint32_t now=micros();
  if(phase==IDLE)return;
  if(phase==SETTLE){if(static_cast<int32_t>(now-deadline)<0)return;phase=READY;}
  if(phase==READY){
    if(now-lastTrigger<QUIET_US)return;
    portENTER_CRITICAL(&mux);rise=0;width=0;rose=false;complete=false;listening=sensor;portEXIT_CRITICAL(&mux);
    lastTrigger=micros();
    digitalWrite(TRIG[sensor],HIGH);delayMicroseconds(10);digitalWrite(TRIG[sensor],LOW);
    phase=LISTEN;return;
  }
  if(phase!=LISTEN)return;
  // Always wait out the full furthest-distance window (TIMEOUT_US = 35 ms)
  // before completing the measurement. Even if an echo arrives early from
  // a close object (e.g. 1 ms), the scanner holds this angle until the furthest
  // possible echo time has elapsed, preventing lingering signals from bleeding
  // into the next angle or next sensor.
  if(now-lastTrigger<TIMEOUT_US)return;
  bool done;uint32_t pulse;
  portENTER_CRITICAL(&mux);done=complete;pulse=width;listening=255;portEXIT_CRITICAL(&mux);
  const float rawCm=done?pulseToCm(pulse):0.0f;
  if(done){
    if(rawCm>=2.0f&&rawCm<=400.0f&&sampleCount<MEDIAN_PINGS){
      pingSamples[sampleCount++]=pulse;
    }else{
      ++outOfRangeCount;
    }
  }
  ++pingIndex;
  if(pingIndex<MEDIAN_PINGS){phase=READY;return;}
  const bool valid=sampleCount>=2;
  const uint32_t filteredPulse=valid?medianPulse():0;
  const float cm=valid?pulseToCm(filteredPulse):0.0f;
  const char *status=valid?"ok":(outOfRangeCount>=2?"out_of_range":"timeout");
  resetPings();
  char distance[24];
  if(valid)snprintf(distance,sizeof(distance),"%.2f",cm);else strcpy(distance,"null");
  const int bearing=(angle+sensor*180)%360;
  Serial.printf("@SCAN {\"scan_id\":%lu,\"t_ms\":%lu,\"sensor\":%u,\"servo_deg\":%d,\"bearing_deg\":%d,\"direction\":\"%s\",\"echo_us\":%lu,\"distance_cm\":%s,\"status\":\"%s\"}\n",
    static_cast<unsigned long>(scanId),static_cast<unsigned long>(millis()),sensor+1,angle,bearing,direction>0?"forward":"reverse",
    static_cast<unsigned long>(filteredPulse),distance,status);
  if(sensor==0){sensor=1;phase=READY;return;}
  sensor=0;
  if((direction>0 && angle>=180)||(direction<0 && angle<=0)) {
    ++completedSweeps;
    if(targetSweeps&&completedSweeps>=targetSweeps){
      stop();Serial.printf("[SCAN] Stopped; device test complete: %u/%u sweeps.\n",completedSweeps,targetSweeps);return;
    }
    direction=-direction;
    ++scanId;
    // Sample the turnaround endpoint in both directions before moving away.
    Serial.printf("[SCAN] Sweep %lu %s; continuing until SCAN STOP.\n",
                  static_cast<unsigned long>(scanId),direction>0?"forward":"reverse");
    phase=READY;return;
  }
  angle+=direction;
  if(!servoScanAngle(angle)){stop();Serial.println("[SCAN] PWM failure; stopped.");return;}
  deadline=micros()+SETTLE_US;phase=SETTLE;
}
