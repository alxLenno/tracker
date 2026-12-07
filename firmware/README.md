# ESP32 tracker: compact minute records and batched uploads

The receiver continues accepting legacy JSON at `/api/tracker`. Current firmware
collects a sample every 60 seconds and uploads compact records to
`/api/tracker/batch` every 60 seconds. The first attempt occurs after the first
minute sample. GPS, OLED, USB motion output, scanner and servo commands keep
running locally. Cellular delays or failed attempts can increase arrival gaps.

## Data and retry policy

Each sample is 20 bytes, with a six-byte header per upload. One reading normally
produces a 26-byte body. An upload may contain more records if earlier attempts
failed. A fresh TLS connection and HTTP headers add overhead beyond that body.

Daily byte and attempt limits are **disabled** (`ENFORCE_DAILY_LIMITS = false`),
as requested for current use. The retained optional budget settings have no
effect while disabled. Encrypted TCP TX/RX bytes are still logged over USB.
The 16,000-byte per-exchange transport limit remains a bounded connection guard,
not an annual allowance. TLS certificate verification remains enabled.

Failed batches retain their ID and bytes and retry at the next one-minute
interval. Server acknowledgements are idempotent. RAM holds up to six hours
(360 samples); if full, newer samples are dropped with a USB log. A restart loses
the RAM backlog; servo calibration and other NVS settings are preserved.

Each new request includes `X-Report-Interval: 60` so the server/dashboard expect
minute reporting. Older three-hour firmware remains compatible without that
header. No fake GPS fixes are generated when GPS quality is poor.

## Wire format (TRK1)

HTTP headers: `X-API-Key`, `X-Device-ID`, `X-Batch-ID`, and
`Content-Type: application/octet-stream`. The body is little-endian:

- Header: four ASCII bytes `TRK1`, then uint16 record count (1–360).
- Each 20-byte record: uint32 UTC epoch seconds; int32 latitude and longitude
  in millionths of a degree; uint16 speed in tenths of km/h; uint8 HDOP in tenths;
  uint8 satellite count; uint16 RMS activity in thousandths of g; uint8 flags;
  uint8 reserved zero.
- Flags: bit 0 valid GPS fix, bit 1 valid MPU summary, bit 2 timestamp estimated
  from the upload clock and monotonic sample age. Other bits must be zero.
- Missing speed/RMS: 65535. Missing HDOP: 255. No-fix coordinates are ignored.

The receiver validates every record before writing a batch in one transaction.
It stores sample time separately from server receipt time. Identical retries get
HTTP 204; a new batch gets HTTP 201 with no JSON body. Reusing a batch ID with
changed contents gets HTTP 409. Legacy data is preserved. Online status reflects
the expected reporting interval, not a continuously connected modem.

## Build and flash

Copy `include/tracker_config.example.h` to `include/tracker_config.h`, set the
APN, device ID and receiver API key, then run `pio run` and `pio run -t upload`.
Keep the private configuration out of Git. Cellular TLS certificate verification
remains enabled. USB logs at 115200 show batch acknowledgements and measured
TX/RX bytes. Use those figures together with SIM usage to validate the allowance.

The uploader probes 9600, 115200, 19200, 38400, 57600 and 4800 baud at boot
on the configured modem pins without changing stored modem settings. USB logs
show whether AT replies were received. If all probes return zero bytes, check
modem power, shared ground and crossed TX/RX wiring before expecting uploads.

Wiring: modem ESP32 RX14 / TX13; GPS RX32 / TX33; I2C SDA21 / SCL22. Servo and
scanner use their existing modules. Close other serial monitors before flashing.

## Persistent MQTT transport

See [MQTT.md](../MQTT.md) for the private broker, Python subscriber and firmware
transport switch. With the ignored MQTT configuration enabled, one-minute
reports reuse a verified TLS session instead of opening a fresh HTTP connection.
