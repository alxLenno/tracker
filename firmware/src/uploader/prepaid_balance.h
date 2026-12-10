#pragma once
// Called only from the task owning the modem UART. Codes are read-only queries.
static String prepaidReadTail(TinyGsm &modem,String tail){
  // A USSD message may include newlines inside its quoted text.
  uint32_t start=millis();unsigned scanned=0,quotes=0;
  while(millis()-start<8000&&tail.length()<3000){
    while(scanned<tail.length()){
      char c=tail[scanned++];if(c=='"')++quotes;
      if(c=='\n'&&quotes%2==0&&scanned>1)return tail.substring(0,scanned);
    }
    if(modem.stream.available()&&tail.length()<3000)tail+=char(modem.stream.read());
    delay(1);
  }
  return tail;
}
static String prepaidHex(const String &value){
  String out;out.reserve(value.length()*2);
  for(unsigned i=0;i<value.length();++i){char b[3];snprintf(b,sizeof(b),"%02x",(uint8_t)value[i]);out+=b;}
  return out;
}
static String prepaidSMS(TinyGsm &modem){
  // Read only the new SMS announced during the balance query, never the inbox.
  String notice;
  if(modem.waitResponse(25000L,notice,"+CMTI:","ERROR")!=1)return "";
  String location=modem.stream.readStringUntil('\n');
  int a=location.indexOf('"'),b=location.indexOf('"',a+1),comma=location.lastIndexOf(',');
  if(a<0||b<=a||comma<b)return "";
  String storage=location.substring(a+1,b);long index=location.substring(comma+1).toInt();
  if((storage!="ME"&&storage!="SM")||index<0||index>5000)return "";
  modem.sendAT("+CPMS=\"",storage,"\"");if(modem.waitResponse(3000L)!=1)return "";
  modem.sendAT("+CMGF=1");if(modem.waitResponse(2000L)!=1)return "";
  modem.sendAT("+CMGR=",index);String reply;
  if(modem.waitResponse(5000L,reply)!=1)return "";
  int header=reply.indexOf("+CMGR:"),end=reply.indexOf('\n',header);
  if(header<0||end<0)return "";
  String fields=reply.substring(header,end);
  int q0=fields.indexOf('"'),q1=fields.indexOf('"',q0+1),q2=fields.indexOf('"',q1+1),q3=fields.indexOf('"',q2+1);
  if(q0<0||q1<0||q2<0||q3<0)return "";
  String sender=fields.substring(q2+1,q3);sender.toUpperCase();
  if(sender!="144"&&sender!="544"&&sender!="SAFARICOM"&&sender!="SAFARICOMDATA")return "";
  String body=reply.substring(end+1);int ok=body.lastIndexOf("\r\nOK");if(ok>=0)body=body.substring(0,ok);body.trim();
  if(!body.length()||body.length()>1200)return "";
  Serial.println("[BALANCE] Read new operator balance SMS.");
  return String("{\"status\":\"response\",\"session\":0,\"dcs\":15,\"encoding\":\"modem-text\",\"hex\":\"")+prepaidHex(body)+"\"}";
}
static String prepaidUSSD(TinyGsm &modem,const char *code){
  modem.sendAT("+CSCS=\"GSM\"");
  if(modem.waitResponse(2000L)!=1)return "{\"status\":\"command_failed\"}";
  modem.sendAT("+CUSD=1,\"",code,"\",15");
  String initial;
  int reply=modem.waitResponse(5000L,initial);
  String tail;
  const int marker=initial.indexOf("+CUSD:");
  if(marker>=0){
    tail=prepaidReadTail(modem,initial.substring(marker+6));
  }else{
    if(reply==2)return "{\"status\":\"command_failed\"}";
    String response;
    if(modem.waitResponse(20000L,response,"+CUSD:","ERROR")!=1){
              return "{\"status\":\"timeout\"}";
    }
    tail=prepaidReadTail(modem,"");
  }
  const int first=tail.indexOf('"'),last=tail.lastIndexOf('"'),comma=tail.lastIndexOf(',');
  Serial.printf("[BALANCE] USSD reply bytes=%u session=%ld quotes=%d/%d.\n",unsigned(tail.length()),tail.toInt(),first,last);
  if(first<0||last<=first||tail.length()>2600)return "{\"status\":\"no_response\"}";
  const int dcs=comma>last?tail.substring(comma+1).toInt():-1;
  String value=tail.substring(first+1,last);value.trim();
  String upper=value;upper.toUpperCase();
  if(upper.indexOf("SMS")>=0){
    String sms=prepaidSMS(modem);if(sms.length())return sms;
  }
  if(value.length()>1200)return "{\"status\":\"no_response\"}";
  bool encoded=value.length()%2==0;
  for(unsigned i=0;i<value.length();++i)if(!isxdigit(value[i]))encoded=false;
  String hex=value;
  if(!encoded){
    hex="";for(unsigned i=0;i<value.length();++i){char b[3];snprintf(b,sizeof(b),"%02x",(uint8_t)value[i]);hex+=b;}
  }
  return String("{\"status\":\"response\",\"session\":")+tail.toInt()+",\"dcs\":"+dcs+",\"encoding\":\""+(encoded?"hex":"modem-text")+"\",\"hex\":\""+hex+"\"}";
}
static String prepaidEscape(const String &raw){
  String out;out.reserve(raw.length());
  for(unsigned i=0;i<raw.length()&&out.length()<40;++i){
    char c=raw[i];
    if(c>=32&&c<127&&c!='"'&&c!='\\')out+=c;
  }
  out.trim();return out;
}
static String prepaidDiagnostics(TinyGsm &modem,uint32_t uartBaud,uint32_t session,uint32_t txBytes,uint32_t rxBytes,uint32_t lastUploadMs){
  const bool atOk=modem.testAT();
  const int16_t mv=modem.getBattVoltage();
  const int16_t csq=modem.getSignalQuality();
  const SimStatus sim=modem.getSimStatus();
  const char *simStr=(sim==SIM_READY)?"ready":(sim==SIM_LOCKED)?"pin_required":(sim==SIM_ERROR)?"missing_or_error":"unknown";
  const int reg=int(modem.getRegistrationStatus());
  const char *regStr=(reg==1)?"registered_home":(reg==5)?"registered_roaming":(reg==2)?"searching":(reg==3)?"denied":(reg==0)?"not_registered":"unknown";
  const bool gprs=modem.isGprsConnected();
  const String op=prepaidEscape(modem.getOperator());
  String out="{";
  out+=String("\"at_ok\":")+(atOk?"true":"false");
  if(uartBaud>0)out+=String(",\"uart_baud\":")+String((unsigned long)uartBaud);
  if(mv>=1000&&mv<=10000)out+=String(",\"supply_mv\":")+String(mv);
  if(csq>=0&&csq<=99)out+=String(",\"csq\":")+String(csq);
  out+=String(",\"sim_status\":\"")+simStr+"\"";
  out+=String(",\"reg_status\":\"")+regStr+"\"";
  if(op.length())out+=String(",\"operator\":\"")+op+"\"";
  out+=String(",\"gprs\":")+(gprs?"true":"false");
  out+=String(",\"mqtt_session\":")+String((unsigned long)session);
  out+=String(",\"uptime_ms\":")+String((unsigned long)millis());
  out+=String(",\"tx_bytes\":")+String((unsigned long)txBytes);
  out+=String(",\"rx_bytes\":")+String((unsigned long)rxBytes);
  if(lastUploadMs>0)out+=String(",\"last_upload_ms\":")+String((unsigned long)lastUploadMs);
  out+="}";
  Serial.printf("[DIAG] supply=%dmV csq=%d sim=%s reg=%s gprs=%d\n",int(mv),int(csq),simStr,regStr,int(gprs));
  return out;
}
static String prepaidQuery(TinyGsm &modem,uint32_t uartBaud=9600,uint32_t session=0,uint32_t txBytes=0,uint32_t rxBytes=0,uint32_t lastUploadMs=0){
  String diag=prepaidDiagnostics(modem,uartBaud,session,txBytes,rxBytes,lastUploadMs);
  String provider=modem.getOperator();provider.toUpperCase();
  if(provider.indexOf("SAFARICOM")<0&&provider!="63902"){
    const char *name=provider.length()?"unsupported":"unknown";
    return String("{\"provider\":\"")+name+"\",\"airtime\":{\"status\":\"unsupported_provider\"},\"data\":{\"status\":\"unsupported_provider\"},\"diagnostics\":"+diag+"}";
  }
  if(!modem.isNetworkConnected())return String("{\"provider\":\"Safaricom\",\"airtime\":{\"status\":\"network_unavailable\"},\"data\":{\"status\":\"network_unavailable\"},\"diagnostics\":")+diag+"}";
  Serial.println("[BALANCE] Querying Safaricom prepaid airtime and data; no purchases.");
  String data=prepaidUSSD(modem,"*544*44#");
  String airtime=prepaidUSSD(modem,"*144#");
  return String("{\"provider\":\"Safaricom\",\"airtime\":")+airtime+",\"data\":"+data+",\"diagnostics\":"+diag+"}";
}
