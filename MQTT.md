# Private MQTT reporting

The tracker can send its existing compact TRK1 records over a persistent MQTT
connection secured with verified TLS. The Python web service runs a Paho
subscriber in its single Gunicorn worker. Existing HTTP ingestion and the
dashboard remain available; route filtering is unchanged.

## Authentication and delivery

The Mosquitto service allows no anonymous clients. The device account can publish
only the configured reporting topics (currently `t/<device-id>/u/180/<batch-id>`) and subscribe only to its own
`t/<device-id>/a/<batch-id>` acknowledgements. The backend account can read
upload topics and publish acknowledgement topics, but cannot upload readings.
The device username matches its configured device ID. No password or private key
is stored in this repository.

MQTT carries the same 20-byte records and six-byte batch header. Device publishing
uses QoS 0 with an application acknowledgement: the Python subscriber validates
and commits the entire batch through the same storage function as HTTP, then
publishes `ok` to its acknowledgement topic at QoS 1. The ESP32 removes buffered
samples only after receiving that exact acknowledgement. Lost acknowledgements
cause retries with unchanged batch IDs and bytes; storage remains idempotent.
Retained upload messages and unexpected topics are rejected.

The firmware keeps the verified TLS connection open, calls the MQTT client loop
while waiting for three-minute samples, and reconnects after connection loss. It logs
a session number and encrypted TX/RX counters so connection reuse can be measured.
The 360-record RAM backlog holds up to 18 hours at this interval; a power loss loses pending
RAM samples. No daily allowance limit is applied in the current configuration.

## Broker service

`broker/Dockerfile` builds the official Eclipse Mosquitto image. Deploy the broker
folder as the service root and expose application port 8883 through Railway TCP
proxy. There is no HTTP health-check path on the broker. Its private bootstrap
bundle is supplied through the `MQTT_BOOTSTRAP_B64` Railway variable using stdin.
It is a base64-encoded gzip tar archive with only these files: `ca.pem`,
`server.pem` (leaf plus chain), `server.key`, `passwords` (initial plaintext entries,
hashed at startup), and `acl`. The entrypoint removes the archive, hashes the
password file, restricts runtime file ownership, and starts Mosquitto.

The server certificate SAN includes the public TCP proxy hostname and the
private `tracker-mqtt.railway.internal` hostname. The ESP32 uses the public TCP
proxy; the Python subscriber uses Railway private networking on port 8883. The
broker listener accepts IPv4 and IPv6. The
private CA is trusted explicitly by both Python and the ESP32; hostname and
certificate validation are not disabled. Certificates include CA/leaf subject
and authority key identifiers plus appropriate key-usage extensions. Validate
the chain with OpenSSL 3 `openssl verify -x509_strict -CAfile ca.pem server.pem`
before deployment, because modern Python uses strict certificate verification. Local provisioning material is under
`output/mqtt-secrets/`, excluded from Git with private file permissions. Preserve
that directory securely for credential/certificate rotation. The current broker
leaf certificate is valid for two years; rotate it before expiry using the
existing trusted CA or update client trust as part of a CA rotation.

## Python subscriber

Set `MQTT_INGEST_ENABLED=1` and provide `MQTT_CONNECTION_B64`, a base64 JSON object
with `host`, `port`, `username`, `password`, and `ca_pem`. Use Railway's variable
stdin mechanism so secret values are not placed in CLI arguments. The subscriber
uses Paho's version 2 callback API, reconnect backoff, and a persistent client ID.
`MQTT_CLIENT_ID` defaults to `tracker-backend`. Keep one backend replica/worker.
`/health` reports whether MQTT ingestion is enabled and connected, plus its most
recent accepted message time. Health output contains no broker credentials.

## Firmware switch and rollback

Copy `firmware/include/tracker_mqtt_config.example.h` to the ignored
`tracker_mqtt_config.h`, set `TRACKER_MQTT_ENABLED=1`, and configure the broker
hostname, TLS port and device-only credentials. Supply ignored
`tracker_mqtt_ca.h` defining `TRACKER_MQTT_CA` as the public PEM CA certificate.
`pio run -d firmware` builds the selected transport. The HTTP implementation
remains compiled when the MQTT configuration is absent or disabled. Flash only
after the broker and backend subscriber have been verified.

Switching transports and rebooting loses the current RAM backlog, so do this at
a suitable point. A known-good HTTP one-minute image is retained locally in
`output/mqtt-secrets/http-minute-firmware.bin` for rollback. Do not publish binary
images containing private firmware configuration.

## Custom-port TLS guard

Railway's public proxy uses an assigned TCP port rather than necessarily 8883.
ESP_SSLClient auto-detects only a fixed list of standard secure ports. The
`VerifiedMQTTTLS` adapter first calls `connect(host, port)` to establish the
transport and initialize ESP_SSLClient's stored hostname and port. On custom
ports it then upgrades that connection with `connectSSL()`. In ESP_SSLClient
3.1.3, `connectSSL(host, port)` ignores both arguments and cannot initialize a new
destination by itself. The adapter rejects writes until TLS is active, rejects
numeric-IP fallback and overlong hostnames, and flushes MQTT packets before
waiting for replies. The regression test models this stored-destination behavior
and verifies that failed handshakes cannot send MQTT payloads or credentials.

Cellular initialization begins at startup rather than waiting for the first
sample, and logs AT, echo setup, network-clock setup, SIM readiness, registration
and GPRS stages without printing credentials. The current test configuration
samples and uploads every 60 seconds; `BATCH_INTERVAL_MS` follows
`UPLOAD_INTERVAL_MS` so HTTP and MQTT use the same reporting interval. The broker
and backend accept both 60-second tests and 180-second reporting.
