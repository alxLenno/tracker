"""Atomic, transport-independent storage for HTTP and authenticated MQTT batches."""
import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone

from batch_protocol import decode_batch


class BatchError(ValueError):
    status = 400


class BatchConflict(BatchError):
    status = 409


def store_batch(database, raw, device, batch_id, interval=60, now=None):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', device) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', batch_id):
        raise BatchError('Invalid device or batch ID')
    if interval not in (60, 180, 10800):
        raise BatchError('Unsupported reporting interval')
    if len(raw) > 64*1024:
        raise BatchError('Batch too large')
    now = now or datetime.now(timezone.utc)
    try:
        payloads = decode_batch(raw, device, now, report_interval_s=interval)
    except ValueError as error:
        raise BatchError(str(error)) from error
    digest = hashlib.sha256(raw).hexdigest()
    received_at = now.isoformat()
    with sqlite3.connect(database, timeout=10) as db:
        cursor = db.execute('INSERT OR IGNORE INTO batches VALUES (?, ?, ?, ?, ?)',
                            (device, batch_id, received_at, len(payloads), digest))
        if not cursor.rowcount:
            saved = db.execute('SELECT digest FROM batches WHERE device_id=? AND batch_id=?', (device, batch_id)).fetchone()[0]
            if saved != digest:
                raise BatchConflict('Batch ID reused with different contents')
            return 204, len(payloads)
        db.executemany('INSERT INTO readings(received_at,payload) VALUES (?,?)',
                       [(received_at, json.dumps(p)) for p in payloads])
        latest = payloads[-1]
        existing = db.execute('SELECT payload FROM device_telemetry WHERE device_id=?', (device,)).fetchone()
        old = json.loads(existing[0]) if existing else {}
        old_time = old.get('sampled_at')
        if old_time is None:
            seen = db.execute('SELECT last_seen FROM devices WHERE device_id=?', (device,)).fetchone()
            old_time = seen[0] if seen else ''
        if latest['sampled_at'] >= old_time:
            db.execute('''INSERT INTO devices VALUES (?, ?, ?, NULL)
                ON CONFLICT(device_id) DO UPDATE SET last_seen=excluded.last_seen,
                gps_fix=excluded.gps_fix, uptime_ms=NULL''',
                (device, received_at, int(latest['gps']['fix'])))
            db.execute('''INSERT INTO device_telemetry VALUES (?, ?)
                ON CONFLICT(device_id) DO UPDATE SET payload=excluded.payload''',
                (device, json.dumps(latest)))
    return 201, len(payloads)
