#pragma once
#include <ESP_SSLClient.h>

// ESP_SSLClient's generic connect() uses a known-secure-port list. Railway's
// arbitrary TCP proxy port must always use connectSSL(), including calls made
// indirectly by PubSubClient. Never send MQTT credentials over a plain socket.
class VerifiedMQTTTLS final : public ESP_SSLClient {
 public:
  int connect(const char *host, uint16_t port) override {
    if(!host || !host[0] || !ESP_SSLClient::connectSSL(host,port))return 0;
    if(!isSecure()){stop();return 0;}
    return 1;
  }
  size_t write(const uint8_t *data,size_t size) override {
    if(!isSecure())return 0;
    const size_t sent=ESP_SSLClient::write(data,size);
    // BearSSL buffers small writes; PubSubClient expects a complete packet
    // to be transmitted before it waits for the broker's response.
    if(sent)ESP_SSLClient::flush();
    return sent;
  }
  size_t write(uint8_t byte) override { return write(&byte,1); }
  // Hostname validation is required; no numeric-IP fallback is permitted.
  int connect(IPAddress, uint16_t) override { return 0; }
};
