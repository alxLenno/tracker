"""Generate downloadable route & GPS signal-status reports (HTML with map/SVG, CSV, JSON)."""
import csv
import html
import io
import json
import math
from datetime import datetime, timezone

from route_data import gps_point, gps_signal, sample_time
from route_filter import distance_m


STATUS_META = {
    "good": {"label": "Strong fix", "color": "#20a878", "bg": "#123326", "text": "#7df2c3"},
    "weak": {"label": "Weak fix", "color": "#f59e0b", "bg": "#38280d", "text": "#fcd34d"},
    "no_fix": {"label": "No fix", "color": "#ef4444", "bg": "#3b1518", "text": "#fca5a5"},
    "unknown": {"label": "Unknown quality", "color": "#64748b", "bg": "#1e293b", "text": "#cbd5e1"},
}


def _parse_ts(iso_str):
    try:
        return datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
    except (TypeError, ValueError, AttributeError):
        return None


def _fmt_duration(seconds):
    if seconds is None or seconds < 0:
        return "0 s"
    s = int(round(seconds))
    if s < 60:
        return f"{s} s"
    m, sec = divmod(s, 60)
    if m < 60:
        return f"{m}m {sec:02d}s"
    h, m = divmod(m, 60)
    return f"{h}h {m:02d}m {sec:02d}s"


def _fmt_distance(meters):
    if meters is None or meters <= 0:
        return "0 m"
    if meters < 1000:
        return f"{meters:.0f} m"
    return f"{meters / 1000:.2f} km"


def _fmt_coord(lat, lon):
    if lat is None or lon is None:
        return "—"
    return f"{lat:.6f}, {lon:.6f}"


def _avg(values):
    nums = [v for v in values if type(v) in (int, float) and math.isfinite(v)]
    return round(sum(nums) / len(nums), 2) if nums else None


def _imu_rms(payload):
    imu = payload.get("imu") if isinstance(payload.get("imu"), dict) else {}
    rms = imu.get("rms_movement")
    return rms if type(rms) in (int, float) and math.isfinite(rms) and rms >= 0 else None


def build_signal_track(rows):
    """Build a compact chronological track of GPS signal states (good/weak/no_fix/unknown) per device.

    Uses rate-independent physical thresholds (elapsed time + displacement + MPU-6050 IMU)
    so stationary noise filtering and motion release behave identically at 100 ms, 1 s, or 60 s.
    """
    track = []
    last_by_dev = {}
    anchor_by_dev = {}     # Current locked/latest coordinate state per device
    moving_by_dev = {}     # True once confirmed moving; re-locks after >=10 s still
    still_since = {}       # Timestamp when IMU returned to quiet while moving
    pending_move = {}      # Unconfirmed candidate move while stationary
    for row_id, received_at, raw in rows:
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                continue
        except ValueError:
            continue
        device = str(payload.get("device_id", "unknown"))
        sampled_at = sample_time(payload, received_at)
        sig, _ = gps_signal(payload, received_at)
        point = gps_point(row_id, received_at, payload)
        status = sig.get("status", "unknown")
        if status not in STATUS_META:
            status = "unknown"
        lat = point["latitude"] if point else None
        lon = point["longitude"] if point else None
        reason = sig.get("reason") or ""

        prev = last_by_dev.get(device)
        if status == "no_fix":
            pending_move.pop(device, None)
            if prev is not None and prev["status"] == "no_fix":
                prev["end_t"] = sampled_at
                prev["count"] += 1
                continue
            item = dict(id=row_id, device_id=device, t=sampled_at, end_t=sampled_at,
                        status="no_fix", lat=None, lon=None, count=1, reason="No GPS fix")
            track.append(item)
            last_by_dev[device] = item
            continue

        if lat is None or lon is None:
            continue

        rms = _imu_rms(payload)
        has_imu = rms is not None
        imu_still = has_imu and rms <= 0.015
        spd = point.get("speed")
        spd_val = spd if (type(spd) in (int, float) and math.isfinite(spd) and spd >= 0) else None
        hdop = sig.get("hdop")
        hdop_good = type(hdop) in (int, float) and math.isfinite(hdop) and 0 < hdop <= 3.0
        moving_imu = has_imu and rms > 0.015 and (spd_val is not None and spd_val > 3.0) and hdop_good
        moving_gps = spd_val is not None and spd_val > 6.0

        anchor = anchor_by_dev.get(device)
        t_cur = _parse_ts(sampled_at)
        if anchor is not None:
            t_prev = _parse_ts(anchor["end_t"])
            dt = (t_cur - t_prev).total_seconds() if (t_prev and t_cur) else 0.0
            step_m = distance_m({"latitude": anchor["lat"], "longitude": anchor["lon"]},
                                {"latitude": lat, "longitude": lon})

            # Always drop impossible single-sample teleports (>100 m at >200 km/h)
            if step_m > 100 and (dt <= 0 or step_m / dt > 200 / 3.6):
                pending_move.pop(device, None)
                continue

            if has_imu:
                is_moving = moving_by_dev.get(device, False)
                if is_moving:
                    # While moving, record every real step cleanly until still for >=10 s
                    if imu_still and (spd_val is None or spd_val <= 6.0):
                        t_still = still_since.get(device)
                        if t_still is None:
                            still_since[device] = t_cur
                        elif t_cur and (t_cur - t_still).total_seconds() >= 10.0:
                            moving_by_dev[device] = False
                            still_since.pop(device, None)
                            lat, lon = anchor["lat"], anchor["lon"]
                    else:
                        still_since.pop(device, None)
                else:
                    # Stationary lock — rate-independent physical confirmation (matches route_filter.py)
                    if not anchor.get("_good_anchor") and status == "good" and step_m <= 500:
                        # Upgrade initial stationary weak anchor in-place to the first strong fix
                        old_lat, old_lon = anchor["lat"], anchor["lon"]
                        new_lat, new_lon = round(lat, 6), round(lon, 6)
                        for prev_item in track:
                            if (prev_item["device_id"] == device and prev_item["lat"] is not None
                                    and abs(prev_item["lat"] - old_lat) < 1e-6
                                    and abs(prev_item["lon"] - old_lon) < 1e-6):
                                prev_item["lat"], prev_item["lon"] = new_lat, new_lon
                                prev_item["_good_anchor"] = True
                        pending_move.pop(device, None)
                    elif status == "good" and step_m > 300:
                        # Large relocation (e.g. moved while powered off / in tunnel): confirm with 2 nearby strong fixes
                        cand = pending_move.get(device)
                        if (cand and cand["kind"] == "reloc"
                                and distance_m({"latitude": cand["lat"], "longitude": cand["lon"]},
                                               {"latitude": lat, "longitude": lon}) <= 80):
                            cand["count"] += 1
                            if cand["count"] >= 2:
                                pending_move.pop(device, None)
                            else:
                                lat, lon = anchor["lat"], anchor["lon"]
                        else:
                            pending_move[device] = dict(kind="reloc", lat=lat, lon=lon, first_lat=lat,
                                                        first_lon=lon, first_t=sampled_at, last_t=sampled_at, count=1)
                            lat, lon = anchor["lat"], anchor["lon"]
                    elif status == "good" and (moving_imu or moving_gps):
                        evidence = "imu" if moving_imu else "gps"
                        cand = pending_move.get(device)
                        sep = -1.0
                        if cand and t_cur:
                            t_last = _parse_ts(cand["last_t"])
                            sep = (t_cur - t_last).total_seconds() if t_last else -1.0
                        if not cand or cand["kind"] != evidence or not (0 < sep <= 150):
                            pending_move[device] = dict(kind=evidence, lat=lat, lon=lon, first_lat=lat,
                                                        first_lon=lon, first_t=sampled_at, last_t=sampled_at, count=1)
                            lat, lon = anchor["lat"], anchor["lon"]
                        else:
                            t0 = _parse_ts(cand["first_t"])
                            span = (t_cur - t0).total_seconds() if (t0 and t_cur) else 0.0
                            prog = distance_m({"latitude": cand["first_lat"], "longitude": cand["first_lon"]},
                                              {"latitude": lat, "longitude": lon})
                            cand["count"] += 1
                            cand["lat"], cand["lon"] = lat, lon
                            cand["last_t"] = sampled_at
                            released = (
                                (evidence == "imu" and cand["count"] >= 2 and span >= 10 and prog >= 14 and step_m >= 25)
                                or (evidence == "gps" and cand["count"] >= 3 and span >= 15 and step_m >= 100 and prog >= 50)
                            )
                            if released:
                                pending_move.pop(device, None)
                                moving_by_dev[device] = True
                                still_since.pop(device, None)
                            else:
                                lat, lon = anchor["lat"], anchor["lon"]
                    else:
                        pending_move.pop(device, None)
                        lat, lon = anchor["lat"], anchor["lon"]

        # Collapse identical consecutive coordinates with same status
        good_anchor = (status == "good") or (
            anchor is not None and anchor.get("_good_anchor", False)
            and abs(anchor["lat"] - lat) < 1e-6 and abs(anchor["lon"] - lon) < 1e-6
        )
        if (prev is not None and prev["status"] == status and prev["lat"] is not None
                and abs(prev["lat"] - lat) < 1e-6 and abs(prev["lon"] - lon) < 1e-6):
            prev["end_t"] = sampled_at
            prev["count"] += 1
            prev["_good_anchor"] = prev.get("_good_anchor", False) or good_anchor
            anchor_by_dev[device] = prev
            continue
        item = dict(id=row_id, device_id=device, t=sampled_at, end_t=sampled_at,
                    status=status, lat=round(lat, 6), lon=round(lon, 6), count=1, reason=reason,
                    _good_anchor=good_anchor)
        track.append(item)
        last_by_dev[device] = item
        anchor_by_dev[device] = item

    for item in track:
        item.pop("_good_anchor", None)
    track.sort(key=lambda item: (item["t"], item["id"]))
    return track


def build_route_report(rows, device_id, start_iso, end_iso, truncated=False, title=None, prior_coord=None):
    """Build structured report data from raw (id, received_at, payload_json) SQLite rows."""
    samples = []
    counts = {"good": 0, "weak": 0, "no_fix": 0, "unknown": 0}
    last_known = prior_coord

    for row_id, received_at, raw in rows:
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                payload = {}
        except ValueError:
            payload = {}
        sampled_at = sample_time(payload, received_at)
        sig, _ = gps_signal(payload, received_at)
        point = gps_point(row_id, received_at, payload)
        status = sig.get("status", "unknown")
        if status not in counts:
            status = "unknown"
        counts[status] += 1

        lat = point["latitude"] if point else None
        lon = point["longitude"] if point else None
        speed = point.get("speed") if point else None
        if lat is not None and lon is not None:
            last_known = (lat, lon)

        imu = payload.get("imu") if isinstance(payload.get("imu"), dict) else {}
        t_rec = _parse_ts(received_at)
        t_smp = _parse_ts(sampled_at)
        latency_s = round((t_rec - t_smp).total_seconds(), 2) if (t_rec and t_smp) else None

        samples.append(dict(
            id=row_id,
            sampled_at=sampled_at,
            received_at=received_at,
            status=status,
            status_label=STATUS_META[status]["label"],
            reason=sig.get("reason") or "",
            latitude=lat,
            longitude=lon,
            last_known_lat=last_known[0] if last_known else None,
            last_known_lon=last_known[1] if last_known else None,
            satellites=sig.get("satellites"),
            hdop=sig.get("hdop"),
            speed_kmh=round(speed, 2) if type(speed) in (int, float) and math.isfinite(speed) else None,
            imu_rms=imu.get("rms_movement"),
            latency_s=latency_s,
            time_estimated=bool(point["time_estimated"]) if point else (payload.get("clock_estimated") is True),
        ))

    # Build color-coded track segments & contiguous status zones
    track_segments = []   # [{status, coords: [[lat, lon], ...], start_at, end_at, count, reason}]
    zones = []            # Contiguous runs of identical status
    no_fix_markers = []   # Highlighted dropout pins

    total_distance_m = 0.0
    prev_valid = None     # last sample with coordinates
    cur_zone = None

    def _finish_zone(zone, recovery_sample=None):
        if zone is None:
            return
        t0 = _parse_ts(zone["start_at"])
        t1 = _parse_ts(zone["end_at"])
        zone["duration_s"] = max(0.0, (t1 - t0).total_seconds()) if (t0 and t1) else 0.0
        zone["avg_sats"] = _avg(zone.pop("_sats"))
        zone["min_sats"] = min(zone.pop("_sats_min"), default=None)
        zone["avg_hdop"] = _avg(zone.pop("_hdops"))
        zone["max_hdop"] = round(max(zone.pop("_hdops_max"), default=0), 2) if zone["avg_hdop"] is not None else None
        zone["reasons"] = sorted(zone.pop("_reasons"))
        zone["distance_m"] = round(zone["distance_m"], 1)

        if zone["status"] == "no_fix":
            # Anchor no_fix zone between last known position before dropout and recovery position
            entry = zone["start_coord"]
            exit_c = (recovery_sample["latitude"], recovery_sample["longitude"]) if recovery_sample else None
            zone["end_coord"] = exit_c or entry
            if entry and exit_c:
                seg_dist = distance_m(
                    {"latitude": entry[0], "longitude": entry[1]},
                    {"latitude": exit_c[0], "longitude": exit_c[1]},
                )
                zone["distance_m"] = round(seg_dist, 1)
                track_segments.append(dict(
                    status="no_fix",
                    coords=[[entry[0], entry[1]], [exit_c[0], exit_c[1]]],
                    start_at=zone["start_at"],
                    end_at=zone["end_at"],
                    count=zone["count"],
                    duration_s=zone["duration_s"],
                    reason=f"No GPS fix ({zone['count']} samples · {_fmt_duration(zone['duration_s'])})",
                ))
            pin_coord = entry or exit_c
            if pin_coord:
                no_fix_markers.append(dict(
                    lat=pin_coord[0],
                    lon=pin_coord[1],
                    end_lat=exit_c[0] if exit_c else pin_coord[0],
                    end_lon=exit_c[1] if exit_c else pin_coord[1],
                    start_at=zone["start_at"],
                    end_at=zone["end_at"],
                    count=zone["count"],
                    duration_s=zone["duration_s"],
                ))
        zones.append(zone)

    cur_seg = None

    for s in samples:
        st = s["status"]
        has_coord = s["latitude"] is not None and s["longitude"] is not None

        if cur_zone is None or cur_zone["status"] != st:
            _finish_zone(cur_zone, recovery_sample=s if has_coord else None)
            entry_coord = (
                (s["latitude"], s["longitude"])
                if has_coord
                else ((prev_valid["latitude"], prev_valid["longitude"]) if prev_valid else prior_coord)
            )
            cur_zone = dict(
                index=len(zones) + 1,
                status=st,
                status_label=STATUS_META[st]["label"],
                start_at=s["sampled_at"],
                end_at=s["sampled_at"],
                count=0,
                distance_m=0.0,
                start_coord=entry_coord,
                end_coord=entry_coord,
                _sats=[],
                _sats_min=[],
                _hdops=[],
                _hdops_max=[],
                _reasons=set(),
            )

        cur_zone["count"] += 1
        cur_zone["end_at"] = s["sampled_at"]
        if type(s["satellites"]) in (int, float) and math.isfinite(s["satellites"]):
            cur_zone["_sats"].append(s["satellites"])
            cur_zone["_sats_min"].append(int(s["satellites"]))
        if type(s["hdop"]) in (int, float) and math.isfinite(s["hdop"]):
            cur_zone["_hdops"].append(s["hdop"])
            cur_zone["_hdops_max"].append(s["hdop"])
        if s["reason"]:
            cur_zone["_reasons"].add(s["reason"])

        if has_coord:
            coord = [s["latitude"], s["longitude"]]
            if cur_zone["start_coord"] is None:
                cur_zone["start_coord"] = (s["latitude"], s["longitude"])
            cur_zone["end_coord"] = (s["latitude"], s["longitude"])

            # Step distance (filter obvious GPS teleport > 500 m in <= 5 s)
            if prev_valid is not None:
                t_prev = _parse_ts(prev_valid["sampled_at"])
                t_cur = _parse_ts(s["sampled_at"])
                dt = (t_cur - t_prev).total_seconds() if (t_prev and t_cur) else 0
                step_m = distance_m(prev_valid, s)
                if not (step_m > 500 and dt <= 5):
                    total_distance_m += step_m
                    cur_zone["distance_m"] += step_m

            # Append to color-coded polyline segment (connecting seamlessly from previous point!)
            if cur_seg is None or cur_seg["status"] != st:
                coords = []
                if prev_valid is not None and (cur_seg is None or cur_seg["status"] != "no_fix"):
                    # Bridge smoothly from last valid coordinate unless there was a no_fix gap
                    if cur_zone["index"] == 1 or zones[-1]["status"] != "no_fix":
                        coords.append([prev_valid["latitude"], prev_valid["longitude"]])
                coords.append(coord)
                cur_seg = dict(
                    status=st,
                    coords=coords,
                    start_at=s["sampled_at"],
                    end_at=s["sampled_at"],
                    count=1,
                    reason=s["reason"] or STATUS_META[st]["label"],
                )
                track_segments.append(cur_seg)
            else:
                cur_seg["coords"].append(coord)
                cur_seg["end_at"] = s["sampled_at"]
                cur_seg["count"] += 1
            prev_valid = s
        else:
            cur_seg = None

    _finish_zone(cur_zone, recovery_sample=None)

    total = len(samples)
    percentages = {
        k: round((v / total) * 100, 1) if total else 0.0
        for k, v in counts.items()
    }
    speeds = [s["speed_kmh"] for s in samples if s["speed_kmh"] is not None]
    valid_coords = [s for s in samples if s["latitude"] is not None and s["longitude"] is not None]

    # Collect highlighted weak-fix markers (sample down if very dense, keeping transitions)
    weak_markers = []
    for z in zones:
        if z["status"] == "weak" and z["start_coord"]:
            weak_markers.append(dict(
                lat=z["start_coord"][0],
                lon=z["start_coord"][1],
                end_lat=z["end_coord"][0] if z["end_coord"] else z["start_coord"][0],
                end_lon=z["end_coord"][1] if z["end_coord"] else z["start_coord"][1],
                start_at=z["start_at"],
                end_at=z["end_at"],
                count=z["count"],
                duration_s=z["duration_s"],
                avg_sats=z["avg_sats"],
                avg_hdop=z["avg_hdop"],
                reasons=", ".join(z["reasons"]) or "Weak GPS signal",
            ))

    t_first = _parse_ts(samples[0]["sampled_at"]) if samples else None
    t_last = _parse_ts(samples[-1]["sampled_at"]) if samples else None
    span_s = max(0.0, (t_last - t_first).total_seconds()) if (t_first and t_last) else 0.0

    summary = dict(
        device_id=device_id,
        title=title or f"GPS Route & Signal Report · {device_id}",
        generated_at=datetime.now(timezone.utc).isoformat(),
        requested_start=start_iso,
        requested_end=end_iso,
        first_sample_at=samples[0]["sampled_at"] if samples else None,
        last_sample_at=samples[-1]["sampled_at"] if samples else None,
        duration_s=round(span_s, 1),
        total_samples=total,
        valid_coordinate_samples=len(valid_coords),
        truncated=truncated,
        counts=counts,
        percentages=percentages,
        zone_counts={k: sum(1 for z in zones if z["status"] == k) for k in counts},
        total_distance_m=round(total_distance_m, 1),
        avg_speed_kmh=_avg(speeds),
        max_speed_kmh=round(max(speeds), 1) if speeds else None,
        avg_satellites=_avg([s["satellites"] for s in samples]),
        avg_hdop=_avg([s["hdop"] for s in samples]),
        start_coord=[valid_coords[0]["latitude"], valid_coords[0]["longitude"]] if valid_coords else None,
        end_coord=[valid_coords[-1]["latitude"], valid_coords[-1]["longitude"]] if valid_coords else None,
    )

    return dict(
        summary=summary,
        zones=zones,
        track_segments=track_segments,
        weak_markers=weak_markers,
        no_fix_markers=no_fix_markers,
        samples=samples,
    )


def _downsample_coords(coords, max_pts=400):
    if len(coords) <= max_pts:
        return coords
    step = (len(coords) - 1) / (max_pts - 1)
    return [coords[int(round(i * step))] for i in range(max_pts)]


def _render_svg_track(report):
    """Render an offline/print-safe SVG map of the color-coded path and signal zones."""
    segments = report["track_segments"]
    all_pts = [pt for seg in segments for pt in seg["coords"]]
    for m in report["no_fix_markers"]:
        all_pts.append([m["lat"], m["lon"]])
    for m in report["weak_markers"]:
        all_pts.append([m["lat"], m["lon"]])

    if not all_pts:
        return (
            '<div class="svg-empty">No valid GPS coordinates were recorded in this period '
            '(all samples had No Fix).</div>'
        )

    lats = [p[0] for p in all_pts]
    lons = [p[1] for p in all_pts]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)

    mid_lat = (min_lat + max_lat) / 2.0
    cos_lat = max(0.1, math.cos(math.radians(mid_lat)))
    lat_span = max(max_lat - min_lat, 0.0004)
    lon_span = max((max_lon - min_lon) * cos_lat, 0.0004)

    w, h, pad = 860.0, 380.0, 36.0
    plot_w, plot_h = w - 2 * pad, h - 2 * pad
    scale = min(plot_w / lon_span, plot_h / lat_span)
    used_w = lon_span * scale
    used_h = lat_span * scale
    off_x = pad + (plot_w - used_w) / 2.0
    off_y = pad + (plot_h - used_h) / 2.0

    c_lat = (min_lat + max_lat) / 2.0
    c_lon = (min_lon + max_lon) / 2.0

    def project(lat, lon):
        x = off_x + ((lon - c_lon) * cos_lat + lon_span / 2.0) * scale
        y = off_y + (lat_span / 2.0 - (lat - c_lat)) * scale
        return round(x, 1), round(y, 1)

    parts = [
        f'<svg viewBox="0 0 {int(w)} {int(h)}" class="svg-map" role="img" '
        'aria-label="Color-coded GPS track by signal quality">',
        '<rect x="0" y="0" width="100%" height="100%" rx="10" fill="#0d1419"/>',
    ]
    # Subtle grid
    for gx in range(1, 6):
        x = round(w * gx / 6, 1)
        parts.append(f'<line x1="{x}" y1="0" x2="{x}" y2="{int(h)}" stroke="#1b2630" stroke-width="1"/>')
    for gy in range(1, 4):
        y = round(h * gy / 4, 1)
        parts.append(f'<line x1="0" y1="{y}" x2="{int(w)}" y2="{y}" stroke="#1b2630" stroke-width="1"/>')

    # Draw track segments color-coded by status
    for seg in segments:
        color = STATUS_META.get(seg["status"], STATUS_META["unknown"])["color"]
        pts = _downsample_coords(seg["coords"], 300)
        if len(pts) == 1:
            x, y = project(pts[0][0], pts[0][1])
            parts.append(f'<circle cx="{x}" cy="{y}" r="4.5" fill="{color}"/>')
        else:
            poly = " ".join(f"{project(p[0], p[1])[0]},{project(p[0], p[1])[1]}" for p in pts)
            dash = ' stroke-dasharray="8 6"' if seg["status"] == "no_fix" else ""
            parts.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="4" '
                f'stroke-linecap="round" stroke-linejoin="round"{dash} points="{poly}"/>'
            )

    # Highlight weak zones and no_fix dropout points
    for m in report["weak_markers"]:
        x, y = project(m["lat"], m["lon"])
        parts.append(f'<circle cx="{x}" cy="{y}" r="6" fill="#f59e0b" fill-opacity="0.35" stroke="#f59e0b" stroke-width="2"/>')
    for m in report["no_fix_markers"]:
        x, y = project(m["lat"], m["lon"])
        parts.append(
            f'<g><circle cx="{x}" cy="{y}" r="8" fill="#ef4444" stroke="#ffffff" stroke-width="1.5"/>'
            f'<text x="{x}" y="{y + 3.5}" text-anchor="middle" fill="#ffffff" font-size="10" font-weight="800">✕</text></g>'
        )

    # Start & End markers
    sc = report["summary"]["start_coord"]
    ec = report["summary"]["end_coord"]
    if sc:
        sx, sy = project(sc[0], sc[1])
        parts.append(
            f'<g><circle cx="{sx}" cy="{sy}" r="9" fill="#0b1014" stroke="#b9ed80" stroke-width="2.5"/>'
            f'<text x="{sx}" y="{sy + 3.5}" text-anchor="middle" fill="#b9ed80" font-size="10" font-weight="800">S</text></g>'
        )
    if ec:
        ex, ey = project(ec[0], ec[1])
        parts.append(
            f'<g><circle cx="{ex}" cy="{ey}" r="9" fill="#b9ed80" stroke="#0b1014" stroke-width="2"/>'
            f'<text x="{ex}" y="{ey + 3.5}" text-anchor="middle" fill="#0b1014" font-size="10" font-weight="800">E</text></g>'
        )

    # Bounding box readout
    bbox_label = f"Lat {min_lat:.5f}..{max_lat:.5f} · Lon {min_lon:.5f}..{max_lon:.5f}"
    parts.append(
        f'<text x="14" y="{int(h) - 12}" fill="#8b9da7" font-family="ui-monospace,monospace" font-size="11">'
        f'{html.escape(bbox_label)}</text>'
    )
    parts.append("</svg>")
    return "".join(parts)


def render_report_csv(report):
    """Render full per-sample CSV for spreadsheet / GIS workflows."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id", "sampled_at", "received_at", "status", "status_label", "reason",
        "latitude", "longitude", "last_known_lat", "last_known_lon",
        "satellites", "hdop", "speed_kmh", "imu_rms", "latency_s", "time_estimated",
    ])
    for s in report["samples"]:
        writer.writerow([
            s["id"], s["sampled_at"], s["received_at"], s["status"], s["status_label"], s["reason"],
            "" if s["latitude"] is None else f"{s['latitude']:.6f}",
            "" if s["longitude"] is None else f"{s['longitude']:.6f}",
            "" if s["last_known_lat"] is None else f"{s['last_known_lat']:.6f}",
            "" if s["last_known_lon"] is None else f"{s['last_known_lon']:.6f}",
            "" if s["satellites"] is None else s["satellites"],
            "" if s["hdop"] is None else s["hdop"],
            "" if s["speed_kmh"] is None else s["speed_kmh"],
            "" if s["imu_rms"] is None else s["imu_rms"],
            "" if s["latency_s"] is None else s["latency_s"],
            "true" if s["time_estimated"] else "false",
        ])
    return buf.getvalue()


def render_report_html(report):
    """Render a standalone, printable HTML report with interactive signal-colored Leaflet map + offline SVG."""
    s = report["summary"]
    counts = s["counts"]
    pcts = s["percentages"]
    zcounts = s["zone_counts"]

    # Prepare map payload (downsample individual huge segments safely while preserving all status transitions)
    map_payload = dict(
        segments=[
            dict(
                status=seg["status"],
                coords=_downsample_coords(seg["coords"], 350),
                start_at=seg["start_at"],
                end_at=seg["end_at"],
                count=seg["count"],
                reason=seg.get("reason", ""),
            )
            for seg in report["track_segments"]
        ],
        weak_markers=report["weak_markers"][:500],
        no_fix_markers=report["no_fix_markers"][:500],
        start_coord=s["start_coord"],
        end_coord=s["end_coord"],
        status_meta=STATUS_META,
    )
    safe_json = json.dumps(map_payload, separators=(",", ":")).replace("</", "<\\/")

    # Build contiguous Signal Status Zones table rows
    zone_rows = []
    for z in report["zones"]:
        st = z["status"]
        meta = STATUS_META.get(st, STATUS_META["unknown"])
        start_c = _fmt_coord(*z["start_coord"]) if z["start_coord"] else "—"
        end_c = _fmt_coord(*z["end_coord"]) if z["end_coord"] else "—"
        coord_text = start_c if start_c == end_c else f"{start_c} → {end_c}"
        sats_text = "—" if z["avg_sats"] is None else f"avg {z['avg_sats']} (min {z['min_sats']})"
        hdop_text = "—" if z["avg_hdop"] is None else f"avg {z['avg_hdop']} (max {z['max_hdop']})"
        notes = ", ".join(z["reasons"]) if z["reasons"] else (
            "Anchored to last known / recovery fix" if st == "no_fix" else "Nominal"
        )
        zone_rows.append(
            f'<tr data-status="{html.escape(st)}">'
            f'<td>#{z["index"]}</td>'
            f'<td><span class="badge st-{html.escape(st)}">{html.escape(meta["label"])}</span></td>'
            f'<td class="mono">{html.escape(z["start_at"])}<br><small>→ {html.escape(z["end_at"])}</small></td>'
            f'<td class="mono">{html.escape(_fmt_duration(z["duration_s"]))}</td>'
            f'<td class="mono">{z["count"]}</td>'
            f'<td class="mono">{html.escape(_fmt_distance(z["distance_m"]))}</td>'
            f'<td class="mono">{html.escape(coord_text)}</td>'
            f'<td class="mono">{html.escape(sats_text)}</td>'
            f'<td class="mono">{html.escape(hdop_text)}</td>'
            f'<td>{html.escape(notes)}</td>'
            f"</tr>"
        )
    zones_html = "\n".join(zone_rows) or '<tr><td colspan="10" class="empty">No readings in this window.</td></tr>'

    # Sample log rows (cap HTML table at 1000 rows for snappy rendering; CSV holds all rows)
    all_samples = report["samples"]
    shown_samples = all_samples[-1000:]
    sample_rows = []
    for smp in reversed(shown_samples):
        st = smp["status"]
        meta = STATUS_META.get(st, STATUS_META["unknown"])
        sample_rows.append(
            f'<tr>'
            f'<td class="mono">#{smp["id"]}</td>'
            f'<td class="mono">{html.escape(smp["sampled_at"])}</td>'
            f'<td><span class="badge st-{html.escape(st)}">{html.escape(meta["label"])}</span></td>'
            f'<td class="mono">{html.escape(_fmt_coord(smp["latitude"], smp["longitude"]))}</td>'
            f'<td class="mono">{"—" if smp["satellites"] is None else smp["satellites"]}</td>'
            f'<td class="mono">{"—" if smp["hdop"] is None else smp["hdop"]}</td>'
            f'<td class="mono">{"—" if smp["speed_kmh"] is None else str(smp["speed_kmh"]) + " km/h"}</td>'
            f'<td>{html.escape(smp["reason"] or ("No fix" if st == "no_fix" else "OK"))}</td>'
            f"</tr>"
        )
    samples_html = "\n".join(sample_rows) or '<tr><td colspan="8" class="empty">No readings in this window.</td></tr>'
    sample_note = (
        f"Showing latest {len(shown_samples)} of {len(all_samples)} readings (download CSV for full table)."
        if len(all_samples) > len(shown_samples)
        else f"Showing all {len(all_samples)} readings."
    )

    svg_map = _render_svg_track(report)
    title_esc = html.escape(s["title"])
    dev_esc = html.escape(s["device_id"])
    window_str = f'{s["requested_start"] or s["first_sample_at"] or "—"} → {s["requested_end"] or s["last_sample_at"] or "—"}'
    trunc_notice = (
        '<div class="notice">History limit (50,000 samples) reached — select a shorter time window for complete coverage.</div>'
        if s["truncated"]
        else ""
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title_esc}</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css">
<style>
:root{{--bg:#0b1014;--panel:#141c22;--line:#2a363f;--ink:#edf3f4;--muted:#a3b3bc;--accent:#b9ed80;--good:#20a878;--weak:#f59e0b;--nofix:#ef4444;--unk:#64748b}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);font:500 14px/1.55 -apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;padding:24px}}
.wrap{{max-width:1180px;margin:0 auto}}
header{{display:flex;align-items:flex-start;justify-content:space-between;gap:16px;flex-wrap:wrap;padding-bottom:18px;border-bottom:1px solid var(--line);margin-bottom:20px}}
h1{{margin:0 0 6px;font-size:24px;letter-spacing:-.5px}}
.sub{{color:var(--muted);font-size:13px}}
.actions{{display:flex;gap:10px;flex-wrap:wrap}}
.btn{{padding:9px 16px;border-radius:8px;border:1px solid var(--line);background:#1b262e;color:var(--ink);font-weight:700;cursor:pointer;font-size:13px}}
.btn.primary{{background:var(--accent);color:#172411;border-color:var(--accent)}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:18px}}
.kpi{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:13px 15px}}
.kpi small{{display:block;color:var(--muted);font-size:12px}}
.kpi strong{{display:block;font-size:21px;margin-top:3px;font-variant-numeric:tabular-nums}}
.kpi span{{display:block;font-size:11px;color:#8b9da7;margin-top:2px}}
.card{{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:18px}}
.card h2{{margin:0 0 10px;font-size:16px}}
.bar-track{{display:flex;height:14px;border-radius:999px;overflow:hidden;background:#0e151a;border:1px solid var(--line);margin:10px 0 14px}}
.bar-seg{{height:100%;transition:width .2s}}
.bar-good{{background:var(--good)}}.bar-weak{{background:var(--weak)}}.bar-no_fix{{background:var(--nofix)}}.bar-unknown{{background:var(--unk)}}
.stat-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px}}
.stat-pill{{display:flex;align-items:center;justify-content:space-between;padding:10px 12px;border-radius:8px;background:#10171d;border:1px solid #26333c}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:8px}}
.map-head{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-bottom:10px}}
.filters{{display:flex;gap:6px;flex-wrap:wrap}}
.fbtn{{padding:5px 11px;border-radius:999px;border:1px solid var(--line);background:#10171d;color:var(--muted);font-size:12px;font-weight:700;cursor:pointer}}
.fbtn.active{{background:var(--accent);color:#172411;border-color:var(--accent)}}
#report-map{{height:440px;border-radius:10px;border:1px solid var(--line);background:#0d1419}}
.legend{{display:flex;gap:16px;flex-wrap:wrap;margin-top:10px;font-size:12px;color:var(--muted)}}
.legend-line{{display:inline-block;width:24px;height:4px;border-radius:2px;vertical-align:middle;margin-right:6px}}
.legend-dash{{display:inline-block;width:24px;height:0;border-top:3px dashed var(--nofix);vertical-align:middle;margin-right:6px}}
.svg-wrap{{margin-top:14px}}
.svg-map{{display:block;width:100%;height:auto;border-radius:10px;border:1px solid var(--line)}}
.svg-empty{{padding:28px;text-align:center;color:var(--muted);background:#0d1419;border-radius:10px;border:1px dashed var(--line)}}
table{{width:100%;border-collapse:collapse;font-size:12px}}
th,td{{padding:9px 10px;border-bottom:1px solid #243039;text-align:left;vertical-align:top}}
th{{color:var(--muted);font-size:11px;text-transform:uppercase;letter-spacing:.4px;background:#10171d;position:sticky;top:0}}
.table-scroll{{overflow:auto;max-height:460px}}
.mono{{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-variant-numeric:tabular-nums}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;white-space:nowrap}}
.st-good{{background:#20a87826;color:#7df2c3;border:1px solid #20a87855}}
.st-weak{{background:#f59e0b26;color:#fcd34d;border:1px solid #f59e0b55}}
.st-no_fix{{background:#ef444426;color:#fca5a5;border:1px solid #ef444455}}
.st-unknown{{background:#64748b26;color:#cbd5e1;border:1px solid #64748b55}}
.notice{{padding:10px 14px;border-radius:8px;background:#f59e0b1f;border:1px solid #f59e0b55;color:#fcd34d;margin-bottom:16px;font-size:13px}}
.empty{{text-align:center;color:var(--muted);padding:20px}}
details summary{{cursor:pointer;font-weight:700;color:var(--accent);padding:4px 0}}
.print-only{{display:none}}
@media print{{
  body{{background:#fff;color:#111;padding:0}}
  .card,.kpi,.stat-pill{{background:#fff;border-color:#d1d5db;color:#111}}
  .sub,.kpi small,.kpi span,th{{color:#4b5563;background:#f3f4f6}}
  .actions,.filters,#report-map{{display:none!important}}
  .print-only{{display:block}}
  .table-scroll{{max-height:none;overflow:visible}}
}}
</style>
</head>
<body>
<div class="wrap">
<header>
  <div>
    <h1>{title_esc}</h1>
    <div class="sub">Device: <strong>{dev_esc}</strong> · Window: <span class="mono">{html.escape(window_str)}</span> · Generated: <span class="mono">{html.escape(s["generated_at"])}</span></div>
  </div>
  <div class="actions">
    <button type="button" class="btn primary" onclick="window.print()">Print / Save as PDF</button>
  </div>
</header>
{trunc_notice}
<section class="kpis">
  <div class="kpi"><small>Total readings</small><strong>{s["total_samples"]}</strong><span>Duration: {html.escape(_fmt_duration(s["duration_s"]))}</span></div>
  <div class="kpi"><small>Distance covered</small><strong>{html.escape(_fmt_distance(s["total_distance_m"]))}</strong><span>Valid fixes: {s["valid_coordinate_samples"]}</span></div>
  <div class="kpi"><small>Speed (avg / max)</small><strong>{"—" if s["avg_speed_kmh"] is None else str(s["avg_speed_kmh"]) + " km/h"}</strong><span>Peak: {"—" if s["max_speed_kmh"] is None else str(s["max_speed_kmh"]) + " km/h"}</span></div>
  <div class="kpi"><small>GPS quality (avg)</small><strong>{"—" if s["avg_satellites"] is None else str(s["avg_satellites"]) + " sats"}</strong><span>Avg HDOP: {"—" if s["avg_hdop"] is None else s["avg_hdop"]}</span></div>
</section>

<section class="card">
  <h2>GPS Signal Status Breakdown</h2>
  <div class="bar-track" aria-label="Signal status share">
    <div class="bar-seg bar-good" style="width:{pcts['good']}%" title="Strong fix: {pcts['good']}%"></div>
    <div class="bar-seg bar-weak" style="width:{pcts['weak']}%" title="Weak fix: {pcts['weak']}%"></div>
    <div class="bar-seg bar-no_fix" style="width:{pcts['no_fix']}%" title="No fix: {pcts['no_fix']}%"></div>
    <div class="bar-seg bar-unknown" style="width:{pcts['unknown']}%" title="Unknown quality: {pcts['unknown']}%"></div>
  </div>
  <div class="stat-grid">
    <div class="stat-pill"><span><i class="dot" style="background:var(--good)"></i>Strong fix</span><strong class="mono">{counts['good']} ({pcts['good']}%) · {zcounts['good']} zone(s)</strong></div>
    <div class="stat-pill"><span><i class="dot" style="background:var(--weak)"></i>Weak fix</span><strong class="mono">{counts['weak']} ({pcts['weak']}%) · {zcounts['weak']} zone(s)</strong></div>
    <div class="stat-pill"><span><i class="dot" style="background:var(--nofix)"></i>No fix</span><strong class="mono">{counts['no_fix']} ({pcts['no_fix']}%) · {zcounts['no_fix']} zone(s)</strong></div>
    <div class="stat-pill"><span><i class="dot" style="background:var(--unk)"></i>Unknown</span><strong class="mono">{counts['unknown']} ({pcts['unknown']}%) · {zcounts['unknown']} zone(s)</strong></div>
  </div>
</section>

<section class="card">
  <div class="map-head">
    <h2>Path Followed — Colored by Signal Status</h2>
    <div class="filters" role="group" aria-label="Filter track by signal status">
      <button type="button" class="fbtn active" data-filter="all">All statuses</button>
      <button type="button" class="fbtn" data-filter="good">Strong fix</button>
      <button type="button" class="fbtn" data-filter="weak">Weak fix</button>
      <button type="button" class="fbtn" data-filter="no_fix">No fix</button>
    </div>
  </div>
  <div id="report-map" aria-label="Interactive GPS signal track map"></div>
  <div class="legend">
    <span><i class="legend-line" style="background:var(--good)"></i>Strong fix (≥4 sats, HDOP ≤5)</span>
    <span><i class="legend-line" style="background:var(--weak)"></i>Weak fix (&lt;4 sats / high HDOP / stale)</span>
    <span><i class="legend-dash"></i>No fix dropout bridge (red ✕ = signal lost)</span>
    <span><i class="legend-line" style="background:var(--unk)"></i>Unknown quality</span>
    <span><strong>S</strong> = Start · <strong>E</strong> = End</span>
  </div>
  <div class="svg-wrap">
    <details open>
      <summary>Offline / Print-ready Signal Track Vector Map</summary>
      {svg_map}
    </details>
  </div>
</section>

<section class="card">
  <h2>Signal Status Zones (Areas Along Route)</h2>
  <div class="table-scroll">
    <table id="zones-table">
      <thead><tr><th>Zone</th><th>Status</th><th>Time Window (UTC)</th><th>Duration</th><th>Samples</th><th>Distance</th><th>Coordinates (Start → End)</th><th>Satellites</th><th>HDOP</th><th>Details / Reason</th></tr></thead>
      <tbody>{zones_html}</tbody>
    </table>
  </div>
</section>

<section class="card">
  <details>
    <summary>Detailed Sample Log ({html.escape(sample_note)})</summary>
    <div class="table-scroll" style="margin-top:10px">
      <table>
        <thead><tr><th>ID</th><th>Sampled At (UTC)</th><th>Status</th><th>Coordinates</th><th>Sats</th><th>HDOP</th><th>Speed</th><th>Reason</th></tr></thead>
        <tbody>{samples_html}</tbody>
      </table>
    </div>
  </details>
</section>
</div>
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
<script>
const REPORT = {safe_json};
(function(){{
  const mapEl = document.getElementById('report-map');
  if (typeof L === 'undefined') {{
    mapEl.innerHTML = '<div class="svg-empty">Interactive street map requires internet access — use the vector track map below.</div>';
    return;
  }}
  const map = L.map(mapEl, {{zoomControl: true}}).setView([0, 0], 2);
  L.tileLayer('https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png', {{
    maxZoom: 19, attribution: '&copy; OpenStreetMap contributors'
  }}).addTo(map);
  L.control.scale({{imperial: false}}).addTo(map);

  const layers = {{good: L.layerGroup().addTo(map), weak: L.layerGroup().addTo(map), no_fix: L.layerGroup().addTo(map), unknown: L.layerGroup().addTo(map)}};
  const bounds = [];

  for (const seg of REPORT.segments) {{
    const meta = REPORT.status_meta[seg.status] || REPORT.status_meta.unknown;
    const grp = layers[seg.status] || layers.unknown;
    for (const c of seg.coords) bounds.push(c);
    if (seg.coords.length === 1) {{
      L.circleMarker(seg.coords[0], {{radius: 6, color: '#fff', weight: 1.5, fillColor: meta.color, fillOpacity: 0.95}})
        .bindPopup('<strong>'+meta.label+'</strong><br>'+seg.count+' sample(s)<br>'+seg.start_at+'<br>'+seg.reason)
        .addTo(grp);
    }} else {{
      L.polyline(seg.coords, {{
        color: meta.color,
        weight: seg.status === 'no_fix' ? 4 : 5,
        opacity: 0.92,
        dashArray: seg.status === 'no_fix' ? '8 8' : null
      }}).bindPopup('<strong>'+meta.label+'</strong><br>'+seg.count+' sample(s)<br>'+seg.start_at+' → '+seg.end_at+'<br>'+seg.reason)
        .addTo(grp);
    }}
  }}

  for (const w of REPORT.weak_markers) {{
    bounds.push([w.lat, w.lon]);
    L.circleMarker([w.lat, w.lon], {{radius: 7, color: '#fff', weight: 2, fillColor: '#f59e0b', fillOpacity: 0.9}})
      .bindPopup('<strong>Weak fix zone</strong><br>'+w.count+' samples ('+Math.round(w.duration_s)+' s)<br>'+w.reasons+'<br>Sats: '+(w.avg_sats??'—')+' · HDOP: '+(w.avg_hdop??'—'))
      .addTo(layers.weak);
  }}
  for (const nf of REPORT.no_fix_markers) {{
    bounds.push([nf.lat, nf.lon]);
    const icon = L.divIcon({{
      className: '',
      html: '<div style="width:20px;height:20px;border-radius:50%;background:#ef4444;border:2px solid #fff;color:#fff;font:800 11px/16px sans-serif;text-align:center;box-shadow:0 2px 8px #0008">✕</div>',
      iconSize: [20, 20], iconAnchor: [10, 10]
    }});
    L.marker([nf.lat, nf.lon], {{icon}})
      .bindPopup('<strong>No fix dropout</strong><br>'+nf.count+' samples ('+Math.round(nf.duration_s)+' s)<br>'+nf.start_at+' → '+nf.end_at)
      .addTo(layers.no_fix);
  }}

  if (REPORT.start_coord) {{
    bounds.push(REPORT.start_coord);
    const sIcon = L.divIcon({{className:'',html:'<div style="width:22px;height:22px;border-radius:50%;background:#0b1014;border:2.5px solid #b9ed80;color:#b9ed80;font:800 11px/17px sans-serif;text-align:center">S</div>',iconSize:[22,22],iconAnchor:[11,11]}});
    L.marker(REPORT.start_coord, {{icon: sIcon}}).bindTooltip('Route Start').addTo(map);
  }}
  if (REPORT.end_coord) {{
    bounds.push(REPORT.end_coord);
    const eIcon = L.divIcon({{className:'',html:'<div style="width:22px;height:22px;border-radius:50%;background:#b9ed80;border:2px solid #0b1014;color:#0b1014;font:800 11px/18px sans-serif;text-align:center">E</div>',iconSize:[22,22],iconAnchor:[11,11]}});
    L.marker(REPORT.end_coord, {{icon: eIcon}}).bindTooltip('Route End').addTo(map);
  }}
  if (bounds.length) map.fitBounds(L.latLngBounds(bounds), {{padding: [36, 36], maxZoom: 17}});

  document.querySelectorAll('.fbtn').forEach(btn => {{
    btn.onclick = () => {{
      document.querySelectorAll('.fbtn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const f = btn.dataset.filter;
      for (const [k, grp] of Object.entries(layers)) {{
        if (f === 'all' || f === k) map.addLayer(grp); else map.removeLayer(grp);
      }}
      document.querySelectorAll('#zones-table tbody tr[data-status]').forEach(tr => {{
        tr.hidden = (f !== 'all' && tr.dataset.status !== f);
      }});
    }};
  }});
}})();
</script>
</body>
</html>"""
