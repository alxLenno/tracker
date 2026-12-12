import json
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from datetime import datetime,timezone,timedelta
from app import create_app
from mqtt_bridge import MQTTBridge
from prepaid_balance import decode_reply,normalize_result,store_result


def encoded(text):
    return {'status':'response','session':0,'dcs':72,'hex':text.encode('utf-16-be').hex()}


def result(data='Your data balance is 45.5 MB. Expires tomorrow.'):
    return {'provider':'Safaricom','airtime':encoded('Your airtime balance is Ksh 12.50.'),'data':encoded(data)}


class BalanceTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=self.tmp.name+'/db'
        self.app=create_app({'TESTING':True,'DATABASE':self.db,'TRACKER_API_KEY':'test','PUBLIC_DEMO':True})
        self.client=self.app.test_client()
        with sqlite3.connect(self.db) as db:db.execute('INSERT INTO devices VALUES (?,?,0,NULL)',('tracker-001',datetime.now(timezone.utc).isoformat()))
    def tearDown(self):self.tmp.cleanup()
    def request(self):
        r=self.client.post('/api/balance',json={'device_id':'tracker-001'});self.assertEqual(r.status_code,202);return r.json['request_id']
    def test_real_zero_is_different_from_unknown_and_offers(self):
        x=normalize_result(result('Your data balance is 0 MB. Buy 1GB for Ksh 20.'))
        self.assertTrue(x['data']['confirmed']);self.assertEqual(x['data']['amounts'],[{'value':0.0,'unit':'MB'}])
        x=normalize_result(result('No active data bundles. Buy 2 GB now.'))
        self.assertTrue(x['data']['no_active_bundle']);self.assertEqual(x['data']['amounts'],[])
        x=normalize_result(result('Dear Customer, you do not have an active data bundle. Dial *544# to buy.'))
        self.assertTrue(x['data']['confirmed']);self.assertTrue(x['data']['no_active_bundle']);self.assertEqual(x['data']['amounts'],[])
        x=normalize_result(result('PrepaidBalanceSubaccount: 4KSh (NO EXPIRY)\nClick on https://myaccount.safaricom.co.ke/account/usage to view your data usage'))
        self.assertTrue(x['data']['confirmed']);self.assertTrue(x['data']['no_active_bundle']);self.assertEqual(x['data']['amounts'],[])
        self.assertEqual(x['data']['buckets'],[{'label':'Prepaid Balance Subaccount','value':'4KSh (NO EXPIRY)'}])
        x=normalize_result(result('You have 250.5 MB valid till 15-12-2026.'))
        self.assertTrue(x['data']['confirmed']);self.assertEqual(x['data']['amounts'],[{'value':250.5,'unit':'MB'}]);self.assertEqual(x['data']['expiry'],'15-12-2026')
        x=normalize_result(result('You will receive SMS shortly. Simply dial *544# to Buy or Okoa Data and Browse bila waas!!'))
        self.assertFalse(x['data']['confirmed']);self.assertEqual(x['data']['status'],'sms_not_received')
        x=normalize_result(result('Buy 2GB now. Dial 1 for balance.'))
        self.assertFalse(x['data']['confirmed'])
    def test_decode_gsm7_and_ucs2(self):
        text='Balance Ksh 12.50';n=sum(ord(c)<<(7*i) for i,c in enumerate(text));raw=n.to_bytes((len(text)*7+7)//8,'little')
        self.assertEqual(decode_reply(raw.hex(),15),text)
        self.assertEqual(decode_reply('004b00730068',72),'Ksh')
    def test_plain_modem_text_and_multiline_response(self):
        raw=result();text='Your data balance is 12 MB.\nExpires tomorrow.'
        raw['data']={'status':'response','session':0,'dcs':15,'encoding':'modem-text','hex':text.encode().hex()}
        parsed=normalize_result(raw)['data']
        self.assertTrue(parsed['confirmed']);self.assertEqual(parsed['amounts'][0]['value'],12)
        self.assertIn('\n',parsed['text'])

    def test_pending_cooldown_and_no_fabricated_balance(self):
        self.request();self.assertEqual(self.client.get('/api/balance').json['latest']['status'],'requested')
        self.assertIsNone(self.client.get('/api/balance').json['latest']['result'])
        self.assertEqual(self.client.post('/api/balance',json={'device_id':'tracker-001'}).status_code,429)
    def test_timeout_preserves_previous_confirmed_result(self):
        rid=self.request();store_result(self.db,'tracker-001',rid,json.dumps(result()))
        old=(datetime.now(timezone.utc)-timedelta(minutes=5)).isoformat()
        with sqlite3.connect(self.db) as db:db.execute('UPDATE balance_checks SET requested_at=?',(old,))
        self.request()
        with sqlite3.connect(self.db) as db:db.execute('UPDATE balance_checks SET requested_at=? WHERE received_at IS NULL',((datetime.now(timezone.utc)-timedelta(minutes=3)).isoformat(),))
        d=self.client.get('/api/balance').json
        self.assertEqual(d['latest']['status'],'timeout');self.assertEqual(d['last_confirmed']['request_id'],rid)
    def test_menu_is_not_a_balance_and_invalid_encoding_is_unknown(self):
        raw=result();raw['data']['session']=1
        self.assertEqual(normalize_result(raw)['data']['status'],'interaction_required')
        raw['data']=encoded('Your balance is 40 MB');raw['data']['dcs']=99
        self.assertEqual(normalize_result(raw)['data']['status'],'unsupported_encoding')
    def test_only_requested_device_reply_is_accepted_and_duplicates_are_safe(self):
        rid=self.request();wire=json.dumps(result()).encode()
        bridge=MQTTBridge(self.db);calls=[]
        c=SimpleNamespace(publish=lambda *a,**kw:calls.append(a))
        msg=SimpleNamespace(topic='t/tracker-001/b/'+rid,payload=wire,retain=False)
        bridge.on_message(c,None,msg);bridge.on_message(c,None,msg)
        self.assertEqual(len(calls),2)
        self.assertEqual(self.client.get('/api/balance').json['latest']['result']['data']['amounts'][0]['value'],45.5)
        with self.assertRaises(ValueError):store_result(self.db,'other',rid,wire)
        with self.assertRaises(ValueError):store_result(self.db,'tracker-001','a'*32,wire)
    def test_private_mode_and_unknown_device(self):
        self.app.config['PUBLIC_DEMO']=False
        self.assertEqual(self.client.get('/api/balance').status_code,401)
        self.assertEqual(self.client.post('/api/balance',json={'device_id':'other'},headers={'X-API-Key':'test'}).status_code,404)

    def test_live_safaricom_airtime_and_data_bundle_replies_parse_cleanly(self):
        airtime_text='Airtime Bal: 0.01KSH.Expire date:08-03-2027. Tariff:S-Hook . A SPECIAL NEW offer Awaits you! Dial *131# today and stay connected.'
        data_text='PrepaidBalanceSubaccount: 0KSh (NO EXPIRY)\nData Bundles: 147MB (NO EXPIRY)\nClick on https://myaccount.safaricom.co.ke/account/usage to view your data usage'
        raw={
            'provider':'Safaricom',
            'airtime':{'status':'response','session':0,'dcs':15,'encoding':'modem-text','hex':airtime_text.encode().hex()},
            'data':{'status':'response','session':0,'dcs':15,'encoding':'modem-text','hex':data_text.encode().hex()},
        }
        parsed=normalize_result(raw)
        self.assertTrue(parsed['airtime']['confirmed'])
        self.assertEqual(parsed['airtime']['amounts'],[{'value':0.01,'unit':'KES'}])
        self.assertEqual(parsed['airtime']['expiry'],'08-03-2027')
        self.assertEqual(parsed['airtime']['tariff'],'S-Hook')

        self.assertTrue(parsed['data']['confirmed'])
        self.assertEqual(parsed['data']['amounts'],[{'value':147.0,'unit':'MB'}])
        self.assertEqual(parsed['data']['expiry'],'No expiry')
        self.assertFalse(parsed['data']['no_active_bundle'])
        self.assertEqual(len(parsed['data']['buckets']),2)

        # Verify older stored unparsed_response rows are enriched dynamically on GET /api/balance
        rid=self.request()
        stale_payload={
            'provider':'Safaricom',
            'airtime':{'status':'unparsed_response','confirmed':False,'text':airtime_text,'amounts':[]},
            'data':{'status':'unparsed_response','confirmed':False,'text':data_text,'amounts':[]},
        }
        with sqlite3.connect(self.db) as db:
            db.execute('UPDATE balance_checks SET received_at=?, payload=? WHERE request_id=?',
                       (datetime.now(timezone.utc).isoformat(), json.dumps(stale_payload), rid))
        live=self.client.get('/api/balance').json['latest']['result']
        self.assertTrue(live['airtime']['confirmed'])
        self.assertEqual(live['airtime']['amounts'][0]['value'],0.01)
        self.assertTrue(live['data']['confirmed'])
        self.assertEqual(live['data']['amounts'][0]['value'],147.0)

    def test_modem_diagnostics_and_seven_stage_fault_isolation(self):
        raw=result()
        raw['diagnostics']={
            'at_ok':True,'uart_baud':9600,'supply_mv':4120,'csq':20,
            'sim_status':'ready','reg_status':'registered_home','operator':'Safaricom',
            'gprs':True,'mqtt_session':3,'uptime_ms':120000,'tx_bytes':5400,'rx_bytes':2100,'last_upload_ms':420,
        }
        rid=self.request()
        store_result(self.db,'tracker-001',rid,json.dumps(raw))
        resp=self.client.get('/api/balance').json
        diag=resp['diagnostics']
        self.assertTrue(diag['online'])
        self.assertFalse(diag['last_known_only'])
        self.assertEqual(diag['modem']['supply_mv'],4120)
        self.assertEqual(diag['modem']['rssi_dbm'],-73)
        stage_ids=[s['id'] for s in diag['stages']]
        self.assertEqual(stage_ids,['power','uart','sim','cellular','gprs','mqtt','cloud'])
        self.assertEqual(diag['stages'][0]['state'],'ok')
        self.assertIn('4.12 V',diag['stages'][0]['detail'])
        self.assertIn('-73 dBm',diag['stages'][3]['detail'])

        # When device goes overdue/offline, modem stages are clearly flagged as last_known
        old=(datetime.now(timezone.utc)-timedelta(minutes=10)).isoformat()
        with sqlite3.connect(self.db) as db:
            db.execute('UPDATE devices SET last_seen=? WHERE device_id=?',(old,'tracker-001'))
        off=self.client.get('/api/balance').json['diagnostics']
        self.assertFalse(off['online'])
        self.assertTrue(off['last_known_only'])
        self.assertTrue(off['stages'][0]['last_known'])
        self.assertEqual(off['stages'][-1]['state'],'err')
