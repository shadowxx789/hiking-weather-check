#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hike_weather.py — 徒步天气决策的数据层与规则体检。

只做三件事：
  1. 按"路线最高点海拔"取预报（不是山下城市的预报）；
  2. 多模型取中位数，把模型分歧标出来；
  3. 跑一套预先钉死的阈值规则，输出 BLOCK / WARN / INFO。

最终判 go / no-go 的仍然是人和 agent。本脚本只保证证据不被漏看、阈值不被随手改。

用法示例：
  ./hike_weather.py --lat 30.13 --lon 118.16 --elev 1864 \
      --date 2026-12-20 --window 06:00-17:00 --exposure ridge --name 黄山

  看未来一周哪天最合适：
  ./hike_weather.py --lat 30.13 --lon 118.16 --elev 1864 --scan 7

  只输出机器可读的：
  ./hike_weather.py ... --json

数据来源：Open-Meteo（CC-BY 4.0，无需 API key）。
无第三方依赖，Python 3.8+。
"""

import argparse
import datetime
import json
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.open-meteo.com/v1/forecast"
ELEV_API = "https://api.open-meteo.com/v1/elevation"

DEFAULT_MODELS = "ecmwf_ifs025,gfs_seamless,icon_seamless"

HOURLY_VARS = [
    "temperature_2m",
    "apparent_temperature",
    "dew_point_2m",
    "precipitation",
    "precipitation_probability",
    "weather_code",
    "cloud_cover",
    "wind_speed_10m",
    "wind_gusts_10m",
    "wind_direction_10m",
    "visibility",
    "cape",
    "snowfall",
    "uv_index",
]
DAILY_VARS = [
    "sunrise",
    "sunset",
    "precipitation_sum",
    "wind_speed_10m_max",
    "wind_gusts_10m_max",
    "temperature_2m_max",
    "temperature_2m_min",
]

WMO = {
    0: "晴",
    1: "大部晴",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "冻雾",
    51: "毛毛雨-弱",
    53: "毛毛雨",
    55: "毛毛雨-强",
    56: "冻毛毛雨-弱",
    57: "冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨-弱",
    67: "冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "阵雨-弱",
    81: "阵雨",
    82: "阵雨-强",
    85: "阵雪-弱",
    86: "阵雪",
    95: "雷暴",
    96: "雷暴伴小冰雹",
    99: "雷暴伴冰雹",
}

# 风速阈值（持续风 / 阵风，km/h），按地形暴露度分档。
# 参考：40km/h≈6级强风，50≈7级疾风，60≈8级大风。在山脊上，7级持续风就能把人吹偏。
WIND = {
    "trail":  {"block": (70, 100), "warn": (45, 65)},
    "ridge":  {"block": (50, 75),  "warn": (35, 50)},
    "alpine": {"block": (40, 60),  "warn": (28, 45)},
}
# 体感温度阈值（°C）
COLD = {
    "trail":  {"block": -12, "warn": -6},
    "ridge":  {"block": -15, "warn": -8},
    "alpine": {"block": -18, "warn": -12},
}

BLOCK, WARN, INFO = "BLOCK", "WARN", "INFO"


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def get_json(url, retries=3, timeout=30):
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "hiking-weather-check/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, json.JSONDecodeError) as exc:
            last = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
    raise SystemExit("请求失败（已重试 %d 次）：%s\n检查网络，或换个时间再试。" % (retries, last))


def resolve_elevation(lat, lon):
    data = get_json("%s?latitude=%s&longitude=%s" % (ELEV_API, lat, lon))
    return float(data["elevation"][0])


# --------------------------------------------------------------------------- #
# 取数与聚合
# --------------------------------------------------------------------------- #
def fetch(lat, lon, elev, days, tz, models):
    params = {
        "latitude": lat,
        "longitude": lon,
        "elevation": elev,
        "hourly": ",".join(HOURLY_VARS),
        "daily": ",".join(DAILY_VARS),
        "models": models,
        "forecast_days": days,
        "timezone": tz,
        "wind_speed_unit": "kmh",
    }
    return get_json(API + "?" + urllib.parse.urlencode(params))


def model_list(data, requested):
    """哪些模型真的返回了数据。"""
    hourly = data.get("hourly", {})
    present = []
    for m in requested.split(","):
        m = m.strip()
        if any(k.endswith("_" + m) for k in hourly):
            present.append(m)
    return present


def aggregate(data, models):
    hourly = data["hourly"]
    times = hourly["time"]
    n = len(times)
    rows = []
    for i in range(n):
        row = {"time": times[i]}
        for field in HOURLY_VARS:
            vals = []
            for m in models:
                series = hourly.get("%s_%s" % (field, m))
                if series is None:
                    continue
                v = series[i] if i < len(series) else None
                if v is not None:
                    vals.append(float(v))
            if not vals:
                row[field] = None
                row[field + "_spread"] = None
                row[field + "_n"] = 0
                continue
            if field == "weather_code":
                # 天气码取最坏值：宁可高估恶劣程度
                row[field] = max(vals)
            elif field == "wind_direction_10m":
                row[field] = vals[0]
            else:
                row[field] = statistics.median(vals)
            row[field + "_spread"] = (max(vals) - min(vals)) if len(vals) > 1 else None
            row[field + "_n"] = len(vals)
        rows.append(row)
    return rows


def aggregate_daily(data, models):
    """daily 字段同样按模型加了后缀，这里合并回单列（数值取中位数，日出日落取首个）。"""
    dra = data.get("daily", {})
    days = dra.get("time", [])
    out = {"time": days}
    for field in DAILY_VARS:
        col = []
        for i in range(len(days)):
            vals = []
            for m in models:
                s = dra.get("%s_%s" % (field, m))
                if s is None:
                    continue
                v = s[i] if i < len(s) else None
                if v is not None:
                    vals.append(v)
            if not vals:
                col.append(None)
            elif field in ("sunrise", "sunset"):
                col.append(vals[0])
            else:
                col.append(statistics.median([float(v) for v in vals]))
        out[field] = col
    return out


def cloud_base(row, elev):
    """抬升凝结高度 LCL ≈ 125 * (T - Td) 米，加上取数海拔得到云底海拔。"""
    t, td = row.get("temperature_2m"), row.get("dew_point_2m")
    if t is None or td is None:
        return None
    return elev + 125.0 * max(0.0, t - td)


def parse_date_param(s):
    if not s:
        return None
    return s.strip()


def hhmm_to_min(s):
    h, m = s.strip().split(":")[:2]
    return int(h) * 60 + int(m)


def min_to_hhmm(v):
    v = int(round(v))
    return "%02d:%02d" % (v // 60 % 24, v % 60)


def filter_window(rows, date, window):
    """按日期与时间窗裁剪小时序列。"""
    start, end = window.split("-")
    lo, hi = hhmm_to_min(start), hhmm_to_min(end)
    out = []
    for r in rows:
        day, hm = r["time"].split("T")
        if date and day != date:
            continue
        m = hhmm_to_min(hm)
        if lo <= m <= hi:
            out.append(r)
    return out


# --------------------------------------------------------------------------- #
# 规则
# --------------------------------------------------------------------------- #
def evaluate(rows, ctx):
    """逐条规则体检。每条规则都返回该时段最坏的一小时作为证据。"""
    f = []
    if not rows:
        return f

    def worst(key, reverse=False):
        cands = [r for r in rows if r.get(key) is not None]
        if not cands:
            return None
        return max(cands, key=lambda r: r[key]) if reverse else min(cands, key=lambda r: r[key])

    exposure = ctx["exposure"]

    # 1. 雷电
    thunder = max(rows, key=lambda r: (r.get("weather_code") or 0))
    tc = thunder.get("weather_code") or 0
    cape = max((r.get("cape") or 0) for r in rows)
    rain_at_cape = max((r.get("precipitation") or 0) for r in rows)
    if tc >= 95:
        f.append((BLOCK, "THUNDER", "%s 预报 %s（WMO %d）——雷暴是一票否决项，不论其他条件多好。" % (thunder["time"], WMO.get(int(tc), "?"), int(tc))))
    elif cape >= 800 and rain_at_cape >= 0.5:
        f.append((BLOCK, "THUNDER", "CAPE 峰值 %.0f J/kg 且有降水 —— 对流条件成立，有雷暴风险。" % cape))
    elif cape >= 500 and rain_at_cape >= 0.2:
        f.append((WARN, "THUNDER", "CAPE 峰值 %.0f J/kg —— 对流不稳，午后需盯天。" % cape))

    # 2. 风
    ws_block, wg_block = WIND[exposure]["block"]
    ws_warn, wg_warn = WIND[exposure]["warn"]
    w = worst("wind_speed_10m", reverse=True)
    g = worst("wind_gusts_10m", reverse=True)
    if w and w["wind_speed_10m"] >= ws_block:
        f.append((BLOCK, "WIND", "%s 持续风 %.0f km/h（%s 档上限 %.0f）——暴露地形会失控。" % (w["time"], w["wind_speed_10m"], exposure, ws_block)))
    elif g and g.get("wind_gusts_10m") and g["wind_gusts_10m"] >= wg_block:
        f.append((BLOCK, "WIND", "%s 阵风 %.0f km/h（%s 档上限 %.0f）。" % (g["time"], g["wind_gusts_10m"], exposure, wg_block)))
    else:
        if w and w["wind_speed_10m"] >= ws_warn:
            f.append((WARN, "WIND", "%s 持续风 %.0f km/h —— 山脊段要压低重心、加硬壳。" % (w["time"], w["wind_speed_10m"])))
        elif g and g.get("wind_gusts_10m") and g["wind_gusts_10m"] >= wg_warn:
            f.append((WARN, "WIND", "%s 阵风 %.0f km/h。" % (g["time"], g["wind_gusts_10m"])))

    # 3. 失温
    cold = worst("apparent_temperature")
    if cold and cold.get("apparent_temperature") is not None:
        at = cold["apparent_temperature"]
        wet = (cold.get("precipitation") or 0) >= 0.2
        if at <= COLD[exposure]["block"]:
            f.append((BLOCK, "COLD", "%s 体感 %.1f°C（%s 档硬阈值 %.0f°C）。" % (cold["time"], at, exposure, COLD[exposure]["block"])))
        elif at <= COLD[exposure]["warn"]:
            f.append((WARN, "COLD", "%s 体感 %.1f°C —— 需备厚抓绒/羽绒，缩短暴露。" % (cold["time"], at)))
        elif at <= 3 and wet:
            f.append((WARN, "COLD", "%s 体感 %.1f°C 且有降水 —— 湿冷叠加，失温风险高于温度读数。" % (cold["time"], at)))

    # 4. 能见度
    vis = worst("visibility")
    if vis and vis.get("visibility") is not None:
        v = vis["visibility"]
        if v < 200:
            f.append((BLOCK, "VISIBILITY", "%s 能见度 %.0f m —— 无法导航。" % (vis["time"], v)))
        elif v < 1000:
            f.append((WARN, "VISIBILITY", "%s 能见度 %.0f m —— 需离线轨迹 + 指北针，队伍不能散。" % (vis["time"], v)))

    # 5. 云底/白墙
    low_cb = None
    for r in rows:
        cb = cloud_base(r, ctx["elev"])
        if cb is not None and (r.get("cloud_cover") or 0) >= 80:
            if low_cb is None or cb < low_cb[0]:
                low_cb = (cb, r["time"])
    if low_cb and low_cb[0] - ctx["elev"] < 150:
        f.append((WARN, "CLOUD_BASE", "%s 云底约 %.0f m，你自己就在 %.0f m —— 大概率走在云里，白墙风险。" % (low_cb[1], low_cb[0], ctx["elev"])))

    # 6. 累计降水
    total_p = sum((r.get("precipitation") or 0) for r in rows)
    if total_p >= 40:
        f.append((BLOCK, "PRECIP", "时段累计降水 %.0f mm —— 山洪/溪流/失温三重风险。" % total_p))
    elif total_p >= 15:
        f.append((WARN, "PRECIP", "时段累计降水 %.0f mm —— 全程防水，溪流绕行。" % total_p))

    # 7. 雪
    snow = sum((r.get("snowfall") or 0) for r in rows)
    if snow > 0:
        f.append((WARN, "SNOW", "时段新增降雪 %.1f cm —— 需冰爪/雪套，行程时间上浮 30%%。" % snow))

    # 8. 高温
    hot = worst("apparent_temperature", reverse=True)
    if hot and hot.get("apparent_temperature") is not None:
        at = hot["apparent_temperature"]
        if at >= 35:
            f.append((BLOCK, "HEAT", "%s 体感 %.1f°C —— 热射病风险。" % (hot["time"], at)))
        elif at >= 30:
            f.append((WARN, "HEAT", "%s 体感 %.1f°C —— 补水按 0.6L/h 起算，避开 11-15 点爬升。" % (hot["time"], at)))

    # 9. 紫外线
    uvs = [r.get("uv_index") for r in rows if r.get("uv_index") is not None]
    if uvs and max(uvs) >= 8:
        f.append((INFO, "UV", "UV 峰值 %.1f —— 雪面反射加倍，墨镜 + 防晒必带。" % max(uvs)))

    # 10. 模型分歧
    t_spread = max((r.get("temperature_2m_spread") or 0) for r in rows)
    p_spread = max((r.get("precipitation_probability_spread") or 0) for r in rows)
    if t_spread >= 5 or p_spread >= 40:
        f.append((WARN, "MODEL_SPREAD", "模型分歧大（气温 ±%.1f°C，降水概率 ±%.0f%%）—— 此预报不足以定生死，临行前 12h 复跑。" % (t_spread / 2, p_spread / 2)))

    # 11. 日累计降水（山洪）
    dp = ctx.get("daily_precip")
    if dp is not None and dp >= 50:
        f.append((WARN, "RAIN24", "当日累计降水 %.0f mm —— 溪流翻涨，任何涉水点都要重估。" % dp))

    # 12. 结冰（冬季山地最被低估的杀手：石阶、铁链、树根）
    icy = [r for r in rows if int(r.get("weather_code") or 0) in (56, 57, 66, 67)]
    freeze_wet = [r for r in rows
                  if r.get("temperature_2m") is not None
                  and r["temperature_2m"] <= 0.5
                  and (r.get("precipitation") or 0) >= 0.2]
    if icy or freeze_wet:
        hit = (icy or freeze_wet)[0]
        f.append((WARN, "ICE", "%s 低温降水/冻雨 —— 石阶、铁链、树根结冰，滑坠风险陡增。需冰爪，或改走土路。" % hit["time"]))

    # 13. 摸黑出发
    ws, sr = ctx.get("window_start_min"), ctx.get("sunrise_min")
    if ws is not None and sr is not None and ws < sr - 15:
        f.append((WARN, "DARK_START", "计划出发早于日出 —— 头灯、热身各留 30 分钟，别把黑天算进行程。" ))

    return f


def verdict_of(findings):
    if any(s == BLOCK for s, _, _ in findings):
        return "NO-GO"
    if any(s == WARN for s, _, _ in findings):
        return "GO-WITH-CHANGES"
    return "GO"


VERDICT_LABEL = {
    "GO": "可行",
    "GO-WITH-CHANGES": "可行，但必须改条件",
    "NO-GO": "不要去",
}


# --------------------------------------------------------------------------- #
# 输出
# --------------------------------------------------------------------------- #
def fmt(v, nd=1, unit=""):
    if v is None:
        return "—"
    return ("%." + str(nd) + "f%s") % (v, unit)


def render(ctx, rows, findings, daily):
    L = []
    ev = ctx["elev"]
    L.append("# 徒步天气判定 · %s" % (ctx["name"] or "未命名路线"))
    L.append("")
    L.append("- 坐标 %.4f, %.4f ｜ 取数海拔 **%.0f m**（路线最高点，不是山下城市）" % (ctx["lat"], ctx["lon"], ev))
    L.append("- 日期 %s ｜ 时段 %s ｜ 地形暴露度 %s ｜ 下撤耗时 %.1f h" % (
        ctx["date"] or "默认首日", ctx["window"], ctx["exposure"], ctx["descent_hours"]))
    if ctx.get("models"):
        L.append("- 模型 %s（取中位数；分歧度单独标注）" % ", ".join(ctx["models"]))
    L.append("")
    v = verdict_of(findings)
    L.append("## 判定：%s" % VERDICT_LABEL[v])
    L.append("")
    if findings:
        for sev, rid, msg in sorted(findings, key=lambda x: {BLOCK: 0, WARN: 1, INFO: 2}[x[0]]):
            mark = {BLOCK: "⛔", WARN: "⚠️", INFO: "ℹ️"}[sev]
            L.append("- %s **%s** %s" % (mark, rid, msg))
    else:
        L.append("- 无触发项。注意：这表示没有命中阈值，不表示山里没有风险。")
    L.append("")

    # 逐小时表
    if rows:
        L.append("## 时段逐小时")
        L.append("")
        L.append("| 时刻 | 气温 | 体感 | 降水mm | 降水% | 风 | 阵风 | 能见度 | CAPE | 云底 | 天气 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for r in rows:
            cb = cloud_base(r, ev)
            L.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                r["time"].split("T")[1],
                fmt(r.get("temperature_2m")),
                fmt(r.get("apparent_temperature")),
                fmt(r.get("precipitation"), 1),
                fmt(r.get("precipitation_probability"), 0),
                fmt(r.get("wind_speed_10m"), 0),
                fmt(r.get("wind_gusts_10m"), 0),
                fmt(None if r.get("visibility") is None else r["visibility"] / 1000.0, 1),
                fmt(r.get("cape"), 0),
                fmt(cb, 0),
                WMO.get(int(r.get("weather_code") or 0), "—"),
            ))
        L.append("")

    # 折返时钟
    if daily and daily.get("sunrise") and daily.get("sunset"):
        L.append("## 折返时钟")
        L.append("")
        sr = daily["sunrise"][0].split("T")[1]
        ss = daily["sunset"][0].split("T")[1]
        latest = hhmm_to_min(ss) - ctx["descent_hours"] * 60
        soft = latest - 90  # 留 90 分钟容错
        L.append("- 日出 %s ｜ 日落 %s（可用日照 %.1f h）" % (sr, ss, (hhmm_to_min(ss) - hhmm_to_min(sr)) / 60.0))
        L.append("- **建议折返点：%s**（日落 %s − 下撤 %.1fh）" % (min_to_hhmm(soft), ss, ctx["descent_hours"]))
        L.append("- 绝对底线：%s。到点无论走到哪，掉头。" % min_to_hhmm(latest))
        L.append("")

    if daily:
        L.append("## 当日概览")
        L.append("")
        L.append("- 气温 %.1f ~ %.1f°C ｜ 累计降水 %.1f mm ｜ 最大风 %.0f km/h ｜ 最大阵风 %.0f km/h" % (
            daily["temperature_2m_min"][0] or 0.0, daily["temperature_2m_max"][0] or 0.0,
            daily["precipitation_sum"][0] or 0.0,
            daily["wind_speed_10m_max"][0] or 0.0, daily["wind_gusts_10m_max"][0] or 0.0))
        L.append("")

    L.append("---")
    L.append("数据 Open-Meteo（CC-BY 4.0）。本判定不替代官方气象预警与实地判断。")
    return "\n".join(L)


def render_scan(ctx, per_day):
    L = []
    L.append("# 逐日筛选 · %s" % (ctx["name"] or "未命名路线"))
    L.append("")
    L.append("取数海拔 %.0f m ｜ 时段 %s ｜ 地形 %s" % (ctx["elev"], ctx["window"], ctx["exposure"]))
    L.append("")
    L.append("| 日期 | 判定 | 气温 | 降水 | 最大阵风 | 触发项 |")
    L.append("|---|---|---|---|---|---|")
    for d in per_day:
        ids = ",".join(sorted({rid for sev, rid, _ in d["findings"] if sev != INFO})) or "—"
        L.append("| %s | %s | %.1f~%.1f°C | %.1f mm | %.0f km/h | %s |" % (
            d["date"], VERDICT_LABEL[d["verdict"]],
            d["tmin"], d["tmax"], d["precip"], d["gust"], ids))
    L.append("")
    best = [d for d in per_day if d["verdict"] == "GO"] or [d for d in per_day if d["verdict"] == "GO-WITH-CHANGES"]
    if best:
        L.append("首选：**%s**（%s）" % (best[0]["date"], VERDICT_LABEL[best[0]["verdict"]]))
    else:
        L.append("这几天没有一天干净。硬要去，就挑触发项最少的那天，并把行程降级。")
    L.append("")
    L.append("---")
    L.append("数据 Open-Meteo（CC-BY 4.0）。")
    return "\n".join(L)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main(argv=None):
    p = argparse.ArgumentParser(description="徒步天气决策：按路线最高点海拔取预报并做规则体检。")
    p.add_argument("--lat", type=float, required=True, help="路线中心或最高点纬度")
    p.add_argument("--lon", type=float, required=True, help="经度")
    p.add_argument("--elev", type=float, default=None, help="路线最高点海拔(m)，省略则用 API 地面高程")
    p.add_argument("--date", default=None, help="YYYY-MM-DD，省略则用首日")
    p.add_argument("--window", default="06:00-17:00", help="HH:MM-HH:MM，默认 06:00-17:00")
    p.add_argument("--exposure", default="ridge", choices=list(WIND.keys()), help="地形暴露度，默认 ridge")
    p.add_argument("--descent-hours", type=float, default=2.0, help="从最高点下撤所需小时数，默认 2.0")
    p.add_argument("--models", default=DEFAULT_MODELS, help="Open-Meteo 模型列表")
    p.add_argument("--tz", default="Asia/Shanghai", help="时区")
    p.add_argument("--name", default=None, help="路线名，用于标题")
    p.add_argument("--scan", type=int, default=0, metavar="N", help="扫未来 N 天，逐日给判定")
    p.add_argument("--json", action="store_true", help="输出 JSON")
    args = p.parse_args(argv)

    elev = args.elev if args.elev is not None else resolve_elevation(args.lat, args.lon)

    def days_needed(date_str):
        """--date 指定的日子必须在 forecast_days 范围内，否则时间窗是空的。"""
        if not date_str:
            return 1
        try:
            d = datetime.date.fromisoformat(date_str.strip())
        except ValueError:
            raise SystemExit("--date 格式应为 YYYY-MM-DD")
        today = datetime.datetime.now().date()
        return max(1, min(16, (d - today).days + 2))

    days = max(1, min(16, args.scan)) if args.scan else days_needed(args.date)

    data = fetch(args.lat, args.lon, elev, days, args.tz, args.models)
    models = model_list(data, args.models) or [args.models.split(",")[0]]
    rows = aggregate(data, models)
    daily_raw = aggregate_daily(data, models)

    ctx = {
        "lat": args.lat, "lon": args.lon, "elev": elev,
        "name": args.name, "window": args.window, "exposure": args.exposure,
        "descent_hours": args.descent_hours, "models": models,
        "date": args.date, "tz": args.tz,
        "window_start_min": hhmm_to_min(args.window.split("-")[0]),
    }

    if args.scan:
        per_day = []
        for i, day in enumerate(daily_raw.get("time", [])):
            drows = filter_window(rows, day, args.window)
            d = {
                "date": day,
                "tmin": daily_raw["temperature_2m_min"][i],
                "tmax": daily_raw["temperature_2m_max"][i],
                "precip": daily_raw["precipitation_sum"][i],
                "gust": daily_raw["wind_gusts_10m_max"][i],
            }
            dctx = dict(ctx, date=day, daily_precip=d["precip"])
            sr = (daily_raw.get("sunrise") or [None] * (i + 1))[i]
            dctx["sunrise_min"] = hhmm_to_min(sr.split("T")[1]) if sr else None
            d["findings"] = evaluate(drows, dctx)
            d["verdict"] = verdict_of(d["findings"])
            per_day.append(d)
        if args.json:
            print(json.dumps({"ctx": ctx, "days": per_day}, ensure_ascii=False, indent=2))
        else:
            print(render_scan(ctx, per_day))
        return 0

    date = args.date or (daily_raw.get("time") or [None])[0]
    rows_w = filter_window(rows, date, args.window)
    idx = (daily_raw.get("time") or []).index(date) if date in (daily_raw.get("time") or []) else 0
    daily = {}
    for k, v in daily_raw.items():
        if isinstance(v, list) and idx < len(v):
            daily[k] = [v[idx]]
    ctx["date"] = date
    ctx["daily_precip"] = daily.get("precipitation_sum", [None])[0]
    ctx["window_start_min"] = hhmm_to_min(args.window.split("-")[0])
    sr_s = (daily.get("sunrise") or [None])[0]
    ctx["sunrise_min"] = hhmm_to_min(sr_s.split("T")[1]) if sr_s else None

    findings = evaluate(rows_w, ctx)
    verdict = verdict_of(findings)

    if args.json:
        print(json.dumps({
            "ctx": ctx,
            "verdict": verdict,
            "findings": [{"severity": s, "id": r, "message": m} for s, r, m in findings],
            "hours": rows_w,
            "daily": {k: v[0] for k, v in daily.items()},
        }, ensure_ascii=False, indent=2, default=str))
    else:
        print(render(ctx, rows_w, findings, daily))

    if not rows_w:
        print("\n注意：时间窗内没有数据 —— 检查 --date 是否超出预报范围（最多 16 天）。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
