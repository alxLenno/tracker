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
            number(point.get('speed')) and 0 <= point['speed'] <= 2.5)


def filter_route(points):
    """Return display points, with route_break marking discontinuities per device."""
    result, anchors, pending, broken = [], {}, {}, set()
    relocations = {}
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
            relocations.pop(device, None)
            continue
        previous = anchors.get(device)
        point = dict(point, route_break=previous is None or device in broken)
        if previous:
            elapsed = (datetime.fromisoformat(point['received_at']) -
                       datetime.fromisoformat(previous['received_at'])).total_seconds()
            distance = distance_m(previous, point)
            if quiet_fix(previous) and quiet_fix(point) and elapsed >= 0:
                if distance <= 100:
                    previous['last_observed_at'] = point['received_at']
                    previous['stationary_held'] = True
                    relocations.pop(device, None)
                    continue
                # Permit a new stationary location only after three nearby fixes.
                # Never draw a path from the old stationary anchor to the new one.
                candidate, count = relocations.get(device, (None, 0))
                separation = ((datetime.fromisoformat(point['received_at']) -
                               datetime.fromisoformat(candidate['received_at'])).total_seconds()
                              if candidate else -1)
                if candidate is None or distance_m(candidate, point) > 30 or not 0 < separation <= 90:
                    candidate, count = point, 0
                relocations[device] = (candidate, count + 1)
                if count + 1 < 3:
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
        relocations.pop(device, None)
        broken.discard(device)
        anchors[device] = point
        result.append(point)
    return result
