#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline unit tests for the supply (water / food) model and supply calibration.

Standard library only, no network:  python3 -m unittest discover tests
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import analyze_route as ar  # noqa: E402


def day(hours=6.0, km=15.0, gain=1000.0, loss=1000.0, temp=18.0, min_temp=10.0, min_app=8.0, n=1):
    return {"day": n, "hours": hours, "distance_km": km, "gain_m": gain, "loss_m": loss,
            "temp_ref_c": temp, "min_temp_c": min_temp, "min_apparent_c": min_app}


def plan(profile=None, style="day_light", pack=None, days=None, nights=0, high_alt=False, party="group"):
    prof = dict(ar.DEFAULT_PROFILE)
    prof.update(profile or {})
    return ar.build_supply_plan(prof, style, pack, days or [day()], nights, high_alt, party=party)


class SupplyPlanTest(unittest.TestCase):
    def test_missing_body_weight_uses_default(self):
        sp = plan()
        self.assertTrue(sp["body_weight_assumed"])
        self.assertEqual(sp["body_weight_kg"], ar.DEFAULT_BODY_WEIGHT_KG)
        self.assertTrue(any(n.startswith("profile.md 未填体重") for n in sp["notes"]))
        # Out-of-range weights count as missing too
        self.assertTrue(plan({"body_weight_kg": 10.0})["body_weight_assumed"])
        given = plan({"body_weight_kg": 60.0})
        self.assertFalse(given["body_weight_assumed"])
        self.assertEqual(given["body_weight_kg"], 60.0)

    def test_default_pack_by_style(self):
        self.assertEqual(plan(style="day_light")["pack_kg"], 6.0)
        self.assertEqual(plan(style="heavy_camp")["pack_kg"], 15.0)
        sp = plan(pack=8.0)
        self.assertFalse(sp["pack_assumed"])
        self.assertEqual(sp["pack_kg"], 8.0)

    def test_single_day_numbers(self):
        # energy = 76 x (0.6x15 + 1.0x10 + 0.3x10) x 1.2 + 70 x 6 = 2427.6 kcal
        sp = plan()
        d = sp["days"][0]
        self.assertEqual(d["energy_kcal"], 2430)
        self.assertEqual(d["water_temp_factor"], 1.0)
        self.assertAlmostEqual(d["water_l"], 2.9, places=1)        # 2427.6 x 1.2 ml
        self.assertEqual(sp["totals"]["water_l"], round(d["water_l"] + ar.RESERVE_WATER_L, 1))
        self.assertEqual(sp["totals"]["food_kcal"], int(round(2427.6 * 0.5 + 400, -1)))
        self.assertIsNone(sp["camp"])

    def test_multi_day_adds_camp(self):
        sp = plan({"body_weight_kg": 70.0}, style="heavy_camp",
                  days=[day(n=1), day(n=2, hours=5.0, km=12.0)], nights=1)
        self.assertEqual(len(sp["days"]), 2)
        camp = sp["camp"]
        self.assertEqual(camp["nights"], 1)
        self.assertEqual(camp["water_l_per_night"], ar.CAMP_WATER_L_PER_NIGHT)
        self.assertEqual(camp["meal_kcal_per_night"], int(round(18.0 * 70, -1)))
        self.assertEqual(sp["totals"]["camp_water_l"], ar.CAMP_WATER_L_PER_NIGHT)
        trail = sum(x["trail_food_kcal"] for x in sp["days"])
        # totals include trail food + camp meals + reserve (rounding tolerance 20 kcal)
        self.assertAlmostEqual(sp["totals"]["food_kcal"], trail + 1260 + 400, delta=20)
        self.assertTrue(any("营地做饭" in n for n in sp["notes"]))
        self.assertTrue(any("多日行程" in n for n in sp["notes"]))

    def test_cold_factors(self):
        warm = plan(days=[day(temp=18.0, min_app=8.0)])
        cold = plan(days=[day(temp=2.0, min_temp=-3.0, min_app=-8.0)])
        self.assertEqual(cold["days"][0]["water_temp_factor"], ar.WATER_TEMP_COLD)
        # feels-like <= 0 C adds 10 % energy
        self.assertAlmostEqual(cold["days"][0]["energy_kcal"] / warm["days"][0]["energy_kcal"],
                               ar.COLD_ENERGY_MULT, delta=0.01)
        self.assertTrue(cold["hot_drink"])
        self.assertTrue(any("保温杯" in n for n in cold["notes"]))
        self.assertEqual(plan(days=[day(temp=10.0)])["days"][0]["water_temp_factor"], 0.75)

    def test_hot_factors(self):
        self.assertEqual(plan(days=[day(temp=27.0)])["days"][0]["water_temp_factor"], 1.3)
        hot = plan(days=[day(temp=32.0, min_temp=24.0, min_app=26.0)])
        self.assertEqual(hot["days"][0]["water_temp_factor"], 1.6)
        self.assertTrue(hot["electrolytes"])
        self.assertTrue(any("电解质" in n and "25°C" in n for n in hot["notes"]))
        self.assertFalse(hot["hot_drink"])

    def test_high_altitude_and_personal_factors(self):
        base = plan()["days"][0]["water_l"]
        self.assertAlmostEqual(plan(high_alt=True)["days"][0]["water_l"] / base, ar.HIGH_ALT_WATER_MULT, delta=0.05)
        sp = plan({"water_factor": 1.5, "food_factor": 0.8})
        self.assertAlmostEqual(sp["days"][0]["water_l"] / base, 1.5, delta=0.05)
        self.assertEqual(sp["days"][0]["trail_food_kcal"], int(round(2427.6 * 0.5 * 0.8, -1)))

    def test_spot_hours_only(self):
        sp = plan(days=[{"day": 1, "hours": 6.0, "temp_ref_c": 18.0}])
        self.assertEqual(sp["days"][0]["energy_kcal"], int(round(76 * ar.SPOT_KCAL_PER_KG_H * 6.0, -1)))

    def test_per_person_and_weight_scaling(self):
        sp = plan({"body_weight_kg": 70.0})
        self.assertTrue(sp["per_person"])
        heavier = plan({"body_weight_kg": 80.0})
        k = sp["per_10kg_body"]
        # Linear in body weight: the per-10-kg coefficient matches a rerun at +10 kg
        self.assertAlmostEqual(heavier["totals"]["water_l"] - sp["totals"]["water_l"], k["water_l"], delta=0.1)
        self.assertAlmostEqual(heavier["totals"]["food_g"] - sp["totals"]["food_g"], k["food_g"], delta=10)
        self.assertGreater(k["water_l"], 0)
        self.assertGreater(k["food_g"], 0)
        # Camp meals scale with body weight as well
        camp = plan({"body_weight_kg": 70.0}, style="heavy_camp", days=[day(), day(n=2)], nights=1)
        camp80 = plan({"body_weight_kg": 80.0}, style="heavy_camp", days=[day(), day(n=2)], nights=1)
        self.assertAlmostEqual(camp80["totals"]["food_g"] - camp["totals"]["food_g"],
                               camp["per_10kg_body"]["food_g"], delta=10)

    def test_party_note(self):
        group = plan({"body_weight_kg": 70.0}, party="group")
        solo = plan({"body_weight_kg": 70.0}, party="solo")
        note = [n for n in group["notes"] if "同伴" in n]
        self.assertEqual(len(note), 1)
        self.assertIn("每人", note[0])
        self.assertIn("70 kg", note[0])
        self.assertIn("%g L" % group["per_10kg_body"]["water_l"], note[0])
        self.assertFalse(any("同伴" in n for n in solo["notes"]))
        self.assertTrue(any("同伴" in n for n in plan(party="beginner")["notes"]))

    def test_planned_for_calibrate(self):
        sp = plan(style="heavy_camp", days=[day(), day(n=2, hours=4.0, km=10.0)], nights=1)
        p = sp["planned_for_calibrate"]
        self.assertAlmostEqual(p["water_l"], sum(d["water_l"] for d in sp["days"]), places=1)
        self.assertEqual(p["food_g"], sum(d["trail_food_g"] for d in sp["days"]))


class CalibrateSupplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.profile = os.path.join(self.tmp.name, "profile.md")
        with open(self.profile, "w", encoding="utf-8") as f:
            f.write("# 画像\n\n```json\n%s\n```\n\n## 装备\n\n- 水具：有（2 L）\n"
                    % json.dumps(dict(ar.DEFAULT_PROFILE, body_weight_kg=70.0, water_factor=1.0), indent=2))

    def tearDown(self):
        self.tmp.cleanup()

    def calibrate(self, *extra):
        args = ar.build_parser().parse_args(
            ["calibrate", "--profile", self.profile, "--cache-dir", os.path.join(self.tmp.name, "cache")] + list(extra))
        return ar.run_calibrate(args)

    def read_params(self):
        params, loaded = ar.load_profile(self.profile)
        self.assertTrue(loaded)
        return params

    def test_water_smoothing_applied(self):
        out = self.calibrate("--water-planned-l", "2.0", "--water-used-l", "3.0", "--apply")
        cal = out["supply_calibration"]["water_factor"]
        self.assertEqual(cal["observed"], 1.5)
        self.assertEqual(cal["recommended"], 1.25)       # 0.5 x 1.0 + 0.5 x 1.5
        self.assertEqual(self.read_params()["water_factor"], 1.25)
        # Second hike smooths from the stored value: observed = 1.25 x 2/2.5 = 1.0
        out = self.calibrate("--water-planned-l", "2.5", "--water-used-l", "2.0", "--apply")
        self.assertAlmostEqual(out["supply_calibration"]["water_factor"]["recommended"], 1.12, places=2)
        # Markdown below the JSON block is preserved
        with open(self.profile, encoding="utf-8") as f:
            self.assertIn("- 水具：有（2 L）", f.read())

    def test_food_smoothing_with_alpha_dry_run(self):
        out = self.calibrate("--food-planned-g", "500", "--food-used-g", "250", "--alpha", "0.25")
        cal = out["supply_calibration"]["food_factor"]
        self.assertEqual(cal["observed"], 0.5)
        self.assertAlmostEqual(cal["recommended"], 0.88, places=2)   # 0.75 x 1.0 + 0.25 x 0.5
        self.assertFalse(out["applied"])
        self.assertEqual(self.read_params()["food_factor"], 1.0)

    def test_factor_clamped(self):
        out = self.calibrate("--water-planned-l", "1.0", "--water-used-l", "10.0", "--alpha", "1.0")
        self.assertEqual(out["proposed_updates"]["water_factor"], 2.0)
        out = self.calibrate("--water-factor", "0.1")
        self.assertEqual(out["proposed_updates"]["water_factor"], 0.5)

    def test_out_of_range_errors(self):
        with self.assertRaises(RuntimeError):
            self.calibrate("--water-planned-l", "0", "--water-used-l", "1.0")
        with self.assertRaises(RuntimeError):
            self.calibrate("--food-planned-g", "400", "--food-used-g", "-5")
        with self.assertRaises(RuntimeError):
            self.calibrate("--water-planned-l", "2.0")          # used amount missing
        with self.assertRaises(RuntimeError):
            self.calibrate("--body-weight-kg", "300", "--apply")
        with self.assertRaises(RuntimeError):
            self.calibrate("--apply")                           # nothing to apply
        self.assertEqual(self.read_params()["body_weight_kg"], 70.0)

    def test_body_weight_update(self):
        self.calibrate("--body-weight-kg", "65", "--apply")
        self.assertEqual(self.read_params()["body_weight_kg"], 65.0)


if __name__ == "__main__":
    unittest.main()
