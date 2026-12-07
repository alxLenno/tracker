import json
import sqlite3
import struct
import tempfile
import unittest
from datetime import datetime, timezone

from app import create_app
from batch_protocol import HEADER, RECORD


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.db = self.folder.name + '/tracker.db'
        self.client = create_app({'TESTING': True, 'DATABASE': self.db,
                                  'TRACKER_API_KEY': 'key'}).test_client()
        self.headers = {'X-API-Key': 'key', 'X-Device-ID': 'tracker-001', 'X-Batch-ID': 'boot1-1',
                        'Content-Type': 'application/octet-stream'}
        self.epoch = int(datetime.now(timezone.utc).timestamp()) - 3600

    def tearDown(self):
        self.folder.cleanup()

    def batch(self, count=2):
        return HEADER.pack(b'TRK1', count) + b''.join(
            RECORD.pack(self.epoch+i*60, -1265000, 36811000, 10, 23, 7, 5, 3, 0)
            for i in range(count))

    def test_decode_store_sample_times_and_duplicate_ack(self):
        raw = self.batch()
        self.assertEqual(len(raw), 46)
        response = self.client.post('/api/tracker/batch', data=raw, headers=self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.data, b'')
        self.assertEqual(self.client.post('/api/tracker/batch', data=raw, headers=self.headers).status_code, 204)
        with sqlite3.connect(self.db) as db:
            rows = db.execute('SELECT received_at,payload FROM readings ORDER BY id').fetchall()
            self.assertEqual(len(rows), 2)
            payload = json.loads(rows[0][1])
            self.assertEqual(payload['gps']['latitude'], -1.265)
            self.assertEqual(payload['imu']['rms_movement'], .005)
            self.assertEqual(datetime.fromisoformat(payload['sampled_at']).timestamp(), self.epoch)
            self.assertNotEqual(payload['sampled_at'], rows[0][0])
        data = self.client.get('/api/positions').get_json()
        self.assertEqual(data['points'][0]['received_at'], payload['sampled_at'])
        self.assertEqual(data['devices'][0]['telemetry']['report_interval_s'], 10800)

    def test_authentication_and_atomic_rejection(self):
        self.assertEqual(self.client.post('/api/tracker/batch', data=self.batch()).status_code, 401)
        raw = self.batch()[:-1]
        self.assertEqual(self.client.post('/api/tracker/batch', data=raw, headers=self.headers).status_code, 400)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM readings').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM batches').fetchone()[0], 0)

    def test_bad_coordinate_flags_timestamps_and_count(self):
        for record in [RECORD.pack(self.epoch, 91000000, 0, 0, 1, 4, 0, 1, 0),
                       RECORD.pack(self.epoch, 0, 0, 0, 1, 4, 0, 8, 0),
                       RECORD.pack(self.epoch+100000, 0, 0, 0, 1, 4, 0, 1, 0)]:
            self.assertEqual(self.client.post('/api/tracker/batch', data=HEADER.pack(b'TRK1', 1)+record,
                                             headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post('/api/tracker/batch', data=HEADER.pack(b'TRK1', 361),
                                         headers=self.headers).status_code, 400)

    def test_late_batch_does_not_replace_latest_telemetry(self):
        self.client.post('/api/tracker/batch', data=self.batch(), headers=self.headers)
        latest = self.client.get('/api/positions').get_json()['devices'][0]['telemetry']['sampled_at']
        self.epoch -= 600
        response = self.client.post('/api/tracker/batch', data=self.batch(),
                                    headers={**self.headers, 'X-Batch-ID': 'older'})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.client.get('/api/positions').get_json()['devices'][0]['telemetry']['sampled_at'], latest)

    def test_no_fix_and_missing_fields(self):
        raw = HEADER.pack(b'TRK1', 1) + RECORD.pack(self.epoch, 0, 0, 65535, 255, 0, 65535, 0, 0)
        self.assertEqual(self.client.post('/api/tracker/batch', data=raw, headers=self.headers).status_code, 201)
        data = self.client.get('/api/positions').get_json()
        self.assertEqual(data['points'], [])
        self.assertFalse(data['devices'][0]['gps_fix'])

    def test_batch_id_collision_is_rejected(self):
        self.client.post('/api/tracker/batch', data=self.batch(), headers=self.headers)
        self.assertEqual(self.client.post('/api/tracker/batch', data=self.batch(1), headers=self.headers).status_code, 409)

    def test_scheduled_status_does_not_expire_after_90_seconds(self):
        self.client.post('/api/tracker/batch', data=self.batch(), headers=self.headers)
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE devices SET last_seen=datetime('now','-30 minutes') || '+00:00'")
        self.assertTrue(self.client.get('/api/positions').get_json()['devices'][0]['online'])

    def test_estimated_clock_flag(self):
        raw = HEADER.pack(b'TRK1', 1)+RECORD.pack(self.epoch, 0, 0, 65535, 255, 0, 65535, 4, 0)
        self.assertEqual(self.client.post('/api/tracker/batch', data=raw, headers=self.headers).status_code, 201)
        self.assertTrue(self.client.get('/api/positions').get_json()['devices'][0]['telemetry']['clock_estimated'])

    def test_one_minute_reporting_metadata(self):
        self.assertEqual(self.client.post('/api/tracker/batch', data=self.batch(),
                         headers={**self.headers, 'X-Report-Interval': '60'}).status_code, 201)
        self.assertEqual(self.client.get('/api/positions').get_json()['devices'][0]['telemetry']['report_interval_s'], 60)
        self.assertEqual(self.client.post('/api/tracker/batch', data=self.batch(),
                         headers={**self.headers, 'X-Report-Interval': 'garbage'}).status_code, 400)
