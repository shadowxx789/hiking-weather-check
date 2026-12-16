#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for phase 3: trip card, water sources and refill plan, risk-scaled
reserves, eating schedule, sweat-type water factor. Standard library only, no network."""

import datetime
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import analyze_route as ar  # noqa: E402
import render_report as rr  # noqa: E402

START = datetime.datetime(2026, 12, 19, 7, 30)


def track(n=101, km=10.0, lat0=31.0, lon0=117.0):
    """Straight north-south track of n points over about km kilometres."""
    step = km / 111.2 / (n - 1)
    pts = [{"lat": lat0 + i * step, "lon": lon0, "ele": 100.0, "time": None, "name": ""} for i in range(n)]
    return pts, ar.compute_cumulative_dist(pts)


def day(hours=6.0):
    return {"day": 1, "hours": hours, "distance_km": 15.0, "gain_m": 1000.0, "loss_m": 1000.0,
            "temp_ref_c": 18.0, "min_temp_c": 10.0, "min_apparent_c": 8.0}


def plan(profile=None, sweat=None, reasons=None, party="group"):
    prof = dict(ar.DEFAULT_PROFILE, body_weight_kg=70.0)
    prof.update(profile or {})
    return ar.build_supply_plan(prof, "day_light", None, [day()], 0, False, party=party,
                                sweat_type=sweat, reserve_reasons=reasons)


class TripCardTest(unittest.TestCase):
    def card(self, party="solo", lat=31.24, lon=117.09, buffer_h=2.0):
        return ar.build_trip_card("测试线", party, START, "虎洞村", lat, lon,
                                  START + datetime.timedelta(hours=9, minutes=12), "终点", 17.0,
                                  buffer_h, {"km": 10.2, "latest_turnaround": "12:19"})

    def test_alert_time_and_text(self):
        c = self.card()
        self.assertTrue(c["required"])
        self.assertEqual(c["eta_finish"], "2026-12-19T16:42")
        self.assertEqual(c["alert_at"], "2026-12-19T18:42")
        for s in ("测试线", "2026-12-19（周六）", "独行", "虎洞村", "07:30", "12:19", "km 10.2", "16:42", "18:42", "110"):
            self.assertIn(s, c["text"])
        self.assertEqual(c["rescue_numbers"], ["110", "119", "120"])

    def test_group_optional_and_buffer(self):
        c = self.card(party="group", buffer_h=3.0)
        self.assertFalse(c["required"])
        self.assertIn("结伴", c["text"])
        self.assertEqual(c["alert_at"], "2026-12-19T19:42")

    def test_outside_china_needs_local_number(self):
        c = self.card(lat=46.5, lon=8.0)
        self.assertEqual(c["rescue_numbers"], [])
        self.assertTrue(c["rescue_numbers_needed"])
        self.assertNotIn("110", c["text"])

    def test_alarm_next_day_shows_date(self):
        c = ar.build_trip_card("夜线", "solo", START, "起点", 31.0, 117.0,
                               START + datetime.timedelta(hours=15), "终点", 20.0)
        self.assertIn("12-20 00:30", c["text"])

    def test_gpx_names(self):
        with tempfile.NamedTemporaryFile("w", suffix=".gpx", delete=False, encoding="utf-8") as f:
            f.write('<?xml version="1.0"?><gpx xmlns="http://www.topografix.com/GPX/1/1"><extensions>'
                    "<name>2024-12-08 牛王寨蝴蝶线</name><PosStartName>虎洞村</PosStartName></extensions>"
                    '<trk><trkseg><trkpt lat="31" lon="117"/><trkpt lat="31.01" lon="117"/></trkseg></trk></gpx>')
        try:
            self.assertEqual(ar.gpx_names(f.name), {"name": "牛王寨蝴蝶线", "start_name": "虎洞村"})
        finally:
            os.remove(f.name)


class WaterSourceTest(unittest.TestCase):
    def test_find_from_wpt_names(self):
        pts, cum = track()
        wpts = [
            {"lat": pts[30]["lat"], "lon": pts[30]["lon"] + 0.001, "name": "山泉水源"},   # ~95 m off track
            {"lat": pts[60]["lat"], "lon": pts[60]["lon"], "name": "王家山庄"},
            {"lat": pts[50]["lat"], "lon": pts[50]["lon"], "name": "温泉酒店"},          # not a water source
            {"lat": pts[70]["lat"], "lon": pts[70]["lon"] + 0.01, "name": "小溪"},       # ~950 m off track
            {"lat": pts[80]["lat"], "lon": pts[80]["lon"], "name": "右转"},
        ]
        found = ar.find_water_sources(pts, cum, wpts)
        self.assertEqual([s["name"] for s in found], ["山泉水源", "王家山庄"])
        self.assertTrue(all(not s["confirmed"] for s in found))
        self.assertEqual([s["kind"] for s in found], ["natural", "shop"])

    def test_user_sources_confirmed_and_replace_gpx(self):
        pts, cum = track()
        wpts = [{"lat": pts[30]["lat"], "lon": pts[30]["lon"], "name": "泉"}]
        found = ar.find_water_sources(pts, cum, wpts, "3.0,7.5")
        self.assertEqual(len(found), 2)
        self.assertTrue(all(s["confirmed"] for s in found))
        by_name = ar.find_water_sources(pts, cum, wpts, "泉")
        self.assertEqual(len(by_name), 1)
        self.assertTrue(by_name[0]["confirmed"])
        with self.assertRaises(RuntimeError):
            ar.find_water_sources(pts, cum, wpts, "99")
        with self.assertRaises(RuntimeError):
            ar.find_water_sources(pts, cum, wpts, "不存在的地名")

    def test_out_and_back_passes_twice(self):
        pts, _ = track(n=51, km=5.0)
        pts = pts + list(reversed(pts[:-1]))
        cum = ar.compute_cumulative_dist(pts)
        wpts = [{"lat": pts[20]["lat"], "lon": pts[20]["lon"], "name": "溪边取水"}]
        kms = [s["km"] for s in ar.find_water_sources(pts, cum, wpts)]
        self.assertEqual(len(kms), 2)
        self.assertAlmostEqual(kms[0] + kms[1], 10.0, delta=0.2)


class RefillPlanTest(unittest.TestCase):
    DAY = [{"day": 1, "water_l": 3.0, "start_h": 0.0, "end_h": 6.0, "start_km": 0.0, "end_km": 15.0}]

    def src(self, km, h, confirmed=True, kind="natural"):
        return {"km": km, "h": h, "eta": "10:30", "name": "泉", "kind": kind, "confirmed": confirmed}

    def test_split_by_time(self):
        rp = ar.build_refill_plan(self.DAY, [self.src(7.5, 3.0)], 0.5)
        d = rp["days"][0]
        self.assertEqual(d["start_carry_l"], 2.0)          # 1.5 L + 0.5 L reserve
        self.assertEqual(d["refills"][0]["fill_to_l"], 2.0)
        self.assertEqual(rp["capacity_l"], 2.0)
        self.assertIn("出发带 2.0 L，在 km 7.5（泉）补到 2.0 L", rp["text"][0])
        self.assertIn("过滤", rp["text"][0])
        self.assertFalse(rp["has_unconfirmed"])

    def test_unconfirmed_keeps_full_capacity(self):
        rp = ar.build_refill_plan(self.DAY, [self.src(7.5, 3.0, confirmed=False, kind="shop")], 0.5)
        self.assertIn("未确认", rp["text"][0])
        self.assertTrue(rp["has_unconfirmed"])
        self.assertEqual(rp["capacity_l"], 3.5)           # bottles still hold the whole day
        self.assertNotIn("过滤", rp["text"][0])

    def test_sources_at_ends_ignored(self):
        rp = ar.build_refill_plan(self.DAY, [self.src(0.1, 0.05), self.src(14.9, 5.95)], 0.5)
        self.assertEqual(rp["text"], [])
        self.assertIsNone(ar.build_refill_plan(self.DAY, [], 0.5))

    def test_attach_refill_notes_and_gear(self):
        sp = plan()
        sp["notes"].append("饮水 ≥3 L（约 3 kg），确认途中能否补水，能补就少背")
        ar.attach_refill(sp, ar.build_refill_plan(self.DAY, [self.src(7.5, 3.0)], 0.5))
        self.assertFalse(any(n.startswith("饮水 ≥3 L") for n in sp["notes"]))
        items = ar.build_gear_checklist("day_light", "group", False, 500.0, {}, [], [], supply=sp)
        water = [g for g in items if g["needs"] == ["水具"]][0]
        self.assertEqual(water["item"], "水具（容量 ≥ 2.0 L）")
        self.assertTrue(any(g["needs"] == ["净水"] for g in items))


class ReserveAndSweatTest(unittest.TestCase):
    def test_reserve_reasons(self):
        self.assertEqual(ar.reserve_reasons_for("solo", 30, 90, True), ["独行", "日落余量不足", "积雪减速"])
        self.assertEqual(ar.reserve_reasons_for("group", 120, 60, False), [])
        self.assertEqual(ar.reserve_reasons_for("group", None, None, False), [])

    def test_reserve_raised_per_reason(self):
        base = plan()
        two = plan(reasons=["独行", "积雪减速"])
        self.assertEqual(two["totals"]["reserve_water_l"], ar.RESERVE_WATER_L + 2 * ar.RESERVE_RISK_WATER_L)
        self.assertEqual(two["totals"]["reserve_food_kcal"], ar.RESERVE_FOOD_KCAL + 2 * ar.RESERVE_RISK_KCAL)
        self.assertAlmostEqual(two["totals"]["water_l"] - base["totals"]["water_l"], 0.5, delta=0.1)
        self.assertEqual(two["planned_for_calibrate"], base["planned_for_calibrate"])
        self.assertTrue(any(n.startswith("余量上调（独行、积雪减速）") for n in two["notes"]))

    def test_sweat_type_initial_value(self):
        self.assertEqual(ar.resolve_water_factor({"water_factor": None}, "易出汗"), (1.2, "sweat_type"))
        self.assertEqual(ar.resolve_water_factor({"water_factor": None}, "常规"), (1.0, "default"))
        self.assertEqual(ar.resolve_water_factor({"water_factor": 0.9}, "易出汗"), (0.9, "profile"))
        sweaty = plan(sweat="易出汗")
        self.assertAlmostEqual(sweaty["days"][0]["water_l"] / plan()["days"][0]["water_l"], 1.2, delta=0.05)
        self.assertTrue(any("易出汗" in n for n in sweaty["notes"]))
        self.assertEqual(plan({"water_factor": 1.1}, sweat="易出汗")["water_factor_source"], "profile")

    def test_load_sweat_type(self):
        cases = {"- **耐寒与出汗体质**：易出汗\n": "易出汗", "- 耐寒与出汗体质：常规（不怕冷）\n": "常规",
                 "- **耐寒与出汗体质**：易出汗 / 偏怕冷 / 常规\n": None, "- 别的：易出汗\n": None}
        for text, want in cases.items():
            with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
                f.write("# 画像\n" + text)
            try:
                self.assertEqual(ar.load_sweat_type(f.name), want, text)
            finally:
                os.remove(f.name)

    def test_calibrate_starts_from_sweat_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "profile.md")
            with open(path, "w", encoding="utf-8") as f:
                f.write('```json\n{"water_factor": null}\n```\n- 耐寒与出汗体质：易出汗\n')
            args = ar.build_parser().parse_args(["calibrate", "--profile", path, "--water-planned-l", "3.0",
                                                 "--water-used-l", "3.0"])
            out = ar.run_calibrate(args)
            self.assertEqual(out["supply_calibration"]["water_factor"]["previous"], 1.2)
            self.assertAlmostEqual(out["proposed_updates"]["water_factor"], 1.2, places=2)


class EatScheduleTest(unittest.TestCase):
    def test_spacing_and_split(self):
        s = ar.build_eat_schedule(1, START, 6.0, 1200, [])
        self.assertEqual(len(s), 4)                         # every 1.2 h
        self.assertEqual(s[0]["time"], "08:42")
        self.assertEqual({x["kcal"] for x in s}, {300})
        self.assertEqual(s[0]["food_g"], 80)
        # n stops split the day into n + 1 gaps of 1.0-1.5 h
        self.assertTrue(1.0 <= 6.0 / (len(s) + 1) <= 1.5)

    def test_snap_to_node(self):
        s = ar.build_eat_schedule(1, START, 6.0, 1200, [(1.4, "垭口"), (5.9, "终点")])
        self.assertEqual(s[0]["where"], "垭口")
        self.assertTrue(s[0]["at_node"])
        self.assertEqual(s[0]["time"], "08:54")

    def test_short_day_no_stops(self):
        self.assertEqual(ar.build_eat_schedule(1, START, 1.4, 300, []), [])
        self.assertEqual(len(ar.build_eat_schedule(1, START, 2.0, 300, [])), 1)

    def test_eat_line(self):
        sp = {"eat_schedule": [
            {"day": 1, "time": "08:48", "km": 1.5, "at_node": False, "where": "A→B（km 1.5）", "kcal": 300, "food_g": 70},
            {"day": 1, "time": "12:48", "km": 7.9, "at_node": True, "where": "起风尖（最高点）", "kcal": 300, "food_g": 70}]}
        self.assertEqual(rr.eat_line(sp), "进食：08:48 km 1.5 · 12:48 起风尖，每次约 300 kcal（70 g）")
        self.assertEqual(rr.eat_line(sp, compact=True), "进食：08:48 · 12:48 起风尖，每次约 300 kcal（70 g）")


if __name__ == "__main__":
    unittest.main()
