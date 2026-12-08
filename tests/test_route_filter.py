import unittest
from datetime import datetime, timedelta, timezone

from route_filter import filter_route


class RouteFilterTest(unittest.TestCase):
    def point(self, seconds=0, north=0, speed=0, device='a', **quality):
        return dict(device_id=device, latitude=north / 111195, longitude=0,
                    received_at=(datetime(2026, 12, 3, tzinfo=timezone.utc) +
                                 timedelta(seconds=seconds)).isoformat(),
                    speed=speed, quality=quality)

    def test_stationary_jitter_and_genuine_slow_movement(self):
        points = [self.point(i*15, north=n) for i, n in enumerate([0, 8, -5, 20, 30, 45, 60])]
        self.assertEqual([round(p['latitude']*111195) for p in filter_route(points)], [0, 30, 60])

    def test_poor_quality_and_missing_quality(self):
        points = [self.point(), self.point(15, 20, hdop=9),
                  self.point(30, 30, satellites=3), self.point(45, 40, fix_age_ms=6000),
                  self.point(60, 50)]
        result = filter_route(points)
        self.assertEqual(len(result), 2)
        self.assertTrue(result[1]['route_break'])
        self.assertEqual(len(points), 5)
        self.assertNotIn('route_break', points[0])

    def test_isolated_jump_does_not_move_marker(self):
        result = filter_route([self.point(), self.point(15, 5000), self.point(30, 10)])
        self.assertEqual(len(result), 1)

    def test_new_location_requires_confirmation_and_breaks_line(self):
        result = filter_route([self.point(), self.point(15, 5000), self.point(30, 5010)])
        self.assertEqual(len(result), 2)
        self.assertTrue(result[1]['route_break'])

    def test_long_gap_and_device_isolation(self):
        result = filter_route([self.point(), self.point(15, 2000, device='b'),
                               self.point(600, 1000)])
        self.assertEqual(len(result), 3)
        self.assertTrue(all(p['route_break'] for p in result))

    def test_moving_points_are_preserved(self):
        result = filter_route([self.point(0, 0, speed=5), self.point(15, 10, speed=5)])
        self.assertEqual(len(result), 2)
        self.assertFalse(result[1]['route_break'])

    def test_quiet_stationary_drift_stays_anchored_across_long_gaps(self):
        points = [dict(self.point(i*120, north=n, speed=1), motion_rms=.005)
                  for i, n in enumerate([0, 30, -45, 75, 55, -60])]
        result = filter_route(points)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['last_observed_at'], points[-1]['received_at'])
        self.assertEqual(result[0]['received_at'], points[0]['received_at'])
        self.assertNotIn('stationary_held', points[0])

    def test_quiet_constant_speed_travel_is_not_frozen(self):
        points = [dict(self.point(i*15, north=i*50, speed=12), motion_rms=.005)
                  for i in range(5)]
        self.assertEqual(len(filter_route(points)), 5)

    def test_stationary_large_drift_and_false_speed_do_not_release_hold(self):
        points = [dict(self.point(i*15, north=n, speed=speed), motion_rms=.003)
                  for i, (n, speed) in enumerate([(0, .2), (30, 2.96), (150, 4.19),
                                                 (180, 4.22), (220, 1.5), (225, 1)])]
        self.assertEqual(len(filter_route(points)), 1)

    def test_motion_releases_stationary_anchor_after_confirmation(self):
        points = [dict(self.point(), motion_rms=.005),
                  dict(self.point(15, 40, speed=4, hdop=2), motion_rms=.04),
                  dict(self.point(30, 55, speed=4, hdop=2), motion_rms=.05)]
        result = filter_route(points)
        self.assertEqual(len(result), 2)
        self.assertTrue(result[-1]['route_break'])

    def test_sustained_faster_travel_releases_even_with_quiet_imu(self):
        points = [dict(self.point(), motion_rms=.005)] + [
            dict(self.point(i*15, north=i*50, speed=12), motion_rms=.005)
            for i in range(1, 4)]
        self.assertEqual(len(filter_route(points)), 2)

    def test_single_vibration_or_speed_spike_does_not_release(self):
        points = [dict(self.point(), motion_rms=.005),
                  dict(self.point(15, 80, speed=20), motion_rms=.003),
                  dict(self.point(30, 50, speed=1), motion_rms=.003),
                  dict(self.point(45, 60, speed=1), motion_rms=.05),
                  dict(self.point(60, 55, speed=1), motion_rms=.003)]
        self.assertEqual(len(filter_route(points)), 1)

    def test_repeated_stationary_vibration_does_not_become_gps_travel(self):
        points = [dict(self.point(), motion_rms=.008)] + [
            dict(self.point(i*15, north=20*i, speed=1.65, hdop=4.38), motion_rms=.017)
            for i in range(1, 5)]
        self.assertEqual(len(filter_route(points)), 1)

    def test_poor_gps_quality_does_not_corroborate_vibration(self):
        points = [dict(self.point(), motion_rms=.008)] + [
            dict(self.point(i*15, north=20*i, speed=4.2, hdop=4.38), motion_rms=.03)
            for i in range(1, 5)]
        self.assertEqual(len(filter_route(points)), 1)

    def test_quiet_stationary_anchor_releases_across_large_relocation(self):
        points = [dict(self.point(0, north=0, speed=0.5), motion_rms=.003),
                  dict(self.point(86400, north=10000, speed=0.8), motion_rms=.003)]
        result = filter_route(points)
        self.assertEqual(len(result), 2)
        self.assertTrue(result[1]['route_break'])
        self.assertAlmostEqual(result[1]['latitude']*111195, 10000, places=3)
