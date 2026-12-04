import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from app import create_app


class RouteHistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = self.tmp.name+'/tracker.db'
        self.config = {'TESTING': True, 'DATABASE': self.db, 'TRACKER_API_KEY': 'test', 'PUBLIC_DEMO': False}
        self.client = create_app(self.config).test_client()
        self.headers = {'X-API-Key': 'test'}
        self.start = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def tearDown(self):
        self.tmp.cleanup()

    def add(self, time, device='a', quality=1, **extra):
        payload = {'device_id': device, 'sampled_at': time.isoformat(),
                   'gps': {'fix': True, 'latitude': 0, 'longitude': 0,
                           'speed_kmh': 10, 'hdop': quality}, **extra}
        with sqlite3.connect(self.db) as db:
            db.execute('INSERT INTO readings(received_at,payload) VALUES (?,?)',
                       ('2026-02-01T00:00:00+00:00', json.dumps(payload)))

    def read(self, start=None, end=None, device='a', headers=None):
        return self.client.get('/api/route-history', query_string={
            'device_id': device, 'start': (start or self.start).isoformat(),
            'end': (end or self.start+timedelta(hours=2)).isoformat()},
            headers=self.headers if headers is None else headers)

    def test_sample_time_boundaries_device_isolation_and_quality(self):
        self.add(self.start-timedelta(seconds=1))
        self.add(self.start)
        self.add(self.start+timedelta(minutes=10), quality=9)
        self.add(self.start+timedelta(minutes=20), device='b')
        self.add(self.start+timedelta(hours=2))
        self.add(self.start+timedelta(hours=2, seconds=1))
        data = self.read().get_json()
        self.assertEqual(data['sample_count'], 3)
        self.assertEqual(len(data['points']), 2)
        self.assertEqual(data['points'][0]['received_at'], self.start.isoformat())
        self.assertFalse(data['truncated'])
        self.assertEqual(self.read(device="a' OR 1=1 --").get_json()['points'], [])

    def test_late_upload_fills_an_already_stopped_window(self):
        self.assertEqual(self.read().get_json()['points'], [])
        self.add(self.start+timedelta(minutes=10))
        self.assertEqual(len(self.read().get_json()['points']), 1)

    def test_old_recording_is_not_limited_to_live_5000(self):
        self.add(self.start)
        with sqlite3.connect(self.db) as db:
            db.executemany('INSERT INTO readings(received_at,payload) VALUES (?,?)', [
                ('2026-02-01T00:00:00+00:00', json.dumps({'device_id': 'b'}))]*5001)
        self.assertEqual(len(self.read().get_json()['points']), 1)

    def test_private_access_and_bad_times(self):
        self.assertEqual(self.read(headers={}).status_code, 401)
        for start, end in [('bad','bad'), ('2026-01-01','2026-01-02'),
                           ('2026-02-01T00:00:00Z','2026-01-01T00:00:00Z')]:
            self.assertEqual(self.client.get('/api/route-history', query_string={
                'device_id': 'a', 'start': start, 'end': end}, headers=self.headers).status_code, 400)
        public = create_app({**self.config, 'PUBLIC_DEMO': True}).test_client()
        self.assertEqual(public.get('/api/route-history', query_string={
            'device_id': 'a', 'start': self.start.isoformat(), 'end': self.start.isoformat()}).status_code, 200)

    def test_nan_legacy_payload_does_not_break_history_index(self):
        with sqlite3.connect(self.db) as db:
            db.execute('INSERT INTO readings(received_at,payload) VALUES (?,?)',
                       (self.start.isoformat(), '{"device_id":"a","temperature":NaN}'))
        self.assertEqual(self.read().status_code, 200)
