# ESP32 tracker: compact minute records and batched uploads

The receiver continues accepting legacy JSON at `/api/tracker`. Current firmware
collects a sample every 60 seconds and uploads binary batches to
`/api/tracker/batch` every three hours. An initial batch is attempted just after
two minutes at boot. Cloud locations can therefore lag by three hours. Sensors,
GPS, OLED, USB motion output, scanner and servo commands keep running locally.

## Data allowance

Each sample is 20 bytes. A three-hour batch of 180 samples is 3,606 bytes,
including its six-byte header. Payload alone is about 10.53 MB per 365-day year.
TLS and HTTP connection overhead, IP headers, retransmissions and carrier billing
rounding add traffic. Keeping a connection open for hours is not assumed.

The firmware meters encrypted TCP bytes (including TLS setup), reserves traffic
before each connection, and persists its allowance in ESP32 NVS. It permits at
most 90,000 metered bytes and eight attempts per UTC day, with 16,000 bytes per
exchange. Failed attempts count; a restart does not restore the allowance.
Reservations are refunded to actual metered usage after an attempt; an interrupted
attempt conservatively keeps its reservation. Metered traffic is capped at roughly
32.85 MB per year, leaving margin toward a 50 MB carrier allowance. This is not an
exact carrier quota guarantee: check SIM-reported usage, especially on weak signal
or plans that round each data session. A valid GPS or cellular clock is required
before the budget can reset or TLS can run. Budget exhaustion delays uploads.

Failed batches retain their ID and bytes and are retried at the next three-hour
attempt, subject to the allowance. Server acknowledgements are idempotent. RAM
holds up to six hours (360 samples); if full, newer samples are dropped with a USB
log. A power loss/restart loses the RAM backlog. NVS budget and servo calibration
are preserved. Do not claim a complete offline track from this bounded buffer.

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
