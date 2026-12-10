"""Persistent authenticated MQTT subscriber; acknowledge only committed batches."""
import logging
import json
import base64
import os
import re
import sqlite3
import ssl
from datetime import datetime, timezone

from batch_ingest import BatchError, store_batch
from prepaid_balance import store_result, pending_check

TOPIC = re.compile(r't/([A-Za-z0-9_-]{1,128})/u/(60|180|10800)/([A-Za-z0-9_-]{1,80})')


class MQTTBridge:
    def __init__(self, database, logger=None):
        self.database = database
        self.logger = logger or logging.getLogger(__name__)
        self.connected = False
        self.last_received_at = None
        self.client = None

    def on_connect(self, client, userdata, flags, reason_code, properties):
        self.connected = not reason_code.is_failure
        if self.connected:
            client.subscribe('t/+/u/+/+', qos=1)
            client.subscribe('t/+/b/+', qos=1)
            self.logger.info('MQTT subscriber connected')
        else:
            self.logger.warning('MQTT subscriber connection rejected: %s', reason_code)

    def on_connect_fail(self, client, userdata):
        self.connected = False
        self.logger.warning('MQTT TCP/TLS connection failed; retrying automatically')

    def on_disconnect(self, client, userdata, disconnect_flags, reason_code, properties):
        self.connected = False
        self.logger.warning('MQTT subscriber disconnected; reconnecting automatically')

    def on_message(self, client, userdata, message):
        balance = re.fullmatch(r't/([A-Za-z0-9_-]{1,128})/b/([a-f0-9]{32})', message.topic)
        if balance:
            if message.retain:
                return
            device, rid = balance.groups()
            try:
                store_result(self.database, device, rid, message.payload)
            except (ValueError, UnicodeError, sqlite3.Error):
                self.logger.warning('Balance result rejected; no acknowledgement sent')
                return
            client.publish('t/'+device+'/a/bal-'+rid, b'ok', qos=1, retain=False)
            return
        match = TOPIC.fullmatch(message.topic)
        if match is None or message.retain:
            self.logger.warning('MQTT message ignored: unexpected topic or retained payload')
            return
        device, interval, batch_id = match.groups()
        try:
            store_batch(self.database, message.payload, device, batch_id, int(interval))
        except BatchError as error:
            self.logger.warning('MQTT batch rejected: %s', error)
            return
        except Exception:
            self.logger.exception('MQTT storage failed; no application acknowledgement sent')
            return
        self.last_received_at = datetime.now(timezone.utc).isoformat()
        client.publish('t/'+device+'/a/'+batch_id, b'ok', qos=1, retain=False)
        self._push_pending_balance(client, device)
        interval_ms = self._configured_interval_ms(device)
        if interval_ms is not None:
            client.publish('t/'+device+'/a/cfg', f'cfg:{interval_ms}'.encode('ascii'), qos=1, retain=False)

    def _push_pending_balance(self, client, device):
        rid = pending_check(self.database, device)
        if rid:
            client.publish('t/'+device+'/a/balance', ('bal:'+rid).encode('ascii'), qos=1, retain=False)

    def publish_balance_check(self, device, request_id):
        if not self.client or not self.connected:
            return False
        info = self.client.publish('t/'+device+'/a/balance', ('bal:'+request_id).encode('ascii'), qos=1, retain=False)
        return getattr(info, 'rc', 0) == 0

    def _configured_interval_ms(self, device):
        try:
            with sqlite3.connect(self.database, timeout=5) as db:
                row = db.execute('SELECT interval_ms FROM device_config WHERE device_id=?', (device,)).fetchone()
            return int(row[0]) if row else None
        except sqlite3.Error:
            return None

    def publish_config(self, device, interval_ms):
        if not self.client or not self.connected:
            return False
        self.client.publish('t/'+device+'/a/cfg', f'cfg:{int(interval_ms)}'.encode('ascii'), qos=1, retain=False)
        return True

    def start(self):
        import paho.mqtt.client as mqtt
        packed = os.environ.get('MQTT_CONNECTION_B64')
        config = json.loads(base64.b64decode(packed)) if packed else {}
        host = config.get('host') or os.environ.get('MQTT_HOST', '')
        username = config.get('username') or os.environ.get('MQTT_USERNAME', '')
        password = config.get('password') or os.environ.get('MQTT_PASSWORD', '')
        if not host or not username or not password:
            raise RuntimeError('MQTT host and authenticated credentials are required')
        port = int(config.get('port') or os.environ.get('MQTT_PORT', '8883'))
        context = ssl.create_default_context(cadata=config.get('ca_pem') or os.environ.get('MQTT_CA_PEM') or None)
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                  client_id=os.environ.get('MQTT_CLIENT_ID', 'tracker-backend'),
                                  clean_session=False, protocol=mqtt.MQTTv311)
        self.client.username_pw_set(username, password)
        self.client.tls_set_context(context)
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)
        self.client.max_queued_messages_set(100)
        self.client.enable_logger(self.logger)
        self.client.on_connect = self.on_connect
        self.client.on_connect_fail = self.on_connect_fail
        self.client.on_disconnect = self.on_disconnect
        self.client.on_message = self.on_message
        self.client.connect_async(host, port, keepalive=180)
        self.client.loop_start()

    def status(self):
        return dict(enabled=True, connected=self.connected, last_received_at=self.last_received_at)
