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


def _parse_reply_fields(kind, reply):
    """Extract confirmed amounts and metadata (expiry, tariff, buckets) from decoded USSD/SMS text."""
    item = {'confirmed': False, 'amounts': [], 'expiry': None, 'tariff': None, 'buckets': []}
    no_bundle_re = re.compile(
        r'\b(?:no\s+(?:active\s+)?(?:data\s+)?bundles?|do(?:n\'t|\s+not)\s+have\s+(?:any\s+|an?\s+)?(?:active\s+)?(?:data\s+)?bundles?|currently\s+have\s+no\s+(?:active\s+)?(?:data\s+)?bundles?)\b',
        re.I,
    )
    balance_text = re.split(r'\b(?:buy|purchase|offers?|dial)\b', reply, maxsplit=1, flags=re.I)[0]
    if re.search(r'(?m)^\s*\d+[.)]\s', balance_text):
        item['status'] = 'interaction_required'
        return item

    # Detect operator "You will receive SMS shortly" notice when the follow-up SMS did not arrive.
    if kind == 'data' and re.search(r'\breceive\s+(?:an?\s+)?sms\s+shortly\b', balance_text, re.I) and not re.search(r'\d\s*(?:GB|MB|KB)\b', balance_text, re.I) and not no_bundle_re.search(balance_text):
        item['status'] = 'sms_not_received'
        return item

    has_balance_context = bool(
        re.search(r'\b(?:balance|bal|remaining|bundles?|data|prepaid\w*balance\w*|subaccount|active|valid|expir\w*|all[\s\-]?in[\s\-]?one|daily|weekly|monthly|you\s+have)\b', balance_text, re.I)
        or no_bundle_re.search(balance_text)
    )
    if not has_balance_context:
        item['status'] = 'unparsed_response'
        return item

    # Extract expiry & tariff metadata if present
    exp_match = (
        re.search(r'expir(?:e|y)\s*date\s*[:\-]\s*([^\.\n;]+)', balance_text, re.I)
        or re.search(r'\(\s*(NO\s+EXPIRY)\s*\)', balance_text, re.I)
        or re.search(r'\b(?:expires?|expiring\s+on|valid\s+(?:till|until|for))\s+([^\.\n;]+)', balance_text, re.I)
    )
    if exp_match:
        exp_val = exp_match.group(1).strip()
        item['expiry'] = 'No expiry' if exp_val.upper() == 'NO EXPIRY' else exp_val

    tariff_match = re.search(r'\btariff\s*[:\-]\s*([A-Za-z0-9][A-Za-z0-9 _\-]{0,40}?)(?:\s*\.|\n|;|$)', balance_text, re.I)
    if tariff_match:
        item['tariff'] = tariff_match.group(1).strip()

    if kind == 'data':
        # Preserve buckets; do not sum base/promotional/expired allowances.
        item['amounts'] = [{'value': float(n.replace(',', '')), 'unit': unit.upper()}
                           for n, unit in re.findall(r'(\d[\d,]*(?:\.\d+)?)\s*(GB|MB|KB|bytes?)\b', balance_text, re.I) if len(n) < 16]
        # Capture individual labeled lines (e.g. "Data Bundles: 147MB (NO EXPIRY)", "PrepaidBalanceSubaccount: 0KSh (NO EXPIRY)")
        for line in balance_text.splitlines():
            clean = line.strip()
            if not clean or re.match(r'^click\s+on\b|^https?://', clean, re.I):
                continue
            m = re.match(r'^([A-Za-z][A-Za-z0-9 _\-]{1,40})\s*:\s*(.+)$', clean)
            if m:
                raw_lbl, val = m.group(1).strip(), m.group(2).strip()
                label = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', raw_lbl)
                item['buckets'].append({'label': label, 'value': val})
        # Safaricom *544*44# omits the "Data Bundles:" line completely when no bundle is active,
        # returning only PrepaidBalanceSubaccount + the myaccount.safaricom.co.ke/account/usage footer.
        safaricom_empty_bundle = (
            not item['amounts']
            and bool(re.search(r'\bprepaid\w*balance\w*subaccount\b', balance_text, re.I))
            and not re.search(r'\bdata\s+bundles?\b', balance_text, re.I)
        )
        item['no_active_bundle'] = bool(no_bundle_re.search(balance_text)) or safaricom_empty_bundle
        item['confirmed'] = bool(item['amounts']) or item['no_active_bundle']
        if item['no_active_bundle']:
            item['amounts'] = []
    else:
        matches = re.findall(
            r'(?:(?:KSHS?\.?|KES)\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*(?:KSHS?\.?|KES)\b)',
            balance_text, re.I
        )
        nums = [a or b for a, b in matches if len(a or b) < 16]
        item['amounts'] = [{'value': float(n.replace(',', '')), 'unit': 'KES'} for n in nums]
        item['confirmed'] = bool(item['amounts'])

    item['status'] = 'confirmed' if item['confirmed'] else 'unparsed_response'
    return item


def _enrich_stored_result(res):
    """Re-apply parser to stored text replies so already-received replies show newly parsed fields."""
    if not isinstance(res, dict):
        return res
    out = dict(res)
    for kind in ('airtime', 'data'):
        val = out.get(kind)
        if not isinstance(val, dict):
            continue
        text = val.get('text') or ''
        if text and val.get('status') in ('confirmed', 'unparsed_response'):
            parsed = _parse_reply_fields(kind, text)
            merged = dict(val)
            merged.update(parsed)
            merged['text'] = text
            out[kind] = merged
    return out


def _normalize_diagnostics(raw_diag):
    """Validate optional modem & transport diagnostics reported by the ESP32/SIM800L."""
    if not isinstance(raw_diag, dict):
        return None
    out = {}
    def _int_range(key, lo, hi):
        v = raw_diag.get(key)
        if type(v) is int and lo <= v <= hi:
            out[key] = v
    _int_range('supply_mv', 1000, 10000)
    _int_range('csq', 0, 99)
    if 'csq' in out and 0 <= out['csq'] <= 31:
        out['rssi_dbm'] = -113 + 2 * out['csq']
        c = out['csq']
        if c >= 20:
            out['signal_label'], out['signal_bars'] = 'Excellent', 4
        elif c >= 15:
            out['signal_label'], out['signal_bars'] = 'Good', 3
        elif c >= 10:
            out['signal_label'], out['signal_bars'] = 'Fair', 2
        elif c >= 1:
            out['signal_label'], out['signal_bars'] = 'Weak', 1
        else:
            out['signal_label'], out['signal_bars'] = 'No signal', 0
    _int_range('uart_baud', 1200, 921600)
    _int_range('uart_rx', 0, 39)
    _int_range('uart_tx', 0, 39)
    _int_range('mqtt_session', 0, 10**9)
    _int_range('uptime_ms', 0, 2**32 - 1)
    _int_range('tx_bytes', 0, 2**32 - 1)
    _int_range('rx_bytes', 0, 2**32 - 1)
    _int_range('last_upload_ms', 0, 600000)
    _int_range('last_ack_age_s', 0, 2**32 - 1)
    for key in ('at_ok', 'gprs', 'mqtt_connected', 'cloud_ack'):
        if type(raw_diag.get(key)) is bool:
            out[key] = raw_diag[key]
    sim = raw_diag.get('sim_status')
    if sim in ('ready', 'pin_required', 'puk_required', 'missing_or_error', 'unknown'):
        out['sim_status'] = sim
    reg = raw_diag.get('reg_status')
    if reg in ('registered_home', 'registered_roaming', 'searching', 'denied', 'not_registered', 'unknown'):
        out['reg_status'] = reg
    op = raw_diag.get('operator')
    if isinstance(op, str) and op.strip():
        out['operator'] = op.strip()[:40]
    err = raw_diag.get('last_error')
    if isinstance(err, str) and err.strip():
        out['last_error'] = err.strip()[:120]
    return out or None


def _build_fault_stages(device_row, last_batch, mqtt_status, latest_balance, latest_diag_row, now):
    """Assemble the 7-stage fault isolation pipeline: Power -> UART -> SIM -> Cellular -> GPRS -> TLS/MQTT -> Cloud ACK."""
    seen_iso = device_row[0] if device_row else None
    raw_tel = device_row[1] if device_row else None
    interval_s = 0
    if raw_tel:
        try:
            iv = json.loads(raw_tel).get('report_interval_s', 0)
            if type(iv) is int:
                interval_s = min(10800, max(0, iv))
        except ValueError:
            pass
    online = False
    if seen_iso:
        try:
            online = (now - datetime.fromisoformat(seen_iso)).total_seconds() < (90 + interval_s)
        except ValueError:
            online = False

    diag_at = latest_diag_row[0] if latest_diag_row else None
    diag = latest_diag_row[1] if latest_diag_row else {}
    provider = (latest_balance or {}).get('result', {}) or {}
    prov_name = diag.get('operator') or (provider.get('provider') if provider.get('provider') not in (None, 'unknown') else None)
    bal_at = (latest_balance or {}).get('received_at')
    batch_at = last_batch[0] if last_batch else None
    batch_rec = last_batch[1] if last_batch else None
    last_known_only = not online

    # 1. Power (SIM800L supply voltage via AT+CBC)
    if 'supply_mv' in diag:
        mv = diag['supply_mv']
        v = mv / 1000.0
        p_state = 'err' if mv < 3500 else ('warn' if mv < 3750 or mv > 4400 else 'ok')
        p_detail = f'{v:.2f} V ({mv} mV) at SIM800L' + (' · low supply' if mv < 3750 else '')
    elif online:
        p_state = 'ok'
        p_detail = 'Powered · click Check balance now for AT+CBC voltage'
    else:
        p_state = 'unknown'
        p_detail = 'No supply reading yet'

    # 2. UART / Modem AT
    if 'at_ok' in diag:
        u_state = 'ok' if diag['at_ok'] else 'err'
        baud = f" @ {diag['uart_baud']} baud" if 'uart_baud' in diag else ''
        u_detail = f'AT responding{baud}' if diag['at_ok'] else 'Modem not responding to AT'
    elif online or seen_iso:
        u_state = 'ok' if online else 'warn'
        u_detail = 'Responding (verified by active uploads)' if online else 'Last known OK (tracker offline)'
    else:
        u_state = 'unknown'
        u_detail = 'Not observed yet'

    # 3. SIM card
    sim_labels = {
        'ready': ('ok', 'SIM ready'),
        'pin_required': ('err', 'SIM PIN required'),
        'puk_required': ('err', 'SIM PUK required'),
        'missing_or_error': ('err', 'SIM missing or error'),
    }
    if diag.get('sim_status') in sim_labels:
        s_state, s_detail = sim_labels[diag['sim_status']]
    elif prov_name or online:
        s_state = 'ok' if online else 'warn'
        s_detail = 'SIM ready (confirmed via carrier)' if online else 'Last known ready (offline)'
    else:
        s_state, s_detail = 'unknown', 'SIM status not reported yet'

    # 4. Cellular registration + signal strength
    reg_map = {
        'registered_home': ('ok', 'Registered (home)'),
        'registered_roaming': ('ok', 'Registered (roaming)'),
        'searching': ('warn', 'Searching for network'),
        'denied': ('err', 'Registration denied'),
        'not_registered': ('err', 'Not registered'),
    }
    sig_str = ''
    if 'rssi_dbm' in diag:
        lbl = diag.get('signal_label')
        if not lbl:
            c = diag.get('csq', 0)
            lbl = 'Excellent' if c >= 20 else 'Good' if c >= 15 else 'Fair' if c >= 10 else 'Weak' if c >= 1 else 'No signal'
        sig_str = f" · {lbl} ({diag['rssi_dbm']} dBm)"
    if diag.get('reg_status') in reg_map:
        c_state, reg_txt = reg_map[diag['reg_status']]
        c_detail = (f'{prov_name} · ' if prov_name else '') + reg_txt + sig_str
    elif prov_name or online:
        c_state = 'ok' if online else 'warn'
        c_detail = (f'{prov_name} · ' if prov_name else '') + ('Registered' if online else 'Last known registered') + sig_str
    else:
        c_state, c_detail = 'unknown', 'Cellular state unknown'

    # 5. Internet / GPRS
    if 'gprs' in diag:
        g_state = 'ok' if diag['gprs'] else 'err'
        g_detail = 'GPRS attached' if diag['gprs'] else 'GPRS detached / failed'
    elif online:
        g_state, g_detail = 'ok', 'GPRS active'
    elif seen_iso:
        g_state, g_detail = 'warn', 'Last known attached (currently offline)'
    else:
        g_state, g_detail = 'unknown', 'No GPRS session yet'

    # 6. TLS / MQTT
    mqtt_en = bool(mqtt_status.get('enabled'))
    mqtt_conn = bool(mqtt_status.get('connected'))
    if mqtt_en and not mqtt_conn:
        m_state, m_detail = 'err', 'Backend MQTT subscriber disconnected'
    elif online:
        sess = f" · Session #{diag['mqtt_session']}" if 'mqtt_session' in diag else ''
        m_state, m_detail = 'ok', ('Verified TLS/MQTT active' if mqtt_en else 'HTTPS TLS active') + sess
    elif seen_iso:
        m_state, m_detail = 'warn', 'Broker OK · waiting for tracker reconnect' if mqtt_conn else 'Tracker offline'
    else:
        m_state, m_detail = 'unknown', 'No transport session yet'

    # 7. Cloud Acknowledgement
    ack_at = batch_at or seen_iso
    if online and ack_at:
        a_state = 'ok'
        a_detail = f'Batch ACKed ({batch_rec} rec)' if batch_rec is not None else 'Upload acknowledged'
    elif ack_at:
        a_state = 'err'
        a_detail = 'Overdue · no recent cloud ACK'
    else:
        a_state, a_detail = 'unknown', 'No uploads acknowledged yet'

    modem_ts = diag_at or bal_at or seen_iso
    stages = [
        dict(id='power', label='Power', state=p_state, detail=p_detail, timestamp=diag_at, last_known=last_known_only),
        dict(id='uart', label='UART', state=u_state, detail=u_detail, timestamp=modem_ts, last_known=last_known_only),
        dict(id='sim', label='SIM', state=s_state, detail=s_detail, timestamp=modem_ts, last_known=last_known_only),
        dict(id='cellular', label='Cellular', state=c_state, detail=c_detail, timestamp=modem_ts, last_known=last_known_only),
        dict(id='gprs', label='Internet', state=g_state, detail=g_detail, timestamp=modem_ts, last_known=last_known_only),
        dict(id='mqtt', label='TLS / MQTT', state=m_state, detail=m_detail, timestamp=mqtt_status.get('last_received_at') or seen_iso, last_known=False),
        dict(id='cloud', label='Cloud ACK', state=a_state, detail=a_detail, timestamp=ack_at, last_known=False),
    ]
    return dict(
        online=online,
        last_known_only=last_known_only,
        last_seen=seen_iso,
        modem_reported_at=diag_at,
        modem=diag,
        stages=stages,
        capabilities=dict(
            supply_voltage='SIM800L AT+CBC (supply reaching modem; regulated rail does not measure battery %)',
            battery_percent='Requires battery-side voltage divider or fuel gauge + battery spec',
            tx_power_current='Requires external shunt monitor (e.g., INA226) for peak TX current & power',
        ),
    )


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
        if isinstance(value.get('sender'), str) and value['sender'].strip():
            item['sender'] = value['sender'].strip()[:40]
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
            else:
                item.update(_parse_reply_fields(kind, reply))
        result[kind] = item
    diag = _normalize_diagnostics(raw.get('diagnostics'))
    if diag is not None:
        result['diagnostics'] = diag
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
            device_row=db.execute('''SELECT d.last_seen, t.payload FROM devices d
                LEFT JOIN device_telemetry t ON t.device_id=d.device_id WHERE d.device_id=?''',(device,)).fetchone()
            last_batch=db.execute('''SELECT received_at, record_count FROM batches
                WHERE device_id=? ORDER BY received_at DESC LIMIT 1''',(device,)).fetchone()
            rows=db.execute('''SELECT request_id,requested_at,received_at,payload FROM balance_checks
                WHERE device_id=? ORDER BY requested_at DESC LIMIT 20''',(device,)).fetchall()
            confirmed=db.execute('''SELECT request_id,requested_at,received_at,payload FROM balance_checks
                WHERE device_id=? AND json_valid(payload) AND
                (json_extract(payload,'$.data.confirmed')=1 OR json_extract(payload,'$.airtime.confirmed')=1)
                ORDER BY requested_at DESC LIMIT 1''',(device,)).fetchone()
            diag_row=db.execute('''SELECT received_at, json_extract(payload,'$.diagnostics') FROM balance_checks
                WHERE device_id=? AND received_at IS NOT NULL AND json_valid(payload)
                AND json_extract(payload,'$.diagnostics') IS NOT NULL
                ORDER BY received_at DESC LIMIT 1''',(device,)).fetchone()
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
                        result=_enrich_stored_result(json.loads(payload)) if payload else None)
        latest=view(rows[0]) if rows else None
        previous=view(confirmed) if confirmed else None
        parsed_diag=(diag_row[0], json.loads(diag_row[1])) if (diag_row and diag_row[1]) else None
        bridge=app.extensions.get('mqtt_bridge')
        mqtt_status=bridge.status() if bridge else {'enabled':False,'connected':False,'last_received_at':None}
        diagnostics=_build_fault_stages(device_row, last_batch, mqtt_status, latest, parsed_diag, now)
        return jsonify(device_id=device,latest=latest,last_confirmed=previous,diagnostics=diagnostics)
