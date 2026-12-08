import tempfile
import unittest

from app import create_app


class GPSSignalTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.client = create_app({'TESTING':True, 'DATABASE':self.folder.name+'/db',
                                  'TRACKER_API_KEY':'key', 'PUBLIC_DEMO':True}).test_client()

    def tearDown(self):
        self.folder.cleanup()

    def send(self, satellites, hdop, fix=True, **extra):
        payload={'device_id':'a','gps':{'fix':fix,'latitude':-1.26,'longitude':36.81,
                 'satellites':satellites,'hdop':hdop,**extra}}
        self.client.post('/api/tracker',json=payload,headers={'X-API-Key':'key'})
        return self.client.get('/api/positions').get_json()

    def test_four_satellites_and_high_hdop_appear_only_as_approximate_marker(self):
        data=self.send(4,12.8)
        self.assertEqual(data['points'],[])
        self.assertEqual(len(data['weak_positions']),1)
        self.assertTrue(data['weak_positions'][0]['weak_signal'])
        self.assertEqual(data['devices'][0]['gps_signal']['status'],'weak')
        self.assertIn('12.8',data['devices'][0]['gps_signal']['reason'])

    def test_four_satellites_with_good_hdop_is_accepted_as_good(self):
        data=self.send(4,2)
        self.assertEqual(len(data['points']),1)
        self.assertEqual(data['weak_positions'],[])
        self.assertEqual(data['devices'][0]['gps_signal']['status'],'good')

    def test_other_weak_fixes_are_displayed_and_not_dropped(self):
        data=self.send(3,2)
        self.assertEqual(data['points'],[])
        self.assertEqual(len(data['weak_positions']),1)
        self.assertEqual(data['devices'][0]['gps_signal']['status'],'weak')
        data=self.send(4,12.8,fix_age_ms=6000)
        self.assertEqual(len(data['weak_positions']),1)
        self.assertEqual(data['devices'][0]['gps_signal']['status'],'weak')

    def test_good_quality_clears_weak_marker(self):
        self.send(4,12.8)
        data=self.send(7,2)
        self.assertEqual(data['weak_positions'],[])
        self.assertEqual(data['devices'][0]['gps_signal']['status'],'good')
        self.assertEqual(len(data['points']),1)

    def test_latest_relocated_fix_is_not_overridden_by_older_anchor(self):
        self.client.post('/api/tracker',json={'device_id':'a','sampled_at':'2026-12-03T10:00:00+00:00',
            'gps':{'fix':True,'latitude':-1.265,'longitude':36.811,'satellites':6,'hdop':2.0,'speed_kmh':0.5},
            'imu':{'rms_movement':0.003}},headers={'X-API-Key':'key'})
        self.client.post('/api/tracker',json={'device_id':'a','sampled_at':'2026-12-08T04:14:00+00:00',
            'gps':{'fix':True,'latitude':-1.294,'longitude':36.726,'satellites':5,'hdop':3.0,'speed_kmh':0.8},
            'imu':{'rms_movement':0.003}},headers={'X-API-Key':'key'})
        data=self.client.get('/api/positions').get_json()
        self.assertAlmostEqual(data['points'][-1]['latitude'],-1.294,places=3)
        self.assertAlmostEqual(data['points'][-1]['longitude'],36.726,places=3)

    def test_no_fix_and_invalid_coordinate_not_previewed(self):
        self.assertEqual(self.send(4,12.8,fix=False)['weak_positions'],[])
        self.assertEqual(self.send(4,12.8,latitude=91)['weak_positions'],[])
