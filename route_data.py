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


def gps_signal(payload, received_at):
    """Classify the latest fix for display without changing route acceptance."""
    point = gps_point(-1, received_at, payload)
    source = payload.get('gps') if isinstance(payload.get('gps'), dict) else payload
    sats, hdop, age = (source.get(k) for k in ('satellites', 'hdop', 'fix_age_ms'))
    numeric = lambda x: type(x) in (int, float) and math.isfinite(x)
    result = dict(status='unknown', label='GPS quality not reported', reason='', satellites=sats, hdop=hdop)
    if point is None:
        result.update(status='no_fix', label='No valid GPS fix')
        return result, None
    if numeric(age) and (age < 0 or age > 5000):
        result.update(status='stale', label='GPS fix is stale')
        return result, None
    if numeric(sats) and sats < 4:
        result.update(status='insufficient', label='Insufficient GPS satellites', reason='Fewer than 4 satellites')
        return result, None
    reasons = []
    if numeric(sats) and sats == 4:
        reasons.append('4 satellites')
    if numeric(hdop) and (hdop <= 0 or hdop > 5):
        reasons.append('HDOP '+str(hdop))
    if reasons:
        result.update(status='weak', label='Weak GPS signal', reason=' · '.join(reasons))
        point.update(weak_signal=True, signal_reason=result['reason'])
        return result, point
    if numeric(sats) and numeric(hdop):
        result.update(status='good', label='GPS signal good')
    return result, None
