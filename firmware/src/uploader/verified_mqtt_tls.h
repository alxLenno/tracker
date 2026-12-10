#pragma once
#include <ESP_SSLClient.h>
#include <string.h>

// Establish TCP with a stored hostname, then require verified TLS before MQTT
// writes. connectSSL(host,port) in ESP_SSLClient 3.1.3 ignores its arguments:
// connect(host,port) must run first to initialize the destination for upgrades.
class VerifiedMQTTTLS final : public ESP_SSLClient {
 public:
  int connect(const char *host, uint16_t port) override {
    // ESP_SSLClient stores the hostname in a fixed 64-byte buffer.
    if(!host || !host[0] || strlen(host)>=64)return 0;
    if(!ESP_SSLClient::connect(host,port)){stop();return 0;}
    // Standard secure ports may already have completed TLS in connect().
    // Custom proxy ports need an explicit upgrade of the established TCP link.
    if(!isSecure() && !ESP_SSLClient::connectSSL()){stop();return 0;}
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
