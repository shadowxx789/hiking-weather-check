#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Offline end-to-end tests for route / spot on cached real forecasts (phase 4.4).

tests/fixtures/forecast_{126,355,588}m.json.gz are Open-Meteo four-model responses for the
Niuwangzhai grid (31.25 N, 117.0 E) fetched 2026-12-16 12:52 CST, covering 12-14 .. 12-22.
fetch_forecasts_batch is replaced by a lookup on the nearest fixture elevation, and HWC_NOW
pins "now" to the fetch time, so the tests need no network and keep working after the dates
pass. The track is synthetic (a 7.9 km loop from 126 m to 588 m).

Dates used: 12-17 snow cover + ice + snow slowdown, dry; 12-19 wet cold with snowfall (all
four models), whiteout and one-model low visibility; 12-21 dry, extreme-cold red line.
"""

import gzip
import json
import math
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import analyze_route as ar  # noqa: E402

FETCHED_AT = "2026-12-16T12:52"
FIXTURES = {
    e: json.load(gzip.open(os.path.join(HERE, "fixtures", "forecast_%dm.json.gz" % e), "rt", encoding="utf-8"))
    for e in (126, 355, 588)
}

INVENTORY = """# 画像

```json
{"pace_factor": 1.0, "sunset_buffer_min": 60, "body_weight_kg": 70}
```

- 硬壳：有（冲锋衣）
- 羽绒服：有（700 蓬）
- 冰爪：有（12 齿）
- 登山杖：有
- 防风手套：暂无
- 急救包：未写
"""


def fake_fetch(points, **_kw):
    return [FIXTURES[min(FIXTURES, key=lambda e: abs(e - p[2]))] for p in points]


def write_loop_gpx(path):
    pts = []
    n = 120
    for i in range(n):
        f = i / (n - 1)
        ele = 126 + (588 - 126) * math.sin(math.pi * f)
        lat = 31.24 + 0.03 * math.sin(math.pi * f)
        lon = 117.06 + 0.04 * f
        pts.append('<trkpt lat="%.6f" lon="%.6f"><ele>%.1f</ele></trkpt>' % (lat, lon, ele))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1">'
                 "<trk><name>测试环线</name><trkseg>%s</trkseg></trk></gpx>" % "".join(pts))


class FixtureBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._env = os.environ.get("HWC_NOW")
        os.environ["HWC_NOW"] = FETCHED_AT
        cls._fetch = ar.fetch_forecasts_batch
        ar.fetch_forecasts_batch = fake_fetch
        cls.tmp = tempfile.TemporaryDirectory()
        cls.gpx = os.path.join(cls.tmp.name, "loop.gpx")
        write_loop_gpx(cls.gpx)
        cls.profile = os.path.join(cls.tmp.name, "profile.md")
        with open(cls.profile, "w", encoding="utf-8") as fh:
            fh.write(INVENTORY)
        cls._cache = {}

    @classmethod
    def tearDownClass(cls):
        ar.fetch_forecasts_batch = cls._fetch
        if cls._env is None:
            os.environ.pop("HWC_NOW", None)
        else:
            os.environ["HWC_NOW"] = cls._env
        cls.tmp.cleanup()

    def route(self, date, *extra):
        key = (date,) + extra
        if key not in self._cache:
            argv = ["route", self.gpx, "--date", date, "--coord", "wgs84", "--profile", self.profile,
                    "--cache-dir", os.path.join(self.tmp.name, "cache")] + list(extra)
            self._cache[key] = ar.run_route(ar.build_parser().parse_args(argv))
        return self._cache[key]

    @staticmethod
    def flags(r):
        return {f for w in r["waypoints"] for f in w["flags"]}

    @staticmethod
    def gear(r, need):
        return [g for g in r["gear_checklist"] if need in (g.get("needs") or [])]


class RouteFixtureTest(FixtureBase):
    def test_snow_cover_and_pace(self):
        r = self.route("2026-12-17")
        self.assertEqual(r["route_summary"]["distance_km"], 7.93)
        self.assertEqual(set(r["past_48h_ground"]["surface_flags"]), {"ICE_RISK", "SNOW_COVER"})
        self.assertFalse(r["past_48h_ground"]["is_forecast"])     # HWC_NOW is after the 48 h window
        sp = r["route_summary"]["snow_pace"]
        self.assertTrue(sp["applied"])
        self.assertEqual(sp["multiplier"], 1.25)
        self.assertEqual(r["safety_override_alerts"], [])
        self.assertIn("全天干", r["precip_timeline"]["conclusion"])
        self.assertIn("积雪减速", r["supply_plan"]["reserve_reasons"])
        crampons = self.gear(r, "冰爪")
        self.assertEqual(crampons[0]["priority"], "REQUIRED")
        self.assertEqual(crampons[0]["status"], "ok")

    def test_wet_cold_snowfall(self):
        r = self.route("2026-12-19")
        fl = self.flags(r)
        for f in ("HYPOTHERMIA_WET_COLD", "SNOWFALL", "WHITEOUT_POSSIBLE", "LOW_VISIBILITY_SINGLE_MODEL"):
            self.assertIn(f, fl)
        self.assertEqual(r["safety_override_alerts"], [])        # one model alone is not a red line
        self.assertTrue(r["single_model_alerts"])
        pt = r["precip_timeline"]
        self.assertEqual(pt["models_reporting_precip"], "4/4")
        self.assertFalse(r["route_summary"]["snow_pace"]["applied"])
        shell = self.gear(r, "雨裤")
        self.assertEqual(shell[0]["priority"], "REQUIRED")

    def test_extreme_cold_red_line(self):
        r = self.route("2026-12-21")
        self.assertTrue(r["safety_override_alerts"])
        self.assertTrue(all("-15°C" in a for a in r["safety_override_alerts"]))
        self.assertIn("SEVERE_COLD", self.flags(r))

    def test_inventory_gap_caps_verdict(self):
        r = self.route("2026-12-17")
        gs = r["gear_status"]
        self.assertEqual(gs["verdict_cap"], "CAUTION")
        self.assertTrue(any("防风手套" in str(g) for g in gs["required_gaps"]))
        gloves = self.gear(r, "防风手套")[0]
        self.assertEqual(gloves["status"], "gap")
        self.assertEqual(self.gear(r, "急救包")[0]["status"], "confirm")
        # "ok" only when every needed item is 有: 羽绒服 有 but 保暖帽 / 保温杯 not recorded
        self.assertEqual(self.gear(r, "羽绒服")[0]["status"], "confirm")
        self.assertEqual(self.gear(r, "硬壳")[0]["status"], "ok")

    def test_trip_card_and_eat_schedule(self):
        r = self.route("2026-12-17", "--party", "solo")
        tc = r["trip_card"]
        self.assertTrue(tc["required"])
        self.assertIn("测试环线", tc["text"])
        self.assertEqual(tc["rescue_numbers"], ["110", "119", "120"])
        self.assertTrue(r["supply_plan"]["eat_schedule"])
        self.assertEqual(r["supply_plan"]["reserve_reasons"][0], "独行")

    def test_latest_finish_tightens_turnaround(self):
        base = self.route("2026-12-17")
        bus = self.route("2026-12-17", "--latest-finish", "10:30")
        fd = bus["route_summary"]["finish_deadline"]
        self.assertEqual(fd["source"], "latest_finish")
        self.assertEqual(fd["arrive_by"], "10:00")
        self.assertTrue(fd["short"])
        self.assertEqual(bus["route_summary"]["point_of_no_return"]["based_on"], "latest_finish")
        self.assertLess(bus["route_summary"]["point_of_no_return"]["latest_turnaround"],
                        base["route_summary"]["point_of_no_return"]["latest_turnaround"])
        self.assertIn("回程截止：10:30", bus["trip_card"]["text"])
        late = self.route("2026-12-17", "--latest-finish", "20:00")
        self.assertEqual(late["route_summary"]["finish_deadline"]["source"], "sunset")
        self.assertEqual(late["route_summary"]["point_of_no_return"]["latest_turnaround"],
                         base["route_summary"]["point_of_no_return"]["latest_turnaround"])

    def test_low_route_has_no_altitude_reminders(self):
        alt = self.route("2026-12-17")["route_summary"]["altitude"]
        self.assertEqual(alt["band"], "<2500")
        self.assertEqual(alt["reminders"], [])

    def test_multi_day(self):
        r = self.route("2026-12-17", "--style", "multi_hut", "--days", "2")
        self.assertTrue(r["meta"]["multi_day"])
        self.assertEqual(len(r["days"]), 2)
        self.assertIn("camp_night", r)
        self.assertEqual(len(r["supply_plan"]["days"]), 2)
        self.assertIn("Day 2", r["trip_card"]["text"])
        self.assertIn("finish_deadline", r["route_summary"])


class SpotFixtureTest(FixtureBase):
    def test_spot_three_days(self):
        argv = ["spot", "--lat", "31.25", "--lon", "117.0", "--elev", "588", "--date", "2026-12-17",
                "--days", "3", "--name", "牛王寨", "--hours", "6", "--profile", self.profile,
                "--cache-dir", os.path.join(self.tmp.name, "cache")]
        r = ar.run_spot(ar.build_parser().parse_args(argv))
        levels = [d["risk_level"] for d in r["days"]]
        self.assertEqual(len(levels), 3)
        self.assertEqual(levels[0], "CAUTION")
        self.assertTrue(all(set(d["segments"]) == {"morning", "afternoon", "night"} for d in r["days"]))
        self.assertTrue(all(d.get("supply_plan") for d in r["days"]))
        self.assertEqual(r["meta"]["altitude"]["band"], "<2500")
        self.assertEqual(r["gear_status"]["verdict_cap"], "CAUTION")


if __name__ == "__main__":
    unittest.main()
