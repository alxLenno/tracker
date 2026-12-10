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
    while(modem.stream.available()&&tail.length()<3000)tail+=char(modem.stream.read());
    delay(1);
  }
  return tail;
}
static String prepaidUSSD(TinyGsm &modem,const char *code){
  modem.sendAT("+CUSD=2");modem.waitResponse(1500L);
  modem.sendAT("+CSCS=\"HEX\"");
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
      modem.sendAT("+CUSD=2");modem.waitResponse(1500L);
      modem.sendAT("+CSCS=\"GSM\"");modem.waitResponse(1500L);
      return "{\"status\":\"timeout\"}";
    }
    tail=prepaidReadTail(modem,"");
  }
  modem.sendAT("+CUSD=2");modem.waitResponse(1500L);
  modem.sendAT("+CSCS=\"GSM\"");modem.waitResponse(1500L);
  const int first=tail.indexOf('"'),last=tail.lastIndexOf('"'),comma=tail.lastIndexOf(',');
  Serial.printf("[BALANCE] USSD reply bytes=%u session=%ld quotes=%d/%d.\n",unsigned(tail.length()),tail.toInt(),first,last);
  if(first<0||last<=first||tail.length()>2600)return "{\"status\":\"no_response\"}";
  const int dcs=comma>last?tail.substring(comma+1).toInt():-1;
  String value=tail.substring(first+1,last);value.trim();
  if(value.length()>1200)return "{\"status\":\"no_response\"}";
  bool encoded=value.length()%2==0;
  for(unsigned i=0;i<value.length();++i)if(!isxdigit(value[i]))encoded=false;
  String hex=value;
  if(!encoded){
    hex="";for(unsigned i=0;i<value.length();++i){char b[3];snprintf(b,sizeof(b),"%02x",(uint8_t)value[i]);hex+=b;}
  }
  return String("{\"status\":\"response\",\"session\":")+tail.toInt()+",\"dcs\":"+dcs+",\"encoding\":\""+(encoded?"hex":"modem-text")+"\",\"hex\":\""+hex+"\"}";
}
static String prepaidQuery(TinyGsm &modem){
  String provider=modem.getOperator();provider.toUpperCase();
  if(provider.indexOf("SAFARICOM")<0&&provider!="63902"){
    const char *name=provider.length()?"unsupported":"unknown";
    return String("{\"provider\":\"")+name+"\",\"airtime\":{\"status\":\"unsupported_provider\"},\"data\":{\"status\":\"unsupported_provider\"}}";
  }
  if(!modem.isNetworkConnected())return "{\"provider\":\"Safaricom\",\"airtime\":{\"status\":\"network_unavailable\"},\"data\":{\"status\":\"network_unavailable\"}}";
  Serial.println("[BALANCE] Querying Safaricom prepaid airtime and data; no purchases.");
  String airtime=prepaidUSSD(modem,"*144#");
  String data=prepaidUSSD(modem,"*544*44#");
  return String("{\"provider\":\"Safaricom\",\"airtime\":")+airtime+",\"data\":"+data+"}";
}
