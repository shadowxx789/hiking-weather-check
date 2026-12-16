#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for phase 2 heat / humidity / sun logic (constructed forecast data)."""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import analyze_route as ar  # noqa: E402

MODELS = ["ecmwf_ifs025", "gfs_seamless", "icon_seamless", "cma_grapes_global"]
START = datetime.datetime(2026, 7, 20, 8, 0)


def payload(temp, dew, sw=0.0, uv=None, hours=6, gust=3.0):
    """Hourly payload where all four models report the same values (uv: GFS only)."""
    times = [(START + datetime.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M") for h in range(hours)]
    hourly = {"time": times}
    for m in MODELS:
        hourly["temperature_2m_" + m] = [temp] * hours
        hourly["apparent_temperature_" + m] = [temp + 2] * hours
        hourly["dew_point_2m_" + m] = [dew] * hours
        hourly["precipitation_" + m] = [0.0] * hours
        hourly["wind_gusts_10m_" + m] = [gust] * hours
        hourly["wind_speed_10m_" + m] = [gust / 2] * hours
        hourly["cloud_cover_low_" + m] = [10.0] * hours
        hourly["weather_code_" + m] = [1] * hours
        hourly["shortwave_radiation_" + m] = [sw] * hours
        hourly["uv_index_" + m] = [uv if (uv is not None and m == "gfs_seamless") else None] * hours
    return {"hourly": hourly}


def window(p, style="day_light", party="group", hours=6):
    return ar.evaluate_window(p, MODELS, [], 300.0, START, START + datetime.timedelta(hours=hours - 1),
                              dict(ar.DEFAULT_PROFILE), style, party, False, label="测试")


class HeatIndexTest(unittest.TestCase):
    def test_matches_nws_table(self):
        # NWS heat index chart values (°F): (temp °F, RH %, HI °F)
        for tf, rh, ref in ((90, 60, 100), (96, 65, 121), (86, 90, 105), (104, 40, 119), (80, 40, 80)):
            hi_f = ar.heat_index_c((tf - 32) * 5 / 9, rh) * 9 / 5 + 32
            self.assertAlmostEqual(hi_f, ref, delta=1.0)

    def test_humidity_from_dew_point(self):
        self.assertAlmostEqual(ar.relative_humidity_pct(30.0, 30.0), 100.0, places=3)
        self.assertAlmostEqual(ar.relative_humidity_pct(30.0, 18.4), 50.0, delta=1.0)


class HeatFlagsTest(unittest.TestCase):
    def test_mild_day_no_heat_flags(self):
        ev = window(payload(22.0, 12.0, sw=700.0, uv=5.0))
        self.assertNotIn("HEAT_STRESS", ev["flags"])
        self.assertNotIn("UV_HIGH", ev["flags"])
        self.assertIsNone(ev["worst_case"]["heat_index_c"])     # below 27 °C not reported

    def test_heat_stress_caution(self):
        # 32 °C, dew 24 °C -> RH ~62 %, HI ~38 °C: flag, no red line in shade
        ev = window(payload(32.0, 24.0, sw=300.0))
        self.assertIn("HEAT_STRESS", ev["flags"])
        self.assertEqual(ev["override_alerts"], [])
        self.assertGreaterEqual(ev["worst_case"]["heat_index_c"], ar.HEAT_WARN_HI_C)
        self.assertEqual(ar._risk_level_from_day([], ev["flags"]), "CAUTION")

    def test_scenario_tightening(self):
        # HI ~31 °C: below the base line, above it for beginner / heavy_camp
        p = payload(29.0, 20.0)
        hi = window(p)["worst_case"]["heat_index_c"]
        self.assertTrue(ar.HEAT_WARN_HI_C - ar.HEAT_SCENARIO_TIGHTEN_C <= hi < ar.HEAT_WARN_HI_C)
        self.assertNotIn("HEAT_STRESS", window(p)["flags"])
        self.assertIn("HEAT_STRESS", window(p, party="beginner")["flags"])
        self.assertIn("HEAT_STRESS", window(p, style="heavy_camp")["flags"])

    def test_red_line_needs_sun_and_duration(self):
        hot = (35.0, 27.0)   # RH ~64 %, HI ~49 °C
        self.assertEqual(window(payload(*hot, sw=200.0))["override_alerts"], [])     # shade / cloud
        ev = window(payload(*hot, sw=850.0))
        self.assertEqual(len(ev["override_alerts"]), 1)
        self.assertIn("中暑红线", ev["override_alerts"][0])
        self.assertEqual(ar._risk_level_from_day(ev["override_alerts"], ev["flags"]), "NO-GO")
        # A single hot hour is not enough
        one = payload(*hot, sw=850.0)
        for m in MODELS:
            one["hourly"]["temperature_2m_" + m] = [35.0] + [28.0] * 5
            one["hourly"]["dew_point_2m_" + m] = [27.0] + [15.0] * 5
        self.assertEqual(window(one)["override_alerts"], [])

    def test_extreme_heat_red_without_sun(self):
        ev = window(payload(38.0, 30.0, sw=0.0))   # HI ~62 °C
        self.assertEqual(len(ev["override_alerts"]), 1)

    def test_uv_high_is_reminder_only(self):
        ev = window(payload(22.0, 10.0, sw=900.0, uv=9.0))
        self.assertIn("UV_HIGH", ev["flags"])
        self.assertEqual(ev["uv"], {"max": 9.0, "models": ["GFS"]})
        self.assertEqual(ar._risk_level_from_day([], ev["flags"]), "GO")


class HeatSupplyAndGearTest(unittest.TestCase):
    def day(self, temp, hi=None, sw=None):
        return {"day": 1, "hours": 5.0, "distance_km": 12.0, "gain_m": 600.0, "loss_m": 600.0,
                "temp_ref_c": temp, "min_temp_c": temp - 5, "min_apparent_c": temp - 3,
                "heat_index_c": hi, "max_shortwave_wm2": sw}

    def plan(self, d):
        return ar.build_supply_plan(dict(ar.DEFAULT_PROFILE, body_weight_kg=70.0), "day_light", None, [d], 0, False)

    def test_humid_heat_moves_up_a_tier(self):
        dry = self.plan(self.day(28.0))
        humid = self.plan(self.day(28.0, hi=32.0))
        self.assertEqual(dry["days"][0]["water_temp_factor"], 1.3)
        self.assertEqual(humid["days"][0]["water_temp_factor"], 1.6)
        self.assertTrue(any("闷热" in n for n in humid["notes"]))
        self.assertEqual(self.plan(self.day(30.0, hi=40.0))["days"][0]["water_temp_factor"], 1.9)

    def test_sun_factor(self):
        shade = self.plan(self.day(26.0, sw=300.0))
        sun = self.plan(self.day(26.0, sw=800.0))
        self.assertEqual(sun["days"][0]["water_sun_factor"], ar.SUN_WATER_MULT)
        self.assertAlmostEqual(sun["days"][0]["water_l"] / shade["days"][0]["water_l"], ar.SUN_WATER_MULT, delta=0.05)
        self.assertTrue(any("日照强" in n for n in sun["notes"]))
        # Strong sun on a cold day (snow) does not raise water
        self.assertEqual(self.plan(self.day(2.0, sw=800.0))["days"][0]["water_sun_factor"], 1.0)

    def test_sun_gear(self):
        def gear(flags, temp):
            w = {"flags": flags, "median": {"temp_c": temp}, "worst_case": {"apparent_c": temp, "gust_ms": 3.0}}
            items = ar.build_gear_checklist("day_light", "group", False, 500.0, {}, [w], [])
            return [g for g in items if "遮阳帽" in g["item"]]
        self.assertEqual(gear([], 20.0), [])
        self.assertEqual(gear(["UV_HIGH"], 20.0)[0]["priority"], "RECOMMENDED")
        self.assertIn("墨镜", gear(["UV_HIGH"], 20.0)[0]["needs"])
        hot = gear(["HEAT_STRESS"], 33.0)[0]
        self.assertEqual(hot["priority"], "REQUIRED")
        self.assertEqual(hot["needs"], ["遮阳帽", "防晒霜", "防晒衣"])
        self.assertEqual(ar._canon_gear("冰袖"), "防晒衣")


if __name__ == "__main__":
    unittest.main()
