#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
render_report.py — turn analyze_route.py JSON + agent verdict into an A4 PDF.

Python 3.9+ standard library only. PDF conversion uses a locally installed
Chrome/Chromium in headless mode; without one the script writes the HTML and
exits with code 3 so the agent can fall back to a Markdown brief.

The deterministic numbers (distance, ETA, turnaround, precip timeline, nodes,
elevation profile) come from the analyze JSON. The judgement text (verdict,
reasons, risk bullets, gear lines, layering) comes from a small brief JSON the
agent writes, because those parts depend on profile.md reasoning.

Brief JSON (all keys optional except verdict):
{
  "title": "示例山 · 环线",
  "subtitle": "07:30 出发 · 结伴轻装",
  "verdict": "CAUTION",                 # GO / CAUTION / NO-GO
  "verdict_note": "补两件小装备即 GO",
  "reasons": ["安全：……", "路面：……"],
  "precip_notes": ["上午 07–11 点：……"],
  "risks": ["最难路段：……"],
  "gear": [{"mark": "ok|confirm|gap|info", "text": "冲锋衣 + 雨裤"}],
  "layering": ["上坡行进：……"],
  "assumptions": "出发 07:30 · 结伴 · 四模型 · 已加载 profile.md"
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
AGREE_CN = {"HIGH": "高", "MEDIUM": "中", "LOW": "低"}
VERDICT_COLOR = {"GO": "#2e8b57", "CAUTION": "#e0a100", "NO-GO": "#c0392b"}
MARK = {"ok": "✅", "confirm": "⚠️", "gap": "❌", "info": "•"}
CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge",
]

e = html.escape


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


# --------------------------------------------------------------------------- #
# Sections
# --------------------------------------------------------------------------- #
def kpis(r: Dict[str, Any]) -> str:
    S = r.get("route_summary") or {}
    if not S:
        return ""
    pnr = S.get("point_of_no_return") or {}
    sp = S.get("snow_pace") or {}
    eta_note = "%s h（个人配速%s）" % (S.get("naismith_est_hours"), "，含积雪 ×%s" % sp["multiplier"] if sp.get("applied") else "")
    cells = [
        ("距离 / 爬升", "%s km / %s m" % (S.get("distance_km"), S.get("elevation_gain_m")), ""),
        ("预计到终点", (S.get("eta_finish") or "")[11:], eta_note),
        ("最晚折返", pnr.get("latest_turnaround", "—"), "km %s 处" % pnr["km"] if pnr.get("km") is not None else ""),
        ("日落 / 余量", "%s / %s min" % ((S.get("sunset") or "")[11:], S.get("daylight_buffer_min")),
         "要求 ≥ %s min" % S.get("required_buffer_min")),
    ]
    out = '<div class="kpis">'
    for i, (k, v, sub) in enumerate(cells):
        style = ' style="color:#c0392b"' if i == 2 else ""
        out += '<div class="kpi"><span>%s</span><b%s>%s</b><span>%s</span></div>' % (e(k), style, e(str(v)), e(sub))
    return out + "</div>"


def _label_positions(points: List[Tuple[float, float, str]], width: float) -> List[Tuple[float, float, str, str]]:
    """Greedy label de-overlap: alternate above/below and push apart horizontally."""
    placed: List[Tuple[float, float, float, float]] = []
    out = []
    for x, y, text in sorted(points, key=lambda p: p[0]):
        w = sum(9.2 if ord(ch) > 0x2E80 else 5.2 for ch in text) + 4
        anchor = "middle"
        lx = x
        if x - w / 2 < 2:
            anchor, lx = "start", x + 3
        elif x + w / 2 > width - 2:
            anchor, lx = "end", x - 3
        x0 = lx - (0 if anchor == "start" else (w if anchor == "end" else w / 2))
        for dy in (-9, 15, -21, 27, -33):
            ly = y + dy
            box = (x0, ly - 9, x0 + w, ly + 2)
            if all(box[2] < b[0] or box[0] > b[2] or box[3] < b[1] or box[1] > b[3] for b in placed):
                break
        placed.append(box)
        out.append((lx, ly, text, anchor))
    return out


def profile_svg(r: Dict[str, Any], waypoints: List[Dict[str, Any]]) -> str:
    prof = r.get("elevation_profile") or []
    S = r.get("route_summary") or {}
    if len(prof) < 2:
        return ""
    W, H, P = 680, 190, 30
    total = prof[-1][0] or 1.0
    emax = max(p[1] for p in prof)
    emin = min(p[1] for p in prof)
    lo = max(0.0, emin - (emax - emin) * 0.25)
    hi = emax + (emax - lo) * 0.25
    X = lambda d: P + d / total * (W - 2 * P)
    Y = lambda v: H - 22 - (v - lo) / max(1.0, hi - lo) * (H - 46)
    poly = " ".join("%.1f,%.1f" % (X(d), Y(v)) for d, v in prof)
    svg = '<svg viewBox="0 0 %d %d" width="100%%">' % (W, H)
    svg += '<polygon points="%.1f,%.1f %s %.1f,%.1f" fill="#e8eef2"/>' % (X(0), Y(lo), poly, X(total), Y(lo))
    svg += '<polyline points="%s" fill="none" stroke="#33566e" stroke-width="1.6"/>' % poly
    pnr = S.get("point_of_no_return") or {}
    if pnr.get("km") is not None:
        x = X(pnr["km"])
        svg += '<line x1="%.1f" x2="%.1f" y1="12" y2="%d" stroke="#c0392b" stroke-dasharray="4 3"/>' % (x, x, H - 22)
        txt = "折返线 km %s · 最晚 %s" % (pnr["km"], pnr.get("latest_turnaround", "—"))
        anchor = "end" if x > W * 0.6 else "start"
        svg += '<text x="%.1f" y="11" text-anchor="%s" class="s r">%s</text>' % (x + (-4 if anchor == "end" else 4), anchor, e(txt))
    pts = []
    for w in waypoints:
        x, y = X(w["km"]), Y(w["ele_m"])
        ice = "ICE_RISK" in (w.get("flags") or [])
        svg += '<circle cx="%.1f" cy="%.1f" r="3.5" fill="%s"/>' % (x, y, "#c0392b" if ice else "#33566e")
        pts.append((x, y, "%s %sm" % (w["label"], w["ele_m"])))
    for lx, ly, text, anchor in _label_positions(pts, W):
        svg += '<text x="%.1f" y="%.1f" text-anchor="%s" class="s">%s</text>' % (lx, ly, anchor, e(text))
    step = 2 if total <= 20 else (5 if total <= 50 else 10)
    k = 0
    while k <= total + 0.01:
        svg += '<text x="%.1f" y="%d" text-anchor="middle" class="s g">%dkm</text>' % (X(k), H - 6, k)
        k += step
    return svg + "</svg>"


def _mm_cell(v: Optional[float]) -> str:
    if v is None:
        return '<td class="na">—</td>'
    cls = "z" if v == 0 else ("l" if v < 0.3 else "m")
    return '<td class="%s">%g</td>' % (cls, v)


def precip_section(pt: Dict[str, Any], notes: List[str]) -> str:
    if not pt:
        return ""
    hours = [h for h in pt.get("hours", []) if h.get("where") not in ("出发前", "已下山")] or pt.get("hours", [])
    models = [m for m in MODEL_ORDER if any(m in h["per_model_mm"] for h in hours)]
    out = '<table><tr><th>时刻</th>' + "".join("<th>%s</th>" % h["hour"][:2] for h in hours) + "</tr>"
    out += "<tr class='pos'><th>你在</th>" + "".join("<td>%s</td>" % e(h.get("where", "")) for h in hours) + "</tr>"
    for m in models:
        out += "<tr><th>%s mm</th>" % m + "".join(_mm_cell(h["per_model_mm"].get(m)) for h in hours) + "</tr>"
    reporters = pt.get("reporting_models") or []
    for m in reporters[:2]:
        out += "<tr><th>%s 概率</th>" % m + "".join(
            "<td>%s</td>" % ("—" if h["per_model_prob"].get(m) is None else "%.0f%%" % h["per_model_prob"][m]) for h in hours) + "</tr>"
        out += "<tr><th>%s 天气</th>" % m
        for h in hours:
            w = h["wmo"].get(m)
            cls = "warn" if w in (56, 57, 66, 67) else ""
            out += "<td class='%s'>%s</td>" % (cls, e(WMO_CN.get(w, str(w) if w is not None else "—")))
        out += "</tr>"
    out += "</table>"
    gp = pt.get("grid_point") or {}
    out += '<div class="sub">取%s「%s」%s m 格点，逐小时降水量 mm/h；蓝色越深降水越多。%s 家报降水。</div>' % (
        e(gp.get("source", "")), e(gp.get("label", "")), gp.get("ele_m", ""), e(pt.get("models_reporting_precip", "")))
    out += '<div class="note"><b>结论：</b>%s</div>' % e(pt.get("conclusion", ""))
    for n in notes:
        red = " red" if ("冻" in n or "红线" in n) else ""
        out += '<div class="note%s">%s</div>' % (red, e(n))
    return out


def spot_precip_section(r: Dict[str, Any]) -> str:
    out = "<table><tr><th>日期</th><th>上午</th><th>午后</th><th>夜间</th></tr>"
    for d in r.get("days", []):
        out += "<tr><td>%s</td>" % e(d["date"])
        for k in ("morning", "afternoon", "night"):
            p = (d["segments"].get(k) or {}).get("precip") or {}
            out += "<td style='text-align:left'>%s</td>" % e(p.get("conclusion", "—"))
        out += "</tr>"
    return out + "</table>"


def nodes_table(waypoints: List[Dict[str, Any]]) -> str:
    out = ("<table><tr><th>节点</th><th>km / 海拔</th><th>时段</th><th>气温</th><th>体感 中位/最坏</th>"
           "<th>阵风 m/s</th><th>窗口降水 mm</th><th>路面</th><th>模型一致</th></tr>")
    for w in waypoints:
        m, x = w.get("median", {}), w.get("worst_case", {})
        fl = w.get("flags") or []
        road = "冻毛毛雨" if "FREEZING_PRECIP" in fl else ("暗冰" if "ICE_RISK" in fl else "—")
        out += ("<tr><td>%s</td><td>%s / %s</td><td>%s</td><td>%s°C</td><td>%s / <b>%s</b></td><td>%s / %s</td>"
                "<td>%s / %s</td><td class='%s'>%s</td><td>%s</td></tr>") % (
            e(w["label"]), w["km"], w["ele_m"], e(w.get("eta_window", "")), m.get("temp_c"),
            m.get("apparent_c"), x.get("apparent_c"), m.get("gust_ms"), x.get("gust_ms"),
            m.get("precip_window_mm"), x.get("precip_window_mm"),
            "warn" if road != "—" else "", road, AGREE_CN.get(w.get("model_agreement"), ""))
    out += "</table>"
    out += '<div class="sub">窗口降水 = 到达前后各 1 h 的累计量（中位 / 最湿的一家）。</div>'
    return out


def spot_table(r: Dict[str, Any]) -> str:
    out = "<table><tr><th>日期</th><th>等级</th><th>时段</th><th>气温</th><th>体感 中位/最坏</th><th>阵风 m/s</th><th>窗口降水 mm</th><th>一致</th></tr>"
    for d in r.get("days", []):
        for k, cn in (("morning", "上午"), ("afternoon", "午后"), ("night", "夜间")):
            s = d["segments"].get(k) or {}
            m, x = s.get("median", {}), s.get("worst_case", {})
            out += "<tr><td>%s</td><td>%s</td><td>%s %s</td><td>%s</td><td>%s / %s</td><td>%s / %s</td><td>%s / %s</td><td>%s</td></tr>" % (
                d["date"], d["risk_level"], cn, s.get("window", ""), m.get("temp_c"), m.get("apparent_c"),
                x.get("apparent_c"), m.get("gust_ms"), x.get("gust_ms"), m.get("precip_window_mm"),
                x.get("precip_window_mm"), AGREE_CN.get(s.get("model_agreement"), ""))
    return out + "</table>"


def ul(items: List[str], cls: str = "") -> str:
    if not items:
        return ""
    return '<ul class="%s">' % cls + "".join("<li>%s</li>" % e(i) for i in items) + "</ul>"


def gear_section(brief: Dict[str, Any], r: Dict[str, Any]) -> str:
    gear = brief.get("gear")
    if not gear:
        gear = []
        for g in r.get("gear_checklist", []):
            mark = {"ok": "ok", "confirm": "confirm", "gap": "gap"}.get(g.get("status"), "info")
            text = g["item"] + ("（%s）" % g["fallback"] if g.get("fallback") else "")
            gear.append({"mark": mark, "text": text})
    lines = ["%s %s" % (MARK.get(g.get("mark"), "•"), g.get("text", "")) for g in gear]
    half = (len(lines) + 1) // 2
    return '<div class="two">%s%s</div>' % (ul(lines[:half], "ck"), ul(lines[half:], "ck"))


CSS = """
@page { size: A4; margin: 13mm 13mm 12mm; }
body { font-family: "PingFang SC","Hiragino Sans GB","Noto Sans CJK SC","Microsoft YaHei",sans-serif; color:#1f2a30; font-size:10.2pt; line-height:1.5; }
h1 { font-size:17pt; margin:0; } h2 { font-size:12pt; margin:14px 0 6px; padding-bottom:3px; border-bottom:2px solid #33566e; color:#33566e; page-break-after:avoid; }
.sub { color:#66757d; font-size:9pt; }
.alert { background:#fde3df; border-left:4px solid #c0392b; color:#a93226; padding:6px 10px; margin:8px 0; font-weight:600; }
.verdict { display:flex; gap:12px; margin:12px 0 4px; }
.badge { color:#fff; font-weight:700; font-size:15pt; padding:10px 16px; border-radius:6px; white-space:nowrap; }
.vtxt { flex:1; } .vtxt p { margin:0 0 3px; }
.kpis { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin:10px 0; }
.kpi { border:1px solid #d6dee3; border-radius:5px; padding:6px 8px; } .kpi b { display:block; font-size:12pt; white-space:nowrap; } .kpi span { color:#66757d; font-size:8.5pt; }
table, .note, .two { page-break-inside:avoid; }
table { border-collapse:collapse; width:100%; font-size:8.6pt; } th,td { border:1px solid #d6dee3; padding:3px 4px; text-align:center; }
th { background:#f1f4f6; font-weight:600; } tr.pos td { color:#33566e; font-size:7.6pt; }
td.z { color:#9aa7ad; } td.l { background:#e3f0fb; } td.m { background:#b9daf4; font-weight:600; } td.na { color:#bbb; }
td.warn { background:#fde3df; color:#a93226; font-weight:600; }
.note { background:#f6f8f9; border-left:3px solid #33566e; padding:6px 10px; margin:6px 0; font-size:9.3pt; }
.red { border-left-color:#c0392b; } ul { margin:4px 0; padding-left:18px; } li { margin:1px 0; }
.ck li { list-style:none; margin-left:-16px; }
.two { display:grid; grid-template-columns:1fr 1fr; gap:14px; }
svg .s { font-size:9px; fill:#1f2a30; } svg .g { fill:#889; } svg .r { fill:#c0392b; }
.foot { color:#889; font-size:8pt; margin-top:12px; }
"""


def build_html(r: Dict[str, Any], brief: Dict[str, Any]) -> str:
    meta = r.get("meta", {})
    mode = meta.get("mode")
    multi = bool(meta.get("multi_day"))
    title = brief.get("title") or meta.get("name") or "徒步气象简报"
    date_s = meta.get("date") or " ~ ".join(meta.get("date_range") or [])
    sub = "出行日 %s · 报告生成 %s" % (date_s, datetime.date.today().isoformat())
    if brief.get("subtitle"):
        sub = "%s · %s" % (sub, brief["subtitle"])
    verdict = (brief.get("verdict") or "CAUTION").upper()

    parts = ["<!doctype html><html><head><meta charset='utf-8'><style>%s</style></head><body>" % CSS]
    for a in r.get("safety_override_alerts") or []:
        parts.append('<div class="alert">⛔ 硬安全红线：%s</div>' % e(a))
    parts.append("<h1>%s</h1><div class='sub'>%s</div>" % (e(title), e(sub)))
    parts.append('<div class="verdict"><div class="badge" style="background:%s">%s<br><span style="font-size:10pt;font-weight:400">%s</span></div><div class="vtxt">%s</div></div>' % (
        VERDICT_COLOR.get(verdict, "#e0a100"), e(verdict), e(brief.get("verdict_note", "")),
        "".join("<p>%s</p>" % e(x) for x in brief.get("reasons", []))))
    if brief.get("assumptions"):
        parts.append('<div class="sub">默认假设：%s</div>' % e(brief["assumptions"]))

    if mode == "route":
        parts.append(kpis(r))
        wps = r.get("waypoints") or [w for d in r.get("days", []) for w in d.get("waypoints", [])]
        parts.append(profile_svg(r, r.get("waypoints") or []) if not multi else profile_svg(r, []))
        cc = meta.get("coord_check") or {}
        if cc.get("as_is"):
            parts.append('<div class="sub">红点 = 暗冰路段。坐标系 %s（DEM 误差 %s m，r=%s）。</div>' % (
                e(cc.get("detected", "")), cc["as_is"].get("median_err_m"), cc["as_is"].get("r")))
        parts.append("<h2>一、降水</h2>")
        if multi:
            for d in r.get("days", []):
                parts.append("<div class='sub'><b>Day %s · %s</b></div>" % (d["day"], d["date"]))
                parts.append(precip_section(d.get("precip_timeline") or {}, []))
            parts.append("".join('<div class="note">%s</div>' % e(n) for n in brief.get("precip_notes", [])))
        else:
            parts.append(precip_section(r.get("precip_timeline") or {}, brief.get("precip_notes", [])))
        parts.append("<h2>二、节点速览</h2>")
        parts.append(nodes_table(wps))
    else:
        parts.append("<h2>一、降水</h2>")
        parts.append(spot_precip_section(r))
        parts.append("".join('<div class="note">%s</div>' % e(n) for n in brief.get("precip_notes", [])))
        parts.append("<h2>二、逐日速览</h2>")
        parts.append(spot_table(r))

    single = r.get("single_model_alerts") or []
    if single:
        parts.append('<div class="sub">单模型触发（已降为黄灯）：%s</div>' % e("；".join(single[:4]) + ("……" if len(single) > 4 else "")))

    parts.append("<h2>三、风险与时间卡点</h2>")
    parts.append(ul(brief.get("risks", [])))
    parts.append("<h2>四、装备核查</h2>")
    parts.append(gear_section(brief, r))
    if brief.get("layering"):
        parts.append("<h2>五、穿法</h2>")
        parts.append(ul(brief["layering"]))
    parts.append('<div class="foot">数据：Open-Meteo（%s）+ 90 m DEM；hiking-weather-check 确定性计算。本判定不替代当地气象台官方预警与实地观察。</div>' % e(
        " / ".join(meta.get("models") or [])))
    parts.append("</body></html>")
    return "".join(parts)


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


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="把 analyze_route.py 的 JSON 渲染成 A4 PDF 简报（Chrome headless）")
    ap.add_argument("analysis", help="analyze_route.py 输出的 JSON 文件")
    ap.add_argument("--brief", default=None, help="Agent 写的裁决/风险/装备/穿法 JSON（见文件头说明）")
    ap.add_argument("--name", default=None, help="线路名（用于标题与文件名）")
    ap.add_argument("--out", default=None, help="输出 PDF 路径（默认 ~/.config/hiking-weather-check/reports/<日期>_<线路名>.pdf）")
    ap.add_argument("--chrome", default=None, help="Chrome/Chromium 可执行文件路径（也可设 CHROME_PATH）")
    ap.add_argument("--html-only", action="store_true", help="只生成 HTML，不转 PDF")
    args = ap.parse_args(argv)

    try:
        r = json.load(open(args.analysis, encoding="utf-8"))
        brief = json.load(open(args.brief, encoding="utf-8")) if args.brief else {}
    except (OSError, json.JSONDecodeError) as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1
    if args.name and not brief.get("title"):
        brief["title"] = args.name

    meta = r.get("meta", {})
    date_s = meta.get("date") or (meta.get("date_range") or [datetime.date.today().isoformat()])[0]
    name = args.name or brief.get("title") or meta.get("name") or "route"
    pdf_path = args.out or os.path.join(DEFAULT_REPORT_DIR, "%s_%s.pdf" % (date_s, safe_filename(name)))
    os.makedirs(os.path.dirname(os.path.abspath(pdf_path)), exist_ok=True)
    html_path = os.path.splitext(pdf_path)[0] + ".html"
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(build_html(r, brief))

    result: Dict[str, Any] = {"html": html_path}
    if args.html_only:
        print(json.dumps(result, ensure_ascii=False))
        return 0
    chrome = find_chrome(args.chrome)
    if not chrome:
        result["error"] = "no_chrome"
        result["fallback"] = "未找到 Chrome/Chromium：改用 Markdown 简报输出"
        print(json.dumps(result, ensure_ascii=False))
        return 3
    try:
        html_to_pdf(chrome, html_path, pdf_path)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        result["error"] = str(exc)
        result["fallback"] = "PDF 转换失败：改用 Markdown 简报输出"
        print(json.dumps(result, ensure_ascii=False))
        return 3
    result["pdf"] = pdf_path
    result["pages"] = count_pdf_pages(pdf_path)
    if result["pages"] and result["pages"] > 2:
        result["warning"] = "超过 2 页：精简 brief 的 risks/gear/layering 后重渲染"
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
