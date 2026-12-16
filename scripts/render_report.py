#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
render_report.py — turn analyze_route.py JSON + agent brief into a PDF brief.

Python 3.9+ standard library only. PDF conversion uses a locally installed
Chrome/Chromium in headless mode; without one the script writes the HTML and
exits with code 3 so the agent can fall back to a Markdown brief.

Two layout presets share the same content and section order:
  mobile  120 mm wide single column, 11 pt body, long page; for phone / chat.
  a4      A4 portrait, two-column KPI and gear blocks; for printing.
Pass --preset mobile|a4|both. The agent asks the user which one before rendering.

Numbers (distance, ETA, turnaround, precip, nodes, elevation profile) come from
the analyze JSON. Judgement text comes from a brief JSON written by the agent.
Length limits keep the verdict block compact; longer text is cut with "…" and
reported in "warnings".

The analysis JSON and brief are copied next to the PDF as
<date>_<route>.analysis.json / .brief.json (paths in "saved"), so post-hike
calibration and rerun comparison can read the previous run from reports/.

Brief JSON (only verdict is required):
{
  "title": "示例山 · 环线",                       # <= 24 chars
  "subtitle": "07:30 出发 · 结伴轻装",            # <= 30 chars
  "verdict": "CAUTION",                          # GO / CAUTION / NO-GO
  "verdict_tag": "补装备 + 时间压线",              # <= 10 chars, shown in the badge
  "headline": "能走，但 13:42 过不了 km 8.0 就下撤",  # <= 40 chars, one sentence
  "reasons": ["日落余量 10 min，要求 60 min", "缺防风手套、急救包"],  # <= 3 items, <= 40 chars each
  "key_metric": "daylight_buffer_min",           # KPI to highlight: daylight_buffer_min /
                                                 # latest_turnaround / eta_finish / distance
  "precip_notes": ["进入下撤段之前穿好冰爪"],       # <= 2 items, <= 60 chars each
  "risks": ["折返：13:42 前要过 km 8.0"],          # <= 5 items, <= 60 chars each
  "gear": [{"mark": "gap", "text": "防风手套：带两副普通手套轮换"}],  # mark: gap / confirm / ok
  "supply": ["山庄可买水，出发带 1.5 L 即可"],    # <= 3 items, <= 50 chars each; numbers
                                                 # come from supply_plan, write only route-specific advice
  "layering": ["上坡：内层 + 抓绒，冲锋衣进包"],   # <= 4 items, <= 50 chars each
  "assumptions": "07:30 出发 · 结伴 · 四模型"     # <= 60 chars
}
"""

import argparse
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_REPORT_DIR = os.path.expanduser("~/.config/hiking-weather-check/reports")
MODEL_ORDER = ["ECMWF", "GFS", "ICON", "CMA"]
WMO_CN = {
    0: "晴", 1: "少云", 2: "多云", 3: "阴", 45: "雾", 48: "雾凇雾",
    51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨", 56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "米雪", 80: "阵雨", 81: "阵雨", 82: "强阵雨",
    85: "阵雪", 86: "强阵雪", 95: "雷暴", 96: "雷暴冰雹", 99: "雷暴冰雹",
}
PHASE_CN = {"rain": "雨", "snow": "雪", "freezing_drizzle": "冻毛毛雨", "freezing_rain": "冻雨", "mixed": "雨夹雪"}
AGREE_CN = {"HIGH": "高", "MEDIUM": "中", "LOW": "低"}
VERDICT_STYLE = {
    # badge background, light panel background, accent
    "GO": ("#1f7a4d", "#eaf6ef", "#1f7a4d"),
    "CAUTION": ("#b7791f", "#fdf6e7", "#b7791f"),
    "NO-GO": ("#b42318", "#fdecea", "#b42318"),
}
MARK = {"gap": "❌", "confirm": "⚠️", "ok": "✅", "info": "•"}
MARK_ORDER = {"gap": 0, "confirm": 1, "ok": 2, "info": 3}
CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge",
]
LIMITS = {
    "title": 24, "subtitle": 30, "verdict_tag": 10, "headline": 40, "assumptions": 60,
    "reasons": (3, 40), "precip_notes": (2, 60), "risks": (5, 60), "gear_text": 40, "layering": (4, 50),
    "supply": (3, 50),
}

# Layout presets. Everything that differs between mobile and print lives here.
PRESETS: Dict[str, Dict[str, Any]] = {
    "mobile": {
        "label": "手机版",
        "page": "@page { size: 120mm 1000mm; margin: 6mm 5mm; }",
        "body_pt": 11.0,
        "table_pt": 10.0,
        "kpi_cols": 2,
        "gear_cols": 1,
        "svg_w": 420, "svg_h": 200, "svg_font": 12,
        "max_pages": None,
        "extra_css": "",
    },
    "a4": {
        "label": "A4 打印版",
        "page": "@page { size: A4; margin: 12mm 13mm; }",
        "body_pt": 10.5,
        "table_pt": 9.5,
        "kpi_cols": 4,
        "gear_cols": 2,
        "svg_w": 680, "svg_h": 190, "svg_font": 10,
        "max_pages": 2,
        # Print density: tighter rows and headings so a single-day brief fits 2 pages
        "extra_css": "th, td { padding:3px 4px; } h2 { margin:12px 0 6px; padding-bottom:3px; } "
                     ".callout { padding:5px 9px; margin:4px 0; } .verdict { padding:8px 11px; margin:6px 0 8px; }",
    },
}

e = html.escape


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def find_chrome(explicit: Optional[str]) -> Optional[str]:
    for c in ([explicit] if explicit else []) + [os.environ.get("CHROME_PATH", "")] + CHROME_CANDIDATES:
        if not c:
            continue
        if os.path.isabs(c) and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
        found = shutil.which(c)
        if found:
            return found
    return None


def safe_filename(s: str) -> str:
    s = re.sub(r"[\\/:*?\"<>|\s·]+", "", s)
    return s[:60] or "route"


def clip(text: str, limit: int, field: str, warnings: List[str]) -> str:
    text = (text or "").strip()
    if len(text) > limit:
        warnings.append("%s 超过 %d 字（%d 字），已截断" % (field, limit, len(text)))
        return text[: limit - 1] + "…"
    return text


def clip_list(items: List[str], limits: Tuple[int, int], field: str, warnings: List[str]) -> List[str]:
    max_n, max_len = limits
    items = [i for i in (items or []) if i]
    if len(items) > max_n:
        warnings.append("%s 超过 %d 条（%d 条），只保留前 %d 条" % (field, max_n, len(items), max_n))
        items = items[:max_n]
    return [clip(i, max_len, "%s[%d]" % (field, k), warnings) for k, i in enumerate(items)]


def normalize_brief(brief: Dict[str, Any], warnings: List[str]) -> Dict[str, Any]:
    b = dict(brief)
    # Backward compatibility with the first brief format
    if not b.get("headline") and b.get("verdict_note"):
        b["headline"] = b["verdict_note"]
    for k in ("title", "subtitle", "verdict_tag", "headline", "assumptions"):
        if b.get(k):
            b[k] = clip(b[k], LIMITS[k], k, warnings)
    for k in ("reasons", "precip_notes", "risks", "layering", "supply"):
        b[k] = clip_list(b.get(k) or [], LIMITS[k], k, warnings)
    gear = []
    for g in b.get("gear") or []:
        gear.append({"mark": g.get("mark", "info"), "text": clip(g.get("text", ""), LIMITS["gear_text"], "gear", warnings)})
    b["gear"] = gear
    return b


def ul(items: List[str], cls: str = "") -> str:
    if not items:
        return ""
    return '<ul class="%s">' % cls + "".join("<li>%s</li>" % e(i) for i in items) + "</ul>"


def short_where(where: str) -> str:
    """'A→B（km 3.4）' -> 'A→B'; keeps tables narrow."""
    return re.sub(r"（km [\d.]+）", "", where or "")


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #
def verdict_block(r: Dict[str, Any], b: Dict[str, Any]) -> str:
    verdict = (b.get("verdict") or "CAUTION").upper()
    badge, panel, accent = VERDICT_STYLE.get(verdict, VERDICT_STYLE["CAUTION"])
    out = '<section class="verdict" style="background:%s;border-left-color:%s">' % (panel, accent)
    out += '<div class="vhead"><span class="badge" style="background:%s">%s</span>' % (badge, e(verdict))
    if b.get("verdict_tag"):
        out += '<span class="vtag" style="color:%s">%s</span>' % (accent, e(b["verdict_tag"]))
    out += "</div>"
    if b.get("headline"):
        out += '<p class="headline">%s</p>' % e(b["headline"])
    out += ul(b.get("reasons", []), "reasons")
    out += "</section>"
    return out


def kpis(r: Dict[str, Any], b: Dict[str, Any]) -> str:
    S = r.get("route_summary") or {}
    if not S:
        return ""
    pnr = S.get("point_of_no_return") or {}
    sp = S.get("snow_pace") or {}
    buf = S.get("daylight_buffer_min")
    req = S.get("required_buffer_min")
    fd = S.get("finish_deadline") or {}
    if fd.get("source") == "latest_finish":
        # The last bus (etc.) is tighter than sunset: show that margin instead
        last_cell = ("daylight_buffer_min", "回程余量", "%s min" % fd.get("buffer_min"),
                     "截止 %s · 要求 ≥ %s" % (fd.get("time"), fd.get("required_buffer_min")))
        buf, req = fd.get("buffer_min"), fd.get("required_buffer_min")
    else:
        last_cell = ("daylight_buffer_min", "日落余量", "%s min" % buf,
                     "日落 %s · 要求 ≥ %s" % ((S.get("sunset") or "")[11:], req))
    cells = [
        ("distance", "距离 / 爬升", "%s km" % S.get("distance_km"), "爬升 %s m" % S.get("elevation_gain_m")),
        ("eta_finish", "预计到终点", (S.get("eta_finish") or "")[11:],
         "%s h%s" % (S.get("naismith_est_hours"), "，含积雪 ×%s" % sp["multiplier"] if sp.get("applied") else "")),
        ("latest_turnaround", "最晚折返", pnr.get("latest_turnaround", "—"),
         "km %s 处" % pnr["km"] if pnr.get("km") is not None else ""),
        last_cell,
    ]
    key = b.get("key_metric")
    if not key and buf is not None and req is not None and buf < req:
        key = "daylight_buffer_min"
    out = '<div class="kpis">'
    for cid, k, v, sub in cells:
        hot = " hot" if cid == key else ""
        out += '<div class="kpi%s"><span class="k">%s</span><b>%s</b><span class="sub">%s</span></div>' % (
            hot, e(k), e(str(v)), e(sub))
    return out + "</div>"


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _pct(own: float, ref: float) -> str:
    return "%+.1f%%" % ((own - ref) / ref * 100.0) if ref else "—"


def gpx_ext_line(r: Dict[str, Any]) -> str:
    """One small line comparing the GPX file's own distance / gain with the
    script's. Reference only; the line is omitted when any of the four values
    (file or script, distance or gain) is missing."""
    ext = (r.get("meta") or {}).get("gpx_extensions") or {}
    S = r.get("route_summary") or {}
    fd, fg = _num(ext.get("distance_m")), _num(ext.get("elevation_gain_m"))
    od, og = _num(S.get("distance_km")), _num(S.get("elevation_gain_m"))
    if not ext.get("present") or None in (fd, fg, od, og) or fd <= 0 or fg <= 0:
        return ""
    return ('<p class="cap gpxext">轨迹自带 %.2f km / +%d m；脚本自算 %.2f km / +%d m'
            '（距离 %s，爬升 %s，以自算为准）</p>') % (
        fd / 1000.0, round(fg), od, round(og), _pct(od * 1000.0, fd), _pct(og, fg))


def _label_positions(points: List[Tuple[float, float, str]], width: float, font: int) -> List[Tuple[float, float, str, str]]:
    """Place labels above the curve first, then below; never overlap each other or markers."""
    placed: List[Tuple[float, float, float, float]] = []
    for x, y, _ in points:
        placed.append((x - 5, y - 5, x + 5, y + 5))
    out = []
    for x, y, text in sorted(points, key=lambda p: p[0]):
        w = sum(font * (1.0 if ord(ch) > 0x2E80 else 0.58) for ch in text) + 4
        h = font + 2
        best = None
        for dy in (-(h + 2), -(2 * h + 4), h + 8, 2 * h + 10, -(3 * h + 6)):
            for anchor in ("middle", "start", "end"):
                lx = x + (4 if anchor == "start" else (-4 if anchor == "end" else 0))
                x0 = lx - (0 if anchor == "start" else (w if anchor == "end" else w / 2))
                if x0 < 1 or x0 + w > width - 1:
                    continue
                ly = y + dy
                box = (x0, ly - h + 2, x0 + w, ly + 2)
                if box[1] < 14:
                    continue
                if all(box[2] < q[0] or box[0] > q[2] or box[3] < q[1] or box[1] > q[3] for q in placed):
                    best = (lx, ly, anchor, box)
                    break
            if best:
                break
        if not best:
            lx, ly, anchor = x, y - (h + 2), "middle"
            best = (lx, ly, anchor, (x - w / 2, ly - h, x + w / 2, ly))
        placed.append(best[3])
        out.append((best[0], best[1], text, best[2]))
    return out


def profile_svg(r: Dict[str, Any], waypoints: List[Dict[str, Any]], P: Dict[str, Any]) -> str:
    prof = r.get("elevation_profile") or []
    S = r.get("route_summary") or {}
    if len(prof) < 2:
        return ""
    W, H, F = P["svg_w"], P["svg_h"], P["svg_font"]
    pad_l, pad_r, top, bottom = 8, 8, 30, 20
    total = prof[-1][0] or 1.0
    emax = max(p[1] for p in prof)
    emin = min(p[1] for p in prof)
    lo = max(0.0, emin - (emax - emin) * 0.15)
    hi = emax + (emax - lo) * 0.45
    X = lambda d: pad_l + d / total * (W - pad_l - pad_r)
    Y = lambda v: H - bottom - (v - lo) / max(1.0, hi - lo) * (H - top - bottom)
    poly = " ".join("%.1f,%.1f" % (X(d), Y(v)) for d, v in prof)
    svg = '<svg viewBox="0 0 %d %d" width="100%%" style="font-size:%dpx">' % (W, H, F)
    svg += '<polygon points="%.1f,%.1f %s %.1f,%.1f" fill="#e9eef2"/>' % (X(0), Y(lo), poly, X(total), Y(lo))
    svg += '<polyline points="%s" fill="none" stroke="#3b5a70" stroke-width="1.8"/>' % poly
    pnr = S.get("point_of_no_return") or {}
    if pnr.get("km") is not None:
        x = X(pnr["km"])
        svg += '<line x1="%.1f" x2="%.1f" y1="%d" y2="%d" stroke="#b42318" stroke-width="1.2" stroke-dasharray="4 3"/>' % (x, x, F + 4, H - bottom)
        txt = "折返 km %s · 最晚 %s" % (pnr["km"], pnr.get("latest_turnaround", "—"))
        anchor = "end" if x > W * 0.55 else "start"
        svg += '<text x="%.1f" y="%d" text-anchor="%s" fill="#b42318" font-weight="600">%s</text>' % (
            x + (-5 if anchor == "end" else 5), F + 2, anchor, e(txt))
    pts = []
    for w in waypoints:
        x, y = X(w["km"]), Y(w["ele_m"])
        ice = any(f in (w.get("flags") or []) for f in ("ICE_RISK", "FREEZING_PRECIP"))
        svg += '<circle cx="%.1f" cy="%.1f" r="4" fill="%s" stroke="#fff" stroke-width="1.2"/>' % (
            x, y, "#b42318" if ice else "#3b5a70")
        pts.append((x, y, short_where(w["label"])))
    for lx, ly, text, anchor in _label_positions(pts, W, F):
        svg += '<text x="%.1f" y="%.1f" text-anchor="%s" fill="#1f2a30">%s</text>' % (lx, ly, anchor, e(text))
    step = 2 if total <= 16 else (5 if total <= 40 else 10)
    k = 0
    while k <= total + 0.01:
        anchor = "start" if k == 0 else ("end" if X(k) > W - 20 else "middle")
        svg += '<text x="%.1f" y="%d" text-anchor="%s" fill="#8a97a0">%dkm</text>' % (X(k), H - 4, anchor, k)
        k += step
    svg += "</svg>"
    svg += '<p class="cap"><span class="dot red"></span>暗冰 / 冻雨路段　<span class="dot"></span>其他节点</p>'
    return svg


SEG_CN = {"morning": "上午", "afternoon": "午后", "night": "夜间"}


def _single_model_records(r: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
    """(where, record) for every single-model downgrade, in route / spot order."""
    out: List[Tuple[str, Dict[str, Any]]] = []
    wps = r.get("waypoints") or [w for d in r.get("days", []) for w in d.get("waypoints", [])]
    for w in wps:
        for a in w.get("single_model_alerts") or []:
            out.append((short_where(w.get("label", "")), a))
    for d in r.get("days", []):
        for k, seg in (d.get("segments") or {}).items():
            for a in seg.get("single_model_alerts") or []:
                out.append(("%s %s" % (d["date"][5:], SEG_CN.get(k, k)), a))
    return out


def single_model_lines(r: Dict[str, Any]) -> List[str]:
    """Merge single-model downgrades that share a field and model into one line:
    every place is still named, with the worst reading and the other models' range.
    Falls back to the script's per-node strings when no structured records exist."""
    recs = _single_model_records(r)
    if not recs:
        return list(r.get("single_model_alerts") or [])
    groups: Dict[Tuple[str, str], List[Tuple[str, Dict[str, Any]]]] = {}
    for where, a in recs:
        groups.setdefault((a.get("field", ""), "/".join(a.get("models") or [])), []).append((where, a))
    lines = []
    for (field, models), items in groups.items():
        places = []
        for where, _ in items:
            if where not in places:
                places.append(where)
        if field == "visibility":
            worst = min(a.get("value_m", 0) for _, a in items)
            others: Dict[str, List[float]] = {}
            for _, a in items:
                for m, v in re.findall(r"(\w+) 最低 (\d+(?:\.\d+)?) m", a.get("others") or ""):
                    others.setdefault(m, []).append(float(v))
            rng = "，".join("%s 最低 %s m" % (m, ("%d" % min(v)) if min(v) == max(v) else "%d–%d" % (min(v), max(v)))
                           for m, v in others.items())
            lines.append("能见度 < 200 m 仅 %s 单模型触发，降为黄灯：%s（%s 最低 %d m%s）" % (
                models, "、".join(places), models, worst, "；" + rng if rng else ""))
        else:
            worst = max(a.get("value", 0) for _, a in items)
            lines.append("CAPE 仅 %s 单模型触发，降为黄灯：%s（最高 %d J/kg）" % (models, "、".join(places), worst))
    return lines


def _hour_has_precip(h: Dict[str, Any]) -> bool:
    return any((v or 0.0) >= 0.1 for v in h["per_model_mm"].values()) or bool(h.get("freezing_models"))


def precip_section(pt: Dict[str, Any], notes: List[str], single: List[str]) -> str:
    if not pt:
        return ""
    hours = [h for h in pt.get("hours", []) if h.get("where") not in ("出发前", "已下山")] or pt.get("hours", [])
    models = [m for m in MODEL_ORDER if any(h["per_model_mm"].get(m) is not None for h in hours)]
    out = '<p class="lead">%s</p>' % e(pt.get("conclusion", ""))

    # One row per wet hour; consecutive dry hours collapse into one row.
    out += '<table class="precip"><tr><th>时刻</th><th class="l">你在</th>'
    out += "".join("<th>%s</th>" % m for m in models) + "<th>相态</th></tr>"
    i = 0
    while i < len(hours):
        h = hours[i]
        if not _hour_has_precip(h):
            j = i
            while j + 1 < len(hours) and not _hour_has_precip(hours[j + 1]):
                j += 1
            span = h["hour"][:2] if i == j else "%s–%s" % (h["hour"][:2], hours[j]["hour"][:2])
            where = short_where(h.get("where", "")) if i == j else "%s → %s" % (
                short_where(h.get("where", "")).split("→")[0], short_where(hours[j].get("where", "")).split("→")[-1])
            out += '<tr class="dry"><td>%s</td><td class="l">%s</td><td colspan="%d">无降水</td><td>—</td></tr>' % (
                span, e(where), len(models))
            i = j + 1
            continue
        cells = ""
        for m in models:
            v = h["per_model_mm"].get(m)
            if v is None:
                cells += '<td class="na">—</td>'
            elif v >= 0.1:
                cls = "m" if v >= 0.5 else "lt"
                cells += '<td class="%s">%g</td>' % (cls, v)
            else:
                cells += '<td class="z">%g</td>' % v
        ph = h.get("phase")
        fz = ph in ("freezing_drizzle", "freezing_rain")
        out += "<tr><td>%s</td><td class='l'>%s</td>%s<td class='%s'>%s</td></tr>" % (
            h["hour"][:2], e(short_where(h.get("where", ""))), cells, "fz" if fz else "", e(PHASE_CN.get(ph, "—") if ph else "—"))
        i += 1
    out += "</table>"
    gp = pt.get("grid_point") or {}
    out += '<p class="cap">单位 mm/h。取%s「%s」%s m 格点，%s 家报降水。</p>' % (
        e(gp.get("source", "")), e(short_where(gp.get("label", ""))), gp.get("ele_m", ""), e(pt.get("models_reporting_precip", "")))
    for n in notes:
        out += '<div class="callout red">%s</div>' % e(n)
    for s in single:
        out += '<div class="callout amber">%s</div>' % e(s)
    return out


def spot_precip_section(r: Dict[str, Any], notes: List[str], single: List[str]) -> str:
    out = ""
    for d in r.get("days", []):
        out += '<div class="day"><b>%s</b>' % e(d["date"])
        for k, cn in (("morning", "上午"), ("afternoon", "午后"), ("night", "夜间")):
            p = (d["segments"].get(k) or {}).get("precip") or {}
            out += '<p><span class="seg">%s</span>%s</p>' % (cn, e(p.get("conclusion", "—")))
        out += "</div>"
    for n in notes:
        out += '<div class="callout red">%s</div>' % e(n)
    for s in single:
        out += '<div class="callout amber">%s</div>' % e(s)
    return out


def _feels_cell(x: Dict[str, Any]) -> str:
    """Worst feels-like for the nodes tables: heat index on hot windows, else the
    coldest apparent temperature."""
    hi = x.get("heat_index_c")
    if hi is not None:
        return "<b>%s°C</b><span class='sub'>热指数</span>" % hi
    return "<b>%s°C</b>" % x.get("apparent_c")


def nodes_table(waypoints: List[Dict[str, Any]]) -> str:
    out = ('<table class="nodes"><tr><th class="l">节点</th><th>到达</th><th>体感最坏</th>'
           '<th>阵风最坏</th><th>路面</th></tr>')
    for w in waypoints:
        x = w.get("worst_case", {})
        fl = w.get("flags") or []
        road = "冻毛毛雨" if "FREEZING_PRECIP" in fl else ("暗冰" if "ICE_RISK" in fl else "—")
        eta = w.get("eta") or (w.get("eta_window", "")[:5])
        out += ("<tr><td class='l'><b>%s</b><span class='sub'>km %s · %s m</span></td><td>%s</td>"
                "<td>%s</td><td>%s m/s</td><td class='%s'>%s</td></tr>") % (
            e(short_where(w["label"])), w["km"], w["ele_m"], e(eta), _feels_cell(x), x.get("gust_ms"),
            "fz" if road != "—" else "", road)
    out += "</table>"
    low = [short_where(w["label"]) for w in waypoints if w.get("model_agreement") == "LOW"]
    if low:
        out += '<p class="cap">模型分歧大：%s。临行前 12 h 复跑。</p>' % e("、".join(low))
    return out


def spot_table(r: Dict[str, Any]) -> str:
    out = '<table class="nodes"><tr><th class="l">日期 / 时段</th><th>等级</th><th>体感最坏</th><th>阵风最坏</th><th>一致</th></tr>'
    for d in r.get("days", []):
        for k, cn in (("morning", "上午"), ("afternoon", "午后")):
            s = d["segments"].get(k) or {}
            x = s.get("worst_case", {})
            out += "<tr><td class='l'><b>%s</b><span class='sub'>%s %s</span></td><td>%s</td><td>%s</td><td>%s m/s</td><td>%s</td></tr>" % (
                d["date"][5:], cn, s.get("window", ""), d["risk_level"], _feels_cell(x), x.get("gust_ms"),
                AGREE_CN.get(s.get("model_agreement"), ""))
    return out + "</table>"


def _supply_basis(sp: Dict[str, Any]) -> str:
    return "每人用量，按体重 %g kg%s、负重 %g kg%s 估算%s。" % (
        sp.get("body_weight_kg"), "（默认）" if sp.get("body_weight_assumed") else "",
        sp.get("pack_kg"), "（默认）" if sp.get("pack_assumed") else "",
        "，已乘个人倍率 水 ×%g / 粮 ×%g" % (sp.get("water_factor"), sp.get("food_factor"))
        if (sp.get("water_factor"), sp.get("food_factor")) != (1.0, 1.0) else "")


def eat_line(sp: Dict[str, Any], compact: bool = False) -> str:
    """One line for supply_plan.eat_schedule: '进食：08:48 km 1.5 · 12:48 起风尖 … 每次约 300 kcal（70 g）'.
    compact (A4) drops the km of stops that are not at a key node."""
    sched = sp.get("eat_schedule") or []
    if not sched:
        return ""
    multi = len({x.get("day") for x in sched}) > 1
    stops = []
    for x in sched:
        where = x.get("where", "")
        if x.get("at_node"):
            place = re.sub(r"（[^）]*）", "", where)
        elif compact:
            place = ""
        else:
            place = "km %s" % x["km"] if x.get("km") is not None else short_where(where)
        stops.append(("%s%s %s" % ("D%s " % x["day"] if multi else "", x["time"], place)).strip())
    kcals = sorted({x["kcal"] for x in sched})
    grams = sorted({x["food_g"] for x in sched})
    amount = ("每次约 %s kcal（%s g）" % (kcals[0], grams[0]) if len(kcals) == 1 else
              "每次约 %s–%s kcal" % (kcals[0], kcals[-1]))
    return "进食：%s，%s" % (" · ".join(stops), amount)


def supply_section(r: Dict[str, Any], b: Dict[str, Any], cols: int = 1, compact: bool = False) -> str:
    """Water / food plan from supply_plan (route) or days[].supply_plan (spot --hours)."""
    sp = r.get("supply_plan")
    out = ""
    if sp:
        T = sp.get("totals") or {}
        water_k = "每人饮水（全程行进）" if len(sp.get("days") or []) > 1 else "每人饮水（行进）"
        reasons = sp.get("reserve_reasons") or []
        why = "，%s上调" % "、".join(reasons) if reasons else ""
        if compact:  # A4: one line instead of two KPI boxes, keeps the brief within 2 pages
            out += '<p class="lead">%s %s L（含余量 %s L）· 食物 %s g（约 %s kcal，含应急 %s kcal）%s</p>' % (
                water_k, T.get("water_l"), T.get("reserve_water_l"),
                T.get("food_g"), T.get("food_kcal"), T.get("reserve_food_kcal"),
                e("· 余量按%s" % "、".join(reasons) + "上调") if reasons else "")
        else:
            out += '<div class="kpis supply">'
            out += '<div class="kpi"><span class="k">%s</span><b>%s L</b><span class="sub">含余量 %s L%s</span></div>' % (
                water_k, T.get("water_l"), T.get("reserve_water_l"), e(why))
            out += '<div class="kpi"><span class="k">每人食物</span><b>%s g</b><span class="sub">约 %s kcal，含应急 %s kcal%s</span></div>' % (
                T.get("food_g"), T.get("food_kcal"), T.get("reserve_food_kcal"), e(why))
            out += "</div>"
        days = sp.get("days") or []
        camp = sp.get("camp")
        if (len(days) > 1 or camp) and compact:
            segs = ["Day %s：%s h · %s L · 路粮 %s g" % (d["day"], d["hours"], d["water_l"], d["trail_food_g"]) for d in days]
            if camp:
                segs.append("营地 ×%s 晚：%s L/晚 · 正餐 %s g/晚" % (
                    camp["nights"], camp["water_l_per_night"], camp["meal_g_per_night"]))
            out += '<p class="cap">%s。%s</p>' % (e("；".join(segs)), e(_supply_basis(sp)))
        elif len(days) > 1 or camp:
            out += '<table class="nodes"><tr><th class="l">日程</th><th>行进</th><th>水</th><th>路粮</th></tr>'
            for d in days:
                out += "<tr><td class='l'>Day %s</td><td>%s h</td><td>%s L</td><td>%s g</td></tr>" % (
                    d["day"], d["hours"], d["water_l"], d["trail_food_g"])
            if camp:
                out += "<tr><td class='l'>营地 ×%s 晚</td><td>—</td><td>%s L/晚</td><td>%s g/晚</td></tr>" % (
                    camp["nights"], camp["water_l_per_night"], camp["meal_g_per_night"])
            out += "</table>"
        elif days:
            d = days[0]
            per_h = "行进 %s h，约 %s L/h，参考气温 %s°C%s。" % (
                d["hours"], d.get("water_l_per_h"), d.get("temp_ref_c"),
                "（热指数 %s°C）" % d["heat_index_c"] if d.get("heat_index_c") is not None else "")
            if compact:  # A4: per-hour line and basis share one paragraph
                out += '<p class="cap">%s%s</p>' % (e(per_h), e(_supply_basis(sp)))
            else:
                out += '<p class="cap">%s</p>' % e(per_h)
        if not compact:
            out += '<p class="cap">%s</p>' % e(_supply_basis(sp))
        plan_lines = ["补水：%s" % t for t in ((sp.get("refill") or {}).get("text") or [])]
        if eat_line(sp, compact):
            plan_lines.append(eat_line(sp, compact))
        if plan_lines and compact:  # A4: refill and eating stops in one paragraph
            out += '<p class="cap plan">%s</p>' % e("；".join(plan_lines))
        else:
            out += "".join('<p class="cap plan">%s</p>' % e(t) for t in plan_lines)
        notes = list(sp.get("notes") or [])
    else:
        rows = [(d["date"], d["supply_plan"]) for d in r.get("days", []) if d.get("supply_plan")]
        if not rows:
            return ""
        out += '<table class="nodes"><tr><th class="l">日期</th><th>参考气温</th><th>每人水</th><th>每人食物</th></tr>'
        for ds, s in rows:
            T = s.get("totals") or {}
            d0 = s["days"][0]
            out += "<tr><td class='l'>%s</td><td>%s°C%s</td><td>%s L</td><td>%s g</td></tr>" % (
                ds[5:], d0.get("temp_ref_c"),
                "<span class='sub'>热指数 %s°C</span>" % d0["heat_index_c"] if d0.get("heat_index_c") is not None else "",
                T.get("water_l"), T.get("food_g"))
        out += "</table>"
        out += '<p class="cap">%s</p>' % e(_supply_basis(rows[0][1]))
        notes = list(rows[0][1].get("notes") or [])
    # Shown elsewhere: basis line (weight, pack) and the supply headline (raised reserve)
    notes = [n for n in notes if not n.startswith(("profile.md 未填体重", "负重按", "余量上调"))]
    items = list(b.get("supply") or []) + notes
    if not items:
        return out
    return out + '<ul class="supply-notes" style="column-count:%d">' % cols + "".join(
        "<li>%s</li>" % e(i) for i in items) + "</ul>"


def gear_section(b: Dict[str, Any], r: Dict[str, Any], cols: int) -> str:
    gear = b.get("gear")
    if not gear:
        gear = []
        for g in r.get("gear_checklist", []):
            mark = g.get("status") if g.get("status") in ("ok", "confirm", "gap") else "info"
            text = g["item"] + ("：%s" % g["fallback"] if g.get("fallback") else "")
            gear.append({"mark": mark, "text": text})
    gear = sorted(gear, key=lambda g: MARK_ORDER.get(g.get("mark"), 9))
    items = "".join('<li class="g-%s"><span class="mk">%s</span>%s</li>' % (
        e(g.get("mark", "info")), MARK.get(g.get("mark"), "•"), e(g.get("text", ""))) for g in gear)
    return '<ul class="gear" style="column-count:%d">%s</ul>' % (cols, items)


def css(P: Dict[str, Any]) -> str:
    return """
%(page)s
* { box-sizing: border-box; }
body { margin:0; font-family: "PingFang SC","Hiragino Sans GB","Noto Sans CJK SC","Microsoft YaHei",sans-serif;
  color:#1f2a30; font-size:%(body)spt; line-height:1.55; -webkit-print-color-adjust:exact; print-color-adjust:exact; }
h1 { font-size:%(h1)spt; line-height:1.3; margin:0 0 2px; }
h2 { font-size:%(h2)spt; margin:18px 0 8px; padding-bottom:4px; border-bottom:1.5px solid #3b5a70; color:#3b5a70; break-after:avoid; }
.meta { color:#5f6d75; font-size:%(small)spt; margin:0 0 10px; }
.alert { background:#b42318; color:#fff; padding:8px 12px; border-radius:6px; margin:0 0 8px; font-weight:600; }
.verdict { border-left:5px solid; border-radius:6px; padding:10px 12px; margin:8px 0 10px; break-inside:avoid; }
.vhead { display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
.badge { color:#fff; font-weight:700; font-size:%(badge)spt; letter-spacing:.5px; padding:3px 10px; border-radius:4px; }
.vtag { font-weight:700; font-size:%(body)spt; }
.headline { font-size:%(headline)spt; font-weight:600; margin:8px 0 4px; line-height:1.45; }
.reasons { margin:4px 0 0; padding-left:18px; } .reasons li { margin:2px 0; }
.assume { color:#5f6d75; font-size:%(small)spt; margin:0 0 8px; }
.kpis { display:grid; grid-template-columns:repeat(%(kpi_cols)s,1fr); gap:8px; margin:0 0 12px; }
.kpi { border:1px solid #d7dee3; border-radius:6px; padding:7px 9px; break-inside:avoid; }
.kpi .k { display:block; color:#5f6d75; font-size:%(small)spt; }
.kpi b { display:block; font-size:%(kpi)spt; line-height:1.25; white-space:nowrap; }
.kpi .sub { display:block; color:#5f6d75; font-size:%(small)spt; }
.kpi.hot { border-color:#b42318; background:#fdecea; } .kpi.hot b { color:#b42318; }
.cap.gpxext { margin:-8px 0 8px; }
.kpis.supply { grid-template-columns:repeat(2,1fr); margin-bottom:4px; }
.supply-notes { column-gap:20px; margin:2px 0; } .supply-notes li { break-inside:avoid; margin:1px 0; }
table { border-collapse:collapse; width:100%%; font-size:%(table)spt; break-inside:avoid; margin:4px 0; }
th, td { border-bottom:1px solid #e3e8ec; padding:5px 4px; text-align:center; vertical-align:middle; }
th { color:#5f6d75; font-weight:600; border-bottom:1.5px solid #c9d2d8; }
.l { text-align:left; }
td .sub { display:block; color:#7a8890; font-size:%(tiny)spt; font-weight:400; }
td.z { color:#a3aeb5; } td.na { color:#c0c7cc; }
td.lt { background:#e3f0fb; } td.m { background:#bcd8ef; font-weight:700; }
td.fz { color:#b42318; font-weight:700; background:#fdecea; }
tr.dry td { color:#8a97a0; }
.lead { font-size:%(body)spt; font-weight:600; margin:0 0 6px; }
.cap { color:#5f6d75; font-size:%(small)spt; margin:4px 0 6px; }
.dot { display:inline-block; width:8px; height:8px; border-radius:50%%; background:#3b5a70; margin-right:3px; vertical-align:middle; }
.dot.red { background:#b42318; }
.callout { border-left:4px solid; border-radius:4px; padding:7px 10px; margin:6px 0; break-inside:avoid; }
.callout.red { border-color:#b42318; background:#fdecea; }
.callout.amber { border-color:#b7791f; background:#fdf6e7; }
ul { margin:4px 0; padding-left:18px; } li { margin:3px 0; }
.gear { list-style:none; padding:0; column-gap:16px; margin:4px 0; }
.gear li { break-inside:avoid; padding:5px 8px; border-radius:4px; margin:0 0 4px; }
.gear li.g-gap { background:#fdecea; font-weight:600; }
.gear li.g-confirm { background:#fdf6e7; }
.gear .mk { margin-right:6px; }
.day { border:1px solid #e3e8ec; border-radius:6px; padding:6px 9px; margin:0 0 6px; break-inside:avoid; }
.day p { margin:2px 0; } .seg { display:inline-block; min-width:2.6em; color:#5f6d75; }
%(extra)s
.foot { color:#8a97a0; font-size:%(tiny)spt; margin-top:16px; border-top:1px solid #e3e8ec; padding-top:6px; }
""" % {
        "page": P["page"], "extra": P["extra_css"], "body": P["body_pt"], "table": P["table_pt"], "kpi_cols": P["kpi_cols"],
        "h1": P["body_pt"] + 7, "h2": P["body_pt"] + 2, "small": P["body_pt"] - 1.5, "tiny": P["body_pt"] - 2.5,
        "badge": P["body_pt"] + 1, "headline": P["body_pt"] + 2, "kpi": P["body_pt"] + 3,
    }


def build_html(r: Dict[str, Any], b: Dict[str, Any], preset: str) -> str:
    P = PRESETS[preset]
    meta = r.get("meta", {})
    mode = meta.get("mode")
    multi = bool(meta.get("multi_day"))
    title = b.get("title") or meta.get("name") or "徒步气象简报"
    date_s = meta.get("date") or " ~ ".join(meta.get("date_range") or [])
    sub = "出行日 %s · 生成于 %s" % (date_s, datetime.date.today().isoformat())
    if b.get("subtitle"):
        sub += " · " + b["subtitle"]
    single = single_model_lines(r)

    parts = ["<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
             "<style>%s</style></head><body>" % css(P)]
    for a in r.get("safety_override_alerts") or []:
        parts.append('<div class="alert">⛔ 硬安全红线：%s</div>' % e(a))
    parts.append("<h1>%s</h1><p class='meta'>%s</p>" % (e(title), e(sub)))
    parts.append(verdict_block(r, b))
    if b.get("assumptions"):
        parts.append('<p class="assume">默认假设：%s</p>' % e(b["assumptions"]))

    if mode == "route":
        parts.append(kpis(r, b))
        parts.append(gpx_ext_line(r))
        wps = r.get("waypoints") or [w for d in r.get("days", []) for w in d.get("waypoints", [])]
        parts.append(profile_svg(r, r.get("waypoints") or [], P))
        parts.append("<h2>降水</h2>")
        if multi:
            for d in r.get("days", []):
                parts.append("<p class='lead'>Day %s · %s</p>" % (d["day"], d["date"]))
                parts.append(precip_section(d.get("precip_timeline") or {}, [], []))
            parts.append("".join('<div class="callout red">%s</div>' % e(n) for n in b.get("precip_notes", [])))
            parts.append("".join('<div class="callout amber">%s</div>' % e(s) for s in single))
        else:
            parts.append(precip_section(r.get("precip_timeline") or {}, b.get("precip_notes", []), single))
        parts.append("<h2>节点速览</h2>")
        parts.append(nodes_table(wps))
    else:
        parts.append("<h2>降水</h2>")
        parts.append(spot_precip_section(r, b.get("precip_notes", []), single))
        parts.append("<h2>逐日速览</h2>")
        parts.append(spot_table(r))

    if b.get("risks"):
        parts.append("<h2>风险与时间卡点</h2>")
        parts.append(ul(b["risks"]))
    supply_html = supply_section(r, b, P["gear_cols"], compact=(preset == "a4"))
    if supply_html:
        parts.append("<h2>补给</h2>")
        parts.append(supply_html)
    parts.append("<h2>装备核查</h2>")
    parts.append(gear_section(b, r, P["gear_cols"]))
    if b.get("layering"):
        parts.append("<h2>穿法</h2>")
        parts.append(ul(b["layering"]))
    parts.append('<p class="foot">数据：Open-Meteo（%s）+ 90 m DEM；hiking-weather-check 确定性计算。本判定不替代当地气象台官方预警与实地观察。</p>' % e(
        " / ".join(meta.get("models") or [])))
    parts.append("</body></html>")
    return "".join(parts)


# --------------------------------------------------------------------------- #
# PDF conversion
# --------------------------------------------------------------------------- #
def html_to_pdf(chrome: str, html_path: str, pdf_path: str) -> None:
    with tempfile.TemporaryDirectory() as profile_dir:
        cmd = [
            chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
            "--user-data-dir=%s" % profile_dir, "--no-pdf-header-footer",
            "--print-to-pdf=%s" % pdf_path, "file://" + os.path.abspath(html_path),
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if res.returncode != 0 or not os.path.isfile(pdf_path):
        raise RuntimeError("Chrome headless failed (%d): %s" % (res.returncode, res.stderr.decode("utf-8", "replace")[-400:]))


def count_pdf_pages(pdf_path: str) -> Optional[int]:
    try:
        data = open(pdf_path, "rb").read()
    except OSError:
        return None
    m = re.findall(rb"/Type\s*/Pages\b[^>]*?/Count\s+(\d+)", data)
    return int(m[0]) if m else None


def fit_mobile_height(chrome: str, html_path: str, pdf_path: str) -> None:
    """Mobile preset prints on one tall page; set the page height to the content.
    Content is measured at the exact print width (110 mm = 120 mm page - 2 x 5 mm
    margins = 415.7 CSS px at 96 dpi), because headless windows can't go below 500 px."""
    content_px = 110.0 / 25.4 * 96.0
    src = open(html_path, encoding="utf-8").read()
    probe = src.replace(
        "</body>",
        "<script>document.body.style.width='%.1fpx';"
        "document.body.setAttribute('data-h', document.body.getBoundingClientRect().height)</script></body>" % content_px,
    )
    probe_path = html_path + ".probe.html"
    with open(probe_path, "w", encoding="utf-8") as f:
        f.write(probe)
    try:
        with tempfile.TemporaryDirectory() as profile_dir:
            cmd = [chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run",
                   "--user-data-dir=%s" % profile_dir, "--window-size=800,1000", "--virtual-time-budget=2000",
                   "--dump-dom", "file://" + os.path.abspath(probe_path)]
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    finally:
        os.remove(probe_path)
    m = re.search(rb'data-h="([\d.]+)"', res.stdout)
    if not m:
        return
    content_mm = float(m.group(1)) * 25.4 / 96.0
    # top + bottom margin 12 mm, plus 4% headroom for print reflow
    page_mm = content_mm * 1.04 + 12 + 4
    src = src.replace("size: 120mm 1000mm;", "size: 120mm %.0fmm;" % page_mm, 1)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(src)


def render_one(r: Dict[str, Any], b: Dict[str, Any], preset: str, pdf_path: str,
               chrome: Optional[str], html_only: bool) -> Dict[str, Any]:
    html_path = os.path.splitext(pdf_path)[0] + ".html"
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(build_html(r, b, preset))
    out: Dict[str, Any] = {"preset": preset, "html": html_path}
    if html_only:
        return out
    if not chrome:
        out["error"] = "no_chrome"
        return out
    try:
        if preset == "mobile":
            fit_mobile_height(chrome, html_path, pdf_path)
        html_to_pdf(chrome, html_path, pdf_path)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        out["error"] = str(exc)
        return out
    out["pdf"] = pdf_path
    out["pages"] = count_pdf_pages(pdf_path)
    limit = PRESETS[preset]["max_pages"]
    if limit and out["pages"] and out["pages"] > limit:
        out["warning"] = "超过 %d 页：精简 brief 的 risks / gear / supply / layering 后重渲染" % limit
    return out


def save_sources(analysis_path: str, brief_path: Optional[str], out_dir: str, stem: str) -> Dict[str, str]:
    """Keep the analysis JSON and brief next to the PDF (<date>_<route>.analysis.json /
    .brief.json), so a later session can read the previous run for post-hike calibration
    and rerun comparison. Same name overwrites: one saved version per date and route."""
    saved: Dict[str, str] = {}
    for key, src in (("analysis_json", analysis_path), ("brief_json", brief_path)):
        if not src:
            continue
        dst = os.path.join(out_dir, "%s.%s.json" % (stem, key.split("_")[0]))
        if os.path.abspath(src) != os.path.abspath(dst):
            shutil.copyfile(src, dst)
        saved[key] = dst
    return saved


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="把 analyze_route.py 的 JSON 渲染成 PDF 简报（Chrome headless）")
    ap.add_argument("analysis", help="analyze_route.py 输出的 JSON 文件")
    ap.add_argument("--brief", default=None, help="Agent 写的裁决/风险/装备/穿法 JSON（见文件头说明）")
    ap.add_argument("--preset", default="mobile", choices=["mobile", "a4", "both"],
                    help="版式预设：mobile 手机版（默认）/ a4 打印版 / both 两份都出")
    ap.add_argument("--name", default=None, help="线路名（用于标题与文件名）")
    ap.add_argument("--out-dir", default=DEFAULT_REPORT_DIR, help="输出目录（默认 ~/.config/hiking-weather-check/reports）")
    ap.add_argument("--chrome", default=None, help="Chrome/Chromium 可执行文件路径（也可设 CHROME_PATH）")
    ap.add_argument("--html-only", action="store_true", help="只生成 HTML，不转 PDF")
    args = ap.parse_args(argv)

    try:
        r = json.load(open(args.analysis, encoding="utf-8"))
        raw_brief = json.load(open(args.brief, encoding="utf-8")) if args.brief else {}
    except (OSError, json.JSONDecodeError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    warnings: List[str] = []
    if args.name and not raw_brief.get("title"):
        raw_brief["title"] = args.name
    b = normalize_brief(raw_brief, warnings)

    meta = r.get("meta", {})
    date_s = meta.get("date") or (meta.get("date_range") or [datetime.date.today().isoformat()])[0]
    name = safe_filename(args.name or raw_brief.get("title") or meta.get("name") or "route")
    os.makedirs(args.out_dir, exist_ok=True)
    presets = ["mobile", "a4"] if args.preset == "both" else [args.preset]
    suffix = {"mobile": "手机版", "a4": "A4"}

    chrome = None if args.html_only else find_chrome(args.chrome)
    results = []
    for p in presets:
        pdf_path = os.path.join(args.out_dir, "%s_%s_%s.pdf" % (date_s, name, suffix[p]))
        results.append(render_one(r, b, p, pdf_path, chrome, args.html_only))

    out: Dict[str, Any] = {"outputs": results}
    try:
        out["saved"] = save_sources(args.analysis, args.brief, args.out_dir, "%s_%s" % (date_s, name))
    except OSError as exc:
        warnings.append("分析 JSON / brief 未能保存到 %s：%s" % (args.out_dir, exc))
    if warnings:
        out["warnings"] = warnings
    failed = [x for x in results if x.get("error")]
    if failed:
        out["fallback"] = "PDF 未生成（%s）：改用 Markdown 简报输出" % failed[0]["error"]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 3 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
