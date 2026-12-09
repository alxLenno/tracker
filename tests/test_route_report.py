"""Unit tests for route & GPS signal-status downloadable reports."""
import json
import os
import tempfile
import unittest

from app import create_app


class RouteReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.app = create_app(dict(
            DATABASE=self.tmp.name,
            TRACKER_API_KEY="secret-key",
            PUBLIC_DEMO=False,
            TESTING=True,
        ))
        self.client = self.app.test_client()
        self.headers = {"X-API-Key": "secret-key"}

    def tearDown(self):
        if os.path.exists(self.tmp.name):
            os.unlink(self.tmp.name)

    def _post(self, payload):
        r = self.client.post("/api/tracker", json=payload, headers=self.headers)
        self.assertEqual(r.status_code, 201)

    def _seed_mixed_track(self):
        # 2 strong fixes -> 2 weak fixes -> 2 no_fix -> 1 recovery strong fix
        samples = [
            dict(device_id="tracker-001", sampled_at="2026-12-09T10:00:00+00:00",
                 gps=dict(fix=True, latitude=-1.29210, longitude=36.82190, satellites=7, hdop=1.4, speed_kmh=18.0)),
            dict(device_id="tracker-001", sampled_at="2026-12-09T10:00:30+00:00",
                 gps=dict(fix=True, latitude=-1.29250, longitude=36.82240, satellites=6, hdop=1.8, speed_kmh=22.0)),
            dict(device_id="tracker-001", sampled_at="2026-12-09T10:01:00+00:00",
                 gps=dict(fix=True, latitude=-1.29300, longitude=36.82290, satellites=3, hdop=6.2, speed_kmh=12.0)),
            dict(device_id="tracker-001", sampled_at="2026-12-09T10:01:30+00:00",
                 gps=dict(fix=True, latitude=-1.29340, longitude=36.82330, satellites=2, hdop=8.0, speed_kmh=10.0)),
            dict(device_id="tracker-001", sampled_at="2026-12-09T10:02:00+00:00",
                 gps=dict(fix=False)),
            dict(device_id="tracker-001", sampled_at="2026-12-09T10:02:30+00:00",
                 gps=dict(fix=False)),
            dict(device_id="tracker-001", sampled_at="2026-12-09T10:03:00+00:00",
                 gps=dict(fix=True, latitude=-1.29420, longitude=36.82410, satellites=8, hdop=1.2, speed_kmh=25.0)),
        ]
        for s in samples:
            self._post(s)

    def test_requires_auth_when_not_public(self):
        r = self.client.get("/api/route-report?device_id=tracker-001")
        self.assertEqual(r.status_code, 401)

    def test_json_report_captures_all_statuses_and_track_segments(self):
        self._seed_mixed_track()
        r = self.client.get(
            "/api/route-report?device_id=tracker-001&format=json"
            "&start=2026-12-09T09:59:00Z&end=2026-12-09T10:05:00Z",
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        summary = data["summary"]
        self.assertEqual(summary["total_samples"], 7)
        self.assertEqual(summary["counts"], {"good": 3, "weak": 2, "no_fix": 2, "unknown": 0})
        self.assertGreater(summary["total_distance_m"], 200)

        # Contiguous zones: strong -> weak -> no_fix -> strong
        statuses = [z["status"] for z in data["zones"]]
        self.assertEqual(statuses, ["good", "weak", "no_fix", "good"])

        # Track segments must include color-coded good, weak, and no_fix dropout bridge
        seg_statuses = [seg["status"] for seg in data["track_segments"]]
        self.assertIn("good", seg_statuses)
        self.assertIn("weak", seg_statuses)
        self.assertIn("no_fix", seg_statuses)
        self.assertEqual(len(data["weak_markers"]), 1)
        self.assertEqual(len(data["no_fix_markers"]), 1)

    def test_html_and_csv_downloads(self):
        self._seed_mixed_track()
        r_html = self.client.get(
            "/api/route-report?device_id=tracker-001&format=html&title=Morning+Drive",
            headers=self.headers,
        )
        self.assertEqual(r_html.status_code, 200)
        self.assertIn("text/html", r_html.content_type)
        self.assertIn('attachment; filename="tracker-report-tracker-001-', r_html.headers["Content-Disposition"])
        self.assertIn("3 strong, 2 weak, 2 no fix", r_html.headers["X-Report-Summary"])
        body = r_html.get_data(as_text=True)
        self.assertIn("Morning Drive", body)
        self.assertIn("Path Followed — Colored by Signal Status", body)
        self.assertIn("<svg", body)
        self.assertIn('stroke-dasharray="8 6"', body)

        r_csv = self.client.get("/api/route-report?device_id=tracker-001&format=csv", headers=self.headers)
        self.assertEqual(r_csv.status_code, 200)
        self.assertIn("text/csv", r_csv.content_type)
        lines = r_csv.get_data(as_text=True).strip().splitlines()
        self.assertEqual(len(lines), 8)  # header + 7 readings
        self.assertIn("status,status_label,reason", lines[0])
        self.assertTrue(any(",no_fix,No fix," in ln for ln in lines[1:]))
        self.assertTrue(any(",weak,Weak fix," in ln for ln in lines[1:]))

    def test_all_no_fix_window_handles_safely(self):
        self._post(dict(device_id="tracker-001", sampled_at="2026-12-09T11:00:00+00:00", gps=dict(fix=False)))
        r = self.client.get("/api/route-report?device_id=tracker-001&format=html", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        body = r.get_data(as_text=True)
        self.assertIn("No valid GPS coordinates were recorded", body)
        self.assertIn("No fix", body)

    def test_positions_and_route_history_include_signal_track(self):
        self._seed_mixed_track()
        pos = self.client.get("/api/positions", headers=self.headers).get_json()
        self.assertIn("signal_track", pos)
        statuses = [item["status"] for item in pos["signal_track"]]
        self.assertEqual(statuses, ["good", "good", "weak", "weak", "no_fix", "good"])
        # The two consecutive no_fix samples collapse cleanly into one run with count=2
        nf = [item for item in pos["signal_track"] if item["status"] == "no_fix"][0]
        self.assertEqual(nf["count"], 2)

        hist = self.client.get(
            "/api/route-history?device_id=tracker-001&start=2026-12-09T09:59:00Z&end=2026-12-09T10:05:00Z",
            headers=self.headers,
        ).get_json()
        self.assertIn("signal_track", hist)
        self.assertEqual([item["status"] for item in hist["signal_track"]], ["good", "good", "weak", "weak", "no_fix", "good"])

    def test_no_fix_retains_last_known_position_and_prior_coord_bridge(self):
        # Prior fix before report window, then no_fix inside window, then recovery at new location
        self._post(dict(device_id="tracker-001", sampled_at="2026-12-09T09:00:00+00:00",
                        gps=dict(fix=True, latitude=-1.29000, longitude=36.82000, satellites=6, hdop=1.5)))
        self._post(dict(device_id="tracker-001", sampled_at="2026-12-09T10:05:00+00:00", gps=dict(fix=False)))
        pos = self.client.get("/api/positions", headers=self.headers).get_json()
        dev = pos["devices"][0]
        self.assertTrue(dev["online"])
        self.assertEqual(dev["gps_signal"]["status"], "no_fix")
        self.assertIsNotNone(dev["last_known_position"])
        self.assertAlmostEqual(dev["last_known_position"]["latitude"], -1.29000, places=5)

        # Now recover at a new location and query report starting at 10:00 (after the 09:00 prior fix)
        self._post(dict(device_id="tracker-001", sampled_at="2026-12-09T10:06:00+00:00",
                        gps=dict(fix=True, latitude=-1.29500, longitude=36.82500, satellites=7, hdop=1.4)))
        rep = self.client.get(
            "/api/route-report?device_id=tracker-001&format=json&start=2026-12-09T10:00:00Z&end=2026-12-09T10:10:00Z",
            headers=self.headers,
        ).get_json()
        no_fix_segs = [s for s in rep["track_segments"] if s["status"] == "no_fix"]
        self.assertEqual(len(no_fix_segs), 1)
        self.assertEqual(no_fix_segs[0]["coords"], [[-1.29, 36.82], [-1.295, 36.825]])

    def test_signal_track_suppresses_impossible_multipath_teleport(self):
        self._post(dict(device_id="tracker-001", sampled_at="2026-12-09T10:00:00+00:00",
                        gps=dict(fix=True, latitude=-1.29000, longitude=36.82000, satellites=6, hdop=1.5)))
        # Impossible 300 m jump in 1 second (>1000 km/h)
        self._post(dict(device_id="tracker-001", sampled_at="2026-12-09T10:00:01+00:00",
                        gps=dict(fix=True, latitude=-1.29270, longitude=36.82000, satellites=4, hdop=4.0)))
        pos = self.client.get("/api/positions", headers=self.headers).get_json()
        self.assertEqual(len(pos["signal_track"]), 1)

    def test_signal_track_holds_stationary_imu_drift_across_all_statuses(self):
        # Stationary desk (rms=0.003) with indoor GPS wandering 40-80 m across good, weak, and no_fix
        seq = [
            ("2026-12-09T10:00:00+00:00", True, -1.26510, 36.81130, 5, 2.0, 1.2),
            ("2026-12-09T10:00:05+00:00", True, -1.26540, 36.81160, 4, 2.2, 4.2),
            ("2026-12-09T10:00:10+00:00", True, -1.26580, 36.81190, 3, 6.5, 3.8),
            ("2026-12-09T10:00:15+00:00", False, None, None, None, None, None),
            ("2026-12-09T10:00:20+00:00", True, -1.26560, 36.81170, 5, 1.9, 2.1),
        ]
        for ts, fix, lat, lon, sats, hdop, spd in seq:
            gps = dict(fix=False) if not fix else dict(fix=True, latitude=lat, longitude=lon, satellites=sats, hdop=hdop, speed_kmh=spd)
            self._post(dict(device_id="tracker-001", sampled_at=ts, gps=gps, imu=dict(rms_movement=0.003)))
        pos = self.client.get("/api/positions", headers=self.headers).get_json()
        coords = [(i["lat"], i["lon"]) for i in pos["signal_track"] if i["lat"] is not None]
        # All stationary coordinates stay locked to the initial strong anchor (-1.2651, 36.8113)
        self.assertTrue(len(coords) >= 1)
        for lat, lon in coords:
            self.assertAlmostEqual(lat, -1.26510, places=5)
            self.assertAlmostEqual(lon, 36.81130, places=5)

    def test_stationary_large_weak_bounces_and_no_fix_stay_at_one_location_until_real_motion(self):
        # Reproduces the stationary desk triangle: 308 m weak bounce + no_fix + 303 m weak bounce + no_fix
        seq = [
            ("2026-12-09T10:51:00+00:00", True, -1.26511, 36.81146, 5, 2.0, 0.5, 0.003),
            ("2026-12-09T10:54:50+00:00", True, -1.26532, 36.81422, 4, 5.6, 1.0, 0.003),  # 308 m weak bounce!
            ("2026-12-09T10:55:20+00:00", False, None, None, None, None, None, 0.003),
            ("2026-12-09T11:11:36+00:00", True, -1.26302, 36.81278, 3, 5.4, 1.2, 0.003),  # 303 m weak bounce!
            ("2026-12-09T11:11:45+00:00", False, None, None, None, None, None, 0.003),
            ("2026-12-09T11:34:32+00:00", True, -1.26488, 36.81145, 5, 2.1, 0.4, 0.003),
        ]
        for ts, fix, lat, lon, sats, hdop, spd, rms in seq:
            gps = dict(fix=False) if not fix else dict(fix=True, latitude=lat, longitude=lon, satellites=sats, hdop=hdop, speed_kmh=spd)
            self._post(dict(device_id="tracker-001", sampled_at=ts, gps=gps, imu=dict(rms_movement=rms)))
        pos = self.client.get("/api/positions", headers=self.headers).get_json()
        unique_coords = {(i["lat"], i["lon"]) for i in pos["signal_track"] if i["lat"] is not None}
        # Entire stationary session stays locked to ONE single coordinate — no red triangle!
        self.assertEqual(len(unique_coords), 1)
        self.assertEqual(unique_coords, {(-1.26511, 36.81146)})

        # Now simulate real physical motion over >=10 s (works at any rate: 100 ms, 1 s, or 60 s) -> unlocks cleanly!
        for ts, lat, lon in [
            ("2026-12-09T11:35:00+00:00", -1.26550, 36.81180),
            ("2026-12-09T11:35:12+00:00", -1.26590, 36.81210),
        ]:
            self._post(dict(device_id="tracker-001", sampled_at=ts,
                            gps=dict(fix=True, latitude=lat, longitude=lon, satellites=6, hdop=1.5, speed_kmh=15.0),
                            imu=dict(rms_movement=0.08)))
        pos2 = self.client.get("/api/positions", headers=self.headers).get_json()
        moved_coords = [(i["lat"], i["lon"]) for i in pos2["signal_track"] if i["lat"] is not None]
        self.assertIn((-1.2659, 36.8121), moved_coords)

    def test_rate_independent_desk_vibration_at_1hz_and_real_walk_at_60s(self):
        # 1) Stationary desk vibration at 1 Hz (rms 0.025..0.045, small indoor drift <15 m) stays locked!
        self._post(dict(device_id="desk-1hz", sampled_at="2026-12-09T12:40:00+00:00",
                        gps=dict(fix=True, latitude=-1.26488, longitude=36.81145, satellites=6, hdop=1.4, speed_kmh=0.5),
                        imu=dict(rms_movement=0.003)))
        for sec, (lat, lon, spd, rms) in enumerate([
            (-1.26449, 36.81167, 5.4, 0.027),
            (-1.26450, 36.81168, 5.5, 0.022),
            (-1.26450, 36.81184, 7.4, 0.024),
            (-1.26446, 36.81187, 5.1, 0.037),
            (-1.26444, 36.81187, 5.4, 0.046),
        ], start=1):
            self._post(dict(device_id="desk-1hz", sampled_at=f"2026-12-09T12:43:{40 + sec:02d}+00:00",
                            gps=dict(fix=True, latitude=lat, longitude=lon, satellites=5, hdop=1.8, speed_kmh=spd),
                            imu=dict(rms_movement=rms)))
        pos = self.client.get("/api/positions", headers=self.headers).get_json()
        desk_pts = [p for p in pos["points"] if p["device_id"] == "desk-1hz"]
        desk_sig = {(s["lat"], s["lon"]) for s in pos["signal_track"] if s["device_id"] == "desk-1hz" and s["lat"] is not None}
        self.assertEqual(len(desk_pts), 1)
        self.assertEqual(desk_sig, {(-1.26488, 36.81145)})

        # 2) Same filter at 60 s interval: real walk unlocks cleanly on sample 2 (60 s >= 10 s, >25 m)!
        for ts, lat, lon, spd, rms in [
            ("2026-12-09T12:00:00+00:00", -1.26500, 36.81100, 0.3, 0.003),
            ("2026-12-09T12:01:00+00:00", -1.26550, 36.81140, 4.8, 0.045),
            ("2026-12-09T12:02:00+00:00", -1.26610, 36.81190, 5.0, 0.050),
        ]:
            self._post(dict(device_id="walk-60s", sampled_at=ts,
                            gps=dict(fix=True, latitude=lat, longitude=lon, satellites=6, hdop=1.5, speed_kmh=spd),
                            imu=dict(rms_movement=rms)))
        pos2 = self.client.get("/api/positions", headers=self.headers).get_json()
        walk_pts = [p for p in pos2["points"] if p["device_id"] == "walk-60s"]
        walk_sig = [(s["lat"], s["lon"]) for s in pos2["signal_track"] if s["device_id"] == "walk-60s" and s["lat"] is not None]
        self.assertEqual(len(walk_pts), 2)
        self.assertIn((-1.2661, 36.8119), walk_sig)

    def test_1hz_indoor_kalman_speed_glide_and_initial_weak_anchor_stay_locked(self):
        # Initial weak fix 200 m east while still -> first good fix at real desk -> 5-second 1 Hz fake 11 km/h glide!
        seq = [
            ("2026-12-09T10:49:30+00:00", -1.26420, 36.81350, 4, 5.1, 1.0, 0.003),  # initial weak fix
            ("2026-12-09T11:34:32+00:00", -1.26488, 36.81145, 5, 2.1, 1.5, 0.003),  # real good anchor
            ("2026-12-09T11:55:00+00:00", -1.26486, 36.81146, 5, 2.0, 1.1, 0.003),  # still stationary
            ("2026-12-09T12:09:20+00:00", -1.26485, 36.81147, 6, 2.1, 3.1, 0.003),  # still stationary
            ("2026-12-09T12:09:23+00:00", -1.26437, 36.81154, 6, 1.1, 9.9, 0.004),  # 1 Hz Kalman glide
            ("2026-12-09T12:09:24+00:00", -1.26434, 36.81155, 6, 1.1, 11.4, 0.003),
            ("2026-12-09T12:09:25+00:00", -1.26431, 36.81155, 5, 1.6, 11.2, 0.003),
            ("2026-12-09T12:09:26+00:00", -1.26430, 36.81156, 6, 1.6, 8.6, 0.003),
            ("2026-12-09T12:09:27+00:00", -1.26429, 36.81156, 6, 1.6, 7.4, 0.003),
        ]
        for ts, lat, lon, sats, hdop, spd, rms in seq:
            self._post(dict(device_id="tracker-001", sampled_at=ts,
                            gps=dict(fix=True, latitude=lat, longitude=lon, satellites=sats, hdop=hdop, speed_kmh=spd),
                            imu=dict(rms_movement=rms)))
        pos = self.client.get("/api/positions", headers=self.headers).get_json()
        # Both filtered points AND signal_track stay locked at ONE single coordinate (-1.26488, 36.81145)!
        self.assertEqual(len(pos["points"]), 1)
        unique_coords = {(i["lat"], i["lon"]) for i in pos["signal_track"] if i["lat"] is not None}
        self.assertEqual(unique_coords, {(-1.26488, 36.81145)})


if __name__ == "__main__":
    unittest.main()
