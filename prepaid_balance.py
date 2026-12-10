"""Read-only prepaid queries: operator replies, never inferred zero balances."""
import json
import re
import sqlite3
import uuid
import hmac
from datetime import datetime, timezone, timedelta
from flask import request, jsonify

DEVICE = re.compile(r'[A-Za-z0-9_-]{1,128}')
REQUEST = re.compile(r'[a-f0-9]{32}')
GSM = '@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ !"#¤%&\'()*+,-./0123456789:;<=>?¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà'
EXT = {10:'\f',20:'^',40:'{',41:'}',47:'\\',60:'[',61:'~',62:']',64:'|',101:'€'}


def decode_reply(raw, dcs):
    data = bytes.fromhex(raw)
    if dcs == 72:
        return data.decode('utf-16-be')
    if dcs == 15:
        bits = int.from_bytes(data, 'little')
        codes = [(bits >> (7*i)) & 127 for i in range(len(data)*8//7)]
    elif dcs == 4:
        codes = list(data)
    else:
        raise ValueError('Unsupported USSD encoding')
    result, escaped = [], False
    for n in codes:
        if escaped:
            result.append(EXT.get(n, '�')); escaped = False
        elif n == 27:
            escaped = True
        else:
            result.append(GSM[n] if n < len(GSM) else '�')
    return ''.join(result).rstrip('\r\x00')


def normalize_result(raw):
    if not isinstance(raw, dict) or raw.get('provider') not in ('Safaricom', 'unsupported', 'unknown'):
        raise ValueError('Invalid provider')
    result = {'provider': raw['provider']}
    allowed = ('response', 'timeout', 'command_failed', 'no_response', 'unsupported_provider', 'network_unavailable')
    for kind in ('airtime', 'data'):
        value = raw.get(kind)
        if not isinstance(value, dict) or value.get('status') not in allowed:
            raise ValueError('Invalid balance status')
        item = {'status': value['status'], 'confirmed': False, 'text': '', 'amounts': []}
        if value['status'] == 'response':
            text = value.get('hex', '')
            if not isinstance(text, str) or len(text) > 2400 or len(text)%2 or not re.fullmatch('[0-9A-Fa-f]*', text):
                raise ValueError('Invalid encoded response')
            if type(value.get('dcs')) is not int or type(value.get('session')) is not int:
                raise ValueError('Invalid response metadata')
            try:
                if value.get('encoding', 'hex') == 'modem-text':
                    reply = bytes.fromhex(text).decode('utf-8', errors='replace')
                elif value.get('encoding', 'hex') == 'hex':
                    reply = decode_reply(text, value['dcs'])
                else:
                    raise ValueError('Unsupported encoding')
            except (ValueError, UnicodeError):
                item['status'] = 'unsupported_encoding'
                result[kind] = item
                continue
            # Do not expose phone/account numbers in the public demo.
            reply = re.sub(r'(?<!\d)(?:\+?254|0)[17]\d{8}(?!\d)', '[number]', reply)
            item['text'] = reply[:1600]
            if value['session'] == 1:
                item['status'] = 'interaction_required'
            elif value['session'] not in (0, 2):
                item['status'] = 'network_error'
            elif re.search(r'\bbalance\b|\bremaining\b|no (?:active )?data bundles?', reply, re.I):
                balance_text = re.split(r'\b(?:buy|purchase|offers?|dial)\b', reply, maxsplit=1, flags=re.I)[0]
                menu = bool(re.search(r'(?m)^\s*\d+[.)]\s', balance_text))
                if menu:
                    item['status'] = 'interaction_required'
                    result[kind] = item
                    continue
                if kind == 'data':
                    # Preserve buckets; do not sum base/promotional/expired allowances.
                    item['amounts'] = [{'value': float(n.replace(',', '')), 'unit': unit.upper()}
                                       for n, unit in re.findall(r'(\d[\d,]*(?:\.\d+)?)\s*(GB|MB|KB|bytes?)\b', balance_text, re.I) if len(n)<16]
                    item['confirmed'] = bool(item['amounts']) or bool(re.search(r'no (?:active )?data bundles?', reply, re.I))
                    item['no_active_bundle'] = bool(re.search(r'no (?:active )?data bundles?', balance_text, re.I))
                    if item['no_active_bundle']:
                        item['amounts'] = []
                else:
                    amounts = re.findall(r'(?:KSHS?\.?|KES)\s*([\d,]+(?:\.\d+)?)', balance_text, re.I)
                    item['amounts'] = [{'value': float(n.replace(',', '')), 'unit': 'KES'} for n in amounts if len(n)<16]
                    item['confirmed'] = bool(amounts)
                item['status'] = 'confirmed' if item['confirmed'] else 'unparsed_response'
            else:
                item['status'] = 'unparsed_response'
        result[kind] = item
    return result


def init_balance_db(database):
    with sqlite3.connect(database) as db:
        db.execute('''CREATE TABLE IF NOT EXISTS balance_checks (
            request_id TEXT PRIMARY KEY, device_id TEXT NOT NULL,
            requested_at TEXT NOT NULL, received_at TEXT, payload TEXT)''')
        db.execute('CREATE INDEX IF NOT EXISTS balance_device ON balance_checks(device_id, requested_at)')


def pending_check(database, device):
    cutoff = (datetime.now(timezone.utc)-timedelta(minutes=2)).isoformat()
    with sqlite3.connect(database, timeout=5) as db:
        row = db.execute('''SELECT request_id FROM balance_checks WHERE device_id=?
            AND received_at IS NULL AND requested_at>? ORDER BY requested_at DESC LIMIT 1''', (device, cutoff)).fetchone()
    return row[0] if row else None


def store_result(database, device, request_id, payload):
    if not REQUEST.fullmatch(request_id) or len(payload)>8192:
        raise ValueError('Invalid balance result')
    result = normalize_result(json.loads(payload))
    with sqlite3.connect(database, timeout=10) as db:
        row = db.execute('SELECT device_id FROM balance_checks WHERE request_id=?', (request_id,)).fetchone()
        if not row or row[0] != device:
            raise ValueError('Unrequested balance result')
        db.execute('''UPDATE balance_checks SET received_at=COALESCE(received_at,?), payload=COALESCE(payload,?)
            WHERE request_id=?''', (datetime.now(timezone.utc).isoformat(), json.dumps(result), request_id))


def register_balance(app):
    init_balance_db(app.config['DATABASE'])

    @app.route('/api/balance', methods=['GET', 'POST'])
    def balance():
        if not app.config['PUBLIC_DEMO'] and not hmac.compare_digest(request.headers.get('X-API-Key','').encode(), app.config['TRACKER_API_KEY'].encode()):
            return jsonify(error='Unauthorized'),401
        data = request.get_json(silent=True) if request.method == 'POST' else request.args
        if not isinstance(data, dict) and request.method == 'POST':
            return jsonify(error='Body must be a JSON object'),400
        device = data.get('device_id','')
        if not isinstance(device,str) or (device and not DEVICE.fullmatch(device)):
            return jsonify(error='Invalid device_id'),400
        with sqlite3.connect(app.config['DATABASE'],timeout=10) as db:
            if not device:
                devices=db.execute('SELECT device_id FROM devices LIMIT 2').fetchall()
                if len(devices)!=1:return jsonify(error='Select one device'),400
                device=devices[0][0]
            if not db.execute('SELECT 1 FROM devices WHERE device_id=?',(device,)).fetchone():
                return jsonify(error='Unknown device'),404
            rows=db.execute('''SELECT request_id,requested_at,received_at,payload FROM balance_checks
                WHERE device_id=? ORDER BY requested_at DESC LIMIT 20''',(device,)).fetchall()
            confirmed=db.execute('''SELECT request_id,requested_at,received_at,payload FROM balance_checks
                WHERE device_id=? AND json_valid(payload) AND
                (json_extract(payload,'$.data.confirmed')=1 OR json_extract(payload,'$.airtime.confirmed')=1)
                ORDER BY requested_at DESC LIMIT 1''',(device,)).fetchone()
            now=datetime.now(timezone.utc)
            if request.method=='POST':
                db.execute('BEGIN IMMEDIATE')
                latest=db.execute('SELECT requested_at FROM balance_checks WHERE device_id=? ORDER BY requested_at DESC LIMIT 1',(device,)).fetchone()
                if latest and (now-datetime.fromisoformat(latest[0])).total_seconds()<60:
                    return jsonify(error='Please wait 60 seconds between checks'),429
                rid=uuid.uuid4().hex
                db.execute('INSERT INTO balance_checks VALUES (?,?,?,NULL,NULL)',(rid,device,now.isoformat()))
                db.commit()
                bridge=app.extensions.get('mqtt_bridge')
                pushed=bool(bridge and bridge.publish_balance_check(device,rid))
                return jsonify(device_id=device,request_id=rid,status='requested',mqtt_pushed=pushed),202
        def view(row):
            rid,started,received,payload=row
            return dict(request_id=rid,requested_at=started,received_at=received,
                        status='received' if received else 'timeout' if (now-datetime.fromisoformat(started)).total_seconds()>120 else 'requested',
                        result=json.loads(payload) if payload else None)
        latest=view(rows[0]) if rows else None
        previous=view(confirmed) if confirmed else None
        return jsonify(device_id=device,latest=latest,last_confirmed=previous)
