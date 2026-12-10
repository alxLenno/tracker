"""HTTP JSON receiver for tracker telemetry."""
import hmac
import json
import os
import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from route_filter import filter_route, distance_m
from route_data import gps_point, sample_time, gps_signal
from route_report import build_route_report, build_signal_track, render_report_csv, render_report_html
from batch_ingest import store_batch, BatchError

from flask import Flask, jsonify, request, render_template, Response


def create_app(config=None):
    app = Flask(__name__)
    app.config.update(
        TRACKER_API_KEY=os.environ.get("TRACKER_API_KEY"),
        DATABASE=os.environ.get("TRACKER_DATABASE", str(Path(__file__).with_name("tracker.db"))),
        MAX_CONTENT_LENGTH=64 * 1024,
        PUBLIC_DEMO=os.environ.get("TRACKER_PUBLIC_DEMO", "1") == "1",
    )
    if config:
        app.config.update(config)
    if not app.config["TRACKER_API_KEY"]:
        raise RuntimeError("Set TRACKER_API_KEY before starting the application")

    with sqlite3.connect(app.config["DATABASE"]) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            received_at TEXT NOT NULL,
            payload TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS devices (
            device_id TEXT PRIMARY KEY, last_seen TEXT NOT NULL,
            gps_fix INTEGER NOT NULL, uptime_ms INTEGER
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS device_telemetry (
            device_id TEXT PRIMARY KEY, payload TEXT NOT NULL
        )""")

    with sqlite3.connect(app.config["DATABASE"]) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS batches (
            device_id TEXT NOT NULL, batch_id TEXT NOT NULL, received_at TEXT NOT NULL,
            record_count INTEGER NOT NULL, digest TEXT NOT NULL, PRIMARY KEY (device_id, batch_id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS device_config (
            device_id TEXT PRIMARY KEY,
            interval_ms INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        )""")

    def device_interval_ms(device_id, default=60000):
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            row = db.execute("SELECT interval_ms FROM device_config WHERE device_id=?", (device_id,)).fetchone()
        return int(row[0]) if row else default

    with sqlite3.connect(app.config["DATABASE"]) as db:
        db.execute("""CREATE INDEX IF NOT EXISTS readings_device_sample ON readings (
            CASE WHEN json_valid(payload) THEN json_extract(payload,'$.device_id') END,
            julianday(CASE WHEN json_valid(payload) THEN
                COALESCE(json_extract(payload,'$.sampled_at'),received_at) ELSE received_at END))""")

    @app.get("/health")
    def health():
        bridge = app.extensions.get("mqtt_bridge")
        return jsonify(status="ok", mqtt=bridge.status() if bridge else {"enabled": False})

    @app.get("/")
    def dashboard():
        return render_template("dashboard.html", public_demo=app.config["PUBLIC_DEMO"])

    def contact_window(raw):
        interval = json.loads(raw).get("report_interval_s", 0) if raw else 0
        return 90 + min(10800, max(0, interval)) if type(interval) is int else 90

    def find_last_known_fix(db, device, before_iso=None):
        if before_iso:
            cand = db.execute("""SELECT id, received_at, payload FROM readings
                WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.device_id') END = ?
                  AND julianday(CASE WHEN json_valid(payload) THEN
                      COALESCE(json_extract(payload,'$.sampled_at'),received_at) ELSE received_at END) < julianday(?)
                  AND (json_extract(payload,'$.gps.fix') = 1 OR json_extract(payload,'$.latitude') IS NOT NULL)
                ORDER BY julianday(CASE WHEN json_valid(payload) THEN
                      COALESCE(json_extract(payload,'$.sampled_at'),received_at) ELSE received_at END) DESC, id DESC
                LIMIT 20""", (device, before_iso)).fetchall()
        else:
            cand = db.execute("""SELECT id, received_at, payload FROM readings
                WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.device_id') END = ?
                  AND (json_extract(payload,'$.gps.fix') = 1 OR json_extract(payload,'$.latitude') IS NOT NULL)
                ORDER BY id DESC LIMIT 20""", (device,)).fetchall()
        for row_id, received_at, raw in cand:
            try:
                payload = json.loads(raw)
            except ValueError:
                continue
            pt = gps_point(row_id, received_at, payload)
            if pt is not None:
                sig, _ = gps_signal(payload, received_at)
                return dict(id=pt["id"], latitude=pt["latitude"], longitude=pt["longitude"],
                            received_at=pt["received_at"], status=sig.get("status", "unknown"),
                            reason=sig.get("reason") or "")
        return None

    @app.get("/api/positions")
    def positions():
        supplied = request.headers.get("X-API-Key", "")
        if not app.config["PUBLIC_DEMO"] and not hmac.compare_digest(supplied.encode(), app.config["TRACKER_API_KEY"].encode()):
            return jsonify(error="Unauthorized"), 401
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            rows = db.execute("SELECT id, received_at, payload FROM readings ORDER BY id DESC LIMIT 5000").fetchall()
        points = []
        motion = []
        for row_id, received_at, raw in reversed(rows):
            payload = json.loads(raw)
            observed_at = sample_time(payload, received_at)
            imu = payload.get("imu")
            if isinstance(imu, dict):
                values = {name: value for name in ("rms_movement", "peak_magnitude")
                          if type(value := imu.get(name)) in (int, float)
                          and math.isfinite(value) and value >= 0}
                if values:
                    motion.append(dict(id=row_id, received_at=observed_at, uploaded_at=received_at,
                                       device_id=str(payload.get("device_id", "unknown")), **values))
            point = gps_point(row_id, received_at, payload)
            if point is not None:
                points.append(point)
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            devices = db.execute("""SELECT d.device_id, d.last_seen, d.gps_fix,
                d.uptime_ms, t.payload FROM devices d LEFT JOIN device_telemetry t
                ON t.device_id=d.device_id ORDER BY d.device_id""").fetchall()
            configs = dict(db.execute("SELECT device_id, interval_ms FROM device_config").fetchall())
        points.sort(key=lambda p: (p["received_at"], p["id"]))
        motion.sort(key=lambda p: (p["received_at"], p["id"]))
        filtered_points = filter_route(points)
        latest_accepted = {}
        for p in filtered_points:
            latest_accepted[p["device_id"]] = p
        latest_known_by_dev = {}
        for p in points:
            latest_known_by_dev[p["device_id"]] = dict(
                id=p["id"], latitude=p["latitude"], longitude=p["longitude"],
                received_at=p["received_at"],
            )
        now = datetime.now(timezone.utc)
        device_status, weak_positions = [], []
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            for device, seen, fix, uptime, raw in devices:
                telemetry = json.loads(raw) if raw else {}
                signal, approximate = gps_signal(telemetry, seen)
                if approximate is None:
                    latest_fix = gps_point(-1, seen, telemetry)
                    accepted = latest_accepted.get(device)
                    if latest_fix is not None and (accepted is None or distance_m(accepted, latest_fix) > 100):
                        approximate = dict(latest_fix, weak_signal=True,
                                           signal_reason=signal.get("reason") or "Pending route confirmation")
                last_known = latest_known_by_dev.get(device) or find_last_known_fix(db, device)
                device_status.append(dict(device_id=device, last_seen=seen, gps_fix=bool(fix),
                                          uptime_ms=uptime, telemetry=telemetry, gps_signal=signal,
                                          last_known_position=last_known,
                                          transmit_interval_ms=int(configs[device]) if device in configs else 60000,
                                          online=(now-datetime.fromisoformat(seen)).total_seconds()<contact_window(raw)))
                if approximate is not None:
                    weak_positions.append(approximate)
        signal_track = build_signal_track(list(reversed(rows)))
        response = jsonify(points=filtered_points, motion=motion, devices=device_status,
                           weak_positions=weak_positions, signal_track=signal_track)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/api/device-config", methods=["GET", "POST"])
    def device_config():
        supplied = request.headers.get("X-API-Key", "")
        if not app.config["PUBLIC_DEMO"] and not hmac.compare_digest(supplied.encode(), app.config["TRACKER_API_KEY"].encode()):
            return jsonify(error="Unauthorized"), 401
        if request.method == "POST":
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return jsonify(error="Body must be a JSON object"), 400
            device = data.get("device_id", "")
            interval_ms = data.get("interval_ms")
            if not isinstance(device, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", device):
                return jsonify(error="Invalid device_id"), 400
            if type(interval_ms) is not int or not 100 <= interval_ms <= 60000:
                return jsonify(error="interval_ms must be an integer between 100 and 60000"), 400
            updated_at = datetime.now(timezone.utc).isoformat()
            with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
                db.execute("""INSERT INTO device_config VALUES (?, ?, ?)
                    ON CONFLICT(device_id) DO UPDATE SET interval_ms=excluded.interval_ms,
                    updated_at=excluded.updated_at""", (device, interval_ms, updated_at))
            bridge = app.extensions.get("mqtt_bridge")
            pushed = bool(bridge and bridge.publish_config(device, interval_ms))
            return jsonify(device_id=device, interval_ms=interval_ms, updated_at=updated_at, mqtt_pushed=pushed)
        device = request.args.get("device_id", "")
        if device:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", device):
                return jsonify(error="Invalid device_id"), 400
            return jsonify(device_id=device, interval_ms=device_interval_ms(device), min_ms=100, max_ms=60000)
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            rows = db.execute("SELECT device_id, interval_ms, updated_at FROM device_config ORDER BY device_id").fetchall()
        return jsonify(configs={d: {"interval_ms": int(ms), "updated_at": ts} for d, ms, ts in rows}, min_ms=100, max_ms=60000)

    @app.get("/api/live-feed")
    def live_feed():
        supplied = request.headers.get("X-API-Key", "")
        if not app.config["PUBLIC_DEMO"] and not hmac.compare_digest(supplied.encode(), app.config["TRACKER_API_KEY"].encode()):
            return jsonify(error="Unauthorized"), 401
        try:
            since_id = max(0, int(request.args.get("since_id", "0")))
            limit = max(1, min(100, int(request.args.get("limit", "40"))))
        except ValueError:
            return jsonify(error="since_id and limit must be integers"), 400
        device_filter = request.args.get("device_id", "").strip()
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            if device_filter:
                rows = db.execute(
                    """SELECT id, received_at, payload FROM readings
                       WHERE id > ? AND CASE WHEN json_valid(payload) THEN json_extract(payload,'$.device_id') END = ?
                       ORDER BY id DESC LIMIT ?""",
                    (since_id, device_filter, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT id, received_at, payload FROM readings WHERE id > ? ORDER BY id DESC LIMIT ?",
                    (since_id, limit),
                ).fetchall()
            batch_rows = db.execute(
                "SELECT device_id, batch_id, received_at, record_count FROM batches ORDER BY received_at DESC LIMIT 8"
            ).fetchall()
            configs = dict(db.execute("SELECT device_id, interval_ms FROM device_config").fetchall())
        events = []
        latest_id = since_id
        for row_id, received_at, raw in reversed(rows):
            latest_id = max(latest_id, row_id)
            try:
                payload = json.loads(raw)
                if not isinstance(payload, dict):
                    payload = {}
            except ValueError:
                payload = {}
            sampled_at = sample_time(payload, received_at)
            try:
                latency_s = round((datetime.fromisoformat(received_at) - datetime.fromisoformat(sampled_at)).total_seconds(), 2)
            except ValueError:
                latency_s = None
            sig, _ = gps_signal(payload, received_at)
            events.append(dict(
                id=row_id,
                received_at=received_at,
                sampled_at=sampled_at,
                latency_s=latency_s,
                device_id=str(payload.get("device_id", "unknown")),
                payload_bytes=len(raw.encode("utf-8")),
                gps=payload.get("gps") if isinstance(payload.get("gps"), dict) else None,
                gps_signal=sig,
                imu=payload.get("imu") if isinstance(payload.get("imu"), dict) else None,
                report_interval_s=payload.get("report_interval_s"),
                payload=payload,
            ))
        bridge = app.extensions.get("mqtt_bridge")
        mqtt_status = bridge.status() if bridge else {"enabled": False, "connected": False, "last_received_at": None}
        batches = [dict(device_id=d, batch_id=b, received_at=t, record_count=c) for d, b, t, c in batch_rows]
        response = jsonify(
            server_time=datetime.now(timezone.utc).isoformat(),
            latest_id=latest_id,
            mqtt=mqtt_status,
            configs={d: int(ms) for d, ms in configs.items()},
            batches=batches,
            events=events,
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/route-history")
    def route_history():
        supplied = request.headers.get("X-API-Key", "")
        if not app.config["PUBLIC_DEMO"] and not hmac.compare_digest(supplied.encode(), app.config["TRACKER_API_KEY"].encode()):
            return jsonify(error="Unauthorized"), 401
        device = request.args.get("device_id", "")
        if not 1 <= len(device) <= 128:
            return jsonify(error="Choose a device"), 400
        try:
            start = datetime.fromisoformat(request.args.get("start", "").replace("Z", "+00:00"))
            end = datetime.fromisoformat(request.args.get("end", "").replace("Z", "+00:00"))
            if start.tzinfo is None or end.tzinfo is None or start > end:
                raise ValueError()
        except ValueError:
            return jsonify(error="Provide a valid start/end time with timezone"), 400
        start, end = start.astimezone(timezone.utc).isoformat(), end.astimezone(timezone.utc).isoformat()
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            rows = db.execute("""SELECT id, received_at, payload FROM readings
                WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.device_id') END = ?
                AND julianday(CASE WHEN json_valid(payload) THEN
                    COALESCE(json_extract(payload,'$.sampled_at'),received_at) ELSE received_at END)
                    BETWEEN julianday(?) AND julianday(?)
                ORDER BY julianday(CASE WHEN json_valid(payload) THEN
                    COALESCE(json_extract(payload,'$.sampled_at'),received_at) ELSE received_at END), id
                LIMIT 50001""", (device, start, end)).fetchall()
            latest = db.execute("""SELECT d.last_seen,t.payload FROM devices d
                LEFT JOIN device_telemetry t ON d.device_id=t.device_id WHERE d.device_id=?""", (device,)).fetchone()
            prior_pos = find_last_known_fix(db, device, before_iso=start)
        truncated = len(rows) > 50000
        points = []
        for row_id, received_at, raw in rows[:50000]:
            point = gps_point(row_id, received_at, json.loads(raw))
            if point is not None:
                points.append(point)
        signal_track = build_signal_track(rows[:50000])
        result = jsonify(device_id=device, start=start, end=end, points=filter_route(points),
                         signal_track=signal_track, prior_position=prior_pos,
                         truncated=truncated, sample_count=min(len(rows), 50000),
                         latest_sample_at=sample_time(json.loads(latest[1]),latest[0]) if latest and latest[1] else None,
                         last_contact_at=latest[0] if latest else None)
        result.headers["Cache-Control"] = "no-store"
        return result

    @app.get("/api/route-report")
    def route_report():
        supplied = request.headers.get("X-API-Key", "")
        if not app.config["PUBLIC_DEMO"] and not hmac.compare_digest(supplied.encode(), app.config["TRACKER_API_KEY"].encode()):
            return jsonify(error="Unauthorized"), 401
        device = request.args.get("device_id", "").strip()
        if not device:
            with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
                devs = [r[0] for r in db.execute("SELECT device_id FROM devices ORDER BY device_id").fetchall()]
            if len(devs) == 1:
                device = devs[0]
            else:
                return jsonify(error="Choose a device"), 400
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", device):
            return jsonify(error="Invalid device_id"), 400

        fmt = request.args.get("format", "html").strip().lower()
        if fmt not in ("html", "csv", "json"):
            return jsonify(error="format must be html, csv, or json"), 400

        start_arg = request.args.get("start", "").strip()
        end_arg = request.args.get("end", "").strip()
        window = request.args.get("window", "all").strip().lower()
        start_iso, end_iso = None, None
        if start_arg or end_arg:
            try:
                start_dt = datetime.fromisoformat(start_arg.replace("Z", "+00:00"))
                end_dt = datetime.fromisoformat(end_arg.replace("Z", "+00:00"))
                if start_dt.tzinfo is None or end_dt.tzinfo is None or start_dt > end_dt:
                    raise ValueError()
            except ValueError:
                return jsonify(error="Provide a valid start/end time with timezone"), 400
            start_iso = start_dt.astimezone(timezone.utc).isoformat()
            end_iso = end_dt.astimezone(timezone.utc).isoformat()
        elif window == "hour":
            now_utc = datetime.now(timezone.utc)
            start_iso = (now_utc - timedelta(hours=1)).isoformat()
            end_iso = now_utc.isoformat()
        elif window == "today":
            now_utc = datetime.now(timezone.utc)
            start_iso = now_utc.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
            end_iso = now_utc.isoformat()

        prior_pos = None
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            if start_iso and end_iso:
                rows = db.execute("""SELECT id, received_at, payload FROM readings
                    WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.device_id') END = ?
                    AND julianday(CASE WHEN json_valid(payload) THEN
                        COALESCE(json_extract(payload,'$.sampled_at'),received_at) ELSE received_at END)
                        BETWEEN julianday(?) AND julianday(?)
                    ORDER BY julianday(CASE WHEN json_valid(payload) THEN
                        COALESCE(json_extract(payload,'$.sampled_at'),received_at) ELSE received_at END), id
                    LIMIT 50001""", (device, start_iso, end_iso)).fetchall()
                prior_pos = find_last_known_fix(db, device, before_iso=start_iso)
            else:
                rows = db.execute("""SELECT id, received_at, payload FROM readings
                    WHERE CASE WHEN json_valid(payload) THEN json_extract(payload,'$.device_id') END = ?
                    ORDER BY julianday(CASE WHEN json_valid(payload) THEN
                        COALESCE(json_extract(payload,'$.sampled_at'),received_at) ELSE received_at END), id
                    LIMIT 50001""", (device,)).fetchall()

        truncated = len(rows) > 50000
        title = request.args.get("title", "").strip()[:120] or None
        prior_coord = (prior_pos["latitude"], prior_pos["longitude"]) if prior_pos else None
        report = build_route_report(rows[:50000], device, start_iso, end_iso, truncated=truncated, title=title, prior_coord=prior_coord)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        summary_hdr = (
            f"{report['summary']['total_samples']} readings "
            f"({report['summary']['counts']['good']} strong, "
            f"{report['summary']['counts']['weak']} weak, "
            f"{report['summary']['counts']['no_fix']} no fix)"
        )
        if fmt == "json":
            resp = jsonify(report)
            resp.headers["Cache-Control"] = "no-store"
            return resp
        if fmt == "csv":
            body = render_report_csv(report)
            return Response(
                body,
                mimetype="text/csv; charset=utf-8",
                headers={
                    "Content-Disposition": f'attachment; filename="tracker-report-{device}-{stamp}.csv"',
                    "X-Report-Summary": summary_hdr,
                    "Cache-Control": "no-store",
                },
            )
        body = render_report_html(report)
        return Response(
            body,
            mimetype="text/html; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="tracker-report-{device}-{stamp}.html"',
                "X-Report-Summary": summary_hdr,
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/tracker/batch")
    def receive_batch():
        supplied = request.headers.get("X-API-Key", "")
        if not hmac.compare_digest(supplied.encode(), app.config["TRACKER_API_KEY"].encode()):
            return jsonify(error="Unauthorized"), 401
        if request.mimetype != "application/octet-stream":
            return jsonify(error="Use application/octet-stream"), 415
        device = request.headers.get("X-Device-ID", "")
        batch_id = request.headers.get("X-Batch-ID", "")
        interval = request.headers.get("X-Report-Interval", "10800")
        if interval not in ("60", "180", "10800"):
            return jsonify(error="Unsupported reporting interval"), 400
        try:
            status, count = store_batch(app.config["DATABASE"], request.get_data(), device,
                                        batch_id, int(interval))
        except BatchError as error:
            return jsonify(error=str(error)), error.status
        headers = {"X-Transmit-Interval-Ms": str(device_interval_ms(device))}
        if status == 201:
            headers["X-Accepted-Records"] = str(count)
        return Response(status=status, headers=headers)

    @app.post("/api/tracker")
    def receive():
        supplied = request.headers.get("X-API-Key", "")
        if not hmac.compare_digest(supplied.encode(), app.config["TRACKER_API_KEY"].encode()):
            return jsonify(error="Unauthorized"), 401
        if not request.is_json:
            return jsonify(error="Use Content-Type: application/json"), 415
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not payload:
            return jsonify(error="Body must be a non-empty JSON object"), 400
        device = payload.get("device_id", "unknown")
        if not isinstance(device, str) or not 1 <= len(device) <= 128:
            return jsonify(error="device_id must be a string of 1 to 128 characters"), 400
        uptime = payload.get("uptime_ms")
        if uptime is not None and (type(uptime) is not int or not 0 <= uptime <= 2**32 - 1):
            return jsonify(error="uptime_ms must be an unsigned 32-bit integer"), 400
        gps = payload.get("gps")
        fix = payload.get("gps_fix", gps.get("fix", False) if isinstance(gps, dict)
                          else "latitude" in payload and "longitude" in payload)
        if type(fix) is not bool:
            return jsonify(error="gps_fix must be boolean"), 400
        received_at = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(app.config["DATABASE"], timeout=10) as db:
            db.execute("""INSERT INTO devices VALUES (?, ?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET last_seen=excluded.last_seen,
                gps_fix=excluded.gps_fix, uptime_ms=excluded.uptime_ms""",
                (device, received_at, int(fix), uptime))
            db.execute("""INSERT INTO device_telemetry VALUES (?, ?)
                ON CONFLICT(device_id) DO UPDATE SET payload=excluded.payload""",
                (device, json.dumps(payload)))
            reading_id = None
            if ("latitude" in payload and "longitude" in payload) or isinstance(gps, dict) or isinstance(payload.get("imu"), dict):
                cursor = db.execute(
                    "INSERT INTO readings (received_at, payload) VALUES (?, ?)",
                    (received_at, json.dumps(payload)),
                )
                reading_id = cursor.lastrowid
        interval_ms = device_interval_ms(device)
        response = jsonify(status="received", id=reading_id, received_at=received_at, interval_ms=interval_ms)
        response.headers["X-Transmit-Interval-Ms"] = str(interval_ms)
        return response, 201

    @app.errorhandler(413)
    def too_large(error):
        return jsonify(error="Payload exceeds 64 KiB"), 413

    from prepaid_balance import register_balance
    register_balance(app)

    if os.environ.get("MQTT_INGEST_ENABLED", "0") == "1" and not app.config.get("TESTING"):
        from mqtt_bridge import MQTTBridge
        bridge = MQTTBridge(app.config["DATABASE"], app.logger)
        app.extensions["mqtt_bridge"] = bridge
        bridge.start()

    return app
