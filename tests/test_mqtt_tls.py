"""Regression: custom proxy ports must never fall back to plaintext MQTT."""
import pathlib
import shutil
import subprocess
import tempfile
import unittest


@unittest.skipUnless(shutil.which('c++'), 'C++ compiler unavailable')
class MQTTTLSContractTest(unittest.TestCase):
    def test_custom_port_forces_tls_and_plaintext_writes_are_rejected(self):
        root=pathlib.Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            p=pathlib.Path(folder)
            (p/'ESP_SSLClient.h').write_text('''#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string>
class IPAddress {};
class ESP_SSLClient {
 public:
  int tcpCalls=0,secureCalls=0,flushes=0,writes=0,stops=0;
  bool encrypted=false,success=true,tcpSuccess=true;
  std::string storedHost;
  virtual int connect(const char *host,uint16_t port){
   ++tcpCalls;storedHost=host;encrypted=(port==443 && success);return tcpSuccess;
  }
  virtual int connect(IPAddress,uint16_t){++tcpCalls;return 1;}
  bool connectSSL(){++secureCalls;encrypted=success && !storedHost.empty();return encrypted;}
  // Match the installed library: explicit arguments are ignored.
  bool connectSSL(const char*,uint16_t){return connectSSL();}
  bool isSecure()const{return encrypted;}
  virtual size_t write(const uint8_t*,size_t n){++writes;return n;}
  virtual size_t write(uint8_t){++writes;return 1;}
  void flush(){++flushes;}
  void stop(){++stops;encrypted=false;}
};
''')
            (p/'test.cpp').write_text('''#include <cassert>
#include "verified_mqtt_tls.h"
int main(){
 VerifiedMQTTTLS tls;ESP_SSLClient &client=tls;
 const uint8_t packet[]={1,2,3};
 assert(client.write(packet,3)==0);
 assert(client.connect("proxy.example",42964)==1);
 assert(tls.tcpCalls==1 && tls.secureCalls==1 && tls.storedHost=="proxy.example");
 assert(client.write(packet,3)==3 && tls.flushes==1);
 tls.encrypted=false;
 assert(client.write(packet,3)==0 && tls.writes==1);
 tls.success=false;
 assert(client.connect("proxy.example",42964)==0 && tls.stops==1);
 assert(client.write(packet,3)==0 && tls.writes==1);
 tls.success=true;tls.tcpSuccess=false;
 assert(client.connect("proxy.example",42964)==0 && tls.stops==2);
 assert(tls.secureCalls==2);
 tls.tcpSuccess=true;
 assert(client.connect("web.example",443)==1 && tls.secureCalls==2);
 int calls=tls.tcpCalls;
 assert(client.connect(IPAddress(),42964)==0 && tls.tcpCalls==calls);
 assert(client.connect("",42964)==0 && tls.tcpCalls==calls);
 assert(client.connect("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",42964)==0);
}
''')
            subprocess.run(['c++','-std=c++11','-I'+str(p),'-I'+str(root/'firmware/src/uploader'),str(p/'test.cpp'),'-o',str(p/'check')],check=True,capture_output=True)
            subprocess.run([str(p/'check')],check=True)
