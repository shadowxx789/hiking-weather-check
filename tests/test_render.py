#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline unit tests for render_report.py helpers (no Chrome needed)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import render_report as rr  # noqa: E402


def vis(models, value, others):
    return {"field": "visibility", "flag": "LOW_VISIBILITY_SINGLE_MODEL", "models": models,
            "value_m": value, "others": others}


class SingleModelLinesTest(unittest.TestCase):
    def test_route_nodes_merge_into_one_line(self):
        r = {"waypoints": [
            {"label": "起点", "single_model_alerts": [vis(["GFS"], 40, "CMA 最低 5080 m")]},
            {"label": "山顶（km 8.0）", "single_model_alerts": [vis(["GFS"], 20, "CMA 最低 3060 m")]},
            {"label": "终点", "single_model_alerts": []},
        ], "single_model_alerts": ["a", "b"]}
        lines = rr.single_model_lines(r)
        self.assertEqual(len(lines), 1)
        self.assertIn("起点、山顶", lines[0])
        self.assertIn("GFS 最低 20 m", lines[0])
        self.assertIn("CMA 最低 3060–5080 m", lines[0])

    def test_different_models_stay_separate(self):
        r = {"waypoints": [
            {"label": "A", "single_model_alerts": [vis(["GFS"], 40, "CMA 最低 900 m")]},
            {"label": "B", "single_model_alerts": [vis(["CMA"], 60, "GFS 最低 800 m")]},
        ]}
        self.assertEqual(len(rr.single_model_lines(r)), 2)

    def test_spot_segments_and_fallback(self):
        r = {"days": [{"date": "2026-12-17", "segments": {
            "morning": {"single_model_alerts": []},
            "afternoon": {"single_model_alerts": [vis(["GFS"], 80, "CMA 最低 30000 m")]},
        }}]}
        self.assertIn("12-17 午后", rr.single_model_lines(r)[0])
        # Old analysis JSON without structured records: keep the script's strings
        self.assertEqual(rr.single_model_lines({"single_model_alerts": ["x"]}), ["x"])


if __name__ == "__main__":
    unittest.main()
