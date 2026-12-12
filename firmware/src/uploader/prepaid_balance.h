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
static String prepaidEscape(const String &raw);
static String prepaidDecodeNibbleSender(const String &raw){
  // Some SIM800L firmwares emit alphanumeric +CMT senders as nibble-swapped hex pairs
  // (e.g. "35166616279636" -> 53 61 66 61 72 69 63 -> "Safaric").
  if(raw.length()<4||raw.length()%2!=0)return "";
  String decoded;
  for(unsigned i=0;i<raw.length();i+=2){
    char hi=raw[i+1],lo=raw[i];
    if(!isxdigit(hi)||!isxdigit(lo))return "";
    auto hexVal=[](char c)->int{return (c>='0'&&c<='9')?(c-'0'):(toupper(c)-'A'+10);};
    int v=(hexVal(hi)<<4)|hexVal(lo);
    if(v<32||v>126)return "";
    decoded+=char(v);
  }
  return decoded;
}
static bool prepaidIsOperatorSender(String sender){
  sender.trim();
  String upper=sender;upper.toUpperCase();
  auto matches=[](const String &s)->bool{
    if(s=="144"||s=="544"||s=="456"||s=="234"||s=="54444"||s=="22144")return true;
    if(s.indexOf("SAFARIC")>=0||s.indexOf("DATA")>=0||s.indexOf("BUNDLE")>=0||s.indexOf("PREPAID")>=0)return true;
    return false;
  };
  if(matches(upper))return true;
  String swapped=prepaidDecodeNibbleSender(sender);
  swapped.toUpperCase();
  if(swapped.length()&&matches(swapped))return true;
  return false;
}
static bool prepaidLooksLikeBalanceSms(const String &body){
  String u=body;u.toUpperCase();
  return u.indexOf("BUNDLE")>=0||u.indexOf("PREPAID")>=0||u.indexOf("SUBACCOUNT")>=0
         ||u.indexOf("DATA BAL")>=0||u.indexOf("NO EXPIRY")>=0||u.indexOf("NO ACTIVE DATA")>=0
         ||u.indexOf("MB")>=0||u.indexOf("GB")>=0||u.indexOf("SAFARICOM")>=0;
}
static String prepaidExtractSender(const String &headerLine){
  int q0=headerLine.indexOf('"'),q1=headerLine.indexOf('"',q0+1);
  if(q0<0||q1<0)return "";
  // +CMGR: "REC UNREAD","Safaricom",... has sender in 2nd quoted field; +CMT: "Safaricom",... has sender in 1st.
  if(headerLine.indexOf("+CMGR:")>=0){
    int q2=headerLine.indexOf('"',q1+1),q3=headerLine.indexOf('"',q2+1);
    if(q2<0||q3<0)return "";
    return headerLine.substring(q2+1,q3);
  }
  return headerLine.substring(q0+1,q1);
}
static void prepaidClearAllSms(TinyGsm &modem){
  for(const char *store:{"ME","SM"}){
    modem.sendAT("+CPMS=\"",store,"\"");
    if(modem.waitResponse(2000L)==1){
      modem.sendAT("+CMGD=1,4");
      modem.waitResponse(4000L);
    }
  }
  Serial.println("[BALANCE] Cleared SIM800L SMS memory (ME/SM).");
}
static void prepaidSyncAndClearSms(TinyGsm &modem){
  if(!modem.testAT()){
    Serial.println("[BALANCE] Cannot sync/clear SMS: modem not responding to AT.");
    return;
  }
  modem.sendAT("+CMGF=1");modem.waitResponse(2000L);
  unsigned exported=0;
  for(const char *store:{"ME","SM"}){
    modem.sendAT("+CPMS=\"",store,"\"");
    if(modem.waitResponse(2000L)!=1)continue;
    for(int idx=1;idx<=50;++idx){
      modem.sendAT("+CMGR=",idx);
      String reply;
      if(modem.waitResponse(1500L,reply)!=1)continue;
      int header=reply.indexOf("+CMGR:");
      if(header<0)continue;
      int end=reply.indexOf('\n',header);
      if(end<0)continue;
      String fields=reply.substring(header,end);
      String sender=prepaidExtractSender(fields);
      // Timestamp is the 4th quoted field in +CMGR: "stat","sender","","timestamp"
      int q=0,tsStart=-1,tsEnd=-1;
      for(int pos=0;pos<(int)fields.length();++pos){
        if(fields[pos]=='"'){
          ++q;
          if(q==7)tsStart=pos+1;
          else if(q==8){tsEnd=pos;break;}
        }
      }
      String ts=(tsStart>=0&&tsEnd>tsStart)?fields.substring(tsStart,tsEnd):String("");
      String body=reply.substring(end+1);
      int ok=body.lastIndexOf("\r\nOK");if(ok>=0)body=body.substring(0,ok);
      body.trim();
      if(body.length()&&body.length()<=1200){
        String escSender=prepaidEscape(sender);
        String escTs=prepaidEscape(ts);
        Serial.print("@SIMSMS,{\"storage\":\"");Serial.print(store);
        Serial.print("\",\"index\":");Serial.print(idx);
        Serial.print(",\"sender\":\"");Serial.print(escSender);
        Serial.print("\",\"sms_time\":\"");Serial.print(escTs);
        Serial.print("\",\"hex\":\"");Serial.print(prepaidHex(body));
        Serial.println("\"}");
        ++exported;
      }
      modem.sendAT("+CMGD=",idx);modem.waitResponse(1500L);
    }
    modem.sendAT("+CMGD=1,4");modem.waitResponse(4000L);
  }
  Serial.printf("[BALANCE] Archived %u SMS message(s) to USB and cleared SIM800L memory (ME/SM).\n",exported);
}
static String prepaidSMS(TinyGsm &modem){
  // Read only the new SMS announced during the balance query, never old inbox items.
  const uint32_t deadline=millis()+35000UL;
  while(int32_t(deadline-millis())>0){
    const uint32_t rem=uint32_t(deadline-millis());
    String notice;
    const int hit=modem.waitResponse(rem,notice,"+CMTI:","+CMT:","ERROR");
    if(hit==2){
      // Direct delivery (+CMT: "sender","","timestamp"\r\n<body>\r\n)
      String header=String("+CMT:")+modem.stream.readStringUntil('\n');
      String sender=prepaidExtractSender(header);
      String body;
      const uint32_t bodyStart=millis();
      uint32_t lastByte=bodyStart;
      while(uint32_t(millis()-bodyStart)<3000UL&&body.length()<1200){
        if(modem.stream.available()){
          body+=char(modem.stream.read());
          lastByte=millis();
        }else{
          if(body.length()>0&&uint32_t(millis()-lastByte)>=350UL)break;
          delay(10);
        }
      }
      body.trim();
      String decodedSender=prepaidDecodeNibbleSender(sender);
      Serial.printf("[BALANCE] Direct +CMT SMS sender='%s' (decoded='%s') bytes=%u.\n",
                    sender.c_str(),decodedSender.c_str(),unsigned(body.length()));
      if((!prepaidIsOperatorSender(sender)&&!prepaidLooksLikeBalanceSms(body))||!body.length()||body.length()>1200)continue;
      modem.sendAT("+CNMA");modem.waitResponse(1500L);
      prepaidClearAllSms(modem);
      Serial.println("[BALANCE] Accepted direct operator balance SMS.");
      String sName=decodedSender.length()?decodedSender:sender;
      return String("{\"status\":\"response\",\"session\":0,\"dcs\":15,\"encoding\":\"modem-text\",\"sender\":\"")+prepaidEscape(sName)+"\",\"hex\":\""+prepaidHex(body)+"\"}";
    }
    if(hit!=1){
      Serial.printf("[BALANCE] No operator balance SMS arrived (waitResponse=%d).\n",hit);
      return "";
    }
    String location=modem.stream.readStringUntil('\n');
    int a=location.indexOf('"'),b=location.indexOf('"',a+1),comma=location.lastIndexOf(',');
    if(a<0||b<=a||comma<b)continue;
    String storage=location.substring(a+1,b);long index=location.substring(comma+1).toInt();
    if((storage!="ME"&&storage!="SM")||index<0||index>5000)continue;
    modem.sendAT("+CPMS=\"",storage,"\"");if(modem.waitResponse(3000L)!=1)continue;
    modem.sendAT("+CMGF=1");if(modem.waitResponse(2000L)!=1)continue;
    modem.sendAT("+CMGR=",index);String reply;
    if(modem.waitResponse(5000L,reply)!=1){
      Serial.printf("[BALANCE] +CMGR=%ld failed.\n",index);
      continue;
    }
    int header=reply.indexOf("+CMGR:"),end=reply.indexOf('\n',header);
    if(header<0||end<0)continue;
    String fields=reply.substring(header,end);
    String sender=prepaidExtractSender(fields);
    String body=reply.substring(end+1);int ok=body.lastIndexOf("\r\nOK");if(ok>=0)body=body.substring(0,ok);body.trim();
    Serial.printf("[BALANCE] +CMTI SMS #%ld (%s) sender='%s' bytes=%u.\n",index,storage.c_str(),sender.c_str(),unsigned(body.length()));
    if(!prepaidIsOperatorSender(sender)&&!prepaidLooksLikeBalanceSms(body)){
      Serial.printf("[BALANCE] Ignoring non-operator SMS sender='%s'; continuing wait.\n",sender.c_str());
      continue;
    }
    // Clear SIM800L SMS memory after capturing the balance SMS so storage never fills up.
    prepaidClearAllSms(modem);
    if(!body.length()||body.length()>1200)continue;
    Serial.println("[BALANCE] Read new operator balance SMS.");
    return String("{\"status\":\"response\",\"session\":0,\"dcs\":15,\"encoding\":\"modem-text\",\"sender\":\"")+prepaidEscape(sender)+"\",\"hex\":\""+prepaidHex(body)+"\"}";
  }
  Serial.println("[BALANCE] Timed out waiting for operator balance SMS.");
  return "";
}
static void prepaidDrain(TinyGsm &modem,uint32_t ms=120){
  const uint32_t end=millis()+ms;
  while(int32_t(end-millis())>0){
    while(modem.stream.available())modem.stream.read();
    delay(5);
  }
}
static void prepaidPrepareSmsDelivery(TinyGsm &modem){
  modem.sendAT("+CMGF=1");modem.waitResponse(2000L);
  modem.sendAT("+CPMS?");
  String cpms;
  bool storageFull=false;
  if(modem.waitResponse(2000L,cpms)==1){
    int p=cpms.indexOf("+CPMS:");
    if(p>=0){
      int c1=cpms.indexOf(',',p),c2=cpms.indexOf(',',c1+1);
      if(c1>0&&c2>c1){
        int used=cpms.substring(c1+1,c2).toInt();
        int total=cpms.substring(c2+1).toInt();
        Serial.printf("[BALANCE] SMS storage %d/%d.\n",used,total);
        if(total>0&&used>=total)storageFull=true;
      }
    }
  }
  if(storageFull){
    Serial.println("[BALANCE] SMS storage full; enabling direct +CMT delivery.");
    modem.sendAT("+CNMI=2,2,0,0,0");
  }else{
    modem.sendAT("+CNMI=2,1,0,0,0");
  }
  modem.waitResponse(2000L);
}
static String prepaidUSSD(TinyGsm &modem,const char *code,bool expectSmsFallback=false){
  prepaidDrain(modem,150);
  // Cancel any leftover USSD session so a previous timeout never breaks the next query.
  modem.sendAT("+CUSD=2");
  modem.waitResponse(2000L);
  prepaidDrain(modem,150);
  prepaidPrepareSmsDelivery(modem);
  bool cscsOk=false;
  for(int attempt=0;attempt<2&&!cscsOk;++attempt){
    modem.sendAT("+CSCS=\"GSM\"");
    cscsOk=(modem.waitResponse(2000L)==1);
    if(!cscsOk)prepaidDrain(modem,250);
  }
  if(!cscsOk){
    Serial.printf("[BALANCE] %s: AT+CSCS=\"GSM\" failed.\n",code);
    return "{\"status\":\"command_failed\"}";
  }
  modem.sendAT("+CUSD=1,\"",code,"\",15");
  String initial;
  int reply=modem.waitResponse(5000L,initial);
  String tail;
  const int marker=initial.indexOf("+CUSD:");
  if(marker>=0){
    tail=prepaidReadTail(modem,initial.substring(marker+6));
  }else{
    if(reply==2){
      Serial.printf("[BALANCE] %s: AT+CUSD returned ERROR.\n",code);
      modem.sendAT("+CUSD=2");modem.waitResponse(1500L);
      return "{\"status\":\"command_failed\"}";
    }
    String response;
    if(modem.waitResponse(25000L,response,"+CUSD:","ERROR")!=1){
      Serial.printf("[BALANCE] %s: timed out waiting for +CUSD reply.\n",code);
      modem.sendAT("+CUSD=2");modem.waitResponse(1500L);
      return "{\"status\":\"timeout\"}";
    }
    tail=prepaidReadTail(modem,"");
  }
  const int first=tail.indexOf('"'),last=tail.lastIndexOf('"'),comma=tail.lastIndexOf(',');
  Serial.printf("[BALANCE] %s reply bytes=%u session=%ld quotes=%d/%d.\n",code,unsigned(tail.length()),tail.toInt(),first,last);
  if(first<0||last<=first||tail.length()>2600){
    modem.sendAT("+CUSD=2");modem.waitResponse(1500L);
    return "{\"status\":\"no_response\"}";
  }
  const int dcs=comma>last?tail.substring(comma+1).toInt():-1;
  String value=tail.substring(first+1,last);value.trim();
  String upper=value;upper.toUpperCase();
  const bool hasUnit=upper.indexOf("MB")>=0||upper.indexOf("GB")>=0||upper.indexOf("KB")>=0||upper.indexOf("KSH")>=0||upper.indexOf("NO ACTIVE")>=0;
  if(upper.indexOf("SMS")>=0||(expectSmsFallback&&!hasUnit)){
    String sms=prepaidSMS(modem);if(sms.length())return sms;
  }
  if(value.length()>1200)return "{\"status\":\"no_response\"}";
  bool encoded=value.length()%2==0;
  for(unsigned i=0;i<value.length();++i)if(!isxdigit(value[i]))encoded=false;
  String hex=value;
  if(!encoded){
    hex="";for(unsigned i=0;i<value.length();++i){char b[3];snprintf(b,sizeof(b),"%02x",(uint8_t)value[i]);hex+=b;}
  }
  if(tail.toInt()==1){modem.sendAT("+CUSD=2");modem.waitResponse(1500L);}
  return String("{\"status\":\"response\",\"session\":")+tail.toInt()+",\"dcs\":"+dcs+",\"encoding\":\""+(encoded?"hex":"modem-text")+"\",\"hex\":\""+hex+"\"}";
}
static String prepaidEscape(const String &raw){
  String out;out.reserve(raw.length());
  for(unsigned i=0;i<raw.length()&&out.length()<96;++i){
    char c=raw[i];
    if(c>=32&&c<127&&c!='"'&&c!='\\')out+=c;
  }
  out.trim();return out;
}
static String prepaidDiagnostics(TinyGsm &modem,uint32_t uartBaud,uint32_t session,uint32_t txBytes,uint32_t rxBytes,uint32_t lastUploadMs,bool mqttConnected=false,const char *lastError=nullptr,bool cloudAck=false,uint32_t lastAckAgeS=0,int uartRx=-1,int uartTx=-1){
  const bool atOk=modem.testAT();
  const int16_t mv=atOk?modem.getBattVoltage():-1;
  const int16_t csq=atOk?modem.getSignalQuality():99;
  const SimStatus sim=atOk?modem.getSimStatus():SIM_ERROR;
  const char *simStr=(sim==SIM_READY)?"ready":(sim==SIM_LOCKED)?"pin_required":(sim==SIM_ERROR)?"missing_or_error":"unknown";
  const int reg=atOk?int(modem.getRegistrationStatus()):-1;
  const char *regStr=(reg==1)?"registered_home":(reg==5)?"registered_roaming":(reg==2)?"searching":(reg==3)?"denied":(reg==0)?"not_registered":"unknown";
  const bool gprs=atOk&&modem.isGprsConnected();
  const String op=atOk?prepaidEscape(modem.getOperator()):String("");
  String out="{";
  out+=String("\"at_ok\":")+(atOk?"true":"false");
  if(uartBaud>0)out+=String(",\"uart_baud\":")+String((unsigned long)uartBaud);
  if(uartRx>=0&&uartRx<=39)out+=String(",\"uart_rx\":")+String(uartRx);
  if(uartTx>=0&&uartTx<=39)out+=String(",\"uart_tx\":")+String(uartTx);
  if(mv>=1000&&mv<=10000)out+=String(",\"supply_mv\":")+String(mv);
  if(csq>=0&&csq<=99)out+=String(",\"csq\":")+String(csq);
  out+=String(",\"sim_status\":\"")+simStr+"\"";
  out+=String(",\"reg_status\":\"")+regStr+"\"";
  if(op.length())out+=String(",\"operator\":\"")+op+"\"";
  out+=String(",\"gprs\":")+(gprs?"true":"false");
  out+=String(",\"mqtt_connected\":")+(mqttConnected?"true":"false");
  out+=String(",\"cloud_ack\":")+(cloudAck?"true":"false");
  if(cloudAck)out+=String(",\"last_ack_age_s\":")+String((unsigned long)lastAckAgeS);
  out+=String(",\"mqtt_session\":")+String((unsigned long)session);
  out+=String(",\"uptime_ms\":")+String((unsigned long)millis());
  out+=String(",\"tx_bytes\":")+String((unsigned long)txBytes);
  out+=String(",\"rx_bytes\":")+String((unsigned long)rxBytes);
  if(lastUploadMs>0)out+=String(",\"last_upload_ms\":")+String((unsigned long)lastUploadMs);
  if(lastError&&lastError[0])out+=String(",\"last_error\":\"")+prepaidEscape(String(lastError))+"\"";
  out+="}";
  Serial.printf("[DIAG] rx=%d tx=%d supply=%dmV csq=%d sim=%s reg=%s gprs=%d mqtt=%d ack=%d\n",uartRx,uartTx,int(mv),int(csq),simStr,regStr,int(gprs),int(mqttConnected),int(cloudAck));
  return out;
}
static String prepaidQuery(TinyGsm &modem,uint32_t uartBaud=9600,uint32_t session=0,uint32_t txBytes=0,uint32_t rxBytes=0,uint32_t lastUploadMs=0,bool mqttConnected=false,const char *lastError=nullptr,bool cloudAck=false,uint32_t lastAckAgeS=0,int uartRx=-1,int uartTx=-1){
  String diag=prepaidDiagnostics(modem,uartBaud,session,txBytes,rxBytes,lastUploadMs,mqttConnected,lastError,cloudAck,lastAckAgeS,uartRx,uartTx);
  if(diag.indexOf("\"at_ok\":true")<0){
    return String("{\"provider\":\"unknown\",\"airtime\":{\"status\":\"network_unavailable\"},\"data\":{\"status\":\"network_unavailable\"},\"diagnostics\":")+diag+"}";
  }
  String provider=modem.getOperator();provider.toUpperCase();
  if(provider.indexOf("SAFARICOM")<0&&provider!="63902"){
    const char *name=provider.length()?"unsupported":"unknown";
    return String("{\"provider\":\"")+name+"\",\"airtime\":{\"status\":\"unsupported_provider\"},\"data\":{\"status\":\"unsupported_provider\"},\"diagnostics\":"+diag+"}";
  }
  if(!modem.isNetworkConnected())return String("{\"provider\":\"Safaricom\",\"airtime\":{\"status\":\"network_unavailable\"},\"data\":{\"status\":\"network_unavailable\"},\"diagnostics\":")+diag+"}";
  Serial.println("[BALANCE] Querying Safaricom prepaid airtime (*144#) and data (*544*44#); no purchases.");
  String airtime=prepaidUSSD(modem,"*144#",false);
  delay(1200);
  String data=prepaidUSSD(modem,"*544*44#",true);
  return String("{\"provider\":\"Safaricom\",\"airtime\":")+airtime+",\"data\":"+data+",\"diagnostics\":"+diag+"}";
}
