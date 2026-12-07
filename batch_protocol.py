"""TRK1: six-byte header followed by fixed 20-byte little-endian records."""
import struct
from datetime import datetime, timezone

HEADER = struct.Struct('<4sH')
RECORD = struct.Struct('<IiiHBBHBB')
MAX_RECORDS = 360


def decode_batch(raw, device, now, report_interval_s=10800):
    if len(raw) < HEADER.size:
        raise ValueError('Missing batch header')
    magic, count = HEADER.unpack_from(raw)
    if magic != b'TRK1' or not 1 <= count <= MAX_RECORDS:
        raise ValueError('Invalid batch version or record count')
    if len(raw) != HEADER.size + count * RECORD.size:
        raise ValueError('Incorrect batch length')
    result, previous = [], 0
    for index in range(count):
        epoch, lat, lon, speed, hdop, sats, rms, flags, reserved = RECORD.unpack_from(raw, HEADER.size + index * RECORD.size)
        if flags & ~7 or reserved:
            raise ValueError('Unsupported record flags')
        if not 1735689600 <= epoch <= int(now.timestamp()) + 300 or epoch <= previous:
            raise ValueError('Invalid or unordered sample timestamps')
        previous = epoch
        if flags & 1 and not (-90000000 <= lat <= 90000000 and -180000000 <= lon <= 180000000):
            raise ValueError('Invalid coordinates')
        gps = {'fix': bool(flags & 1)}
        if flags & 1:
            gps.update(latitude=lat/1e6, longitude=lon/1e6,
                       speed_kmh=None if speed == 65535 else speed/10,
                       hdop=None if hdop == 255 else hdop/10, satellites=sats)
        payload = dict(device_id=device, sampled_at=datetime.fromtimestamp(epoch, timezone.utc).isoformat(),
                       sample_interval_s=180 if report_interval_s == 180 else 60, report_interval_s=report_interval_s, clock_estimated=bool(flags & 4), gps=gps)
        if flags & 2 and rms != 65535:
            payload['imu'] = {'rms_movement': rms/1000}
        result.append(payload)
    return result
