"""Conservative display filtering; stored tracker payloads remain untouched."""
import math
from datetime import datetime


def distance_m(a, b):
    lat1, lat2 = map(math.radians, (a['latitude'], b['latitude']))
    delta = math.radians(b['longitude'] - a['longitude'])
    h = math.sin((lat2-lat1)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(delta/2)**2
    return 6371000 * 2 * math.asin(math.sqrt(min(1, max(0, h))))


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


def quiet_fix(point):
    # Low vibration alone cannot distinguish rest from constant-speed travel.
    return (number(point.get('motion_rms')) and 0 <= point['motion_rms'] <= .015 and
            number(point.get('speed')) and 0 <= point['speed'] <= 6)


def filter_route(points):
    """Return display points, with route_break marking discontinuities per device."""
    result, anchors, pending, broken = [], {}, {}, set()
    releases = {}
    for point in points:
        device = point['device_id']
        quality = point.get('quality', {})
        if any(number(quality.get(k)) and invalid(quality[k]) for k, invalid in (
            ('hdop', lambda x: x <= 0 or x > 5),
            ('satellites', lambda x: x < 4),
            ('fix_age_ms', lambda x: x < 0 or x > 5000),
        )):
            broken.add(device)
            pending.pop(device, None)
            releases.pop(device, None)
            continue
        previous = anchors.get(device)
        point = dict(point, route_break=previous is None or device in broken)
        if previous:
            elapsed = (datetime.fromisoformat(point['received_at']) -
                       datetime.fromisoformat(previous['received_at'])).total_seconds()
            since_last = (datetime.fromisoformat(point['received_at']) -
                          datetime.fromisoformat(previous.get('last_observed_at', previous['received_at']))).total_seconds()
            distance = distance_m(previous, point)
            if quiet_fix(previous) and 0 <= since_last <= 1800 and distance <= 300:
                if quiet_fix(point):
                    previous['last_observed_at'] = point['received_at']
                    previous['stationary_held'] = True
                    releases.pop(device, None)
                    continue
                # A single speed or vibration spike must not release the anchor.
                moving_imu = (number(point.get('motion_rms')) and point['motion_rms'] > .015 and
                              number(point.get('speed')) and point['speed'] > 3 and
                              number(quality.get('hdop')) and 0 < quality['hdop'] <= 3)
                moving_gps = number(point.get('speed')) and point['speed'] > 6
                if not (moving_imu or moving_gps):
                    releases.pop(device, None)
                    continue
                candidate, first_cand, count, kind = releases.get(device, (None, None, 0, None))
                evidence = 'imu' if moving_imu else 'gps'
                separation = ((datetime.fromisoformat(point['received_at']) -
                               datetime.fromisoformat(candidate['received_at'])).total_seconds()
                              if candidate else -1)
                if kind != evidence or not 0 < separation <= 150:
                    count = 0
                    first_cand = point
                releases[device] = (point, first_cand, count + 1, evidence)
                span = (datetime.fromisoformat(point['received_at']) -
                        datetime.fromisoformat(first_cand['received_at'])).total_seconds()
                progress = distance_m(first_cand, point)
                if moving_imu:
                    # Rate-independent physical confirmation (works for 100 ms, 1 s, 15 s, 60 s):
                    # requires >=10 s sustained motion and >=14 m forward progress (>=25 m from anchor).
                    if count + 1 < 2 or span < 10 or progress < 14 or distance < 25:
                        continue
                else:
                    # Without IMU vibration, require sustained travel (>=15 s, >=100 m from anchor, >=50 m progress).
                    if count + 1 < 3 or span < 15 or distance < 100 or progress < 50:
                        continue
                point['route_break'] = True
            elif elapsed > 300 or elapsed < 0:
                point['route_break'] = True
            elif distance > 100 and (elapsed <= 0 or distance / elapsed > 200 / 3.6):
                # One isolated jump is hidden. Two nearby fixes permit reacquisition,
                # with a new segment rather than a line across the jump.
                candidate = pending.get(device)
                if candidate is None or distance_m(candidate, point) > 100:
                    pending[device] = point
                    continue
                point['route_break'] = True
            elif (distance < 25 and number(point.get('speed')) and
                  number(previous.get('speed')) and
                  0 <= point['speed'] <= 1.5 and 0 <= previous['speed'] <= 1.5 and
                  not point['route_break']):
                continue
        pending.pop(device, None)
        releases.pop(device, None)
        broken.discard(device)
        anchors[device] = point
        result.append(point)
    return result
