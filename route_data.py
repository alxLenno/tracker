"""Project stored payloads into GPS fixes shared by live view and playback."""
import math
from datetime import datetime, timezone


def sample_time(payload, received_at):
    value = payload.get('sampled_at')
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is not None:
                return parsed.astimezone(timezone.utc).isoformat()
        except ValueError:
            pass
    return received_at


def gps_point(row_id, received_at, payload):
    gps, imu = payload.get('gps'), payload.get('imu')
    values = payload
    if isinstance(gps, dict):
        if gps.get('fix') is not True:
            return None
        values = {**payload, **gps, 'speed': gps.get('speed_kmh')}
    if payload.get('gps_fix') is False:
        return None
    lat, lon = values.get('latitude'), values.get('longitude')
    if (type(lat) not in (int, float) or type(lon) not in (int, float) or
        not math.isfinite(lat) or not math.isfinite(lon) or
        not -90 <= lat <= 90 or not -180 <= lon <= 180):
        return None
    return dict(id=row_id, received_at=sample_time(payload, received_at), uploaded_at=received_at,
                device_id=str(payload.get('device_id', 'unknown')), latitude=lat, longitude=lon,
                battery=values.get('battery'), speed=values.get('speed'),
                time_estimated=payload.get('clock_estimated') is True or not isinstance(payload.get('sampled_at'), str),
                motion_rms=imu.get('rms_movement') if isinstance(imu, dict) else None,
                quality={k: values.get(k) for k in ('hdop', 'satellites', 'fix_age_ms')})
