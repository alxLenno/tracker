import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app
from batch_protocol import HEADER, RECORD
from mqtt_bridge import MQTTBridge


class MQTTBridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=self.tmp.name+'/db'
        create_app({'DATABASE':self.db,'TRACKER_API_KEY':'test','TESTING':True})
        self.bridge=MQTTBridge(self.db)
        self.calls=[]
        outer=self
        class Client:
            def publish(self,*args,**kwargs):
                with sqlite3.connect(outer.db) as db:
                    outer.assertEqual(db.execute('SELECT COUNT(*) FROM readings').fetchone()[0],1)
                outer.calls.append((args,kwargs))
            def subscribe(self,*args,**kwargs):outer.calls.append((args,kwargs))
        self.client=Client()
        epoch=int(datetime.now(timezone.utc).timestamp())-1
        raw=HEADER.pack(b'TRK1',1)+RECORD.pack(epoch,0,0,10,20,7,3,3,0)
        self.message=SimpleNamespace(topic='t/tracker-001/u/60/batch1',retain=False,payload=raw)

    def tearDown(self):self.tmp.cleanup()

    def test_commit_then_ack_and_retry_deduplication(self):
        self.bridge.on_message(self.client,None,self.message)
        self.bridge.on_message(self.client,None,self.message)
        self.assertEqual(len(self.calls),2)
        self.assertEqual(self.calls[0],(('t/tracker-001/a/batch1',b'ok'),{'qos':1,'retain':False}))
        self.assertIsNotNone(self.bridge.last_received_at)

    def test_three_minute_report_is_committed_with_correct_intervals(self):
        self.message.topic='t/tracker-001/u/180/batch1'
        self.bridge.on_message(self.client,None,self.message)
        self.assertEqual(len(self.calls),1)
        import json
        with sqlite3.connect(self.db) as db:
            payload=json.loads(db.execute('SELECT payload FROM readings').fetchone()[0])
        self.assertEqual(payload['report_interval_s'],180)
        self.assertEqual(payload['sample_interval_s'],180)

    def test_bad_topics_retained_and_malformed_payload_are_not_acked(self):
        for field,value in [('topic','t/other'),('retain',True),('payload',b'bad')]:
            invalid=SimpleNamespace(**{**vars(self.message),field:value})
            with self.assertLogs(self.bridge.logger,level='WARNING'):
                self.bridge.on_message(self.client,None,invalid)
        self.assertEqual(self.calls,[])

    def test_storage_failure_is_not_acked(self):
        with patch('mqtt_bridge.store_batch',side_effect=sqlite3.OperationalError('test failure')):
            with self.assertLogs(self.bridge.logger,level='ERROR'):
                self.bridge.on_message(self.client,None,self.message)
        self.assertEqual(self.calls,[])

    def test_connect_and_disconnect_status(self):
        self.bridge.on_connect(self.client,None,{},SimpleNamespace(is_failure=False),None)
        self.assertTrue(self.bridge.connected)
        self.assertEqual(self.calls[0],(('t/+/u/+/+',),{'qos':1}))
        with self.assertLogs(self.bridge.logger,level='WARNING'):
            self.bridge.on_disconnect(self.client,None,{},None,None)
        self.assertFalse(self.bridge.connected)

    def test_server_device_config_bounds_http_header_and_mqtt_push(self):
        app=create_app({'DATABASE':self.db,'TRACKER_API_KEY':'test','TESTING':True,'PUBLIC_DEMO':True})
        self.bridge.client=self.client
        self.bridge.connected=True
        app.extensions['mqtt_bridge']=self.bridge
        api=app.test_client()
        for bad in (199, 60001, '1000', 200.5):
            self.assertEqual(api.post('/api/device-config',json={'device_id':'tracker-001','interval_ms':bad}).status_code,400)
        # Seed one reading so mock client.publish assertion holds
        self.bridge.on_message(self.client,None,self.message)
        self.calls.clear()
        res=api.post('/api/device-config',json={'device_id':'tracker-001','interval_ms':200})
        self.assertEqual(res.status_code,200)
        self.assertEqual(res.get_json()['interval_ms'],200)
        self.assertTrue(res.get_json()['mqtt_pushed'])
        self.assertEqual(self.calls[-1],(('t/tracker-001/a/cfg',b'cfg:200'),{'qos':1,'retain':False}))
        post=api.post('/api/tracker',json={'device_id':'tracker-001','gps':{'fix':True,'latitude':-1.29,'longitude':36.72,'satellites':6,'hdop':1.5}},headers={'X-API-Key':'test'})
        self.assertEqual(post.status_code,201)
        self.assertEqual(post.headers.get('X-Transmit-Interval-Ms'),'200')
        self.assertEqual(post.get_json()['interval_ms'],200)
        pos=api.get('/api/positions').get_json()
        self.assertEqual(pos['devices'][0]['transmit_interval_ms'],200)

    def test_subsecond_same_epoch_records_decode(self):
        epoch=int(datetime.now(timezone.utc).timestamp())-1
        raw=HEADER.pack(b'TRK1',2)+RECORD.pack(epoch,0,0,10,20,7,3,3,0)+RECORD.pack(epoch,10,10,10,20,7,3,3,0)
        msg=SimpleNamespace(topic='t/tracker-001/u/60/batch-subsec',retain=False,payload=raw)
        self.bridge.on_message(SimpleNamespace(publish=lambda *a,**k:self.calls.append((a,k))),None,msg)
        self.assertEqual(self.calls[-1],(('t/tracker-001/a/batch-subsec',b'ok'),{'qos':1,'retain':False}))

    def test_live_feed_endpoint_cursors_filters_and_serves_asset(self):
        app=create_app({'DATABASE':self.db,'TRACKER_API_KEY':'test','TESTING':True,'PUBLIC_DEMO':True})
        api=app.test_client()
        with api.get('/static/live_stream.js') as asset:
            self.assertEqual(asset.status_code,200)
        api.post('/api/tracker',json={'device_id':'tracker-001','gps':{'fix':True,'latitude':-1.26,'longitude':36.81,'satellites':6,'hdop':1.5}},headers={'X-API-Key':'test'})
        api.post('/api/tracker',json={'device_id':'tracker-002','gps':{'fix':False}},headers={'X-API-Key':'test'})
        first=api.get('/api/live-feed').get_json()
        self.assertEqual(len(first['events']),2)
        self.assertGreater(first['latest_id'],0)
        empty=api.get(f"/api/live-feed?since_id={first['latest_id']}").get_json()
        self.assertEqual(empty['events'],[])
        filtered=api.get('/api/live-feed?device_id=tracker-001').get_json()
        self.assertEqual([e['device_id'] for e in filtered['events']],['tracker-001'])
        self.assertEqual(filtered['events'][0]['gps_signal']['status'],'good')
