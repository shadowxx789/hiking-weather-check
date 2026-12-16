#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for phase 4: 2500-3500 m reminders and the return-transport deadline."""

import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import analyze_route as ar  # noqa: E402

DAY = datetime.date(2026, 12, 19)


def at(hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime.datetime(2026, 12, 19, h, m)


class AltitudeTest(unittest.TestCase):
    def test_bands(self):
        self.assertEqual(ar.altitude_info(2499)["band"], "<2500")
        self.assertEqual(ar.altitude_info(2499)["reminders"], [])
        mid = ar.altitude_info(3100)
        self.assertEqual(mid["band"], "2500-3500")
        self.assertTrue(any("高原反应" in x for x in mid["reminders"]))
        self.assertTrue(any("下撤" in x for x in mid["reminders"]))
        self.assertTrue(any("紫外线" in x for x in mid["reminders"]))
        self.assertIn("未按海拔修正", mid["not_adjusted"])
        high = ar.altitude_info(4200)
        self.assertEqual(high["band"], ">3500")
        self.assertNotIn("not_adjusted", high)

    def test_sleeping_altitude(self):
        self.assertTrue(any("营地海拔 2900 m" in x for x in ar.altitude_info(3200, 2900)["reminders"]))
        self.assertFalse(any("营地海拔" in x for x in ar.altitude_info(3200, 2000)["reminders"]))

    def test_mid_band_keeps_thresholds(self):
        # 2500-3500 m must not get the > 3500 m pace / threshold corrections
        self.assertEqual(ar.pressure_levels_for_ele(3100), ["700hPa"])
        self.assertFalse(3100 > ar.HIGH_ALT_ELE_M)

    def gear(self, ele, flags=()):
        w = {"flags": list(flags), "median": {"temp_c": 10.0}, "worst_case": {"apparent_c": 8.0, "gust_ms": 3.0}}
        return ar.build_gear_checklist("day_light", "group", ele > 3500, float(ele), {}, [w], [])

    def test_mid_band_sun_gear(self):
        items = [g for g in self.gear(3000) if "防晒霜" in (g.get("needs") or [])]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["priority"], "RECOMMENDED")
        self.assertIn("墨镜", items[0]["needs"])
        self.assertFalse([g for g in self.gear(2000) if "防晒霜" in (g.get("needs") or [])])

    def test_mid_band_merges_into_heat_item(self):
        items = [g for g in self.gear(3000, ["UV_HIGH"]) if "防晒霜" in (g.get("needs") or [])]
        self.assertEqual(len(items), 1)
        self.assertIn("2500 m", items[0]["reason"])


class FinishDeadlineTest(unittest.TestCase):
    SUNSET = "2026-12-19T17:12"

    def test_sunset_only(self):
        fd = ar.resolve_finish_deadline(DAY, self.SUNSET, None, at("15:30"), 60)
        self.assertEqual(fd["source"], "sunset")
        self.assertEqual(fd["arrive_by"], "16:12")
        self.assertEqual(fd["buffer_min"], 102)
        self.assertFalse(fd["short"])
        self.assertEqual(len(fd["checks"]), 1)

    def test_bus_earlier_than_sunset(self):
        fd = ar.resolve_finish_deadline(DAY, self.SUNSET, "16:00", at("15:40"), 60)
        self.assertEqual(fd["source"], "latest_finish")
        self.assertEqual(fd["arrive_by"], "15:30")
        self.assertEqual(fd["buffer_min"], 20)
        self.assertTrue(fd["short"])                       # needs 30 min before the bus

    def test_compare_by_arrive_by(self):
        # Bus 16:30 needs arrival 16:00; sunset 17:12 with 90 min needs 15:42 -> sunset binds
        fd = ar.resolve_finish_deadline(DAY, self.SUNSET, "16:30", at("15:00"), 90)
        self.assertEqual(fd["source"], "sunset")
        self.assertEqual({c["source"] for c in fd["checks"]}, {"sunset", "latest_finish"})

    def test_no_sunset(self):
        fd = ar.resolve_finish_deadline(DAY, None, "17:00", at("15:00"), 60)
        self.assertEqual(fd["source"], "latest_finish")
        self.assertIsNone(ar.resolve_finish_deadline(DAY, None, None, at("15:00"), 60))

    def test_reserve_reason_follows_binding_deadline(self):
        bus = ar.resolve_finish_deadline(DAY, self.SUNSET, "16:00", at("15:40"), 60)
        self.assertEqual(ar.reserve_reasons_for("group", 92, 60, False, bus), ["回程余量不足"])
        ok = ar.resolve_finish_deadline(DAY, self.SUNSET, None, at("15:30"), 60)
        self.assertEqual(ar.reserve_reasons_for("group", 102, 60, False, ok), [])
        self.assertEqual(ar.reserve_reasons_for("group", 30, 60, False), ["日落余量不足"])

    def test_bad_time(self):
        with self.assertRaises(RuntimeError):
            ar.resolve_finish_deadline(DAY, self.SUNSET, "25:00", at("15:00"), 60)


if __name__ == "__main__":
    unittest.main()
