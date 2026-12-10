#pragma once
// Called only from the task owning the modem UART. Codes are read-only queries.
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
    tail=initial.substring(marker+6);int end=tail.indexOf('\r');if(end>=0)tail=tail.substring(0,end);
  }else{
    if(reply==2)return "{\"status\":\"command_failed\"}";
    String response;
    if(modem.waitResponse(20000L,response,"+CUSD:","ERROR")!=1){
      modem.sendAT("+CUSD=2");modem.waitResponse(1500L);
      modem.sendAT("+CSCS=\"GSM\"");modem.waitResponse(1500L);
      return "{\"status\":\"timeout\"}";
    }
    tail=modem.stream.readStringUntil('\n');
  }
  modem.sendAT("+CUSD=2");modem.waitResponse(1500L);
  modem.sendAT("+CSCS=\"GSM\"");modem.waitResponse(1500L);
  const int first=tail.indexOf('"'),last=tail.lastIndexOf('"'),comma=tail.lastIndexOf(',');
  if(first<0||last<=first||comma<last||tail.length()>2600)return "{\"status\":\"no_response\"}";
  String hex=tail.substring(first+1,last);hex.trim();
  if(hex.length()>2400||hex.length()%2)return "{\"status\":\"no_response\"}";
  for(unsigned i=0;i<hex.length();++i)if(!isxdigit(hex[i]))return "{\"status\":\"no_response\"}";
  return String("{\"status\":\"response\",\"session\":")+tail.toInt()+",\"dcs\":"+tail.substring(comma+1).toInt()+",\"hex\":\""+hex+"\"}";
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
