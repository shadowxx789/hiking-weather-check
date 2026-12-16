#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
analyze_route.py — hiking-weather-check v1 deterministic calculation engine.

Pure Python 3.9+ standard library (zero third-party dependencies).
Supports two modes:
  - route: GPX parsing, elevation smoothing, DEM coordinate check, topology
           detection, waypoint decimation (5-8 pts), Naismith ETA, multi-model
           Open-Meteo batch fetch, safety guardrails, compact JSON output.
  - spot:  Single-point multi-day comparison split into morning/afternoon/night
           windows with risk levels, model agreement, and scenery INFO signals.

Data source: Open-Meteo (CC-BY 4.0, no API key required).
"""

import argparse
import bisect
import datetime
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

FORECAST_API = "https://api.open-meteo.com/v1/forecast"
ELEVATION_API = "https://api.open-meteo.com/v1/elevation"

DEFAULT_MODELS = [
    "ecmwf_ifs025",
    "gfs_seamless",
    "icon_seamless",
    "cma_grapes_global",
]

BASE_HOURLY_VARS = [
    "temperature_2m",
    "apparent_temperature",
    "dew_point_2m",
    "precipitation",
    "precipitation_probability",
    "snowfall",
    "weather_code",
    "cloud_cover",
    "cloud_cover_low",
    "wind_speed_10m",
    "wind_gusts_10m",
    "visibility",
    "cape",
    "freezing_level_height",
    "shortwave_radiation",   # all 4 models; sun exposure for heat red line and water
    "uv_index",              # GFS only (ECMWF / ICON / CMA null, checked 2026-12-16)
]

DAILY_VARS = [
    "sunrise",
    "sunset",
    "precipitation_sum",
    "snowfall_sum",
    "temperature_2m_min",
    "temperature_2m_max",
    "wind_gusts_10m_max",
]

DEFAULT_PROFILE = {
    "pace_factor": 1.0,
    "sunset_buffer_min": 60,
    "min_comfort_apparent_c": -5.0,
    "max_gust_ms": 12.0,
    "mud_precip_48h_mm": 15.0,
    "body_weight_kg": None,   # None -> supply plan assumes DEFAULT_BODY_WEIGHT_KG and says so
    "water_factor": None,     # None -> not calibrated yet: initial value from sweat type (resolve_water_factor)
    "food_factor": 1.0,
}

MODEL_SHORT = {
    "ecmwf_ifs025": "ECMWF",
    "gfs_seamless": "GFS",
    "icon_seamless": "ICON",
    "cma_grapes_global": "CMA",
}

# A model "reports precipitation" in an hour when it gives >= this many mm/h
PRECIP_REPORT_MM_H = 0.1
FREEZING_DRIZZLE_WMO = (56, 57)
FREEZING_RAIN_WMO = (66, 67)
SNOW_WMO = (71, 73, 75, 77, 85, 86)
PHASE_CN = {
    "rain": "雨",
    "snow": "雪",
    "freezing_drizzle": "冻毛毛雨",
    "freezing_rain": "冻雨",
    "mixed": "雨夹雪",
}

# Snow-cover pace tiers: (min past-48h snowfall cm, ETA multiplier).
# Provisional defaults from the 2026-12-14 spec review; confirm with the user or
# calibrate after a snowy hike before treating them as personal values.
SNOW_PACE_TIERS = [(20.0, 1.4), (10.0, 1.25), (5.0, 1.1)]

# Heat stress (NWS heat index from temperature + dew point), see references/risk_matrix.md.
# Provisional thresholds from the NWS categories; HI assumes shade, direct sun adds up to ~8 C.
HEAT_WARN_HI_C = 32.0          # NWS "extreme caution": HEAT_STRESS flag (CAUTION)
HEAT_SCENARIO_TIGHTEN_C = 3.0  # beginner / heavy_camp lower the warning line by this much
HEAT_RED_HI_C = 41.0           # NWS "danger": red line when the same hour has strong sun
HEAT_RED_ANY_HI_C = 54.0       # NWS "extreme danger": red line regardless of sun
STRONG_SUN_WM2 = 600.0         # median shortwave radiation counted as strong sun
HEAT_RED_MIN_HOURS = 2         # red line needs this many hours in the window, not one spike
UV_HIGH_INDEX = 6.0            # WHO "high"; reminder only, never affects the verdict
HEAT_INDEX_MIN_C = 27.0        # below this the heat index is not reported (formula range)

# Supply (water / food) model. Provisional field estimates, see
# references/supply_guide.md; users tune water_factor / food_factor after hikes.
DEFAULT_BODY_WEIGHT_KG = 70.0
DEFAULT_PACK_KG = {"day_light": 6.0, "multi_hut": 9.0, "heavy_camp": 15.0}
KCAL_PER_KG_KM = 0.6           # horizontal walking, per kg of body + pack
KCAL_PER_KG_100M_UP = 1.0      # ~ m*g*h at ~25 % muscular efficiency (0.98 rounded)
KCAL_PER_KG_100M_DOWN = 0.3    # braking / eccentric work on descent
TRAIL_TERRAIN = 1.2            # mountain trail vs. paved road
COLD_ENERGY_MULT = 1.1         # median feels-like <= 0 C: shivering / heavier clothing
SPOT_KCAL_PER_KG_H = 5.5       # spot mode has no route: time-based estimate (~MET 6)
WATER_ML_PER_KCAL = 1.2        # ~0.5 L/h for a moderate hike at 15-25 C
# (min reference temp C, factor); below the last tier WATER_TEMP_COLD applies.
# The reference is max(temperature, heat index), so humid heat moves up a tier.
WATER_TEMP_TIERS = [(35.0, 1.9), (30.0, 1.6), (25.0, 1.3), (15.0, 1.0), (5.0, 0.75)]
WATER_TEMP_COLD = 0.6
HIGH_ALT_WATER_MULT = 1.2      # > 3500 m: dry air, faster breathing
SUN_WATER_MULT = 1.1           # strong sun (>= STRONG_SUN_WM2) and reference temp >= 20 C
SUN_WATER_MIN_TEMP_C = 20.0
FOOD_KCAL_PER_G = 4.0          # mixed trail food (bars, nuts, dried fruit, jerky)
TRAIL_FOOD_FRACTION = 0.5      # eat ~half of what you burn while moving
RESERVE_WATER_L = 0.5
RESERVE_FOOD_KCAL = 400
CAMP_WATER_L_PER_NIGHT = 1.5   # dinner, breakfast, hot drinks (from camp water source)
CAMP_MEAL_KCAL_PER_KG = 18.0   # dinner + breakfast per night

# Phase 3 (provisional): reserves scaled by risk, refill plan, eating stops, trip card.
RESERVE_RISK_WATER_L = 0.25    # extra reserve water per trigger (solo / daylight short / snow pace)
RESERVE_RISK_KCAL = 200        # extra emergency food per trigger
SWEAT_WATER_FACTOR = 1.2       # profile "易出汗" while water_factor is not calibrated
EAT_TARGET_H = 1.25            # one eating stop every ~1.25 h, kept within 1.0-1.5 h
EAT_SNAP_H = 0.33              # snap a stop to a key node within 20 min
WATER_SRC_MAX_DIST_M = 300.0   # GPX <wpt> water source must be this close to the track
WATER_SRC_END_MARGIN_KM = 0.3  # sources this close to a day's start / end are not refills
ALERT_BUFFER_H = 2.0           # trip card: alarm time = ETA + this buffer

# Phase 4 (provisional)
TRANSPORT_BUFFER_MIN = 30      # --latest-finish (last bus etc.): arrive at least this early
AMS_WATCH_ELE_M = 2500.0       # altitude sickness can start here; reminders only, no pace / threshold change
HIGH_ALT_ELE_M = 3500.0        # existing > 3500 m tier (pace, wind / cold thresholds, water)

DEFAULT_CONFIG_DIR = os.path.expanduser("~/.config/hiking-weather-check")
CACHE_TTL_SEC = 7200       # 2 hours for forecast cache
DEM_CACHE_TTL_SEC = 86400  # 24 hours for static DEM elevation cache
MAX_FORECAST_AHEAD_DAYS = 15  # Open-Meteo allows today .. today+15 (16 days)

# GCJ-02 constants
_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323

# Direction-only Chinese waypoint names to skip when labeling route waypoints
_DIRECTION_WPT_RE = re.compile(
    r"^(左转|右转|直行|岔路|三岔|四岔|路口|上坡|下坡|起点|终点|打卡|标记|\d+)$"
)
# Action / instruction style names ("这里要右转了", "注意脚下") are not place names
_ACTION_WPT_RE = re.compile(
    r"(转|注意|这里|小心|前方|别走|不要|提示)"
)

# Gear inventory keys used by gear_checklist[].needs and profile.md three-state lines.
# Each key maps to aliases accepted as the item name in profile.md.
GEAR_ALIASES = {
    "速干内层": ["内层", "排汗内层"],
    "保暖中层": ["中层", "抓绒", "行进保暖层"],
    "羽绒服": ["羽绒", "静态保暖层"],
    "硬壳": ["冲锋衣", "防风防水硬壳"],
    "雨裤": ["冲锋裤"],
    "备用干衣袜": ["备用干内层", "备用袜"],
    "防水防滑鞋": ["徒步鞋", "登山鞋", "鞋"],
    "普通手套": [],
    "防风手套": ["防水手套", "防风防水手套"],
    "保暖帽": ["帽子"],
    "墨镜": ["太阳镜"],
    "防风镜": ["雪镜"],
    "保温杯": [],
    "水具": ["水壶", "水袋", "饮水容器"],
    "净水": ["净水片", "滤水器", "净水器"],
    "防雨罩": ["背包防雨罩"],
    "冰爪": [],
    "雪套": [],
    "登山杖": [],
    "头灯": [],
    "充电宝": ["备用电源", "备用电池"],
    "离线导航": ["离线轨迹"],
    "指北针": ["指南针"],
    "哨子": ["救生哨"],
    "保温毯": ["急救毯"],
    "急救包": [],
    "帐篷": [],
    "睡袋": [],
    "防潮垫": [],
    "炉具": [],
    "遮阳帽": ["防晒帽", "宽檐帽", "渔夫帽"],
    "防晒霜": ["防晒"],
    "防晒衣": ["冰袖", "防晒袖套", "皮肤衣"],
}
INVENTORY_STATES = ("有", "暂无", "未写")

# Water sources named in GPX <wpt> (refill plan). "shop" sells water, "natural" needs treatment.
_WATER_WPT_RE = re.compile(r"(水源|取水|泉|溪|山庄|小卖部|补给)")
_WATER_SHOP_RE = re.compile(r"(山庄|小卖部|补给)")
_WATER_NOT_RE = re.compile(r"温泉")

# Camp / hut waypoint detection pattern (case-insensitive)
_CAMP_WPT_RE = re.compile(
    r"(营地|扎营|宿营|露营|大本营|客栈|山庄|木屋|保护站|驿站|农家乐|\bcamp\b|\bhut\b|\bshelter\b|\bbivouac\b|\bc[1-9]\b)",
    re.IGNORECASE,
)


# --------------------------------------------------------------------------- #
# Coordinate & Geometry Utilities
# --------------------------------------------------------------------------- #
def _tlat(x: float, y: float) -> float:
    r = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    r += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    r += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return r


def _tlon(x: float, y: float) -> float:
    r = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    r += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    r += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    r += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return r


def wgs2gcj(lat: float, lon: float) -> Tuple[float, float]:
    dlat = _tlat(lon - 105.0, lat - 35.0)
    dlon = _tlon(lon - 105.0, lat - 35.0)
    rl = math.radians(lat)
    m = 1.0 - _GCJ_EE * math.sin(rl) ** 2
    sm = math.sqrt(m)
    dlat = (dlat * 180.0) / ((_GCJ_A * (1.0 - _GCJ_EE)) / (m * sm) * math.pi)
    dlon = (dlon * 180.0) / (_GCJ_A / sm * math.cos(rl) * math.pi)
    return lat + dlat, lon + dlon


def gcj2wgs(lat: float, lon: float) -> Tuple[float, float]:
    """Iterative GCJ-02 -> WGS-84 inverse transform (cm-level accuracy)."""
    wl, wn = lat, lon
    for _ in range(30):
        gl, gn = wgs2gcj(wl, wn)
        dl, dn = gl - lat, gn - lon
        wl -= dl
        wn -= dn
        if abs(dl) < 1e-10 and abs(dn) < 1e-10:
            break
    return wl, wn


def in_china_gcj_box(lat: float, lon: float) -> bool:
    return 18.0 <= lat <= 54.0 and 73.0 <= lon <= 136.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(math.sqrt(min(1.0, max(0.0, h))))


def pearson_r(xs: List[float], ys: List[float]) -> Optional[float]:
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx < 1e-9 or dy < 1e-9:
        return None
    return num / (dx * dy)


# --------------------------------------------------------------------------- #
# Cache & HTTP
# --------------------------------------------------------------------------- #
def _cache_path(cache_dir: Optional[str], key: str) -> Optional[str]:
    if not cache_dir:
        return None
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    # DEM lists and forecast payloads live in separate subdirectories so external
    # tools can read forecast/*.json without tripping over bare float lists.
    sub = "dem" if key.startswith("dem:") else "forecast"
    return os.path.join(cache_dir, sub, digest + ".json")


def cache_get(cache_dir: Optional[str], key: str, ttl: int) -> Optional[Any]:
    path = _cache_path(cache_dir, key)
    if not path:
        return None
    try:
        st = os.stat(path)
        if time.time() - st.st_mtime > ttl:
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def cache_set(cache_dir: Optional[str], key: str, value: Any) -> None:
    """Silently skip on unwritable cache directory (never blocks evaluation)."""
    path = _cache_path(cache_dir, key)
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def http_get_json(url: str, retries: int = 3, timeout: int = 30, backoff_429: float = 15.0) -> Any:
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "hiking-weather-check/1.0"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8")
                data = json.loads(raw)
                if isinstance(data, dict) and data.get("error"):
                    raise RuntimeError("Open-Meteo API error: %s" % data.get("reason", data))
                return data
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            if exc.code == 429:
                last_err = RuntimeError("HTTP 429 Too Many Requests: %s" % body)
                if attempt < retries - 1:
                    time.sleep(backoff_429 * (attempt + 1))
                    continue
            elif 400 <= exc.code < 500:
                # 4xx client error (e.g. bad date range / field name): fail fast
                raise RuntimeError("HTTP %d from Open-Meteo: %s" % (exc.code, body or exc.reason))
            else:
                last_err = RuntimeError("HTTP %d: %s" % (exc.code, body or exc.reason))
                if attempt < retries - 1:
                    time.sleep(1.5 * (attempt + 1))
                    continue
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_err = exc
            if attempt < retries - 1:
                time.sleep(1.5 * (attempt + 1))
                continue
    raise RuntimeError("Network/API request failed after %d attempts: %s" % (retries, last_err))


def fetch_dem_elevations(
    coords: List[Tuple[float, float]],
    cache_dir: Optional[str] = None,
    use_cache: bool = True,
) -> List[float]:
    """Batch fetch Copernicus 90m DEM elevations (max 100 pts per request)."""
    if not coords:
        return []
    key = "dem:" + ";".join("%.4f,%.4f" % (c[0], c[1]) for c in coords)
    if use_cache:
        cached = cache_get(cache_dir, key, DEM_CACHE_TTL_SEC)
        if isinstance(cached, list) and len(cached) == len(coords):
            return [float(x) for x in cached]

    results: List[float] = []
    batch_size = 95
    for start in range(0, len(coords), batch_size):
        if start > 0:
            time.sleep(3.0)
        batch = coords[start : start + batch_size]
        lats = ",".join("%.5f" % c[0] for c in batch)
        lons = ",".join("%.5f" % c[1] for c in batch)
        url = "%s?latitude=%s&longitude=%s" % (ELEVATION_API, lats, lons)
        data = http_get_json(url, retries=3, timeout=30, backoff_429=15.0)
        elevs = data.get("elevation") if isinstance(data, dict) else None
        if not isinstance(elevs, list) or len(elevs) != len(batch):
            raise RuntimeError("Unexpected DEM elevation response: %r" % (data,))
        results.extend(float(x) for x in elevs)

    cache_set(cache_dir, key, results)
    return results


# --------------------------------------------------------------------------- #
# Profile Loading
# --------------------------------------------------------------------------- #
def load_profile(path: Optional[str]) -> Tuple[Dict[str, float], bool]:
    """Parse top JSON code block from profile.md; fall back to defaults cleanly."""
    profile = dict(DEFAULT_PROFILE)
    if not path or not os.path.isfile(path):
        return profile, False
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        m = re.search(r"```json\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
        if not m:
            return profile, False
        parsed = json.loads(m.group(1))
        if not isinstance(parsed, dict):
            return profile, False
        for k in DEFAULT_PROFILE:
            if k in parsed and isinstance(parsed[k], (int, float)):
                profile[k] = float(parsed[k])
        return profile, True
    except Exception:
        return profile, False


# --------------------------------------------------------------------------- #
# GPX Parsing, Coordinate Check, Smoothing, Topology & Waypoint Selection
# --------------------------------------------------------------------------- #
def save_profile_params(path: str, updates: Dict[str, float]) -> Dict[str, float]:
    """Safely update only the top JSON block in profile.md, preserving Markdown below."""
    if not os.path.isfile(path):
        raise RuntimeError("Profile file does not exist: %s (run with --init first)." % path)
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    m = re.search(r"(```json\s*)(\{.*?\})(\s*```)", text, flags=re.DOTALL)
    if not m:
        raise RuntimeError("No top ```json ... ``` block found in %s." % path)
    parsed = json.loads(m.group(2))
    if not isinstance(parsed, dict):
        raise RuntimeError("Top JSON block in %s is not an object." % path)
    for k, v in updates.items():
        if k in DEFAULT_PROFILE and v is not None:
            if k == "pace_factor":
                parsed[k] = round(float(v), 3)
            elif k == "sunset_buffer_min":
                parsed[k] = int(round(v))
            elif k in ("water_factor", "food_factor"):
                parsed[k] = round(float(v), 2)
            else:
                parsed[k] = round(float(v), 1)
    new_json = json.dumps(parsed, ensure_ascii=False, indent=2)
    new_text = text[: m.start(2)] + new_json + text[m.end(2) :]
    tmp = path + ".tmp.%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new_text)
    os.replace(tmp, path)
    return parsed


def init_profile_file(path: str) -> str:
    """Create profile.md from references/profile_template.md without overwriting existing file."""
    if os.path.isfile(path):
        raise RuntimeError("Profile already exists at %s; refusing to overwrite." % path)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    tpl_path = os.path.normpath(os.path.join(script_dir, "..", "references", "profile_template.md"))
    if os.path.isfile(tpl_path):
        with open(tpl_path, "r", encoding="utf-8") as f:
            content = f.read()
    else:
        content = "# 个人徒步画像\n\n```json\n%s\n```\n" % json.dumps(DEFAULT_PROFILE, indent=2)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    return path


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _parse_iso_time(s: Optional[str]) -> Optional[datetime.datetime]:
    if not s:
        return None
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        return datetime.datetime.fromisoformat(s)
    except ValueError:
        return None


def parse_gpx(path: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    if not os.path.isfile(path):
        raise RuntimeError("GPX file not found: %s" % path)
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise RuntimeError("Failed to parse GPX XML: %s" % exc)

    trkpts: List[Dict[str, Any]] = []
    rtepts: List[Dict[str, Any]] = []
    wpts: List[Dict[str, Any]] = []

    for el in root.iter():
        tag = _strip_ns(el.tag)
        if tag in ("trkpt", "rtept", "wpt"):
            lat_s = el.get("lat")
            lon_s = el.get("lon")
            if lat_s is None or lon_s is None:
                continue
            lat = float(lat_s)
            lon = float(lon_s)
            ele = None
            tm = None
            name = ""
            for child in el:
                ct = _strip_ns(child.tag)
                if ct == "ele" and child.text:
                    try:
                        ele = float(child.text.strip())
                    except ValueError:
                        pass
                elif ct == "time" and child.text:
                    tm = _parse_iso_time(child.text)
                elif ct == "name" and child.text:
                    name = child.text.strip()
            item = {"lat": lat, "lon": lon, "ele": ele, "time": tm, "name": name}
            if tag == "trkpt":
                trkpts.append(item)
            elif tag == "rtept":
                rtepts.append(item)
            else:
                wpts.append(item)

    pts = trkpts if len(trkpts) >= 2 else rtepts
    if len(pts) < 2:
        raise RuntimeError("GPX contains fewer than 2 track/route points.")
    return pts, wpts


def _ext_key(tag: str) -> str:
    """Local tag name, lower-cased; drops '{uri}' and 'prefix:' forms."""
    return _strip_ns(tag).rsplit(":", 1)[-1].lower()


def _ext_float(text: Optional[str]) -> Optional[float]:
    if text is None:
        return None
    try:
        v = float(text.strip())
    except (ValueError, AttributeError):
        return None
    if not math.isfinite(v) or v < 0:
        return None
    return v


def parse_gpx_extensions(path: str) -> Dict[str, Any]:
    """Track totals some apps (e.g. 2bulu via GPSBabel) write in the file-level
    <extensions>: ElevationGain (m), Distance (m), TimeUsed (ms). Shown next to
    the script's own numbers for reference only; never used in any calculation.
    Any parse problem yields nulls instead of an error."""
    out: Dict[str, Any] = {"elevation_gain_m": None, "distance_m": None, "time_used_h": None, "present": False}
    try:
        with open(path, "rb") as f:
            raw = f.read()
        try:
            root = ET.fromstring(raw)
        except ET.ParseError:
            return out
        # Only file-level blocks: <gpx><extensions> and <gpx><metadata><extensions>.
        blocks = []
        for child in root:
            k = _ext_key(child.tag)
            if k == "extensions":
                blocks.append(child)
            elif k == "metadata":
                blocks.extend(c for c in child if _ext_key(c.tag) == "extensions")
        found: Dict[str, Optional[float]] = {}
        for blk in blocks:
            for el in blk.iter():
                k = _ext_key(el.tag)
                if k in ("elevationgain", "distance", "timeused") and found.get(k) is None:
                    found[k] = _ext_float(el.text)
        gain = found.get("elevationgain")
        dist = found.get("distance")
        used = found.get("timeused")
        if gain is not None:
            out["elevation_gain_m"] = round(gain, 2)
        if dist is not None:
            d = round(dist, 1)
            out["distance_m"] = int(d) if d.is_integer() else d
        if used is not None:
            out["time_used_h"] = round(used / 3600000.0, 2)
        out["present"] = any(out[k] is not None for k in ("elevation_gain_m", "distance_m", "time_used_h"))
    except Exception:  # noqa: BLE001 - reference-only field, must never break a run
        return {"elevation_gain_m": None, "distance_m": None, "time_used_h": None, "present": False}
    return out


def check_coordinates_dem(
    pts: List[Dict[str, Any]],
    coord_mode: str,
    cache_dir: Optional[str],
    use_cache: bool,
) -> Dict[str, Any]:
    """
    DEM elevation comparison check.
    Never auto-converts when coord_mode == 'auto'; only reports evidence for agent.
    """
    if coord_mode == "wgs84":
        return {"applied": "wgs84", "detected": "skipped_manual_override", "override": "wgs84"}
    if coord_mode == "gcj02":
        return {"applied": "gcj02_to_wgs84", "detected": "manual_override_gcj02", "override": "gcj02"}

    # auto mode
    mid = pts[len(pts) // 2]
    if not in_china_gcj_box(mid["lat"], mid["lon"]):
        return {
            "applied": "wgs84",
            "detected": "wgs84",
            "reason": "outside_gcj02_region",
        }

    with_ele = [p for p in pts if p["ele"] is not None]
    if len(with_ele) < 10:
        return {
            "applied": "wgs84",
            "detected": "undetermined",
            "reason": "missing_ele_in_gpx",
        }

    # Sample up to 90 evenly spaced points
    sample_n = min(90, len(with_ele))
    if sample_n == len(with_ele):
        sampled = with_ele
    else:
        step = (len(with_ele) - 1) / float(sample_n - 1)
        sampled = [with_ele[int(round(i * step))] for i in range(sample_n)]

    gpx_eles = [p["ele"] for p in sampled]
    ele_span = max(gpx_eles) - min(gpx_eles)
    coords_a = [(p["lat"], p["lon"]) for p in sampled]
    coords_b = [gcj2wgs(p["lat"], p["lon"]) for p in sampled]

    try:
        dem_a = fetch_dem_elevations(coords_a, cache_dir=cache_dir, use_cache=use_cache)
        # Wait between the two DEM requests to respect Open-Meteo rate limit
        key_b = "dem:" + ";".join("%.4f,%.4f" % (c[0], c[1]) for c in coords_b)
        if not (use_cache and cache_get(cache_dir, key_b, DEM_CACHE_TTL_SEC) is not None):
            time.sleep(3.0)
        dem_b = fetch_dem_elevations(coords_b, cache_dir=cache_dir, use_cache=use_cache)
    except Exception as exc:
        return {
            "applied": "wgs84",
            "detected": "undetermined",
            "reason": "dem_fetch_failed: %s" % exc,
        }

    err_a = statistics.median(abs(g - d) for g, d in zip(gpx_eles, dem_a))
    err_b = statistics.median(abs(g - d) for g, d in zip(gpx_eles, dem_b))
    r_a = pearson_r(gpx_eles, dem_a)
    r_b = pearson_r(gpx_eles, dem_b)

    detected = "uncertain"
    action_required = None
    if ele_span >= 40.0 and r_a is not None and r_b is not None:
        if err_a < 50.0 and r_a >= 0.90 and (err_b > err_a * 1.8 or (err_b - err_a) >= 25.0 or (r_a - r_b) >= 0.15):
            detected = "wgs84"
        elif err_b < 50.0 and r_b >= 0.90 and (err_a > err_b * 1.8 or (err_a - err_b) >= 25.0 or (r_b - r_a) >= 0.15):
            detected = "suspected_gcj02"
            action_required = "ask_user_source_then_confirm_gcj02"

    res: Dict[str, Any] = {
        "applied": "wgs84",
        "detected": detected,
        "as_is": {
            "median_err_m": round(err_a, 1),
            "r": round(r_a, 4) if r_a is not None else None,
        },
        "if_gcj02": {
            "median_err_m": round(err_b, 1),
            "r": round(r_b, 4) if r_b is not None else None,
        },
        "sample_n": sample_n,
    }
    if action_required:
        res["action_required"] = action_required
    return res


def fill_missing_elevations(
    pts: List[Dict[str, Any]],
    cache_dir: Optional[str],
    use_cache: bool,
) -> bool:
    """If GPX points lack <ele>, sample and interpolate from DEM."""
    missing = sum(1 for p in pts if p["ele"] is None)
    if missing == 0:
        return False
    if missing < len(pts):
        # Linearly interpolate isolated missing <ele>
        known_idx = [i for i, p in enumerate(pts) if p["ele"] is not None]
        if known_idx:
            for i in range(len(pts)):
                if pts[i]["ele"] is None:
                    # find nearest known before/after
                    before = [k for k in known_idx if k < i]
                    after = [k for k in known_idx if k > i]
                    if before and after:
                        k1, k2 = before[-1], after[0]
                        frac = (i - k1) / float(k2 - k1)
                        pts[i]["ele"] = pts[k1]["ele"] + frac * (pts[k2]["ele"] - pts[k1]["ele"])
                    elif before:
                        pts[i]["ele"] = pts[before[-1]]["ele"]
                    else:
                        pts[i]["ele"] = pts[after[0]]["ele"]
            return False

    # All points missing <ele>: fetch from DEM and interpolate
    # Use up to 180 points (2 batches) on routes > 25 km to preserve ridge/valley detail
    est_dist = sum(
        haversine_m(pts[i]["lat"], pts[i]["lon"], pts[i + 1]["lat"], pts[i + 1]["lon"])
        for i in range(len(pts) - 1)
    )
    max_pts = 180 if est_dist > 25000.0 else 90
    sample_n = min(max_pts, len(pts))
    step = (len(pts) - 1) / float(max(1, sample_n - 1))
    idxs = sorted(set(int(round(i * step)) for i in range(sample_n)))
    coords = [(pts[i]["lat"], pts[i]["lon"]) for i in idxs]
    dem_eles = fetch_dem_elevations(coords, cache_dir=cache_dir, use_cache=use_cache)
    for idx, val in zip(idxs, dem_eles):
        pts[idx]["ele"] = val
    # Interpolate remaining
    for pos in range(len(idxs) - 1):
        i1, i2 = idxs[pos], idxs[pos + 1]
        e1, e2 = pts[i1]["ele"], pts[i2]["ele"]
        for k in range(i1 + 1, i2):
            frac = (k - i1) / float(i2 - i1)
            pts[k]["ele"] = e1 + frac * (e2 - e1)
    return True


def compute_cumulative_dist(pts: List[Dict[str, Any]]) -> List[float]:
    cum = [0.0]
    for i in range(len(pts) - 1):
        d = haversine_m(pts[i]["lat"], pts[i]["lon"], pts[i + 1]["lat"], pts[i + 1]["lon"])
        cum.append(cum[-1] + d)
    return cum


def smooth_elevations_by_distance(eles: List[float], cum_m: List[float], window_m: float = 70.0) -> List[float]:
    """Distance-based sliding window mean (sampling-rate invariant)."""
    n = len(eles)
    half = window_m / 2.0
    out: List[float] = []
    j_lo = 0
    j_hi = 0
    running_sum = 0.0
    for i in range(n):
        ci = cum_m[i]
        while j_hi < n and cum_m[j_hi] - ci <= half:
            running_sum += eles[j_hi]
            j_hi += 1
        while j_lo < i and ci - cum_m[j_lo] > half:
            running_sum -= eles[j_lo]
            j_lo += 1
        cnt = max(1, j_hi - j_lo)
        out.append(running_sum / cnt)
    return out


def detect_topology(pts: List[Dict[str, Any]], cum_m: List[float]) -> Tuple[str, bool]:
    """
    Detect route topology:
      - end_dist > 1000 m -> traverse
      - end_dist <= 500 m and half-track overlap > 65% -> out_and_back
      - 500 < end_dist <= 1000 -> loop with topology_uncertain = True
      - else -> loop
    """
    end_dist = haversine_m(pts[0]["lat"], pts[0]["lon"], pts[-1]["lat"], pts[-1]["lon"])
    if end_dist > 1000.0:
        return "traverse", False
    if end_dist > 500.0:
        return "loop", True

    half_d = cum_m[-1] / 2.0
    mid_i = 0
    for i, d in enumerate(cum_m):
        if d >= half_d:
            mid_i = i
            break
    h1 = pts[: mid_i + 1]
    h2 = pts[mid_i:]
    if len(h1) < 2 or len(h2) < 2:
        return "loop", False

    s1 = h1[:: max(1, len(h1) // 150)]
    s2 = h2[:: max(1, len(h2) // 250)]
    near = 0
    for p in s1:
        md = min(haversine_m(p["lat"], p["lon"], q["lat"], q["lon"]) for q in s2)
        if md <= 80.0:
            near += 1
    overlap = near / float(len(s1))
    if overlap > 0.65:
        return "out_and_back", False
    return "loop", False


def compute_naismith_cum_hours(
    cum_m: List[float],
    sm_eles: List[float],
    total_multiplier: float,
) -> List[float]:
    """
    Naismith's rule (5 km/h horizontal + 600 m/h ascent) + steep descent penalty,
    evaluated on ~100 m sub-segments, then multiplied by pace/pack/party/altitude factor.
    """
    n = len(cum_m)
    cum_h = [0.0] * n
    seg_start = 0
    acc_h = 0.0

    for i in range(1, n):
        dd = cum_m[i] - cum_m[seg_start]
        if dd >= 100.0 or i == n - 1:
            de = sm_eles[i] - sm_eles[seg_start]
            base_h = (dd / 1000.0) / 5.0
            if de > 0:
                base_h += de / 600.0
            elif de < 0 and dd > 1.0:
                drop = -de
                grade = drop / dd
                if grade > 0.35:
                    base_h += (drop / 300.0) * (20.0 / 60.0)
                elif grade > 0.21:
                    base_h += (drop / 300.0) * (10.0 / 60.0)
            seg_h = base_h * total_multiplier
            # Distribute linearly across indices seg_start..i
            span = i - seg_start
            for k in range(seg_start + 1, i + 1):
                cum_h[k] = acc_h + seg_h * ((k - seg_start) / float(span))
            acc_h += seg_h
            seg_start = i
    return cum_h


def _match_wpt_name(
    lat: float,
    lon: float,
    wpts: List[Dict[str, Any]],
    max_dist_m: float = 250.0,
) -> Optional[str]:
    best_name = None
    best_d = max_dist_m
    for w in wpts:
        nm = (w.get("name") or "").strip()
        if not nm or _DIRECTION_WPT_RE.match(nm) or _ACTION_WPT_RE.search(nm):
            # Spec D1: instruction-style names ("这里要右转了") are not place names
            continue
        d = haversine_m(lat, lon, w["lat"], w["lon"])
        if d < best_d:
            best_d = d
            best_name = nm
    return best_name


def select_key_waypoints(
    pts: List[Dict[str, Any]],
    cum_m: List[float],
    sm_eles: List[float],
    wpts: List[Dict[str, Any]],
    topology: str,
) -> Tuple[List[Dict[str, Any]], int]:
    """
    Decimate route into 5-8 key waypoints:
      start, high point, major peaks/saddles, steep descent onset, PNR (for loop/traverse), end.
    Returns (waypoints_list, pnr_track_index).
    """
    n = len(pts)
    total_m = cum_m[-1]
    min_gap = max(800.0, total_m * 0.11)

    # Point of No Return index (~60% distance for loop/traverse, max ele for out_and_back)
    max_idx = max(range(n), key=lambda i: sm_eles[i])
    pnr_target_d = total_m * 0.60
    pnr_idx = min(range(n), key=lambda i: abs(cum_m[i] - pnr_target_d))
    if topology == "out_and_back":
        pnr_idx = max_idx

    # Priority candidates: (priority, index, default_role)
    # Lower priority number = higher importance
    candidates: List[Tuple[int, int, str]] = [
        (0, 0, "起点"),
        (0, n - 1, "终点"),
        (1, max_idx, "最高点"),
    ]

    if topology in ("loop", "traverse"):
        candidates.append((2, pnr_idx, "折返临界点"))

    # Find local peaks and saddles on a coarse ~250 m grid
    grid_idxs = [0]
    for i in range(1, n - 1):
        if cum_m[i] - cum_m[grid_idxs[-1]] >= 250.0:
            grid_idxs.append(i)
    if grid_idxs[-1] != n - 1:
        grid_idxs.append(n - 1)

    if len(grid_idxs) >= 5:
        for gi in range(2, len(grid_idxs) - 2):
            idx = grid_idxs[gi]
            e = sm_eles[idx]
            prev_e = min(sm_eles[grid_idxs[gi - 2]], sm_eles[grid_idxs[gi - 1]])
            next_e = min(sm_eles[grid_idxs[gi + 1]], sm_eles[grid_idxs[gi + 2]])
            prom_peak = e - max(prev_e, next_e)
            if e >= sm_eles[grid_idxs[gi - 1]] and e >= sm_eles[grid_idxs[gi + 1]] and prom_peak >= 45.0:
                candidates.append((3, idx, "山脊高点"))

            prev_hi = max(sm_eles[grid_idxs[gi - 2]], sm_eles[grid_idxs[gi - 1]])
            next_hi = max(sm_eles[grid_idxs[gi + 1]], sm_eles[grid_idxs[gi + 2]])
            prom_sad = min(prev_hi, next_hi) - e
            if e <= sm_eles[grid_idxs[gi - 1]] and e <= sm_eles[grid_idxs[gi + 1]] and prom_sad >= 45.0:
                candidates.append((4, idx, "垭口/低谷"))

    # Find steepest descent segment (~500 m window)
    best_drop = 0.0
    steep_idx = None
    for gi in range(len(grid_idxs) - 2):
        i1, i2 = grid_idxs[gi], grid_idxs[gi + 2]
        drop = sm_eles[i1] - sm_eles[i2]
        dd = cum_m[i2] - cum_m[i1]
        if dd > 100.0 and drop > best_drop and (drop / dd) >= 0.18:
            best_drop = drop
            steep_idx = i1
    if steep_idx is not None:
        candidates.append((4, steep_idx, "陡降段"))

    # Sort by priority, then by elevation prominence / distance
    candidates.sort(key=lambda c: (c[0], -sm_eles[c[1]]))

    chosen: List[Tuple[int, str]] = []
    for prio, idx, role in candidates:
        if len(chosen) >= 8:
            break
        if any(abs(cum_m[idx] - cum_m[c_idx]) < min_gap for c_idx, _ in chosen):
            # Allow start and end even on very short routes
            if idx not in (0, n - 1):
                continue
        chosen.append((idx, role))

    # Ensure at least 5 waypoints, and fill any large blind gap (> 30% of route) up to 7 pts
    chosen.sort(key=lambda x: x[0])
    while total_m > 100.0 and len(chosen) < 7:
        best_gap = -1.0
        best_span: Optional[Tuple[int, int]] = None
        for k in range(len(chosen) - 1):
            i1, i2 = chosen[k][0], chosen[k + 1][0]
            gap = cum_m[i2] - cum_m[i1]
            if gap > best_gap:
                best_gap = gap
                best_span = (i1, i2)
        if best_span is None:
            break
        if len(chosen) >= 5 and best_gap <= total_m * 0.30:
            break
        if best_gap < 200.0:
            break
        i1, i2 = best_span
        # Pick the most prominent local extremum inside the middle 60% of the gap
        d_lo = cum_m[i1] + best_gap * 0.20
        d_hi = cum_m[i2] - best_gap * 0.20
        inner = [i for i in range(i1 + 1, i2) if d_lo <= cum_m[i] <= d_hi]
        if not inner:
            mid_d = (cum_m[i1] + cum_m[i2]) / 2.0
            pick = min(range(i1 + 1, i2), key=lambda i: abs(cum_m[i] - mid_d))
            role = "途经点"
        else:
            hi_i = max(inner, key=lambda i: sm_eles[i])
            lo_i = min(inner, key=lambda i: sm_eles[i])
            end_avg = (sm_eles[i1] + sm_eles[i2]) / 2.0
            if abs(sm_eles[hi_i] - end_avg) >= abs(sm_eles[lo_i] - end_avg):
                pick = hi_i
                role = "山脊高点" if sm_eles[hi_i] > max(sm_eles[i1], sm_eles[i2]) - 40.0 else "途经高点"
            else:
                pick = lo_i
                role = "谷底/低点"
        if any(c_idx == pick for c_idx, _ in chosen):
            break
        chosen.append((pick, role))
        chosen.sort(key=lambda x: x[0])

    # Cap at 8 (keeping start, end, max_idx, pnr_idx)
    if len(chosen) > 8:
        must = {0, n - 1, max_idx, pnr_idx}
        kept = [c for c in chosen if c[0] in must]
        rest = [c for c in chosen if c[0] not in must]
        step = max(1, len(rest) // max(1, (8 - len(kept))))
        kept.extend(rest[::step][: 8 - len(kept)])
        chosen = sorted(kept, key=lambda x: x[0])

    # Build waypoint dicts with meaningful labels
    out: List[Dict[str, Any]] = []
    used_labels: Dict[str, int] = {}
    for idx, role in chosen:
        p = pts[idx]
        wpt_name = _match_wpt_name(p["lat"], p["lon"], wpts)
        if idx == 0:
            label = "起点" + ("（%s）" % wpt_name if wpt_name else "")
        elif idx == n - 1:
            label = "终点" + ("（%s）" % wpt_name if wpt_name else "")
        elif idx == max_idx:
            label = "%s（最高点）" % wpt_name if wpt_name else "最高点"
        elif wpt_name:
            label = "%s（%s）" % (wpt_name, role) if role == "折返临界点" else wpt_name
        else:
            label = role

        if label in used_labels:
            used_labels[label] += 1
            label = "%s#%d" % (label, used_labels[label])
        else:
            used_labels[label] = 1

        out.append({
            "idx": idx,
            "label": label,
            "lat": p["lat"],
            "lon": p["lon"],
            "ele_m": round(sm_eles[idx]),
            "km": round(cum_m[idx] / 1000.0, 2),
        })

    return out, pnr_idx


# --------------------------------------------------------------------------- #
# Open-Meteo Multi-Model Fetch & Aggregation
# --------------------------------------------------------------------------- #
def pressure_levels_for_ele(max_ele_m: float) -> List[str]:
    if max_ele_m < 2000.0:
        return ["850hPa"]
    if max_ele_m <= 3500.0:
        return ["700hPa"]
    return ["700hPa", "600hPa"]


def hourly_vars_for_levels(levels: List[str]) -> List[str]:
    v = list(BASE_HOURLY_VARS)
    for lv in levels:
        v.append("temperature_" + lv)
        v.append("wind_speed_" + lv)
    return v


def _point_cache_key(
    lat: float,
    lon: float,
    ele_m: float,
    forecast_days: int,
    models: List[str],
    levels: List[str],
    tz: str,
) -> str:
    # Grid quantization: 0.05 deg (~5 km), 50 m elevation, today's date.
    # The variable-list hash keeps cached payloads from an older field set from being reused.
    glat = round(lat / 0.05) * 0.05
    glon = round(lon / 0.05) * 0.05
    gele = int(round(ele_m / 50.0) * 50)
    today_s = _today().isoformat()
    vhash = hashlib.sha256(",".join(BASE_HOURLY_VARS).encode("utf-8")).hexdigest()[:6]
    return "fc:%s:%s:%.2f:%.2f:%d:d%d:%s:%s:%s" % (
        today_s,
        vhash,
        glat,
        glon,
        gele,
        forecast_days,
        ",".join(models),
        ",".join(levels),
        tz,
    )


def fetch_forecasts_batch(
    points: List[Tuple[float, float, float]],
    forecast_days: int,
    models: List[str],
    levels: List[str],
    tz: str,
    cache_dir: Optional[str],
    use_cache: bool,
) -> List[Dict[str, Any]]:
    """
    Fetch Open-Meteo multi-model data for multiple points in a single HTTP GET,
    leveraging per-gridpoint 2-hour cache.
    """
    results: List[Optional[Dict[str, Any]]] = [None] * len(points)
    miss_indices: List[int] = []
    keys: List[str] = []

    for i, (lat, lon, ele) in enumerate(points):
        k = _point_cache_key(lat, lon, ele, forecast_days, models, levels, tz)
        keys.append(k)
        if use_cache:
            cached = cache_get(cache_dir, k, CACHE_TTL_SEC)
            if isinstance(cached, dict) and "hourly" in cached:
                results[i] = cached
                continue
        miss_indices.append(i)

    if miss_indices:
        lats = ",".join("%.4f" % points[i][0] for i in miss_indices)
        lons = ",".join("%.4f" % points[i][1] for i in miss_indices)
        eles = ",".join("%.0f" % points[i][2] for i in miss_indices)
        params = {
            "latitude": lats,
            "longitude": lons,
            "elevation": eles,
            "hourly": ",".join(hourly_vars_for_levels(levels)),
            "daily": ",".join(DAILY_VARS),
            "models": ",".join(models),
            "past_days": 2,
            "forecast_days": forecast_days,
            "wind_speed_unit": "ms",
            "timezone": tz,
        }
        url = FORECAST_API + "?" + urllib.parse.urlencode(params)
        raw = http_get_json(url, retries=3, timeout=40, backoff_429=15.0)
        if isinstance(raw, dict):
            fetched = [raw]
        elif isinstance(raw, list):
            fetched = raw
        else:
            raise RuntimeError("Unexpected Open-Meteo forecast payload type: %s" % type(raw))

        if len(fetched) != len(miss_indices):
            raise RuntimeError(
                "Open-Meteo returned %d points, expected %d." % (len(fetched), len(miss_indices))
            )

        for idx, payload in zip(miss_indices, fetched):
            results[idx] = payload
            cache_set(cache_dir, keys[idx], payload)

    return [r for r in results if r is not None]


def present_models(payload: Dict[str, Any], requested: List[str]) -> List[str]:
    hourly = payload.get("hourly", {})
    found = [m for m in requested if any(k.endswith("_" + m) for k in hourly)]
    return found or requested[:1]


def _series_val(hourly: Dict[str, Any], field: str, model: str, idx: int) -> Optional[float]:
    arr = hourly.get("%s_%s" % (field, model))
    if arr is None or idx >= len(arr):
        return None
    v = arr[idx]
    return float(v) if v is not None else None


def relative_humidity_pct(temp_c: float, dew_c: float) -> float:
    """Magnus formula RH% from temperature and dew point (°C)."""
    a, b = 17.625, 243.04
    num = math.exp((a * dew_c) / (b + dew_c))
    den = math.exp((a * temp_c) / (b + temp_c))
    return max(0.0, min(100.0, 100.0 * num / den))


def heat_index_c(temp_c: float, rh_pct: float) -> float:
    """NWS heat index in °C: the simple Steadman form first; when its average with
    the air temperature reaches 80 °F, the Rothfusz regression with the NWS low / high
    humidity adjustments. Assumes shade and light wind. Only meaningful from ~27 °C."""
    t = temp_c * 9.0 / 5.0 + 32.0
    rh = max(0.0, min(100.0, rh_pct))
    hi = 0.5 * (t + 61.0 + (t - 68.0) * 1.2 + rh * 0.094)
    if (hi + t) / 2.0 >= 80.0:
        hi = (-42.379 + 2.04901523 * t + 10.14333127 * rh - 0.22475541 * t * rh
              - 6.83783e-3 * t * t - 5.481717e-2 * rh * rh + 1.22874e-3 * t * t * rh
              + 8.5282e-4 * t * rh * rh - 1.99e-6 * t * t * rh * rh)
        if rh < 13.0 and 80.0 <= t <= 112.0:
            hi -= ((13.0 - rh) / 4.0) * math.sqrt((17.0 - abs(t - 95.0)) / 17.0)
        elif rh > 85.0 and 80.0 <= t <= 87.0:
            hi += ((rh - 85.0) / 10.0) * ((87.0 - t) / 5.0)
    return (hi - 32.0) * 5.0 / 9.0


def estimate_lcl_m(temp_c: float, dew_c: float, ele_m: float) -> float:
    return ele_m + 125.0 * max(0.0, temp_c - dew_c)


def estimate_freezing_level_m(temp_c: float, ele_m: float) -> float:
    """Standard lapse rate 0.65 °C / 100 m fallback."""
    return ele_m + (temp_c / 0.0065)


def extract_daily_for_date(payload: Dict[str, Any], models: List[str], date_str: str) -> Dict[str, Any]:
    daily = payload.get("daily", {})
    dates = daily.get("time", [])
    if date_str not in dates:
        return {}
    di = dates.index(date_str)
    out: Dict[str, Any] = {"date": date_str}
    for field in DAILY_VARS:
        vals = []
        for m in models:
            arr = daily.get("%s_%s" % (field, m))
            if arr is not None and di < len(arr) and arr[di] is not None:
                vals.append(arr[di])
        if not vals:
            out[field] = None
        elif field in ("sunrise", "sunset"):
            out[field] = str(vals[0])
        else:
            out[field] = statistics.median([float(v) for v in vals])
    return out


def compute_past_48h(
    payload: Dict[str, Any],
    models: List[str],
    target_date_str: str,
    profile: Dict[str, float],
    party: str,
) -> Dict[str, Any]:
    """Summarize the 48 hours preceding target_date 00:00 (or available past window)."""
    hourly = payload.get("hourly", {})
    times = hourly.get("time", [])
    target_dt = datetime.datetime.fromisoformat(target_date_str + "T00:00")
    start_dt = target_dt - datetime.timedelta(hours=48)

    idxs = []
    for i, ts in enumerate(times):
        dt = datetime.datetime.fromisoformat(ts)
        if start_dt <= dt < target_dt:
            idxs.append(i)

    # Fallback: if target_date is in the future beyond past_days, still inspect
    # the 48h immediately preceding target_date from forecast hours!
    precip_by_m = []
    snow_by_m = []
    min_temps = []
    for m in models:
        p_sum = 0.0
        p_any = False
        s_sum = 0.0
        s_any = False
        for i in idxs:
            pv = _series_val(hourly, "precipitation", m, i)
            if pv is not None:
                p_sum += pv
                p_any = True
            sv = _series_val(hourly, "snowfall", m, i)
            if sv is not None:
                s_sum += sv
                s_any = True
            tv = _series_val(hourly, "temperature_2m", m, i)
            if tv is not None:
                min_temps.append(tv)
        if p_any:
            precip_by_m.append(p_sum)
        if s_any:
            snow_by_m.append(s_sum)

    precip_mm = round(statistics.median(precip_by_m), 1) if precip_by_m else 0.0
    snowfall_cm = round(statistics.median(snow_by_m), 1) if snow_by_m else 0.0
    min_temp_c = round(min(min_temps), 1) if min_temps else None

    surface_flags: List[str] = []
    ice_temp_th = 1.5 if party == "solo" else 0.5
    ice_precip_th = 0.5 if party == "solo" else 1.0
    if min_temp_c is not None and min_temp_c <= ice_temp_th and (precip_mm >= ice_precip_th or snowfall_cm >= 0.5):
        surface_flags.append("ICE_RISK")
    if precip_mm >= profile["mud_precip_48h_mm"] and (min_temp_c is None or min_temp_c > -1.0):
        surface_flags.append("MUD_RISK")
    if snowfall_cm >= 2.0:
        surface_flags.append("SNOW_COVER")

    # Spec C3: share of the 48 h window that is already observed/analysed (before now).
    now_local = _payload_now(payload)
    observed_n = sum(1 for i in idxs if datetime.datetime.fromisoformat(times[i]) <= now_local)
    observed_ratio = round(observed_n / float(len(idxs)), 2) if idxs else 0.0

    return {
        "precip_mm": precip_mm,
        "snowfall_cm": snowfall_cm,
        "min_temp_c": min_temp_c,
        "surface_flags": surface_flags,
        "observed_ratio": observed_ratio,
        "is_forecast": observed_ratio < 0.5,
    }


def _fixed_now() -> Optional[datetime.datetime]:
    """HWC_NOW=YYYY-MM-DDTHH:MM pins "now" (local wall clock) for offline fixture tests."""
    v = os.environ.get("HWC_NOW")
    if not v:
        return None
    try:
        return datetime.datetime.fromisoformat(v)
    except ValueError:
        raise RuntimeError("Invalid HWC_NOW (expected YYYY-MM-DDTHH:MM): %s" % v)


def _today() -> datetime.date:
    fixed = _fixed_now()
    return fixed.date() if fixed else datetime.date.today()


def _payload_now(payload: Dict[str, Any]) -> datetime.datetime:
    """Current wall-clock time in the payload's timezone (naive, matches hourly.time)."""
    fixed = _fixed_now()
    if fixed:
        return fixed
    offset = payload.get("utc_offset_seconds")
    utc_now = datetime.datetime.utcnow()
    if isinstance(offset, (int, float)):
        return utc_now + datetime.timedelta(seconds=offset)
    return datetime.datetime.now()


def evaluate_window(
    payload: Dict[str, Any],
    models: List[str],
    levels: List[str],
    ele_m: float,
    start_dt: datetime.datetime,
    end_dt: datetime.datetime,
    profile: Dict[str, float],
    style: str,
    party: str,
    high_altitude: bool,
    topology: Optional[str] = None,
    post_midpoint: bool = False,
    label: str = "",
) -> Dict[str, Any]:
    """
    Aggregate multi-model data over [start_dt, end_dt], apply null fallbacks,
    compute median + worst_case + model_agreement, evaluate risk flags,
    safety_override_alerts, and scenery INFO signals.
    """
    hourly = payload.get("hourly", {})
    times = hourly.get("time", [])

    idxs = []
    for i, ts in enumerate(times):
        dt = datetime.datetime.fromisoformat(ts)
        if start_dt <= dt <= end_dt:
            idxs.append(i)

    if not idxs:
        raise RuntimeError(
            "No hourly forecast data found in window %s to %s."
            % (start_dt.isoformat(timespec="minutes"), end_dt.isoformat(timespec="minutes"))
        )

    # Track non-null model counts per field to flag low-sample fields (<= 2 models)
    field_model_presence: Dict[str, set] = {}
    for field in BASE_HOURLY_VARS:
        field_model_presence[field] = set()
        for m in models:
            for i in idxs:
                if _series_val(hourly, field, m, i) is not None:
                    field_model_presence[field].add(m)
                    break

    low_sample_fields = sorted(
        f for f in ("freezing_level_height", "visibility", "cape")
        if 0 < len(field_model_presence.get(f, set())) <= 2
    )

    # Hourly per-model stats
    med_temps: List[float] = []
    med_apparents: List[float] = []
    med_gusts: List[float] = []
    med_low_clouds: List[float] = []
    med_winds: List[float] = []
    med_dews: List[float] = []
    med_his: List[float] = []      # per-hour median heat index
    med_rhs: List[float] = []
    med_sws: List[float] = []      # per-hour median shortwave radiation
    worst_hi: Optional[float] = None
    uv_max: Optional[float] = None
    uv_models: set = set()
    heat_red_hit: Optional[Tuple[float, Optional[float]]] = None  # (HI, shortwave) of the worst red hour
    heat_red_hours = 0

    worst_apparent: Optional[float] = None
    worst_gust: Optional[float] = None
    worst_upper_wind: Optional[float] = None
    worst_wmo = 0
    worst_cape = 0.0
    worst_vis: Optional[float] = None
    worst_precip_hr = 0.0
    worst_freezing_m: Optional[float] = None
    freezing_fallback_used = False

    # Per-model extremes so a single-model reading cannot fire a hard red line alone
    vis_min_by_model: Dict[str, float] = {}
    cape_hit_by_model: Dict[str, float] = {}
    freezing_precip_events: List[Dict[str, Any]] = []

    # Model-wise window totals for precip / snow and spreads
    model_precip_totals: List[float] = []
    model_snow_totals: List[float] = []
    for m in models:
        p_vals = [_series_val(hourly, "precipitation", m, i) for i in idxs]
        p_valid = [v for v in p_vals if v is not None]
        if p_valid:
            model_precip_totals.append(sum(p_valid))
        s_vals = [_series_val(hourly, "snowfall", m, i) for i in idxs]
        s_valid = [v for v in s_vals if v is not None]
        if s_valid:
            model_snow_totals.append(sum(s_valid))

    max_temp_spread = 0.0
    max_gust_spread = 0.0
    max_prob_spread = 0.0

    wet_cold_severe = False
    wet_cold_warn = False
    ice_in_window = False
    rime_hit = False
    sea_of_clouds_hit = False
    whiteout_weak_hit = False

    upper_wind_fields = ["wind_speed_" + lv for lv in levels]

    for i in idxs:
        temps = [v for v in (_series_val(hourly, "temperature_2m", m, i) for m in models) if v is not None]
        apps = [v for v in (_series_val(hourly, "apparent_temperature", m, i) for m in models) if v is not None]
        dews = [v for v in (_series_val(hourly, "dew_point_2m", m, i) for m in models) if v is not None]
        gusts = [v for v in (_series_val(hourly, "wind_gusts_10m", m, i) for m in models) if v is not None]
        winds = [v for v in (_series_val(hourly, "wind_speed_10m", m, i) for m in models) if v is not None]
        precs = [v for v in (_series_val(hourly, "precipitation", m, i) for m in models) if v is not None]
        probs = [v for v in (_series_val(hourly, "precipitation_probability", m, i) for m in models) if v is not None]
        lclouds = [v for v in (_series_val(hourly, "cloud_cover_low", m, i) for m in models) if v is not None]
        wmos = [int(v) for v in (_series_val(hourly, "weather_code", m, i) for m in models) if v is not None]
        capes = [v for v in (_series_val(hourly, "cape", m, i) for m in models) if v is not None]
        viss = [v for v in (_series_val(hourly, "visibility", m, i) for m in models) if v is not None]
        flhs = [v for v in (_series_val(hourly, "freezing_level_height", m, i) for m in models) if v is not None]

        # Upper winds go ONLY to worst_case.upper_wind_ms (never into median)
        for uwf in upper_wind_fields:
            uws = [v for v in (_series_val(hourly, uwf, m, i) for m in models) if v is not None]
            if uws:
                muw = max(uws)
                if worst_upper_wind is None or muw > worst_upper_wind:
                    worst_upper_wind = muw

        if temps:
            med_t = statistics.median(temps)
            med_temps.append(med_t)
            if len(temps) >= 2:
                max_temp_spread = max(max_temp_spread, max(temps) - min(temps))
        else:
            med_t = None

        if apps:
            med_a = statistics.median(apps)
            med_apparents.append(med_a)
            min_a = min(apps)
            if worst_apparent is None or min_a < worst_apparent:
                worst_apparent = min_a
            if len(apps) >= 2:
                max_temp_spread = max(max_temp_spread, max(apps) - min(apps))
        else:
            med_a = None

        if dews:
            med_dews.append(statistics.median(dews))

        # Heat index per model (that model's own temperature and dew point)
        his_h: List[float] = []
        rhs_h: List[float] = []
        for m in models:
            tm = _series_val(hourly, "temperature_2m", m, i)
            tdm = _series_val(hourly, "dew_point_2m", m, i)
            if tm is not None and tdm is not None:
                rhm = relative_humidity_pct(tm, tdm)
                rhs_h.append(rhm)
                his_h.append(heat_index_c(tm, rhm))
        sws_h = [v for v in (_series_val(hourly, "shortwave_radiation", m, i) for m in models) if v is not None]
        med_sw_h = statistics.median(sws_h) if sws_h else None
        if med_sw_h is not None:
            med_sws.append(med_sw_h)
        if his_h:
            med_his.append(statistics.median(his_h))
            med_rhs.append(statistics.median(rhs_h))
            hi_h = max(his_h)
            if worst_hi is None or hi_h > worst_hi:
                worst_hi = hi_h
            red = hi_h >= HEAT_RED_ANY_HI_C or (
                hi_h >= HEAT_RED_HI_C and med_sw_h is not None and med_sw_h >= STRONG_SUN_WM2)
            if red:
                heat_red_hours += 1
                if heat_red_hit is None or hi_h > heat_red_hit[0]:
                    heat_red_hit = (hi_h, med_sw_h)
        for m in models:
            uvm = _series_val(hourly, "uv_index", m, i)
            if uvm is not None:
                uv_models.add(MODEL_SHORT.get(m, m))
                if uv_max is None or uvm > uv_max:
                    uv_max = uvm

        if gusts:
            med_g = statistics.median(gusts)
            med_gusts.append(med_g)
            max_g = max(gusts)
            if worst_gust is None or max_g > worst_gust:
                worst_gust = max_g
            if len(gusts) >= 2:
                max_gust_spread = max(max_gust_spread, max(gusts) - min(gusts))
        else:
            max_g = 0.0

        if winds:
            med_winds.append(statistics.median(winds))

        if probs and len(probs) >= 2:
            max_prob_spread = max(max_prob_spread, max(probs) - min(probs))

        if lclouds:
            med_low_clouds.append(statistics.median(lclouds))

        max_p = max(precs) if precs else 0.0
        worst_precip_hr = max(worst_precip_hr, max_p)

        if wmos:
            worst_wmo = max(worst_wmo, max(wmos))
        if capes:
            worst_cape = max(worst_cape, max(capes))
        if viss:
            mv = min(viss)
            if worst_vis is None or mv < worst_vis:
                worst_vis = mv

        for m in models:
            vm = _series_val(hourly, "visibility", m, i)
            if vm is not None and (m not in vis_min_by_model or vm < vis_min_by_model[m]):
                vis_min_by_model[m] = vm
            cm = _series_val(hourly, "cape", m, i)
            if cm is not None and cm >= 800.0 and max_p >= 0.5:
                cape_hit_by_model[m] = max(cape_hit_by_model.get(m, 0.0), cm)
            wm = _series_val(hourly, "weather_code", m, i)
            if wm is not None and int(wm) in FREEZING_DRIZZLE_WMO + FREEZING_RAIN_WMO:
                freezing_precip_events.append({
                    "time": times[i][11:16],
                    "model": MODEL_SHORT.get(m, m),
                    "wmo": int(wm),
                    "phase": "freezing_drizzle" if int(wm) in FREEZING_DRIZZLE_WMO else "freezing_rain",
                    "precip_mm": _series_val(hourly, "precipitation", m, i),
                })

        # Freezing level null fallback (GFS/ICON -> standard lapse rate)
        if flhs:
            mfl = min(flhs)
            if worst_freezing_m is None or mfl < worst_freezing_m:
                worst_freezing_m = mfl
        elif med_t is not None:
            est_fl = estimate_freezing_level_m(med_t, ele_m)
            freezing_fallback_used = True
            if worst_freezing_m is None or est_fl < worst_freezing_m:
                worst_freezing_m = est_fl

        # Wet-cold hypothermia check (per hour)
        min_t = min(temps) if temps else None
        if min_t is not None and max_p >= 0.3:
            if min_t <= 0.5 or any(w in (56, 57, 66, 67) for w in wmos):
                ice_in_window = True
            if 0.0 <= min_t <= 10.0 and max_p >= 1.5 and max_g >= 12.0:
                wet_cold_severe = True
            elif min_t <= 8.0 and (max_p >= 0.5 and max_g >= 8.0 or (worst_apparent is not None and worst_apparent <= 3.0)):
                wet_cold_warn = True
        elif any(w in (56, 57, 66, 67) for w in wmos):
            ice_in_window = True

        # Scenery INFO signals (strictly INFO only, never affects verdicts)
        if med_t is not None and dews:
            med_td = statistics.median(dews)
            rh = relative_humidity_pct(med_t, med_td)
            med_w = statistics.median(winds) if winds else 0.0
            med_lc = statistics.median(lclouds) if lclouds else 0.0
            lcl = estimate_lcl_m(med_t, med_td, ele_m)
            if -12.0 <= med_t <= -1.0 and rh >= 85.0 and med_w < 6.0:
                rime_hit = True
            if med_lc >= 50.0 and (med_t - med_td) >= 2.0 and ele_m >= 800.0:
                sea_of_clouds_hit = True
            if med_lc >= 75.0 and (lcl - ele_m) <= 150.0:
                whiteout_weak_hit = True

    med_precip_total = statistics.median(model_precip_totals) if model_precip_totals else 0.0
    worst_precip_total = max(model_precip_totals) if model_precip_totals else 0.0
    precip_spread = (max(model_precip_totals) - min(model_precip_totals)) if len(model_precip_totals) >= 2 else 0.0
    med_snow_total = statistics.median(model_snow_totals) if model_snow_totals else 0.0

    # Model agreement classification
    if max_temp_spread >= 5.0 or max_gust_spread >= 6.0 or max_prob_spread >= 40.0 or precip_spread >= 5.0:
        agreement = "LOW"
    elif max_temp_spread >= 2.5 or max_gust_spread >= 3.5 or max_prob_spread >= 25.0 or precip_spread >= 2.0:
        agreement = "MEDIUM"
    else:
        agreement = "HIGH"

    # Dynamic thresholds (4-layer matrix: Baseline + Profile + Trip Context + Hard Floor)
    # Wind thresholds in m/s
    gust_warn_th = min(13.9, profile["max_gust_ms"])
    if style == "heavy_camp":
        gust_warn_th -= 2.5
    if party == "beginner":
        gust_warn_th -= 2.0
    if high_altitude:
        gust_warn_th -= 2.0
    gust_warn_th = max(6.0, gust_warn_th)

    # Hard safety floor for wind (cannot be relaxed by profile)
    gust_override_th = 17.2 if (high_altitude or style == "heavy_camp") else 20.0

    # Cold thresholds in °C
    cold_warn_th = max(-8.0, profile["min_comfort_apparent_c"])
    if high_altitude:
        cold_warn_th += 3.0
    if party == "beginner":
        cold_warn_th += 3.0
    cold_override_th = -12.0 if high_altitude else -15.0

    flags: List[str] = []
    override_alerts: List[str] = []
    single_model_notes: List[Dict[str, Any]] = []
    prefix = ("%s: " % label) if label else ""

    def _red_line_hits(field: str, hit_by_model: Dict[str, float]) -> Tuple[bool, List[str]]:
        """Spec C1: in a low-sample field (<= 2 models give values) one model alone
        cannot fire a hard red line; >= 2 models must cross the threshold.
        Fields with >= 3 reporting models keep the original worst-case rule."""
        reporting = len(field_model_presence.get(field, set()))
        hitters = sorted(MODEL_SHORT.get(m, m) for m in hit_by_model)
        if not hitters:
            return False, hitters
        if reporting <= 2 and len(hitters) < 2:
            return False, hitters
        return True, hitters

    def _other_readings(field_vals: Dict[str, float], hitters: List[str], fmt: str) -> str:
        parts = ["%s %s" % (MODEL_SHORT.get(m, m), fmt % v)
                 for m, v in sorted(field_vals.items()) if MODEL_SHORT.get(m, m) not in hitters]
        return "，".join(parts) if parts else "其余模型无值"

    # 1. Hard Safety Floor: Thunderstorm
    if worst_wmo >= 95:
        flags.append("THUNDER_RISK")
        override_alerts.append("%s预报雷暴（WMO %d）——致命红线，禁止上山/立即下撤。" % (prefix, worst_wmo))
    elif worst_cape >= 800.0 and worst_precip_hr >= 0.5:
        cape_red, cape_hitters = _red_line_hits("cape", cape_hit_by_model)
        if cape_red or not cape_hit_by_model:
            flags.append("THUNDER_RISK")
            override_alerts.append(
                "%s高雷暴位能（CAPE %.0f J/kg 且降水 %.1f mm/h）——强对流致命红线。"
                % (prefix, worst_cape, worst_precip_hr)
            )
        else:
            flags.append("CONVECTIVE_SINGLE_MODEL")
            single_model_notes.append({
                "field": "cape",
                "flag": "CONVECTIVE_SINGLE_MODEL",
                "models": cape_hitters,
                "value": round(worst_cape),
            })
    elif worst_cape >= 500.0 and worst_precip_hr >= 0.2:
        flags.append("CONVECTIVE_WATCH")

    # 2. Wind (Hard Floor + Dynamic)
    if worst_gust is not None:
        if worst_gust >= gust_override_th:
            flags.append("EXTREME_WIND")
            override_alerts.append(
                "%s极端阵风 %.1f m/s（硬安全红线 %.1f m/s）——暴露地形失衡与强风寒风险。"
                % (prefix, worst_gust, gust_override_th)
            )
        elif worst_gust >= gust_warn_th:
            flags.append("HIGH_WIND_FOR_HEAVY_PACK" if style == "heavy_camp" else "HIGH_WIND")
    if worst_upper_wind is not None and worst_upper_wind >= 22.0 and (worst_gust or 0.0) >= 14.0:
        if "EXTREME_WIND" not in flags:
            flags.append("HIGH_UPPER_WIND")
            override_alerts.append(
                "%s高空风 %.1f m/s 叠加地面阵风 %.1f m/s —— 山脊暴露段强风切变风险。"
                % (prefix, worst_upper_wind, worst_gust or 0.0)
            )

    # 3. Hypothermia / Cold (Hard Floor + Dynamic)
    if wet_cold_severe:
        flags.append("HYPOTHERMIA_WET_COLD")
        override_alerts.append("%s强失温叠加窗口（低温+显著降水+大风）——致命失温红线。" % prefix)
    elif wet_cold_warn:
        flags.append("HYPOTHERMIA_WET_COLD")

    if worst_apparent is not None:
        if worst_apparent <= cold_override_th:
            flags.append("SEVERE_COLD")
            override_alerts.append(
                "%s极端低温体感 %.1f°C（硬安全红线 %.0f°C）——冻伤与快速失温风险。"
                % (prefix, worst_apparent, cold_override_th)
            )
        elif worst_apparent <= cold_warn_th:
            flags.append("COLD_BELOW_COMFORT")

    # 3b. Heat stress (heat index; temperature / dew point come from all models,
    # so the worst-case rule applies). The red line needs strong sun in the same hour.
    heat_warn_th = HEAT_WARN_HI_C
    if party == "beginner" or style == "heavy_camp":
        heat_warn_th -= HEAT_SCENARIO_TIGHTEN_C
    if heat_red_hit is not None and heat_red_hours >= HEAT_RED_MIN_HOURS:
        flags.append("HEAT_STRESS")
        hi_v, sw_v = heat_red_hit
        override_alerts.append(
            "%s热指数最高 %.1f°C%s，持续 %d h——中暑红线，避开该时段或改期。"
            % (prefix, hi_v, "且日照强（短波辐射 %.0f W/m²）" % sw_v if sw_v is not None and hi_v < HEAT_RED_ANY_HI_C else "",
               heat_red_hours)
        )
    elif worst_hi is not None and worst_hi >= heat_warn_th:
        flags.append("HEAT_STRESS")
    if uv_max is not None and uv_max >= UV_HIGH_INDEX:
        flags.append("UV_HIGH")

    # 4. Visibility & Whiteout
    if worst_vis is not None:
        if worst_vis < 200.0:
            vis_hits = {m: v for m, v in vis_min_by_model.items() if v < 200.0}
            vis_red, vis_hitters = _red_line_hits("visibility", vis_hits)
            if vis_red:
                flags.append("LOW_VISIBILITY")
                override_alerts.append(
                    "%s能见度低于 200 m（%.0f m，%s 均低于阈值）——导航失效红线。"
                    % (prefix, worst_vis, "/".join(vis_hitters))
                )
            else:
                flags.append("LOW_VISIBILITY_SINGLE_MODEL")
                single_model_notes.append({
                    "field": "visibility",
                    "flag": "LOW_VISIBILITY_SINGLE_MODEL",
                    "models": vis_hitters,
                    "value_m": round(worst_vis),
                    "others": _other_readings(
                        {m: v for m, v in vis_min_by_model.items()}, vis_hitters, "最低 %.0f m"
                    ),
                })
        elif worst_vis < 1000.0:
            flags.append("LOW_VISIBILITY")

    med_lc_peak = max(med_low_clouds) if med_low_clouds else 0.0
    whiteout_lc_th = 65.0 if party == "solo" else 75.0
    if whiteout_weak_hit or med_lc_peak >= whiteout_lc_th:
        if med_lc_peak >= whiteout_lc_th and (worst_vis is None or worst_vis < 3000.0):
            flags.append("WHITEOUT_POSSIBLE")

    # 5. Ice & Heavy Precipitation
    if ice_in_window:
        flags.append("ICE_RISK")
    if freezing_precip_events:
        flags.append("FREEZING_PRECIP")
    if worst_precip_total >= 40.0:
        flags.append("HEAVY_PRECIP")
        override_alerts.append("%s窗口最坏累计降水 %.1f mm —— 山洪/失温红线。" % (prefix, worst_precip_total))
    elif worst_precip_total >= 15.0:
        flags.append("MODERATE_PRECIP")

    if med_snow_total >= 1.0:
        flags.append("SNOWFALL")

    # 6. Model Disagreement (stricter after midpoint on loop/traverse)
    if agreement == "LOW":
        flags.append("LOW_MODEL_AGREEMENT")
    if post_midpoint and topology in ("loop", "traverse") and agreement in ("MEDIUM", "LOW"):
        flags.append("POST_MIDPOINT_SPREAD")

    # Scenery INFO signals (non-blocking)
    scenery_info: List[str] = []
    if rime_hit:
        scenery_info.append("INFO:RIME_LIKELY（高湿+零下+低风，雾凇概率较高）")
    if sea_of_clouds_hit:
        scenery_info.append("INFO:SEA_OF_CLOUDS_WEAK（弱信号：低云发育但接口无云顶高度，仅供参考）")
    if whiteout_weak_hit:
        scenery_info.append("INFO:WHITEOUT_WEAK（弱信号：LCL 云底接近海拔，山顶可能起雾）")

    # precip_window_mm: per-model accumulated precipitation over this ETA window
    # (arrival ±1 h, or the first 2 h at the start point). median = median over
    # models, worst_case = wettest model. Not a daily total.
    median_obj = {
        "temp_c": round(statistics.median(med_temps), 1) if med_temps else None,
        "apparent_c": round(min(med_apparents), 1) if med_apparents else None,
        "gust_ms": round(max(med_gusts), 1) if med_gusts else None,
        "precip_window_mm": round(med_precip_total, 1),
        "low_cloud_pct": round(max(med_low_clouds)) if med_low_clouds else None,
        "heat_index_c": round(max(med_his), 1) if med_his and max(med_his) >= HEAT_INDEX_MIN_C else None,
        "rh_pct": round(statistics.median(med_rhs)) if med_rhs else None,
        "shortwave_wm2": round(max(med_sws)) if med_sws else None,
    }
    worst_obj = {
        "apparent_c": round(worst_apparent, 1) if worst_apparent is not None else None,
        "heat_index_c": round(worst_hi, 1) if worst_hi is not None and worst_hi >= HEAT_INDEX_MIN_C else None,
        "gust_ms": round(worst_gust, 1) if worst_gust is not None else None,
        "precip_window_mm": round(worst_precip_total, 1),
        "upper_wind_ms": round(worst_upper_wind, 1) if worst_upper_wind is not None else None,
    }

    res: Dict[str, Any] = {
        "median": median_obj,
        "worst_case": worst_obj,
        "model_agreement": agreement,
        "flags": flags,
        "scenery_info": scenery_info,
        "override_alerts": override_alerts,
    }
    if single_model_notes:
        res["single_model_alerts"] = single_model_notes
    if uv_max is not None:
        res["uv"] = {"max": round(uv_max, 1), "models": sorted(uv_models)}
    if freezing_precip_events:
        res["freezing_precip"] = freezing_precip_events
    if low_sample_fields:
        res["low_sample_fields"] = low_sample_fields
    if freezing_fallback_used and worst_freezing_m is not None:
        res["freezing_level_est_m"] = round(worst_freezing_m)
    return res


def _copy_ev_extras(ev: Dict[str, Any], entry: Dict[str, Any]) -> None:
    """Carry optional evaluate_window outputs into a waypoint / segment record."""
    for k in ("single_model_alerts", "freezing_precip", "uv"):
        if ev.get(k):
            entry[k] = ev[k]


def evaluate_camp_night(
    payload: Dict[str, Any],
    models: List[str],
    ele_m: float,
    date_str: str,
    label: Optional[str] = None,
    km: Optional[float] = None,
) -> Tuple[Dict[str, Any], List[str]]:
    """Evaluate overnight camp window (20:00 on date_str to 07:00 next day)."""
    hourly = payload.get("hourly", {})
    times = hourly.get("time", [])
    start_dt = datetime.datetime.fromisoformat(date_str + "T20:00")
    end_dt = start_dt + datetime.timedelta(hours=11)

    idxs = []
    for i, ts in enumerate(times):
        dt = datetime.datetime.fromisoformat(ts)
        if start_dt <= dt <= end_dt:
            idxs.append(i)

    base_obj: Dict[str, Any] = {}
    if label:
        base_obj["label"] = label
    if km is not None:
        base_obj["km"] = round(km, 2)
    base_obj["date"] = date_str
    base_obj["ele_m"] = round(ele_m)

    if not idxs:
        base_obj.update({
            "min_temp_c": None,
            "min_apparent_c": None,
            "worst_gust_ms": None,
            "total_snowfall_cm": None,
            "precip_mm": None,
            "flags": [],
        })
        return base_obj, []

    temps = []
    apps = []
    gusts = []
    snow_totals = []
    precip_totals = []
    for m in models:
        s_sum = 0.0
        s_any = False
        p_sum = 0.0
        p_any = False
        for i in idxs:
            tv = _series_val(hourly, "temperature_2m", m, i)
            if tv is not None:
                temps.append(tv)
            av = _series_val(hourly, "apparent_temperature", m, i)
            if av is not None:
                apps.append(av)
            gv = _series_val(hourly, "wind_gusts_10m", m, i)
            if gv is not None:
                gusts.append(gv)
            sv = _series_val(hourly, "snowfall", m, i)
            if sv is not None:
                s_sum += sv
                s_any = True
            pv = _series_val(hourly, "precipitation", m, i)
            if pv is not None:
                p_sum += pv
                p_any = True
        if s_any:
            snow_totals.append(s_sum)
        if p_any:
            precip_totals.append(p_sum)

    min_t = round(min(temps), 1) if temps else None
    min_a = round(min(apps), 1) if apps else None
    max_g = round(max(gusts), 1) if gusts else None
    max_snow = round(max(snow_totals), 1) if snow_totals else 0.0
    max_precip = round(max(precip_totals), 1) if precip_totals else 0.0

    prefix = ("%s(%s): " % (label, date_str)) if label else ("%s 营地: " % date_str)
    flags: List[str] = []
    alerts: List[str] = []
    if min_t is not None and min_t <= -15.0:
        flags.append("CAMP_EXTREME_COLD")
        alerts.append("%s营地夜间极端低温 %.1f°C —— 重装露营防失温红线。" % (prefix, min_t))
    elif min_t is not None and min_t <= 0.0:
        flags.append("CAMP_FREEZING")

    if max_g is not None and max_g >= 15.0:
        flags.append("CAMP_EXTREME_WIND")
        alerts.append("%s营地夜间极端阵风 %.1f m/s —— 帐篷抗风红线。" % (prefix, max_g))
    elif max_g is not None and max_g >= 10.8:
        flags.append("CAMP_HIGH_WIND")

    if max_snow >= 10.0:
        flags.append("CAMP_HEAVY_SNOW")
        alerts.append("%s营地夜间大雪 %.1f cm —— 帐篷积雪压塌与次日路迹掩埋风险。" % (prefix, max_snow))
    elif max_snow >= 1.0:
        flags.append("CAMP_SNOW")

    if max_precip >= 10.0:
        flags.append("CAMP_WET_NIGHT")

    base_obj.update({
        "min_temp_c": min_t,
        "min_apparent_c": min_a,
        "worst_gust_ms": max_g,
        "total_snowfall_cm": max_snow,
        "precip_mm": max_precip,
        "flags": flags,
    })
    return base_obj, alerts


# --------------------------------------------------------------------------- #
# Precipitation timeline (spec B2/B3/B4)
# --------------------------------------------------------------------------- #
def _hour_phase(precip: Optional[float], snow_cm: Optional[float], wmo: Optional[float]) -> Optional[str]:
    """Phase for one model-hour. snowfall is cm of snow; ~0.7 cm per mm of water."""
    if precip is None or precip < PRECIP_REPORT_MM_H:
        return None
    w = int(wmo) if wmo is not None else None
    if w in FREEZING_RAIN_WMO:
        return "freezing_rain"
    if w in FREEZING_DRIZZLE_WMO:
        return "freezing_drizzle"
    snow_water_mm = (snow_cm or 0.0) / 0.7
    if snow_water_mm >= 0.8 * precip or w in SNOW_WMO:
        return "snow"
    if snow_water_mm >= 0.2 * precip:
        return "mixed"
    return "rain"


def _merge_phase(phases: List[str]) -> Optional[str]:
    if not phases:
        return None
    for ph in ("freezing_rain", "freezing_drizzle"):
        if ph in phases:
            return ph
    uniq = set(phases)
    if uniq == {"snow"}:
        return "snow"
    if uniq == {"rain"}:
        return "rain"
    return "mixed"


def _fmt_mm(v: float) -> str:
    return ("%.2f" % v).rstrip("0").rstrip(".") if v < 1.0 else "%.1f" % v


def summarize_precip_hours(hours: List[Dict[str, Any]], models: List[str]) -> Dict[str, Any]:
    """Aggregate hourly per-model rows into per-model totals and a conclusion sentence."""
    names = [MODEL_SHORT.get(m, m) for m in models]
    totals: Dict[str, Optional[float]] = {}
    peak: Dict[str, float] = {}
    prob_first: Dict[str, Optional[float]] = {}
    prob_peak: Dict[str, Optional[float]] = {}
    reporters: List[str] = []
    phases: List[str] = []
    for n in names:
        vals = [h["per_model_mm"].get(n) for h in hours]
        valid = [v for v in vals if v is not None]
        totals[n] = round(sum(valid), 2) if valid else None
        peak[n] = max(valid) if valid else 0.0
        probs = [h["per_model_prob"].get(n) for h in hours if h["per_model_prob"].get(n) is not None]
        wet_probs = [h["per_model_prob"].get(n) for h in hours
                     if (h["per_model_mm"].get(n) or 0.0) >= PRECIP_REPORT_MM_H
                     and h["per_model_prob"].get(n) is not None]
        prob_first[n] = wet_probs[0] if wet_probs else None
        prob_peak[n] = max(probs) if probs else None
        if any((v or 0.0) >= PRECIP_REPORT_MM_H for v in vals):
            reporters.append(n)
    for h in hours:
        if h.get("phase"):
            phases.append(h["phase"])
    reporting_n = sum(1 for n in names if totals[n] is not None)
    # Dominant phase over wet hours; freezing hours are reported separately below
    plain = [ph for ph in phases if ph not in ("freezing_drizzle", "freezing_rain")]
    phase = max(set(plain), key=plain.count) if plain else _merge_phase(phases)
    freezing = [h for h in hours if h.get("phase") in ("freezing_drizzle", "freezing_rain")]

    if not reporters:
        sentence = "全天干：%d 家模型逐小时均 < %.1f mm/h。" % (reporting_n, PRECIP_REPORT_MM_H)
    else:
        rep_parts = []
        for n in reporters:
            part = "%s 累计 %s mm（峰值 %s mm/h" % (n, _fmt_mm(totals[n] or 0.0), _fmt_mm(peak[n]))
            if prob_first[n] is not None and prob_peak[n] is not None:
                part += "，概率 %.0f→%.0f%%" % (prob_first[n], prob_peak[n])
            part += "）"
            rep_parts.append(part)
        dry = [n for n in names if n not in reporters and totals[n] is not None]
        dry_parts = []
        for n in dry:
            dry_parts.append("%s ≤%s mm/h" % (n, _fmt_mm(peak[n])) if peak[n] > 0 else "%s 为 0" % n)
        wet_hours = [h["hour"] for h in hours if any((v or 0.0) >= PRECIP_REPORT_MM_H for v in h["per_model_mm"].values())]
        span = "%s–%s" % (wet_hours[0], wet_hours[-1]) if wet_hours else ""
        sentence = "%s %d/%d 家报%s：%s" % (
            span, len(reporters), reporting_n, PHASE_CN.get(phase or "rain", "降水"), "；".join(rep_parts))
        if dry_parts:
            sentence += "；" + "，".join(dry_parts)
        sentence += "。"
    if freezing:
        fz = sorted(set("%s %s" % (h["hour"], "/".join(h.get("freezing_models") or [])) for h in freezing))
        sentence += " 冻毛毛雨/冻雨：%s。" % "、".join(fz)

    return {
        "models_reporting_precip": "%d/%d" % (len(reporters), reporting_n),
        "reporting_models": reporters,
        "per_model_total_mm": totals,
        "phase": phase,
        "phases_seen": sorted(set(phases)),
        "freezing_precip_hours": [h["hour"] for h in freezing],
        "conclusion": sentence,
    }


def build_precip_hours(
    payload: Dict[str, Any],
    models: List[str],
    start_dt: datetime.datetime,
    end_dt: datetime.datetime,
    where_fn: Optional[Any] = None,
) -> List[Dict[str, Any]]:
    hourly = payload.get("hourly", {})
    times = hourly.get("time", [])
    rows: List[Dict[str, Any]] = []
    for i, ts in enumerate(times):
        dt = datetime.datetime.fromisoformat(ts)
        if not (start_dt <= dt <= end_dt):
            continue
        mm: Dict[str, Optional[float]] = {}
        prob: Dict[str, Optional[float]] = {}
        snow: Dict[str, Optional[float]] = {}
        wmo: Dict[str, Optional[int]] = {}
        phases: List[str] = []
        fz_models: List[str] = []
        for m in models:
            n = MODEL_SHORT.get(m, m)
            pv = _series_val(hourly, "precipitation", m, i)
            sv = _series_val(hourly, "snowfall", m, i)
            wv = _series_val(hourly, "weather_code", m, i)
            mm[n] = round(pv, 2) if pv is not None else None
            prob[n] = _series_val(hourly, "precipitation_probability", m, i)
            snow[n] = round(sv, 2) if sv is not None else None
            wmo[n] = int(wv) if wv is not None else None
            ph = _hour_phase(pv, sv, wv)
            if ph:
                phases.append(ph)
            if wv is not None and int(wv) in FREEZING_DRIZZLE_WMO + FREEZING_RAIN_WMO:
                fz_models.append(n)
                phases.append("freezing_drizzle" if int(wv) in FREEZING_DRIZZLE_WMO else "freezing_rain")
        row: Dict[str, Any] = {
            "hour": dt.strftime("%H:%M"),
            "per_model_mm": mm,
            "per_model_prob": prob,
            "snowfall_cm": snow,
            "wmo": wmo,
            "phase": _merge_phase(phases),
        }
        if fz_models:
            row["freezing_models"] = fz_models
        if where_fn is not None:
            row["where"] = where_fn(dt)
        rows.append(row)
    return rows


def make_where_fn(
    start_dt: datetime.datetime,
    cum_hours: List[float],
    cum_m: List[float],
    waypoints: List[Dict[str, Any]],
    base_h0: float = 0.0,
) -> Any:
    """Map a clock time to the hiker's ETA position: node label or 'A→B (km X.X)'."""
    end_h = cum_hours[-1] if cum_hours else 0.0
    wp_h = [(cum_hours[w["idx"]] - base_h0, w) for w in waypoints]

    def where(dt: datetime.datetime) -> str:
        h = (dt - start_dt).total_seconds() / 3600.0
        if h < -0.25:
            return "出发前"
        if h > (end_h - base_h0) + 0.25:
            return "已下山"
        for wh, w in wp_h:
            if abs(wh - h) <= 0.25:
                return w["label"]
        prev = None
        nxt = None
        for wh, w in wp_h:
            if wh <= h:
                prev = w
            elif nxt is None:
                nxt = w
        target = base_h0 + max(0.0, h)
        k = min(range(len(cum_hours)), key=lambda i: abs(cum_hours[i] - target))
        km = cum_m[k] / 1000.0
        if prev and nxt:
            return "%s→%s（km %.1f）" % (prev["label"], nxt["label"], km)
        return "km %.1f" % km

    return where


def precip_timeline_route(
    payload: Dict[str, Any],
    models: List[str],
    date_str: str,
    sunset_str: Optional[str],
    where_fn: Any,
    grid_label: str,
    grid_ele_m: float,
) -> Dict[str, Any]:
    d = datetime.date.fromisoformat(date_str)
    start = datetime.datetime(d.year, d.month, d.day, 6, 0)
    end = datetime.datetime.fromisoformat(sunset_str) if sunset_str else datetime.datetime(d.year, d.month, d.day, 18, 0)
    hours = build_precip_hours(payload, models, start, end, where_fn)
    summary = summarize_precip_hours(hours, models)
    out: Dict[str, Any] = {
        "grid_point": {"source": "最高航点格点", "label": grid_label, "ele_m": round(grid_ele_m)},
        "window": "%s-%s" % (start.strftime("%H:%M"), end.strftime("%H:%M")),
        "unit": "mm/h（降雪 cm/h）",
    }
    out.update(summary)
    out["hours"] = hours
    return out


def precip_summary_spot(
    payload: Dict[str, Any],
    models: List[str],
    sdt: datetime.datetime,
    edt: datetime.datetime,
) -> Dict[str, Any]:
    hours = build_precip_hours(payload, models, sdt, edt)
    return summarize_precip_hours(hours, models)


# --------------------------------------------------------------------------- #
# Phase 2: Multi-Day Camp Splitting
# --------------------------------------------------------------------------- #
def _project_point_to_track(
    lat: float,
    lon: float,
    pts: List[Dict[str, Any]],
) -> Tuple[int, float]:
    """Return (nearest_track_index, distance_m)."""
    best_i = 0
    best_d = 1e12
    for i, p in enumerate(pts):
        d = haversine_m(lat, lon, p["lat"], p["lon"])
        if d < best_d:
            best_d = d
            best_i = i
    return best_i, best_d


def resolve_camp_splits(
    pts: List[Dict[str, Any]],
    cum_m: List[float],
    sm_eles: List[float],
    cum_hours: List[float],
    wpts: List[Dict[str, Any]],
    camps_arg: Optional[str],
    days_arg: Optional[int],
    max_day_hours: float,
    style: str,
) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """
    Resolve multi-day camp split points with strict priority:
      1. --camps manual specification (km values or <wpt> name substrings)
      2. GPX <wpt> camp/hut markers (when style is multi_hut/heavy_camp or days > 1)
      3. Auto-split by max daily hours (or requested --days)
    Returns (camps_list_sorted_by_idx, split_source).
    """
    total_m = cum_m[-1]
    total_h = cum_hours[-1]
    margin_m = min(500.0, total_m * 0.08)

    # Priority 1: --camps manual
    if camps_arg:
        raw_tokens = [t.strip() for t in camps_arg.split(",") if t.strip()]
        camps: List[Dict[str, Any]] = []
        for k, tok in enumerate(raw_tokens, 1):
            idx = None
            label = "C%d 营地" % k
            try:
                km_val = float(tok)
                target_m = km_val * 1000.0
                if target_m <= margin_m or target_m >= total_m - margin_m:
                    raise RuntimeError(
                        "--camps value %.2f km is outside route interior (route length %.2f km)."
                        % (km_val, total_m / 1000.0)
                    )
                idx = min(range(len(pts)), key=lambda i: abs(cum_m[i] - target_m))
                matched_nm = _match_wpt_name(pts[idx]["lat"], pts[idx]["lon"], wpts, max_dist_m=400.0)
                if matched_nm:
                    label = matched_nm
            except ValueError:
                # Try matching <wpt> by name substring
                matches = [w for w in wpts if tok.lower() in (w.get("name") or "").lower()]
                if not matches:
                    raise RuntimeError(
                        "--camps token '%s' is neither a numeric km nor a matching GPX <wpt> name." % tok
                    )
                w = matches[0]
                idx, dist_m = _project_point_to_track(w["lat"], w["lon"], pts)
                if dist_m > 1500.0:
                    raise RuntimeError(
                        "Waypoint '%s' is %.0f m away from the track (> 1500 m)." % (w["name"], dist_m)
                    )
                label = w["name"]
            if idx is not None and margin_m < cum_m[idx] < total_m - margin_m:
                camps.append({
                    "idx": idx,
                    "label": label,
                    "km": round(cum_m[idx] / 1000.0, 2),
                    "ele_m": round(sm_eles[idx]),
                })
        camps.sort(key=lambda c: c["idx"])
        # Deduplicate camps closer than 500 m
        dedup: List[Dict[str, Any]] = []
        for c in camps:
            if not dedup or cum_m[c["idx"]] - cum_m[dedup[-1]["idx"]] >= 500.0:
                dedup.append(c)
        return dedup, "manual"

    wants_multi = (style in ("multi_hut", "heavy_camp")) or (days_arg is not None and days_arg > 1)
    if not wants_multi:
        return [], None

    # Priority 2: GPX <wpt> camp/hut markers
    wpt_camps: List[Dict[str, Any]] = []
    for w in wpts:
        nm = (w.get("name") or "").strip()
        if not nm or not _CAMP_WPT_RE.search(nm):
            continue
        idx, dist_m = _project_point_to_track(w["lat"], w["lon"], pts)
        if dist_m <= 500.0 and margin_m < cum_m[idx] < total_m - margin_m:
            wpt_camps.append({
                "idx": idx,
                "label": nm,
                "km": round(cum_m[idx] / 1000.0, 2),
                "ele_m": round(sm_eles[idx]),
            })
    wpt_camps.sort(key=lambda c: c["idx"])
    dedup_wpt: List[Dict[str, Any]] = []
    for c in wpt_camps:
        if not dedup_wpt or cum_m[c["idx"]] - cum_m[dedup_wpt[-1]["idx"]] >= 1500.0:
            dedup_wpt.append(c)

    if dedup_wpt:
        if days_arg is not None and days_arg > 1 and len(dedup_wpt) != days_arg - 1:
            # Respect explicit --days if user requested a specific day count not matching wpt count
            pass
        else:
            return dedup_wpt, "gpx_wpt"

    # Priority 3: Auto-split by max daily hours (or explicit --days)
    if days_arg is not None and days_arg > 1:
        num_days = days_arg
    elif total_h > max_day_hours:
        num_days = int(math.ceil(total_h / max(1.0, max_day_hours)))
    else:
        return [], None

    auto_camps: List[Dict[str, Any]] = []
    for k in range(1, num_days):
        target_h = total_h * (k / float(num_days))
        base_idx = min(range(len(pts)), key=lambda i: abs(cum_hours[i] - target_h))
        # Slightly prefer a lower/flatter shelter spot within +/- 500 m
        lo_m = max(margin_m, cum_m[base_idx] - 500.0)
        hi_m = min(total_m - margin_m, cum_m[base_idx] + 500.0)
        window_idxs = [i for i in range(len(pts)) if lo_m <= cum_m[i] <= hi_m]
        pick_idx = min(window_idxs, key=lambda i: sm_eles[i]) if window_idxs else base_idx
        matched_nm = _match_wpt_name(pts[pick_idx]["lat"], pts[pick_idx]["lon"], wpts, max_dist_m=300.0)
        label = ("%s（自动营地 C%d）" % (matched_nm, k)) if matched_nm else ("自动营地 C%d" % k)
        auto_camps.append({
            "idx": pick_idx,
            "label": label,
            "km": round(cum_m[pick_idx] / 1000.0, 2),
            "ele_m": round(sm_eles[pick_idx]),
        })
    return auto_camps, "auto_hours"


def select_day_waypoints(
    pts: List[Dict[str, Any]],
    cum_m: List[float],
    sm_eles: List[float],
    wpts: List[Dict[str, Any]],
    seg_start: int,
    seg_end: int,
    start_label: str,
    end_label: str,
) -> List[Dict[str, Any]]:
    """Select 3-5 representative waypoints for a single day segment [seg_start, seg_end]."""
    seg_len = max(1.0, cum_m[seg_end] - cum_m[seg_start])
    min_gap = max(500.0, seg_len * 0.18)

    max_idx = max(range(seg_start, seg_end + 1), key=lambda i: sm_eles[i])
    min_idx = min(range(seg_start, seg_end + 1), key=lambda i: sm_eles[i])

    chosen: List[Tuple[int, str]] = [
        (seg_start, start_label),
        (seg_end, end_label),
    ]
    if abs(cum_m[max_idx] - cum_m[seg_start]) >= min_gap and abs(cum_m[seg_end] - cum_m[max_idx]) >= min_gap:
        w_nm = _match_wpt_name(pts[max_idx]["lat"], pts[max_idx]["lon"], wpts)
        chosen.append((max_idx, "%s（当日最高点）" % w_nm if w_nm else "当日最高点"))

    if len(chosen) < 4 and abs(cum_m[min_idx] - cum_m[seg_start]) >= min_gap and abs(cum_m[seg_end] - cum_m[min_idx]) >= min_gap:
        if all(abs(cum_m[min_idx] - cum_m[c_idx]) >= min_gap for c_idx, _ in chosen):
            w_nm = _match_wpt_name(pts[min_idx]["lat"], pts[min_idx]["lon"], wpts)
            chosen.append((min_idx, w_nm or "当日低谷"))

    # Fill midpoint if fewer than 3 waypoints
    chosen.sort(key=lambda x: x[0])
    while len(chosen) < 3 and seg_len > 300.0:
        best_gap = -1.0
        best_mid = 0.0
        for k in range(len(chosen) - 1):
            d1, d2 = cum_m[chosen[k][0]], cum_m[chosen[k + 1][0]]
            if d2 - d1 > best_gap:
                best_gap = d2 - d1
                best_mid = (d1 + d2) / 2.0
        mid_idx = min(range(seg_start, seg_end + 1), key=lambda i: abs(cum_m[i] - best_mid))
        if any(c_idx == mid_idx for c_idx, _ in chosen):
            break
        w_nm = _match_wpt_name(pts[mid_idx]["lat"], pts[mid_idx]["lon"], wpts)
        chosen.append((mid_idx, w_nm or "当日途经点"))
        chosen.sort(key=lambda x: x[0])

    out: List[Dict[str, Any]] = []
    for idx, label in chosen:
        p = pts[idx]
        out.append({
            "idx": idx,
            "label": label,
            "lat": p["lat"],
            "lon": p["lon"],
            "ele_m": round(sm_eles[idx]),
            "km": round(cum_m[idx] / 1000.0, 2),
        })
    return out


# --------------------------------------------------------------------------- #
# Date Validation
# --------------------------------------------------------------------------- #
def validate_forecast_dates(start_date_str: str, num_days: int = 1) -> Tuple[datetime.date, int]:
    """Validate requested date(s) against Open-Meteo allowed range; return (start_date, forecast_days)."""
    try:
        start_d = datetime.date.fromisoformat(start_date_str.strip())
    except ValueError:
        raise RuntimeError("Invalid --date format (expected YYYY-MM-DD): %s" % start_date_str)

    today = _today()
    end_d = start_d + datetime.timedelta(days=num_days - 1)
    max_allowed = today + datetime.timedelta(days=MAX_FORECAST_AHEAD_DAYS)
    min_allowed = today - datetime.timedelta(days=2)

    if start_d < min_allowed:
        raise RuntimeError(
            "Date %s is too far in the past (earliest allowed: %s)." % (start_d.isoformat(), min_allowed.isoformat())
        )
    if end_d > max_allowed:
        raise RuntimeError(
            "Requested date %s exceeds Open-Meteo forecast limit (latest allowed: %s, max %d days ahead)."
            % (end_d.isoformat(), max_allowed.isoformat(), MAX_FORECAST_AHEAD_DAYS)
        )

    # Need +1 extra day after end_d when overnight camp/night segment crosses midnight
    needed_ahead = (end_d - today).days + 2
    forecast_days = max(1, min(16, needed_ahead))
    return start_d, forecast_days


def _parse_hhmm(s: str) -> Tuple[int, int]:
    m = re.match(r"^(\d{1,2}):(\d{2})$", s.strip())
    if not m:
        raise RuntimeError("Invalid time format (expected HH:MM): %s" % s)
    h, mn = int(m.group(1)), int(m.group(2))
    if not (0 <= h <= 23 and 0 <= mn <= 59):
        raise RuntimeError("Time out of range: %s" % s)
    return h, mn


# --------------------------------------------------------------------------- #
# Subcommand: route
# --------------------------------------------------------------------------- #
def _pick_worst_camp_night(nights: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Return the most severe camp night summary for top-level compatibility."""
    def severity(cn: Dict[str, Any]) -> Tuple[int, float, float, float]:
        t = cn.get("min_temp_c")
        g = cn.get("worst_gust_ms")
        s = cn.get("total_snowfall_cm")
        return (
            len(cn.get("flags") or []),
            -(t if t is not None else 99.0),
            g if g is not None else 0.0,
            s if s is not None else 0.0,
        )
    return max(nights, key=severity)


def build_gear_checklist(
    style: str,
    party: str,
    high_altitude: bool,
    max_ele_m: float,
    past_48h: Dict[str, Any],
    windows: List[Dict[str, Any]],
    camp_nights: List[Dict[str, Any]],
    distance_km: Optional[float] = None,
    elevation_gain_m: Optional[float] = None,
    est_hours: Optional[float] = None,
    min_daylight_buffer_min: Optional[int] = None,
    required_buffer_min: int = 60,
    start_before_sunrise: bool = False,
    supply: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, str]]:
    """
    Deterministically derive a Gear Suitability Checklist from route geometry,
    daylight margin, weather worst_case, past 48h ground state, and camp nights.
    The LLM reconciles each REQUIRED / RECOMMENDED item against profile.md inventory.
    """
    all_flags = set(past_48h.get("surface_flags") or [])
    min_app: Optional[float] = None
    max_gust = 0.0
    max_precip = 0.0

    for w in windows:
        for fl in (w.get("flags") or []):
            all_flags.add(fl)
        wc = w.get("worst_case") or {}
        a = wc.get("apparent_c")
        if a is not None and (min_app is None or a < min_app):
            min_app = float(a)
        g = wc.get("gust_ms")
        if g is not None:
            max_gust = max(max_gust, float(g))
        p = wc.get("precip_window_mm")
        if p is not None:
            max_precip = max(max_precip, float(p))

    max_med_temp: Optional[float] = None
    for w in windows:
        t = (w.get("median") or {}).get("temp_c")
        if t is not None and (max_med_temp is None or t > max_med_temp):
            max_med_temp = float(t)

    items: List[Dict[str, str]] = []
    has_poles = False

    def add(item: str, category: str, priority: str, reason: str, needs: Optional[List[str]] = None) -> None:
        entry: Dict[str, Any] = {
            "item": item,
            "category": category,
            "priority": priority,
            "reason": reason,
        }
        if needs:
            entry["needs"] = needs
        items.append(entry)

    # 1. Waterproof / windproof shell & wet-cold protection
    wet_cold = (
        "HYPOTHERMIA_WET_COLD" in all_flags
        or "HEAVY_PRECIP" in all_flags
        or "MODERATE_PRECIP" in all_flags
        or max_precip >= 5.0
    )
    if wet_cold:
        add(
            "3L 防水硬壳冲锋衣 + 防水雨裤 + 密封袋装备用干内层/干袜 + 背包防雨罩",
            "clothing",
            "REQUIRED",
            "存在湿冷失温/显著降水风险（窗口最坏降水 %.1f mm%s）"
            % (max_precip, "，体感最低 %.1f°C" % min_app if min_app is not None else ""),
            ["硬壳", "雨裤", "备用干衣袜", "防雨罩"],
        )
    elif max_gust >= 8.0 or any(f in all_flags for f in ("HIGH_WIND", "HIGH_WIND_FOR_HEAVY_PACK", "EXTREME_WIND")) or max_precip >= 1.0:
        add(
            "防风防水硬壳冲锋衣",
            "clothing",
            "REQUIRED",
            "最坏阵风 %.1f m/s 或有降水，山脊/垭口需直接作为行进防风层" % max_gust,
            ["硬壳"],
        )
    else:
        add(
            "轻量防风外壳/硬壳",
            "clothing",
            "RECOMMENDED",
            "山地天气多变，保留基础防风防雨冗余",
            ["硬壳"],
        )

    # 2. Thermal layering (dynamic mid-layer + static down insulation)
    if min_app is not None and min_app <= 5.0:
        add(
            "速干/美利奴羊毛内层 + 透气抓绒/动态棉行进中层",
            "clothing",
            "REQUIRED",
            "最坏体感 %.1f°C，行进需兼顾排汗与保暖防失温" % min_app,
            ["速干内层", "保暖中层"],
        )
    if min_app is not None and min_app <= -8.0:
        add(
            "高蓬厚羽绒服（静态保暖）+ 护耳保暖帽/面罩 + 保温杯热水",
            "clothing",
            "REQUIRED",
            "最坏体感低至 %.1f°C，停歇/山顶/垭口极易快速失温与冻伤" % min_app,
            ["羽绒服", "保暖帽", "保温杯"],
        )
    elif min_app is not None and min_app <= 0.0:
        add(
            "羽绒服（静态保暖，停歇即穿）+ 保暖帽",
            "clothing",
            "REQUIRED",
            "最坏体感 %.1f°C，停下 3 分钟内需穿静态保暖层" % min_app,
            ["羽绒服", "保暖帽"],
        )

    # 2b. Gloves listed on their own (spec C6): snow, snow cover or gust >= 8 m/s
    snow_any = any(f in all_flags for f in ("SNOWFALL", "SNOW_COVER"))
    if snow_any or max_gust >= 8.0 or (min_app is not None and min_app <= -8.0):
        triggers = []
        if "SNOWFALL" in all_flags:
            triggers.append("时段降雪")
        if "SNOW_COVER" in all_flags:
            triggers.append("前 48h 积雪 %.1f cm" % (past_48h.get("snowfall_cm") or 0.0))
        if max_gust >= 8.0:
            triggers.append("最坏阵风 %.1f m/s" % max_gust)
        if min_app is not None and min_app <= -8.0:
            triggers.append("体感 %.1f°C" % min_app)
        add(
            "防风/防水手套" + ("（双层：薄内衬 + 防风外层）" if (min_app is not None and min_app <= -8.0) else ""),
            "clothing",
            "REQUIRED",
            "%s，普通针织手套碰雪即湿、迎风失温" % "、".join(triggers),
            ["防风手套"],
        )
    elif min_app is not None and min_app <= 5.0:
        add("保暖手套", "clothing", "RECOMMENDED", "最坏体感 %.1f°C" % min_app, ["普通手套"])

    # 2c. Heat and sun (phase 2): HEAT_STRESS makes it REQUIRED, UV_HIGH / warm days recommend it
    heat = "HEAT_STRESS" in all_flags
    uv_high = "UV_HIGH" in all_flags
    if heat or uv_high or (max_med_temp is not None and max_med_temp >= 25.0):
        triggers = []
        if heat:
            triggers.append("热指数高（HEAT_STRESS）")
        if uv_high:
            triggers.append("紫外线指数 ≥ %g" % UV_HIGH_INDEX)
        if max_med_temp is not None and max_med_temp >= 25.0:
            triggers.append("中位气温 %.1f°C" % max_med_temp)
        add(
            "遮阳帽 + 防晒霜 + 冰袖/防晒衣" + (" + 墨镜" if uv_high else ""),
            "clothing",
            "REQUIRED" if heat else "RECOMMENDED",
            "%s，暴晒路段防晒伤、减少出汗失水" % "、".join(triggers),
            ["遮阳帽", "防晒霜", "防晒衣"] + (["墨镜"] if uv_high else []),
        )

    if max_gust >= 13.9 or "EXTREME_WIND" in all_flags:
        add(
            "防风镜/雪镜",
            "clothing",
            "RECOMMENDED",
            "最坏阵风 %.1f m/s（≥7 级），暴露山脊保护眼部防吹袭" % max_gust,
            ["防风镜"],
        )

    # 3. Footwear, traction & snow/mud protection
    if "ICE_RISK" in all_flags:
        has_poles = True
        add(
            "冰爪 + 登山杖",
            "footwear_traction",
            "REQUIRED",
            "触发暗冰/冻雨风险（ICE_RISK），陡降、石阶、树根段防滑坠必备",
            ["冰爪", "登山杖"],
        )
    if "SNOW_COVER" in all_flags or "SNOWFALL" in all_flags:
        add(
            "雪套 + 防水防滑徒步鞋 + 防紫外线墨镜",
            "footwear_traction",
            "REQUIRED",
            "过去 48h 积雪 %.1f cm 或时段有降雪，防止进雪湿脚与雪盲" % (past_48h.get("snowfall_cm") or 0.0),
            ["雪套", "防水防滑鞋", "墨镜"],
        )
    elif "MUD_RISK" in all_flags:
        has_poles = True
        add(
            "深齿防滑徒步鞋 + 雪套 + 登山杖 + 备用干袜",
            "footwear_traction",
            "RECOMMENDED",
            "过去 48h 累计降水 %.1f mm（MUD_RISK），泥泞湿滑易摔倒并拖慢配速" % (past_48h.get("precip_mm") or 0.0),
            ["防水防滑鞋", "雪套", "登山杖", "备用干衣袜"],
        )

    if not has_poles and ((elevation_gain_m or 0) >= 800 or (distance_km or 0) >= 12.0):
        add(
            "登山杖",
            "footwear_traction",
            "RECOMMENDED",
            "线路强度较高（%.1f km / 爬升 %.0f m），陡降段保护膝盖与维持平衡"
            % (distance_km or 0.0, elevation_gain_m or 0.0),
            ["登山杖"],
        )

    # 4. Lighting, navigation & emergency baseline (route daylight + visibility)
    tight_daylight = (
        (min_daylight_buffer_min is not None and min_daylight_buffer_min < required_buffer_min)
        or start_before_sunrise
    )
    if tight_daylight:
        reason = (
            "计划出发早于日出，需摸黑行进"
            if start_before_sunrise
            else "预计日落余量 %d min < 安全缓冲 %d min，存在摸黑下山风险"
            % (min_daylight_buffer_min or 0, required_buffer_min)
        )
        add("头灯 + 备用电池/充电宝", "navigation_lighting", "REQUIRED", reason, ["头灯", "充电宝"])
    else:
        add("头灯 + 充电宝", "navigation_lighting", "RECOMMENDED", "延误下撤时的基础夜间照明冗余", ["头灯", "充电宝"])

    if any(f in all_flags for f in ("WHITEOUT_POSSIBLE", "LOW_VISIBILITY", "LOW_VISIBILITY_SINGLE_MODEL")) or party == "solo":
        add(
            "离线轨迹（已提前下载）+ 指北针 + 救生哨 + 保温毯",
            "navigation_lighting",
            "REQUIRED",
            "存在低能见度/白墙风险或独行场景，离线导航与应急自救缺一不可",
            ["离线导航", "指北针", "哨子", "保温毯"],
        )
    else:
        add(
            "离线轨迹 + 保温毯",
            "safety_emergency",
            "REQUIRED",
            "山区常规离线导航与应急失温兜底",
            ["离线导航", "保温毯"],
        )

    # 4b. First-aid kit listed on its own (spec C5); slippery ground raises the minimum kit
    if any(f in all_flags for f in ("ICE_RISK", "SNOW_COVER", "FREEZING_PRECIP")):
        add(
            "急救包（最低配置：弹力绷带 + 碘伏棉签 + 止痛药）",
            "safety_emergency",
            "REQUIRED",
            "暗冰/积雪路面崴脚扭伤概率高，需能现场包扎固定后自行下撤",
            ["急救包"],
        )
    else:
        add("基础急救包", "safety_emergency", "REQUIRED", "山区常规外伤处理兜底", ["急救包"])

    # 5. Water containers sized by supply_plan (amounts themselves live in supply_plan)
    if supply:
        cap = supply.get("max_day_water_l") or 0.0
        reserve = supply.get("totals", {}).get("reserve_water_l", RESERVE_WATER_L)
        refill = supply.get("refill") or {}
        if refill.get("text") and refill.get("capacity_l") is not None and refill["capacity_l"] < cap:
            # Confirmed refills on the way: bottles only need the longest leg
            cap = refill["capacity_l"]
            label = "水具（容量 ≥ %.1f L）" % cap
            why = "途中有确认水源，最长一段要背 %.1f L（含余量），核对水壶/水袋总容量" % cap
        else:
            label = "水具（单日容量 ≥ %.1f L）" % cap
            why = "补给估算单日饮水 %.1f L（含 %.2g L 余量），核对水壶/水袋总容量" % (cap, reserve)
        add(
            label,
            "supply",
            "REQUIRED",
            why,
            ["水具"],
        )
        if supply.get("camp") or len(supply.get("days") or []) > 1:
            add(
                "净水片/滤水器",
                "supply",
                "RECOMMENDED",
                "多日行程靠途中水源补水，未处理的山泉溪水有肠道感染风险",
                ["净水"],
            )
        elif refill.get("has_natural"):
            add(
                "净水片/滤水器",
                "supply",
                "RECOMMENDED",
                "计划在途中泉水、溪水补水，未处理的山泉溪水有肠道感染风险",
                ["净水"],
            )

    # 6a. 2500-3500 m (phase 4): sun reminder; merged into the sun item when that already exists
    if AMS_WATCH_ELE_M <= max_ele_m <= HIGH_ALT_ELE_M:
        sun_item = next((x for x in items if "防晒霜" in (x.get("needs") or [])), None)
        why = "最高海拔 %.0f m（≥2500 m），紫外线强，雪面反射更强" % max_ele_m
        if sun_item:
            sun_item["reason"] += "；" + why
            if "墨镜" not in sun_item["needs"]:
                sun_item["needs"].append("墨镜")
                sun_item["item"] += " + 墨镜"
        else:
            add("防晒霜 + 墨镜 + 唇膏", "clothing", "RECOMMENDED", why, ["防晒霜", "墨镜"])

    # 6. High altitude (> 3500 m)
    if high_altitude:
        add(
            "高倍防晒 + 唇膏 + 防紫外线墨镜 + 高反应急预案",
            "safety_emergency",
            "REQUIRED",
            "最高海拔 %.0f m（>3500 m），强紫外线与高海拔体能衰减叠加" % max_ele_m,
        )

    # 7. Heavy camp overnight system requirements
    if style == "heavy_camp" or camp_nights:
        camp_temps = [c["min_temp_c"] for c in camp_nights if c.get("min_temp_c") is not None]
        camp_gusts = [c["worst_gust_ms"] for c in camp_nights if c.get("worst_gust_ms") is not None]
        min_ct = min(camp_temps) if camp_temps else (min_app if min_app is not None else 0.0)
        max_cg = max(camp_gusts) if camp_gusts else max_gust
        bag_limit = int(math.floor(min_ct - 3.0))
        r_req = "R≥4.5" if min_ct <= -10.0 else ("R≥3.5" if min_ct <= 0.0 else "R≥2.5")
        tent_spec = "四季抗风帐（双交叉/强防风结构）" if max_cg >= 10.8 else "三季及以上防风自立帐"
        add(
            "重装露营系统：%s + 舒适温标≤%d°C 睡袋 + %s 防潮垫 + 炉具" % (tent_spec, bag_limit, r_req),
            "camp",
            "REQUIRED",
            "重装露营夜间最低 %.1f°C、最坏阵风 %.1f m/s，须满足温标与抗风余量" % (min_ct, max_cg),
            ["帐篷", "睡袋", "防潮垫", "炉具"],
        )

    prio_order = {"REQUIRED": 0, "RECOMMENDED": 1, "OPTIONAL": 2}
    items.sort(key=lambda x: prio_order.get(x["priority"], 9))
    return items


# --------------------------------------------------------------------------- #
# Gear inventory (profile.md three-state lines, spec C4)
# --------------------------------------------------------------------------- #
_INV_LINE_RE = re.compile(
    r"^\s*[-*]\s*(?:\[[ xX]\]\s*)?\**\s*([^：:*\n]+?)\s*\**\s*[：:]\s*\**\s*(有|暂无|未写)\s*\**\s*(.*)$"
)


def _canon_gear(name: str) -> Optional[str]:
    n = name.strip()
    for key, aliases in GEAR_ALIASES.items():
        if n == key or n in aliases:
            return key
    return None


def load_inventory(path: Optional[str]) -> Dict[str, Dict[str, str]]:
    """Parse '- 名称：有/暂无/未写（备注）' lines from the Markdown part of profile.md."""
    inv: Dict[str, Dict[str, str]] = {}
    if not path or not os.path.isfile(path):
        return inv
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return inv
    text = re.sub(r"```json.*?```", "", text, count=1, flags=re.DOTALL)
    for line in text.splitlines():
        m = _INV_LINE_RE.match(line)
        if not m:
            continue
        key = _canon_gear(m.group(1))
        if key is None:
            continue
        note = m.group(3).strip().strip("（）()").strip()
        inv[key] = {"state": m.group(2), "note": note}
    return inv


def reconcile_gear(items: List[Dict[str, Any]], inventory: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    """
    Deterministic gear status from three-state inventory:
      every need '有' -> ok; any '暂无' -> gap; otherwise (missing or '未写') -> confirm.
    Only REQUIRED gaps cap the verdict. Spec checks (waterproof rating, crampon fit)
    remain for the agent: '有' means owned, not that its spec is verified.
    """
    gaps: List[str] = []
    confirm: List[str] = []
    for it in items:
        needs = it.get("needs") or []
        if not needs:
            continue
        per = {}
        for nd in needs:
            per[nd] = inventory.get(nd, {}).get("state", "未写")
        it["inventory"] = per
        notes = {nd: inventory[nd]["note"] for nd in needs if nd in inventory and inventory[nd].get("note")}
        if notes:
            it["inventory_notes"] = notes
        states = set(per.values())
        if "暂无" in states:
            status = "gap"
        elif states == {"有"}:
            status = "ok"
        else:
            status = "confirm"
        it["status"] = status
        missing = [nd for nd, st in per.items() if st != "有"]
        if status == "gap" and it.get("priority") == "REQUIRED":
            gaps.append("%s（%s）" % (it["item"], "、".join(nd for nd, st in per.items() if st == "暂无")))
        elif status != "ok":
            confirm.append("%s（%s）" % (it["item"], "、".join(missing)))
        if "防风手套" in needs and per.get("防风手套") != "有":
            if inventory.get("普通手套", {}).get("state") == "有":
                it["fallback"] = "至少带两副普通手套轮换，湿了立刻换"
    return {
        "inventory_loaded": bool(inventory),
        "required_gaps": gaps,
        "needs_confirm": confirm,
        "verdict_cap": "CAUTION" if gaps else None,
    }


def elevation_profile(cum_m: List[float], sm_eles: List[float], n: int = 160) -> List[List[float]]:
    """Downsampled [km, ele_m] pairs for report profile charts."""
    if not cum_m:
        return []
    total = cum_m[-1]
    out: List[List[float]] = []
    j = 0
    for k in range(n + 1):
        target = total * k / float(n)
        while j < len(cum_m) - 1 and cum_m[j] < target:
            j += 1
        out.append([round(cum_m[j] / 1000.0, 2), round(sm_eles[j])])
    return out


def _collect_single_model(records: List[Dict[str, Any]]) -> List[str]:
    """Flatten per-window single-model downgrades into readable lines (spec C1)."""
    out: List[str] = []
    for r in records:
        for a in r.get("single_model_alerts") or []:
            where = r.get("label") or r.get("window") or ""
            if a["field"] == "visibility":
                line = "%s: 能见度 %d m 仅 %s 单模型触发（%s），降为黄灯" % (
                    where, a["value_m"], "/".join(a["models"]), a.get("others", ""))
            else:
                line = "%s: CAPE %d J/kg 仅 %s 单模型触发，降为黄灯" % (where, a["value"], "/".join(a["models"]))
            out.append(line)
    return out


def snow_pace_multiplier(snowfall_cm: Optional[float]) -> float:
    """Spec C2: ETA multiplier for snow on the ground (past 48 h snowfall)."""
    sc = snowfall_cm or 0.0
    for th, mult in SNOW_PACE_TIERS:
        if sc >= th:
            return mult
    return 1.0


def _snow_pace_record(past_48h: Dict[str, Any], enabled: bool) -> Dict[str, Any]:
    sc = past_48h.get("snowfall_cm") or 0.0
    mult = snow_pace_multiplier(sc) if enabled else 1.0
    rec: Dict[str, Any] = {
        "applied": enabled and mult > 1.0,
        "multiplier": mult,
        "snowfall_48h_cm": sc,
        "tiers": "5–10 cm ×1.1 / 10–20 cm ×1.25 / ≥20 cm ×1.4（暂定，待用户确认或行后校准）",
    }
    if not enabled and snow_pace_multiplier(sc) > 1.0:
        rec["note"] = "已用 --no-snow-pace 关闭；ETA 未计入积雪减速"
    return rec


# --------------------------------------------------------------------------- #
# Altitude band and finish deadline (phase 4)
# --------------------------------------------------------------------------- #
def altitude_info(max_ele_m: float, sleep_ele_m: Optional[float] = None) -> Dict[str, Any]:
    """
    Altitude band for reminders. "2500-3500" adds altitude-sickness and sun reminders only:
    pace, wind / cold thresholds and water stay as below 2500 m (not calibrated, to be
    discussed). "> 3500" keeps the existing high-altitude corrections.
      sleep_ele_m: highest camp on multi-day / heavy_camp trips (sleeping altitude matters most)
    """
    if max_ele_m > HIGH_ALT_ELE_M:
        band = ">3500"
    elif max_ele_m >= AMS_WATCH_ELE_M:
        band = "2500-3500"
    else:
        band = "<2500"
    out: Dict[str, Any] = {"band": band, "max_ele_m": int(round(max_ele_m)), "reminders": []}
    if sleep_ele_m is not None:
        out["sleep_ele_m"] = int(round(sleep_ele_m))
    if band == "<2500":
        return out
    r = out["reminders"]
    r.append("最高 %d m，2500 m 以上可能出现高原反应（头痛、恶心、乏力、失眠）" % round(max_ele_m))
    r.append("头痛加重、呕吐、走路不稳或气喘到说不出话时停止上升，立刻下撤；不要靠止痛药硬撑")
    if sleep_ele_m is not None and sleep_ele_m >= AMS_WATCH_ELE_M:
        r.append("营地海拔 %d m，夜里高反更明显；从平原直接住到 2500 m 以上的第一晚最难受" % round(sleep_ele_m))
    r.append("海拔每升 1000 m 紫外线约强 10%，雪面反射再加倍：防晒霜、墨镜、唇膏")
    if band == "2500-3500":
        out["not_adjusted"] = "配速、阵风 / 低温阈值、饮水未按海拔修正（暂定，待讨论）"
    return out


def resolve_finish_deadline(
    day: datetime.date,
    sunset_str: Optional[str],
    latest_finish: Optional[str],
    finish_dt: datetime.datetime,
    sunset_buffer_min: int,
) -> Optional[Dict[str, Any]]:
    """
    The deadline at the finish: sunset (needs sunset_buffer_min) or --latest-finish such as the
    last bus (needs TRANSPORT_BUFFER_MIN). The binding one is whichever leaves the earlier
    "arrive by" time (deadline minus its buffer); the latest turnaround is computed from it.
    """
    cands: List[Tuple[str, datetime.datetime, int]] = []
    if sunset_str:
        cands.append(("sunset", datetime.datetime.fromisoformat(sunset_str), sunset_buffer_min))
    if latest_finish:
        h, m = _parse_hhmm(latest_finish)
        cands.append(("latest_finish", datetime.datetime(day.year, day.month, day.day, h, m), TRANSPORT_BUFFER_MIN))
    if not cands:
        return None
    checks = []
    for src, dl, req in cands:
        buf = int(round((dl - finish_dt).total_seconds() / 60.0))
        checks.append({
            "source": src,
            "time": dl.strftime("%H:%M"),
            "arrive_by": (dl - datetime.timedelta(minutes=req)).strftime("%H:%M"),
            "buffer_min": buf,
            "required_buffer_min": req,
            "short": buf < req,
        })
    k = min(range(len(cands)), key=lambda i: cands[i][1] - datetime.timedelta(minutes=cands[i][2]))
    out: Dict[str, Any] = dict(checks[k])
    out["checks"] = checks
    out["sunset"] = sunset_str[11:16] if sunset_str else None
    out["latest_finish"] = latest_finish
    return out


# --------------------------------------------------------------------------- #
# Supply plan (water / food), see references/supply_guide.md
# --------------------------------------------------------------------------- #
def _water_temp_factor(temp_c: Optional[float]) -> float:
    if temp_c is None:
        return 1.0
    for th, f in WATER_TEMP_TIERS:
        if temp_c >= th:
            return f
    return WATER_TEMP_COLD


_SWEAT_LINE_RE = re.compile(r"出汗体质\**\s*[：:]\s*\**\s*(.+)$")


def load_sweat_type(path: Optional[str]) -> Optional[str]:
    """Read the '耐寒与出汗体质' line from profile.md. Returns '易出汗' / '常规' / '偏怕冷',
    or None when the line is missing or still lists the template options ('易出汗 / 偏怕冷 / 常规')."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return None
    for line in text.splitlines():
        m = _SWEAT_LINE_RE.search(line)
        if not m:
            continue
        val = m.group(1).strip().strip("*").strip()
        if re.search(r"[/／]", val):
            return None  # template not filled in
        for key in ("易出汗", "常规", "偏怕冷"):
            if key in val:
                return key
        return None
    return None


def resolve_water_factor(profile: Dict[str, Any], sweat_type: Optional[str]) -> Tuple[float, str]:
    """Calibrated (or manually set) water_factor wins; while it is unset, 易出汗 starts at 1.2.
    Only null / missing counts as not calibrated; any number in profile.md is used as is.
    Returns (factor, source) with source 'profile' / 'sweat_type' / 'default'."""
    wf = profile.get("water_factor")
    if isinstance(wf, (int, float)) and not isinstance(wf, bool) and wf > 0:
        return float(wf), "profile"
    if sweat_type == "易出汗":
        return SWEAT_WATER_FACTOR, "sweat_type"
    return 1.0, "default"


def reserve_reasons_for(party: str, daylight_buffer_min: Optional[int], required_buffer_min: Optional[int],
                        snow_pace_applied: bool, finish_deadline: Optional[Dict[str, Any]] = None) -> List[str]:
    """Risk triggers that raise the water / emergency-food reserve (one step each).
    With finish_deadline (phase 4) its binding check is used: 日落余量不足 or 回程余量不足."""
    out: List[str] = []
    if party == "solo":
        out.append("独行")
    if finish_deadline:
        if finish_deadline.get("short"):
            out.append("回程余量不足" if finish_deadline.get("source") == "latest_finish" else "日落余量不足")
    elif daylight_buffer_min is not None and required_buffer_min is not None and daylight_buffer_min < required_buffer_min:
        out.append("日落余量不足")
    if snow_pace_applied:
        out.append("积雪减速")
    return out


# --------------------------------------------------------------------------- #
# Water sources on the way (GPX <wpt> names + user-stated --water-sources)
# --------------------------------------------------------------------------- #
def _track_passes(lat: float, lon: float, pts: List[Dict[str, Any]], cum_m: List[float],
                  max_dist_m: float = WATER_SRC_MAX_DIST_M, min_sep_m: float = 1000.0) -> List[Tuple[int, float]]:
    """Every place the track passes within max_dist_m of a point: [(track idx, dist_m)].
    An out-and-back passes a spring twice; passes closer than min_sep_m of track merge."""
    runs: List[Tuple[int, float]] = []
    best: Optional[Tuple[int, float]] = None
    for i, p in enumerate(pts):
        d = haversine_m(lat, lon, p["lat"], p["lon"])
        if d <= max_dist_m:
            if best is None or d < best[1]:
                best = (i, d)
        elif best is not None:
            runs.append(best)
            best = None
    if best is not None:
        runs.append(best)
    merged: List[Tuple[int, float]] = []
    for r in runs:
        if merged and cum_m[r[0]] - cum_m[merged[-1][0]] < min_sep_m:
            if r[1] < merged[-1][1]:
                merged[-1] = r
        else:
            merged.append(r)
    return merged


def water_source_kind(name: str) -> str:
    """'shop' (山庄 / 小卖部 / 补给: buy water) or 'natural' (spring / stream: treat before drinking)."""
    return "shop" if _WATER_SHOP_RE.search(name or "") else "natural"


def find_water_sources(
    pts: List[Dict[str, Any]],
    cum_m: List[float],
    wpts: List[Dict[str, Any]],
    sources_arg: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    Water sources along the track, sorted by km.
      GPX <wpt> whose name contains 水源 / 取水 / 泉 / 溪 / 山庄 / 小卖部 / 补给 (not 温泉) and lies
      within 300 m of the track: confirmed = False (named by the track author, may be dry or closed).
      --water-sources (km values or <wpt> names, comma-separated): confirmed = True (stated by the user).
    A user-stated source within 300 m of track distance of a GPX one replaces it.
    """
    found: List[Dict[str, Any]] = []
    for w in wpts:
        nm = (w.get("name") or "").strip()
        if not nm or not _WATER_WPT_RE.search(nm) or _WATER_NOT_RE.search(nm):
            continue
        for idx, dist in _track_passes(w["lat"], w["lon"], pts, cum_m):
            found.append({"idx": idx, "km": round(cum_m[idx] / 1000.0, 2), "name": nm,
                          "kind": water_source_kind(nm), "confirmed": False, "source": "gpx_wpt",
                          "off_track_m": int(round(dist))})
    user: List[Dict[str, Any]] = []
    for tok in [t.strip() for t in (sources_arg or "").split(",") if t.strip()]:
        try:
            target = float(tok) * 1000.0
        except ValueError:
            matches = [w for w in wpts if tok.lower() in (w.get("name") or "").lower()]
            if not matches:
                raise RuntimeError("--water-sources token '%s' is neither a km value nor a GPX <wpt> name." % tok)
            passes = _track_passes(matches[0]["lat"], matches[0]["lon"], pts, cum_m)
            if not passes:
                raise RuntimeError("Water source '%s' is more than %.0f m from the track." % (tok, WATER_SRC_MAX_DIST_M))
            for idx, dist in passes:
                user.append({"idx": idx, "km": round(cum_m[idx] / 1000.0, 2), "name": matches[0]["name"],
                             "kind": water_source_kind(matches[0]["name"]), "confirmed": True,
                             "source": "user", "off_track_m": int(round(dist))})
            continue
        if not (0.0 <= target <= cum_m[-1]):
            raise RuntimeError("--water-sources %s km is outside the route (0-%.2f km)." % (tok, cum_m[-1] / 1000.0))
        idx = min(range(len(pts)), key=lambda i: abs(cum_m[i] - target))
        user.append({"idx": idx, "km": round(cum_m[idx] / 1000.0, 2), "name": "水源",
                     "kind": "natural", "confirmed": True, "source": "user", "off_track_m": 0})
    out = [s for s in found if all(abs(s["km"] - u["km"]) * 1000.0 >= 300.0 for u in user)] + user
    out.sort(key=lambda s: s["idx"])
    dedup: List[Dict[str, Any]] = []
    for s in out:
        if dedup and (s["km"] - dedup[-1]["km"]) * 1000.0 < 300.0:
            if s["confirmed"] and not dedup[-1]["confirmed"]:
                dedup[-1] = s
            continue
        dedup.append(s)
    return dedup


def _ceil_l(x: float) -> float:
    return math.ceil(round(x, 3) * 10.0) / 10.0


def build_refill_plan(
    days: List[Dict[str, Any]],
    sources: List[Dict[str, Any]],
    reserve_l: float,
) -> Optional[Dict[str, Any]]:
    """
    How much water to carry between refills.
      days:    [{day, water_l, start_h, end_h, start_km, end_km}] (hours on the track's ETA clock)
      sources: [{km, h, eta, name, kind, confirmed}] from find_water_sources plus ETA
    Water between two points is the day's water split by walking time; each leg also carries
    the reserve. Sources within 0.3 km of a day's start or end are not refill stops.
    capacity_l counts confirmed sources only: an unconfirmed source may be dry or closed,
    so bottles must still hold the full day (fallback_carry_l) until it is confirmed.
    """
    if not sources:
        return None

    def plan_days(srcs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for d in days:
            span = max(1e-6, d["end_h"] - d["start_h"])
            stops = [s for s in srcs
                     if d["start_km"] + WATER_SRC_END_MARGIN_KM < s["km"] < d["end_km"] - WATER_SRC_END_MARGIN_KM]
            marks = [d["start_h"]] + [s["h"] for s in stops] + [d["end_h"]]
            legs = [d["water_l"] * max(0.0, marks[k + 1] - marks[k]) / span for k in range(len(marks) - 1)]
            carry = [_ceil_l(x + reserve_l) for x in legs]
            refills = []
            for k, s in enumerate(stops):
                refills.append({"km": s["km"], "eta": s.get("eta"), "name": s["name"], "kind": s["kind"],
                                "confirmed": s["confirmed"], "fill_to_l": carry[k + 1]})
            out.append({"day": d["day"], "start_carry_l": carry[0], "refills": refills,
                        "carry_max_l": max(carry), "fallback_carry_l": round(d["water_l"] + reserve_l, 1)})
        return out

    all_days = plan_days(sources)
    if not any(d["refills"] for d in all_days):
        return {"sources": sources, "days": all_days, "capacity_l": max(d["fallback_carry_l"] for d in all_days),
                "has_unconfirmed": False, "has_natural": False, "text": []}
    conf_days = plan_days([s for s in sources if s["confirmed"]])
    used = [r for d in all_days for r in d["refills"]]
    text: List[str] = []
    for d in all_days:
        if not d["refills"]:
            continue
        segs = ["在 km %.1f（%s%s）补到 %.1f L" % (r["km"], r["name"], "" if r["confirmed"] else "，未确认", r["fill_to_l"])
                for r in d["refills"]]
        prefix = ("Day %d " % d["day"]) if len(all_days) > 1 else ""
        natural = any(r["kind"] == "natural" for r in d["refills"])
        text.append("%s出发带 %.1f L，%s%s" % (prefix, d["start_carry_l"], "，".join(segs),
                                         "（泉水溪水过滤后再喝）" if natural else ""))
    return {
        "sources": sources,
        "days": all_days,
        "capacity_l": max(d["carry_max_l"] for d in conf_days),
        "has_unconfirmed": any(not r["confirmed"] for r in used),
        "has_natural": any(r["kind"] == "natural" for r in used),
        "text": text,
    }


def build_eat_schedule(
    day: int,
    start_dt: datetime.datetime,
    dur_h: float,
    trail_kcal: float,
    nodes: List[Tuple[float, str]],
    where_fn: Any = None,
    km_fn: Any = None,
) -> List[Dict[str, Any]]:
    """
    Eating stops every 1.0-1.5 h (target 1.25 h) between start and finish, splitting the day's
    trail food evenly. A stop within 20 min of a key node moves to that node's ETA.
      nodes:  [(hours after start, label)]
      km_fn:  hours after start -> track km (optional)
    """
    if dur_h <= 0 or trail_kcal <= 0:
        return []
    n = max(0, int(round(dur_h / EAT_TARGET_H)) - 1)
    while dur_h / (n + 1) > 1.5:
        n += 1
    while n > 0 and dur_h / (n + 1) < 1.0:
        n -= 1
    if n == 0:
        return []
    step = dur_h / (n + 1)
    kcal = trail_kcal / n
    inner = [(h, lbl) for h, lbl in nodes if 0.25 < h < dur_h - 0.25]
    used: set = set()
    out: List[Dict[str, Any]] = []
    for k in range(1, n + 1):
        t = step * k
        cand = [(abs(h - t), h, lbl) for h, lbl in inner if lbl not in used and abs(h - t) <= EAT_SNAP_H]
        if cand:
            _, t, where = min(cand)
            used.add(where)
        else:
            where = where_fn(start_dt + datetime.timedelta(hours=t)) if where_fn else "行进中"
        out.append({
            "day": day,
            "time": (start_dt + datetime.timedelta(hours=t)).strftime("%H:%M"),
            "km": round(km_fn(t), 1) if km_fn else None,
            "at_node": bool(cand),
            "where": where,
            "kcal": int(round(kcal, -1)),
            "food_g": int(round(kcal / FOOD_KCAL_PER_G, -1)),
        })
    return out


def supply_day_stats(
    windows: List[Dict[str, Any]],
    day: int,
    hours: float,
    distance_km: Optional[float] = None,
    gain_m: Optional[float] = None,
    loss_m: Optional[float] = None,
) -> Dict[str, Any]:
    """Collect what the supply model needs for one hiking day from evaluated windows."""
    temps = [w["median"]["temp_c"] for w in windows if (w.get("median") or {}).get("temp_c") is not None]
    apps = [w["median"]["apparent_c"] for w in windows if (w.get("median") or {}).get("apparent_c") is not None]
    his = [w["median"]["heat_index_c"] for w in windows if (w.get("median") or {}).get("heat_index_c") is not None]
    sws = [w["median"]["shortwave_wm2"] for w in windows if (w.get("median") or {}).get("shortwave_wm2") is not None]
    return {
        "day": day,
        "hours": hours,
        "distance_km": distance_km,
        "gain_m": gain_m,
        "loss_m": loss_m,
        "temp_ref_c": max(temps) if temps else None,
        "min_temp_c": min(temps) if temps else None,
        "min_apparent_c": min(apps) if apps else None,
        "heat_index_c": max(his) if his else None,
        "max_shortwave_wm2": max(sws) if sws else None,
    }


def build_supply_plan(
    profile: Dict[str, Any],
    style: str,
    pack_kg_arg: Optional[float],
    days: List[Dict[str, Any]],
    nights: int,
    high_altitude: bool,
    party: str = "group",
    sweat_type: Optional[str] = None,
    reserve_reasons: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """
    Deterministic per-person water / food estimate per hiking day, scaled by body weight + pack.
    water_factor: the calibrated profile value; while it is unset (null), the profile sweat
    type gives the initial value (易出汗 1.2, otherwise 1.0).
    reserve_reasons: risk triggers (solo / short daylight / snow pace); each one adds
    RESERVE_RISK_WATER_L and RESERVE_RISK_KCAL on top of the base reserves.
    per_10kg_body gives how much water / food changes per 10 kg of body weight, so
    companions can scale the amounts to their own weight.
      energy = (body + pack) x (0.6/km + 1.0/100 m up + 0.3/100 m down) x 1.2 terrain
               + body x 1.0 kcal/kg/h resting      (x1.1 when median feels-like <= 0 C)
      water  = energy x 1.2 ml/kcal x temp factor x sun factor x water_factor (+0.5 L reserve once)
               temp factor uses max(temperature, heat index): humid heat moves up a tier;
               sun factor 1.1 when median shortwave >= 600 W/m2 and temperature >= 20 C
      food   = energy x 0.5 x food_factor (+400 kcal reserve once), 4 kcal/g
    Without distance (spot --hours) energy = (body + pack) x 5.5 kcal/kg/h.
    """
    bw = profile.get("body_weight_kg")
    bw_assumed = not isinstance(bw, (int, float)) or not (25.0 <= float(bw) <= 200.0)
    body = DEFAULT_BODY_WEIGHT_KG if bw_assumed else float(bw)
    pack_assumed = pack_kg_arg is None
    pack = DEFAULT_PACK_KG.get(style, 6.0) if pack_assumed else max(0.0, float(pack_kg_arg))
    wf, wf_source = resolve_water_factor(profile, sweat_type)
    ff = float(profile.get("food_factor") or 1.0)
    mass = body + pack
    reasons = list(reserve_reasons or [])
    reserve_water = RESERVE_WATER_L + RESERVE_RISK_WATER_L * len(reasons)
    reserve_kcal = RESERVE_FOOD_KCAL + RESERVE_RISK_KCAL * len(reasons)

    day_out: List[Dict[str, Any]] = []
    tot_water = 0.0
    tot_trail_kcal = 0.0
    d_water_per_kg = 0.0       # d(total water L) / d(body kg); everything is linear in body weight
    d_trail_kcal_per_kg = 0.0
    any_cold = False
    hot = False
    strong_sun = False
    humid_up = False
    for d in days:
        h = max(0.0, float(d.get("hours") or 0.0))
        if d.get("distance_km") is not None:
            per_kg = (
                KCAL_PER_KG_KM * float(d["distance_km"])
                + KCAL_PER_KG_100M_UP * float(d.get("gain_m") or 0.0) / 100.0
                + KCAL_PER_KG_100M_DOWN * float(d.get("loss_m") or 0.0) / 100.0
            ) * TRAIL_TERRAIN
            energy = mass * per_kg + body * 1.0 * h
            d_energy = per_kg + 1.0 * h
        else:
            energy = mass * SPOT_KCAL_PER_KG_H * h
            d_energy = SPOT_KCAL_PER_KG_H * h
        app = d.get("min_apparent_c")
        if app is not None and app <= 0.0:
            energy *= COLD_ENERGY_MULT
            d_energy *= COLD_ENERGY_MULT
        tref = d.get("temp_ref_c")
        hi = d.get("heat_index_c")
        heat_ref = max(tref, hi) if (tref is not None and hi is not None) else tref
        tf = _water_temp_factor(heat_ref)
        sw = d.get("max_shortwave_wm2")
        sun = SUN_WATER_MULT if (sw is not None and sw >= STRONG_SUN_WM2 and tref is not None
                                 and tref >= SUN_WATER_MIN_TEMP_C) else 1.0
        if sun > 1.0:
            strong_sun = True
        if hi is not None and tref is not None and _water_temp_factor(hi) > _water_temp_factor(tref):
            humid_up = True
        water_per_kcal = (WATER_ML_PER_KCAL / 1000.0 * tf * sun * wf
                          * (HIGH_ALT_WATER_MULT if high_altitude else 1.0))
        water_l = energy * water_per_kcal
        trail_kcal = energy * TRAIL_FOOD_FRACTION * ff
        tot_water += water_l
        tot_trail_kcal += trail_kcal
        d_water_per_kg += d_energy * water_per_kcal
        d_trail_kcal_per_kg += d_energy * TRAIL_FOOD_FRACTION * ff
        if (d.get("min_temp_c") is not None and d["min_temp_c"] <= 0.0) or (app is not None and app <= -5.0):
            any_cold = True
        if heat_ref is not None and heat_ref >= 25.0:
            hot = True
        day_out.append({
            "day": d.get("day", len(day_out) + 1),
            "hours": round(h, 1),
            "energy_kcal": int(round(energy, -1)),
            "temp_ref_c": tref,
            "heat_index_c": hi,
            "water_temp_factor": tf,
            "water_sun_factor": sun,
            "water_l": round(water_l, 1),
            "water_l_per_h": round(water_l / h, 2) if h > 0 else None,
            "trail_food_kcal": int(round(trail_kcal, -1)),
            "trail_food_g": int(round(trail_kcal / FOOD_KCAL_PER_G, -1)),
        })

    camp_obj: Optional[Dict[str, Any]] = None
    camp_food_kcal = 0.0
    if nights > 0:
        meal_kcal = CAMP_MEAL_KCAL_PER_KG * body * ff
        camp_food_kcal = meal_kcal * nights
        camp_obj = {
            "nights": nights,
            "water_l_per_night": CAMP_WATER_L_PER_NIGHT,
            "meal_kcal_per_night": int(round(meal_kcal, -1)),
            "meal_g_per_night": int(round(meal_kcal / FOOD_KCAL_PER_G, -1)),
        }

    max_day_water = max((x["water_l"] for x in day_out), default=0.0)
    food_kcal = tot_trail_kcal + camp_food_kcal + reserve_kcal
    totals = {
        "water_l": round(tot_water + reserve_water, 1),
        "reserve_water_l": round(reserve_water, 2),
        "food_kcal": int(round(food_kcal, -1)),
        "food_g": int(round(food_kcal / FOOD_KCAL_PER_G, -1)),
        "reserve_food_kcal": reserve_kcal,
    }
    if camp_obj:
        totals["camp_water_l"] = round(CAMP_WATER_L_PER_NIGHT * nights, 1)
    d_food_kcal_per_kg = d_trail_kcal_per_kg + (CAMP_MEAL_KCAL_PER_KG * ff * nights if nights > 0 else 0.0)
    per_10kg = {
        "water_l": round(d_water_per_kg * 10.0, 1),
        "food_g": int(round(d_food_kcal_per_kg * 10.0 / FOOD_KCAL_PER_G, -1)),
    }

    electrolytes = hot or any(x["hours"] >= 4.0 for x in day_out)
    notes: List[str] = []
    if bw_assumed:
        notes.append("profile.md 未填体重，按 %d kg 估算" % DEFAULT_BODY_WEIGHT_KG)
    if party in ("group", "beginner"):
        notes.append("以上为每人用量（按 %g kg）；同伴按自己体重换算：每重 / 轻 10 kg，水约 ±%g L、食物约 ±%d g"
                     % (body, per_10kg["water_l"], per_10kg["food_g"]))
    if pack_assumed:
        notes.append("负重按 %s 默认 %.0f kg 估算（--pack-kg 可改）" % (style, pack))
    if reasons:
        notes.append("余量上调（%s）：备用水 %.2g L、应急粮 %d kcal"
                     % ("、".join(reasons), reserve_water, reserve_kcal))
    if wf_source == "sweat_type":
        notes.append("饮水按「易出汗」×%g 估算（未校准）；行后用实际喝水量校准" % wf)
    if len(day_out) == 1 and max_day_water + reserve_water >= 3.0:
        notes.append("饮水 ≥3 L（约 3 kg），确认途中能否补水，能补就少背")
    if len(day_out) > 1:
        notes.append("多日行程按单日量分段补给，每天出发前按水源位置决定背多少")
    if camp_obj:
        notes.append("营地做饭和热饮另需约 %.1f L/晚；营地无水源时要额外背上" % CAMP_WATER_L_PER_NIGHT)
    if hot:
        notes.append("参考气温或热指数 ≥25°C，每 1 L 水配一份电解质，少量多次喝")
    elif electrolytes:
        notes.append("行进 ≥4 h，带电解质片或盐丸，防抽筋")
    if any_cold:
        notes.append("低温：至少 0.5 L 装保温杯热水；软水袋吸管易冻，换硬水壶或加保温套")
    if high_altitude:
        notes.append("海拔 >3500 m 空气干、呼吸快，饮水已上调 20%")
    if humid_up:
        notes.append("闷热：热指数高于气温，饮水按热指数提了一档")
    if strong_sun:
        notes.append("日照强，饮水已上调 10%；正午暴晒路段多歇、在阴处喝")

    return {
        "body_weight_kg": body,
        "body_weight_assumed": bw_assumed,
        "pack_kg": pack,
        "pack_assumed": pack_assumed,
        "water_factor": wf,
        "water_factor_source": wf_source,
        "food_factor": ff,
        "reserve_reasons": reasons,
        "per_person": True,
        "per_10kg_body": per_10kg,
        "days": day_out,
        "camp": camp_obj,
        "totals": totals,
        # What calibrate --water-planned-l / --food-planned-g expect (no reserves, no camp)
        "planned_for_calibrate": {
            "water_l": round(sum(x["water_l"] for x in day_out), 1),
            "food_g": sum(x["trail_food_g"] for x in day_out),
        },
        "max_day_water_l": round(max_day_water + reserve_water, 1),
        "electrolytes": electrolytes,
        "hot_drink": any_cold,
        "notes": notes,
        "model": "暂定经验估算（见 references/supply_guide.md），已计湿度（热指数）与日晒；行后用 water_factor / food_factor 校准",
    }


def gpx_names(path: str) -> Dict[str, Optional[str]]:
    """
    Names for the trip card from the GPX file:
      name:       <metadata><name>, file-level <extensions><name> (2bulu) or the first <trk><name>,
                  with a leading recording date ('2024-12-08 ') removed
      start_name: file-level <extensions><PosStartName> (2bulu), e.g. the trailhead village
    """
    out: Dict[str, Optional[str]] = {"name": None, "start_name": None}
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return out
    for child in root:
        k = _ext_key(child.tag)
        if k not in ("metadata", "extensions", "trk"):
            continue
        for c in child:
            ck = _ext_key(c.tag)
            txt = (c.text or "").strip()
            if not txt:
                continue
            if ck == "name" and out["name"] is None:
                out["name"] = re.sub(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s*", "", txt) or txt
            elif ck == "posstartname" and k == "extensions" and out["start_name"] is None:
                out["start_name"] = txt
    return out


_WEEKDAY_CN = "一二三四五六日"


def _fmt_clock(dt: datetime.datetime, ref: datetime.date) -> str:
    """'16:45', or '12-18 08:10' when not on the reference date."""
    return dt.strftime("%H:%M") if dt.date() == ref else dt.strftime("%m-%d %H:%M")


def make_km_fn(cum_hours: List[float], cum_m: List[float], base_h0: float = 0.0) -> Any:
    """Hours after the day's start -> track km (nearest track point)."""
    def km(h: float) -> float:
        target = base_h0 + max(0.0, h)
        i = min(len(cum_hours) - 1, bisect.bisect_left(cum_hours, target))
        if i > 0 and abs(cum_hours[i - 1] - target) < abs(cum_hours[i] - target):
            i -= 1
        return cum_m[i] / 1000.0

    return km


def build_trip_card(
    route_name: str,
    party: str,
    start_dt: datetime.datetime,
    start_label: str,
    start_lat: float,
    start_lon: float,
    finish_dt: datetime.datetime,
    end_label: str,
    distance_km: float,
    buffer_h: float = ALERT_BUFFER_H,
    turnaround: Optional[Dict[str, Any]] = None,
    day_plan: Optional[List[Dict[str, str]]] = None,
    latest_finish: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Plain-text trip card for the person staying behind. The alarm time is the planned finish
    plus buffer_h (default 2 h, provisional). Required for solo hikes, optional otherwise.
    Coordinates are WGS-84 (after any --coord gcj02 correction). Rescue numbers are filled
    in only inside China (110 / 119 / 120); elsewhere the agent adds the local number.
    """
    d0 = start_dt.date()
    alert_dt = finish_dt + datetime.timedelta(hours=buffer_h)
    in_cn = in_china_gcj_box(start_lat, start_lon)
    rescue = ["110", "119", "120"] if in_cn else []
    lines = [
        "【出行报备】%s" % route_name,
        "日期：%s（周%s）%s" % (d0.isoformat(), _WEEKDAY_CN[d0.weekday()],
                          "，共 %d 天" % len(day_plan) if day_plan and len(day_plan) > 1 else ""),
        "人数：%s" % ("独行" if party == "solo" else "结伴"),
        ("起点：%s，坐标 %.5f, %.5f（WGS-84）" % (start_label, start_lat, start_lon)) if start_label != "起点"
        else "起点坐标：%.5f, %.5f（WGS-84）" % (start_lat, start_lon),
        "出发：%s，全程 %.1f km" % (start_dt.strftime("%H:%M"), distance_km),
    ]
    if turnaround and turnaround.get("latest_turnaround"):
        lines.append("最晚折返：%s 还没过 km %s 就原路下撤" % (turnaround["latest_turnaround"], turnaround["km"]))
    if day_plan and len(day_plan) > 1:
        for d in day_plan:
            lines.append("Day %s：预计 %s 到%s" % (d["day"], d["eta"], d["end"]))
    lines.append("预计下山：%s（%s）" % (_fmt_clock(finish_dt, d0), end_label))
    if latest_finish:
        lines.append("回程截止：%s（末班车等）" % latest_finish)
    alert_line = "如果 %s 还没收到我的消息，先打我电话；联系不上就报警" % _fmt_clock(alert_dt, d0)
    if rescue:
        alert_line += "（110，或消防救援 119、急救 120）"
    lines.append(alert_line + "，告诉对方线路名和起点坐标。")
    return {
        "required": party == "solo",
        "route": route_name,
        "date": d0.isoformat(),
        "start": start_dt.strftime("%Y-%m-%dT%H:%M"),
        "start_point": {"label": start_label, "lat": round(start_lat, 5), "lon": round(start_lon, 5)},
        "eta_finish": finish_dt.strftime("%Y-%m-%dT%H:%M"),
        "latest_turnaround": (turnaround or {}).get("latest_turnaround"),
        "turnaround_km": (turnaround or {}).get("km"),
        "alert_at": alert_dt.strftime("%Y-%m-%dT%H:%M"),
        "alert_buffer_h": buffer_h,
        "rescue_numbers": rescue,
        "rescue_numbers_needed": not rescue,
        "text": "\n".join(lines),
    }


def attach_refill(supply_plan: Dict[str, Any], refill: Optional[Dict[str, Any]]) -> None:
    """Put the refill plan into supply_plan and adjust the carry-related notes."""
    if not refill:
        supply_plan["refill"] = None
        return
    supply_plan["refill"] = refill
    notes = supply_plan["notes"]
    if not refill["text"]:
        return
    conf_used = any(r["confirmed"] for d in refill["days"] for r in d["refills"])
    if conf_used:
        supply_plan["notes"] = notes = [n for n in notes if not n.startswith("饮水 ≥3 L")]
    if refill["has_unconfirmed"]:
        notes.append("标「未确认」的水源取自轨迹航点名，可能干涸或不营业；确认前水具按 %.1f L 准备"
                     % refill["capacity_l"])


def run_route(args: argparse.Namespace) -> Dict[str, Any]:
    date_str = args.date or (_today() + datetime.timedelta(days=1)).isoformat()
    start_h, start_m = _parse_hhmm(args.start_time)
    if args.latest_finish and _parse_hhmm(args.latest_finish) <= (start_h, start_m):
        raise RuntimeError("--latest-finish %s is not after --start-time %s." % (args.latest_finish, args.start_time))

    # Early date sanity check before any network call
    validate_forecast_dates(date_str, num_days=1)

    profile, profile_loaded = load_profile(args.profile)
    models_req = [m.strip() for m in args.models.split(",") if m.strip()]
    use_cache = not args.no_cache
    cache_dir = args.cache_dir

    # 1. Parse GPX
    pts, wpts = parse_gpx(args.gpx)
    gpx_extensions = parse_gpx_extensions(args.gpx)
    names = gpx_names(args.gpx)
    route_name = args.name or names["name"] or os.path.splitext(os.path.basename(args.gpx))[0]
    sweat_type = load_sweat_type(args.profile)

    # 2. Coordinate check (DEM comparison); NEVER auto-convert in auto mode
    coord_check = check_coordinates_dem(pts, args.coord, cache_dir=cache_dir, use_cache=use_cache)
    if args.coord == "gcj02":
        for p in pts:
            p["lat"], p["lon"] = gcj2wgs(p["lat"], p["lon"])
        for w in wpts:
            w["lat"], w["lon"] = gcj2wgs(w["lat"], w["lon"])

    # 3. Fill missing <ele> if needed, then smooth elevations
    dem_ele_filled = fill_missing_elevations(pts, cache_dir=cache_dir, use_cache=use_cache)
    cum_m = compute_cumulative_dist(pts)
    raw_eles = [float(p["ele"]) for p in pts]
    sm_eles = smooth_elevations_by_distance(raw_eles, cum_m, window_m=70.0)

    ele_gain = sum(max(0.0, sm_eles[i + 1] - sm_eles[i]) for i in range(len(sm_eles) - 1))
    max_ele = max(sm_eles)
    high_altitude = max_ele > 3500.0

    # 4. Topology detection
    topology, topology_uncertain = detect_topology(pts, cum_m)

    # 5. Multipliers & Naismith ETA
    pace_factor = args.pace if args.pace is not None else profile["pace_factor"]
    style_mult = {"day_light": 1.0, "multi_hut": 1.15, "heavy_camp": 1.25}[args.style]
    party_mult = {"group": 1.0, "solo": 1.0, "beginner": 1.3}[args.party]
    alt_mult = (1.15 + 0.1 * max(0.0, (max_ele - 3500.0) / 500.0)) if high_altitude else 1.0
    total_mult = pace_factor * style_mult * party_mult * alt_mult

    cum_hours = compute_naismith_cum_hours(cum_m, sm_eles, total_mult)

    # Check if GPX has recorded timestamps
    gpx_times = [p["time"] for p in pts if p["time"] is not None]
    gpx_recorded_h: Optional[float] = None
    if len(gpx_times) >= 2:
        dur_h = (gpx_times[-1] - gpx_times[0]).total_seconds() / 3600.0
        if 0.15 <= dur_h <= 168.0:
            gpx_recorded_h = round(dur_h, 2)
            if args.use_gpx_time and pts[0]["time"] is not None and pts[-1]["time"] is not None:
                scale = (dur_h * pace_factor * style_mult * party_mult) / max(0.01, dur_h)
                t0 = pts[0]["time"]
                cum_hours = [
                    ((p["time"] - t0).total_seconds() / 3600.0) * scale
                    if p["time"] is not None else cum_hours[i]
                    for i, p in enumerate(pts)
                ]

    # Spec D2: planned-track timestamps (e.g. 2bulu) are often synthetic
    gpx_time_suspect = False
    if gpx_recorded_h is not None and cum_hours[-1] > 0 and not args.use_gpx_time:
        gpx_time_suspect = abs(gpx_recorded_h - cum_hours[-1]) / cum_hours[-1] > 0.30

    # 6. Resolve multi-day camp splits (priority: --camps > GPX <wpt> > auto daily hours)
    camps, camp_split_source = resolve_camp_splits(
        pts=pts,
        cum_m=cum_m,
        sm_eles=sm_eles,
        cum_hours=cum_hours,
        wpts=wpts,
        camps_arg=args.camps,
        days_arg=args.days,
        max_day_hours=args.max_day_hours,
        style=args.style,
    )
    num_days = len(camps) + 1
    water_sources = find_water_sources(pts, cum_m, wpts, args.water_sources)
    needed_days = max(num_days, 2 if args.style == "heavy_camp" else 1)
    target_date, forecast_days = validate_forecast_dates(date_str, num_days=needed_days)

    levels = pressure_levels_for_ele(max_ele)
    req_sunset_buf = int(round(profile["sunset_buffer_min"])) + (30 if args.party == "solo" else 0)

    # ------------------------------------------------------------------ #
    # Branch A: Multi-day route (len(camps) >= 1)
    # ------------------------------------------------------------------ #
    if num_days >= 2:
        bounds = [0] + [c["idx"] for c in camps] + [len(pts) - 1]
        day_wp_lists: List[List[Dict[str, Any]]] = []
        flat_fetch_pts: List[Tuple[float, float, float]] = []
        slices: List[Tuple[int, int]] = []

        for d_i in range(num_days):
            s_idx, e_idx = bounds[d_i], bounds[d_i + 1]
            s_lbl = "起点" if d_i == 0 else camps[d_i - 1]["label"]
            e_lbl = "终点" if d_i == num_days - 1 else camps[d_i]["label"]
            d_wps = select_day_waypoints(pts, cum_m, sm_eles, wpts, s_idx, e_idx, s_lbl, e_lbl)
            p_start = len(flat_fetch_pts)
            for w in d_wps:
                flat_fetch_pts.append((w["lat"], w["lon"], float(w["ele_m"])))
            slices.append((p_start, len(flat_fetch_pts)))
            day_wp_lists.append(d_wps)

        # Single batch HTTP GET for all days & waypoints
        all_payloads = fetch_forecasts_batch(
            flat_fetch_pts,
            forecast_days=forecast_days,
            models=models_req,
            levels=levels,
            tz=args.tz,
            cache_dir=cache_dir,
            use_cache=use_cache,
        )
        actual_models = present_models(all_payloads[0], models_req)

        # Past 48h ground condition from overall highest waypoint
        all_wps_flat = [w for lst in day_wp_lists for w in lst]
        hi_flat_i = max(range(len(all_wps_flat)), key=lambda i: all_wps_flat[i]["ele_m"])
        past_48h = compute_past_48h(all_payloads[hi_flat_i], actual_models, date_str, profile, args.party)
        snow_pace = _snow_pace_record(past_48h, not args.no_snow_pace)
        if snow_pace["applied"]:
            cum_hours = [h * snow_pace["multiplier"] for h in cum_hours]

        all_overrides: List[str] = []
        days_out: List[Dict[str, Any]] = []
        day_ctx: List[Dict[str, Any]] = []
        camp_nights_all: List[Dict[str, Any]] = []
        half_dist_km = (cum_m[-1] / 1000.0) / 2.0

        for d_i in range(num_days):
            d_date = target_date + datetime.timedelta(days=d_i)
            d_date_str = d_date.isoformat()
            s_idx, e_idx = bounds[d_i], bounds[d_i + 1]
            d_wps = day_wp_lists[d_i]
            p_lo, p_hi = slices[d_i]
            d_payloads = all_payloads[p_lo:p_hi]

            d_start_dt = datetime.datetime(d_date.year, d_date.month, d_date.day, start_h, start_m)
            base_h0 = cum_hours[s_idx]
            d_dur_h = cum_hours[e_idx] - base_h0
            d_finish_dt = d_start_dt + datetime.timedelta(hours=d_dur_h)

            d_daily_end = extract_daily_for_date(d_payloads[-1], actual_models, d_date_str)
            d_sunset = d_daily_end.get("sunset")
            d_buf_min: Optional[int] = None
            if d_sunset:
                d_buf_min = int(round((datetime.datetime.fromisoformat(d_sunset) - d_finish_dt).total_seconds() / 60.0))

            d_gain = sum(max(0.0, sm_eles[k + 1] - sm_eles[k]) for k in range(s_idx, e_idx))
            d_loss = sum(max(0.0, sm_eles[k] - sm_eles[k + 1]) for k in range(s_idx, e_idx))
            d_max_ele = max(sm_eles[s_idx : e_idx + 1])
            d_dist_km = round((cum_m[e_idx] - cum_m[s_idx]) / 1000.0, 2)

            d_wps_out: List[Dict[str, Any]] = []
            for wp, payload in zip(d_wps, d_payloads):
                arr_dt = d_start_dt + datetime.timedelta(hours=(cum_hours[wp["idx"]] - base_h0))
                w_start = (arr_dt - datetime.timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
                w_end = (arr_dt + datetime.timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
                if wp["idx"] == s_idx:
                    w_start = d_start_dt.replace(minute=0, second=0, microsecond=0)
                    w_end = w_start + datetime.timedelta(hours=2)

                ev = evaluate_window(
                    payload=payload,
                    models=actual_models,
                    levels=levels,
                    ele_m=float(wp["ele_m"]),
                    start_dt=w_start,
                    end_dt=w_end,
                    profile=profile,
                    style=args.style,
                    party=args.party,
                    high_altitude=high_altitude,
                    topology=topology,
                    post_midpoint=(wp["km"] > half_dist_km),
                    label="D%d %s" % (d_i + 1, wp["label"]),
                )
                all_overrides.extend(ev["override_alerts"])
                wp_entry: Dict[str, Any] = {
                    "label": wp["label"],
                    "km": wp["km"],
                    "ele_m": wp["ele_m"],
                    "eta": arr_dt.strftime("%H:%M"),
                    "eta_window": "%s-%s" % (w_start.strftime("%H:%M"), w_end.strftime("%H:%M")),
                    "median": ev["median"],
                    "worst_case": ev["worst_case"],
                    "model_agreement": ev["model_agreement"],
                    "flags": ev["flags"],
                }
                if ev.get("low_sample_fields"):
                    wp_entry["low_sample_fields"] = ev["low_sample_fields"]
                if ev.get("freezing_level_est_m") is not None:
                    wp_entry["freezing_level_est_m"] = ev["freezing_level_est_m"]
                if ev["scenery_info"]:
                    wp_entry["scenery_info"] = ev["scenery_info"]
                _copy_ev_extras(ev, wp_entry)
                d_wps_out.append(wp_entry)

            # Evaluate overnight camp at the end of Day 1 .. Day K
            d_camp_night: Optional[Dict[str, Any]] = None
            if d_i < num_days - 1:
                camp_info = camps[d_i]
                d_camp_night, camp_alerts = evaluate_camp_night(
                    payload=d_payloads[-1],
                    models=actual_models,
                    ele_m=float(camp_info["ele_m"]),
                    date_str=d_date_str,
                    label=camp_info["label"],
                    km=camp_info["km"],
                )
                all_overrides.extend(camp_alerts)
                camp_nights_all.append(d_camp_night)

            d_hi = max(range(len(d_wps)), key=lambda k: d_wps[k]["ele_m"])
            d_where = make_where_fn(d_start_dt, cum_hours[: e_idx + 1], cum_m[: e_idx + 1], d_wps, base_h0)
            day_ctx.append({"s_idx": s_idx, "e_idx": e_idx, "start_dt": d_start_dt,
                            "finish_dt": d_finish_dt, "where_fn": d_where})
            d_timeline = precip_timeline_route(
                d_payloads[d_hi], actual_models, d_date_str, d_sunset, d_where,
                d_wps[d_hi]["label"], float(d_wps[d_hi]["ele_m"]),
            )

            day_record: Dict[str, Any] = {
                "day": d_i + 1,
                "date": d_date_str,
                "summary": {
                    "distance_km": d_dist_km,
                    "elevation_gain_m": round(d_gain),
                    "max_ele_m": round(d_max_ele),
                    "naismith_est_hours": round(d_dur_h, 2),
                    "eta_finish": d_finish_dt.strftime("%Y-%m-%dT%H:%M"),
                    "sunset": d_sunset,
                    "daylight_buffer_min": d_buf_min,
                    "required_buffer_min": req_sunset_buf,
                },
                "waypoints": d_wps_out,
                "precip_timeline": d_timeline,
            }
            day_record["_supply"] = supply_day_stats(
                d_wps_out, d_i + 1, d_dur_h, d_dist_km, d_gain, d_loss)
            if d_camp_night is not None:
                day_record["camp_night"] = d_camp_night
            days_out.append(day_record)

        meta_obj: Dict[str, Any] = {
            "mode": "route",
            "multi_day": True,
            "num_days": num_days,
            "camp_split_source": camp_split_source,
            "topology": topology,
            "style": args.style,
            "party": args.party,
            "high_altitude": high_altitude,
            "date": date_str,
            "date_range": [date_str, (target_date + datetime.timedelta(days=num_days - 1)).isoformat()],
            "models": actual_models,
            "pressure_levels": levels,
            "profile_loaded": profile_loaded,
            "coord_check": coord_check,
            "gpx_extensions": gpx_extensions,
        }
        if topology_uncertain:
            meta_obj["topology_uncertain"] = True
        if dem_ele_filled:
            meta_obj["ele_source"] = "dem_fallback"
        if gpx_time_suspect:
            meta_obj["gpx_time_suspect"] = True

        route_summary: Dict[str, Any] = {
            "distance_km": round(cum_m[-1] / 1000.0, 2),
            "elevation_gain_m": round(ele_gain),
            "max_ele_m": round(max_ele),
            "naismith_est_hours": round(cum_hours[-1], 2),
            "camps": [{"label": c["label"], "km": c["km"], "ele_m": c["ele_m"]} for c in camps],
            "eta_finish": days_out[-1]["summary"]["eta_finish"],
            "sunset": days_out[-1]["summary"]["sunset"],
            "daylight_buffer_min": days_out[-1]["summary"]["daylight_buffer_min"],
            "required_buffer_min": req_sunset_buf,
            "finish_deadline": resolve_finish_deadline(
                day_ctx[-1]["finish_dt"].date(), days_out[-1]["summary"]["sunset"], args.latest_finish,
                day_ctx[-1]["finish_dt"], req_sunset_buf),
            "altitude": altitude_info(max_ele, max(c["ele_m"] for c in camps)),
        }
        if gpx_recorded_h is not None:
            route_summary["gpx_recorded_hours"] = gpx_recorded_h
        route_summary["snow_pace"] = snow_pace

        day_bufs = [
            d["summary"]["daylight_buffer_min"]
            for d in days_out
            if d["summary"].get("daylight_buffer_min") is not None
        ]
        all_multi_wps = [w for d in days_out for w in d["waypoints"]]
        max_day_h = max(d["summary"]["naismith_est_hours"] for d in days_out)
        max_day_km = max(d["summary"]["distance_km"] for d in days_out)
        max_day_gain = max(d["summary"]["elevation_gain_m"] for d in days_out)
        supply_plan = build_supply_plan(
            profile, args.style, args.pack_kg,
            [d.pop("_supply") for d in days_out],
            nights=len(camp_nights_all),
            high_altitude=high_altitude,
            party=args.party,
            sweat_type=sweat_type,
            reserve_reasons=reserve_reasons_for(args.party, min(day_bufs) if day_bufs else None,
                                                req_sunset_buf, snow_pace["applied"])
            + (["回程余量不足"] if (route_summary["finish_deadline"] or {}).get("source") == "latest_finish"
               and route_summary["finish_deadline"]["short"] else []),
        )
        refill_days: List[Dict[str, Any]] = []
        eat_all: List[Dict[str, Any]] = []
        for d_i, dctx in enumerate(day_ctx):
            s_idx, e_idx = dctx["s_idx"], dctx["e_idx"]
            base_h0 = cum_hours[s_idx]
            for ws in water_sources:
                if s_idx <= ws["idx"] <= e_idx and "h" not in ws:
                    ws["h"] = cum_hours[ws["idx"]]
                    arr = dctx["start_dt"] + datetime.timedelta(hours=ws["h"] - base_h0)
                    ws["eta"] = "D%d %s" % (d_i + 1, arr.strftime("%H:%M"))
            refill_days.append({"day": d_i + 1, "water_l": supply_plan["days"][d_i]["water_l"],
                                "start_h": base_h0, "end_h": cum_hours[e_idx],
                                "start_km": cum_m[s_idx] / 1000.0, "end_km": cum_m[e_idx] / 1000.0})
            eat_all.extend(build_eat_schedule(
                d_i + 1, dctx["start_dt"], cum_hours[e_idx] - base_h0,
                supply_plan["days"][d_i]["trail_food_kcal"],
                [(cum_hours[w["idx"]] - base_h0, w["label"]) for w in day_wp_lists[d_i]],
                dctx["where_fn"], make_km_fn(cum_hours, cum_m, base_h0)))
        attach_refill(supply_plan, build_refill_plan(refill_days, water_sources,
                                                         supply_plan["totals"]["reserve_water_l"]))
        supply_plan["eat_schedule"] = eat_all
        last = day_ctx[-1]
        trip_card = build_trip_card(
            route_name, args.party, day_ctx[0]["start_dt"], names["start_name"] or day_wp_lists[0][0]["label"],
            pts[0]["lat"], pts[0]["lon"], last["finish_dt"], day_wp_lists[-1][-1]["label"],
            cum_m[-1] / 1000.0, args.alert_buffer_h, None,
            [{"day": str(k + 1), "eta": c["finish_dt"].strftime("%m-%d %H:%M"),
              "end": (camps[k]["label"] if k < len(camps) else "终点")} for k, c in enumerate(day_ctx)],
            latest_finish=args.latest_finish)
        gear_checklist = build_gear_checklist(
            style=args.style,
            party=args.party,
            high_altitude=high_altitude,
            max_ele_m=max_ele,
            past_48h=past_48h,
            windows=all_multi_wps,
            camp_nights=camp_nights_all,
            distance_km=max_day_km,
            elevation_gain_m=max_day_gain,
            est_hours=max_day_h,
            min_daylight_buffer_min=min(day_bufs) if day_bufs else None,
            required_buffer_min=req_sunset_buf,
            supply=supply_plan,
        )
        gear_status = reconcile_gear(gear_checklist, load_inventory(args.profile))

        out_multi: Dict[str, Any] = {
            "meta": meta_obj,
            "safety_override_alerts": all_overrides,
            "single_model_alerts": _collect_single_model(all_multi_wps),
            "route_summary": route_summary,
            "past_48h_ground": past_48h,
            "days": days_out,
            "elevation_profile": elevation_profile(cum_m, sm_eles),
            "supply_plan": supply_plan,
            "trip_card": trip_card,
            "gear_checklist": gear_checklist,
            "gear_status": gear_status,
        }
        if camp_nights_all:
            out_multi["camp_night"] = _pick_worst_camp_night(camp_nights_all)
        return out_multi

    # ------------------------------------------------------------------ #
    # Branch B: Single-day route (preserves Phase 1 4.1 JSON contract)
    # ------------------------------------------------------------------ #
    waypoints_raw, pnr_idx = select_key_waypoints(pts, cum_m, sm_eles, wpts, topology)

    fetch_pts = [(w["lat"], w["lon"], float(w["ele_m"])) for w in waypoints_raw]
    payloads = fetch_forecasts_batch(
        fetch_pts,
        forecast_days=forecast_days,
        models=models_req,
        levels=levels,
        tz=args.tz,
        cache_dir=cache_dir,
        use_cache=use_cache,
    )
    actual_models = present_models(payloads[0], models_req)

    # Past 48h ground condition (use highest waypoint payload); snow slows ETA (spec C2)
    high_wp_i = max(range(len(waypoints_raw)), key=lambda i: waypoints_raw[i]["ele_m"])
    past_48h = compute_past_48h(payloads[high_wp_i], actual_models, date_str, profile, args.party)
    snow_pace = _snow_pace_record(past_48h, not args.no_snow_pace)
    if snow_pace["applied"]:
        cum_hours = [h * snow_pace["multiplier"] for h in cum_hours]

    # Sunset & Daylight buffer
    start_dt = datetime.datetime(target_date.year, target_date.month, target_date.day, start_h, start_m)
    finish_dt = start_dt + datetime.timedelta(hours=cum_hours[-1])
    daily_end = extract_daily_for_date(payloads[-1], actual_models, date_str)
    sunset_str = daily_end.get("sunset")
    daylight_buffer_min: Optional[int] = None
    if sunset_str:
        sunset_dt = datetime.datetime.fromisoformat(sunset_str)
        daylight_buffer_min = int(round((sunset_dt - finish_dt).total_seconds() / 60.0))

    finish_deadline = resolve_finish_deadline(target_date, sunset_str, args.latest_finish, finish_dt, req_sunset_buf)

    # Point of No Return
    pnr_km = round(cum_m[pnr_idx] / 1000.0, 1)
    pnr_eta_dt = start_dt + datetime.timedelta(hours=cum_hours[pnr_idx])
    pnr_obj: Dict[str, Any] = {
        "km": pnr_km,
        "eta": pnr_eta_dt.strftime("%H:%M"),
    }
    if finish_deadline:
        h_, m_ = _parse_hhmm(finish_deadline["arrive_by"])
        arrive_by_dt = datetime.datetime(target_date.year, target_date.month, target_date.day, h_, m_)
        rem_hours = max(0.5, cum_hours[-1] - cum_hours[pnr_idx])
        latest_turn_dt = arrive_by_dt - datetime.timedelta(hours=rem_hours)
        pnr_obj["latest_turnaround"] = latest_turn_dt.strftime("%H:%M")
        pnr_obj["based_on"] = finish_deadline["source"]

    # Evaluate each waypoint over its ETA window
    all_overrides = []
    waypoints_out: List[Dict[str, Any]] = []
    half_dist_km = (cum_m[-1] / 1000.0) / 2.0

    for wp, payload in zip(waypoints_raw, payloads):
        arr_dt = start_dt + datetime.timedelta(hours=cum_hours[wp["idx"]])
        w_start = (arr_dt - datetime.timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        w_end = (arr_dt + datetime.timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        if wp["idx"] == 0:
            w_start = start_dt.replace(minute=0, second=0, microsecond=0)
            w_end = w_start + datetime.timedelta(hours=2)

        ev = evaluate_window(
            payload=payload,
            models=actual_models,
            levels=levels,
            ele_m=float(wp["ele_m"]),
            start_dt=w_start,
            end_dt=w_end,
            profile=profile,
            style=args.style,
            party=args.party,
            high_altitude=high_altitude,
            topology=topology,
            post_midpoint=(wp["km"] > half_dist_km),
            label=wp["label"],
        )
        all_overrides.extend(ev["override_alerts"])
        wp_entry = {
            "label": wp["label"],
            "km": wp["km"],
            "ele_m": wp["ele_m"],
            "eta": arr_dt.strftime("%H:%M"),
            "eta_window": "%s-%s" % (w_start.strftime("%H:%M"), w_end.strftime("%H:%M")),
            "median": ev["median"],
            "worst_case": ev["worst_case"],
            "model_agreement": ev["model_agreement"],
            "flags": ev["flags"],
        }
        if ev.get("low_sample_fields"):
            wp_entry["low_sample_fields"] = ev["low_sample_fields"]
        if ev.get("freezing_level_est_m") is not None:
            wp_entry["freezing_level_est_m"] = ev["freezing_level_est_m"]
        if ev["scenery_info"]:
            wp_entry["scenery_info"] = ev["scenery_info"]
        _copy_ev_extras(ev, wp_entry)
        waypoints_out.append(wp_entry)

    # Camp night (when style == heavy_camp on a single-day/1-night trip)
    camp_night_obj: Optional[Dict[str, Any]] = None
    if args.style == "heavy_camp":
        camp_wp_i = len(waypoints_raw) // 2
        camp_night_obj, camp_alerts = evaluate_camp_night(
            payloads[camp_wp_i],
            actual_models,
            float(waypoints_raw[camp_wp_i]["ele_m"]),
            date_str,
            label=waypoints_raw[camp_wp_i]["label"],
            km=waypoints_raw[camp_wp_i]["km"],
        )
        all_overrides.extend(camp_alerts)

    meta_obj = {
        "mode": "route",
        "topology": topology,
        "style": args.style,
        "party": args.party,
        "high_altitude": high_altitude,
        "date": date_str,
        "models": actual_models,
        "pressure_levels": levels,
        "profile_loaded": profile_loaded,
        "coord_check": coord_check,
        "gpx_extensions": gpx_extensions,
    }
    if topology_uncertain:
        meta_obj["topology_uncertain"] = True
    if dem_ele_filled:
        meta_obj["ele_source"] = "dem_fallback"
    if gpx_time_suspect:
        meta_obj["gpx_time_suspect"] = True

    route_summary = {
        "distance_km": round(cum_m[-1] / 1000.0, 2),
        "elevation_gain_m": round(ele_gain),
        "max_ele_m": round(max_ele),
        "eta_finish": finish_dt.strftime("%Y-%m-%dT%H:%M"),
        "sunset": sunset_str,
        "daylight_buffer_min": daylight_buffer_min,
        "required_buffer_min": req_sunset_buf,
        "point_of_no_return": pnr_obj,
        "naismith_est_hours": round(cum_hours[-1], 2),
        "finish_deadline": finish_deadline,
        "altitude": altitude_info(max_ele, float(waypoints_raw[len(waypoints_raw) // 2]["ele_m"])
                                  if args.style == "heavy_camp" else None),
    }
    if gpx_recorded_h is not None:
        route_summary["gpx_recorded_hours"] = gpx_recorded_h
    route_summary["snow_pace"] = snow_pace

    precip_timeline = precip_timeline_route(
        payloads[high_wp_i], actual_models, date_str, sunset_str,
        make_where_fn(start_dt, cum_hours, cum_m, waypoints_raw),
        waypoints_raw[high_wp_i]["label"], float(waypoints_raw[high_wp_i]["ele_m"]),
    )

    sunrise_str = daily_end.get("sunrise")
    start_before_sr = False
    if sunrise_str:
        sr_dt = datetime.datetime.fromisoformat(sunrise_str)
        start_before_sr = start_dt < (sr_dt - datetime.timedelta(minutes=15))

    ele_loss = sum(max(0.0, sm_eles[i] - sm_eles[i + 1]) for i in range(len(sm_eles) - 1))
    supply_plan = build_supply_plan(
        profile, args.style, args.pack_kg,
        [supply_day_stats(waypoints_out, 1, cum_hours[-1], cum_m[-1] / 1000.0, ele_gain, ele_loss)],
        nights=1 if camp_night_obj is not None else 0,
        high_altitude=high_altitude,
        party=args.party,
        sweat_type=sweat_type,
        reserve_reasons=reserve_reasons_for(args.party, daylight_buffer_min, req_sunset_buf,
                                            snow_pace["applied"], finish_deadline),
    )
    where_fn = make_where_fn(start_dt, cum_hours, cum_m, waypoints_raw)
    for ws in water_sources:
        ws["h"] = cum_hours[ws["idx"]]
        ws["eta"] = (start_dt + datetime.timedelta(hours=ws["h"])).strftime("%H:%M")
    attach_refill(supply_plan, build_refill_plan(
        [{"day": 1, "water_l": supply_plan["days"][0]["water_l"], "start_h": 0.0, "end_h": cum_hours[-1],
          "start_km": 0.0, "end_km": cum_m[-1] / 1000.0}],
        water_sources, supply_plan["totals"]["reserve_water_l"]))
    supply_plan["eat_schedule"] = build_eat_schedule(
        1, start_dt, cum_hours[-1], supply_plan["days"][0]["trail_food_kcal"],
        [(cum_hours[w["idx"]], w["label"]) for w in waypoints_raw], where_fn, make_km_fn(cum_hours, cum_m))
    trip_card = build_trip_card(
        route_name, args.party, start_dt, names["start_name"] or waypoints_raw[0]["label"],
        pts[0]["lat"], pts[0]["lon"],
        finish_dt, waypoints_raw[-1]["label"], cum_m[-1] / 1000.0, args.alert_buffer_h, pnr_obj,
        latest_finish=args.latest_finish)

    gear_checklist = build_gear_checklist(
        style=args.style,
        party=args.party,
        high_altitude=high_altitude,
        max_ele_m=max_ele,
        past_48h=past_48h,
        windows=waypoints_out,
        camp_nights=[camp_night_obj] if camp_night_obj is not None else [],
        distance_km=round(cum_m[-1] / 1000.0, 2),
        elevation_gain_m=round(ele_gain),
        est_hours=round(cum_hours[-1], 2),
        min_daylight_buffer_min=daylight_buffer_min,
        required_buffer_min=req_sunset_buf,
        start_before_sunrise=start_before_sr,
        supply=supply_plan,
    )

    gear_status = reconcile_gear(gear_checklist, load_inventory(args.profile))

    out = {
        "meta": meta_obj,
        "safety_override_alerts": all_overrides,
        "single_model_alerts": _collect_single_model(waypoints_out),
        "route_summary": route_summary,
        "past_48h_ground": past_48h,
        "precip_timeline": precip_timeline,
        "waypoints": waypoints_out,
        "elevation_profile": elevation_profile(cum_m, sm_eles),
        "supply_plan": supply_plan,
        "trip_card": trip_card,
        "gear_checklist": gear_checklist,
        "gear_status": gear_status,
    }
    if camp_night_obj is not None:
        out["camp_night"] = camp_night_obj
    return out


# --------------------------------------------------------------------------- #
# Subcommand: calibrate (Cold-start init & post-hike profile self-calibration)
# --------------------------------------------------------------------------- #
def run_calibrate(args: argparse.Namespace) -> Dict[str, Any]:
    if args.init:
        created = init_profile_file(args.profile)
        return {
            "mode": "calibrate",
            "action": "init_profile",
            "profile_path": created,
            "params": dict(DEFAULT_PROFILE),
        }

    profile, profile_loaded = load_profile(args.profile)
    updates: Dict[str, float] = {}
    out: Dict[str, Any] = {
        "mode": "calibrate",
        "profile_path": args.profile,
        "profile_loaded": profile_loaded,
        "previous_params": dict(profile),
    }

    if args.gpx:
        pts, _ = parse_gpx(args.gpx)
        if args.coord == "gcj02":
            for p in pts:
                p["lat"], p["lon"] = gcj2wgs(p["lat"], p["lon"])
        fill_missing_elevations(pts, cache_dir=args.cache_dir, use_cache=not args.no_cache)
        cum_m = compute_cumulative_dist(pts)
        raw_eles = [float(p["ele"]) for p in pts]
        sm_eles = smooth_elevations_by_distance(raw_eles, cum_m, window_m=70.0)
        ele_gain = sum(max(0.0, sm_eles[i + 1] - sm_eles[i]) for i in range(len(sm_eles) - 1))
        max_ele = max(sm_eles)
        high_alt = max_ele > 3500.0

        style_mult = {"day_light": 1.0, "multi_hut": 1.15, "heavy_camp": 1.25}[args.style]
        party_mult = {"group": 1.0, "solo": 1.0, "beginner": 1.3}[args.party]
        alt_mult = (1.15 + 0.1 * max(0.0, (max_ele - 3500.0) / 500.0)) if high_alt else 1.0
        base_hours = compute_naismith_cum_hours(cum_m, sm_eles, style_mult * party_mult * alt_mult)[-1]

        actual_h = args.actual_hours
        if actual_h is None:
            gpx_times = [p["time"] for p in pts if p["time"] is not None]
            if len(gpx_times) >= 2:
                actual_h = (gpx_times[-1] - gpx_times[0]).total_seconds() / 3600.0
        if actual_h is None or actual_h <= 0:
            raise RuntimeError("Provide --actual-hours or a GPX with valid timestamps for calibration.")

        observed_pace = actual_h / max(0.1, base_hours)
        alpha = max(0.05, min(1.0, args.alpha))
        if profile_loaded:
            blended = (1.0 - alpha) * profile["pace_factor"] + alpha * observed_pace
        else:
            blended = observed_pace
        recommended_pace = max(0.5, min(2.5, round(blended, 3)))
        updates["pace_factor"] = recommended_pace

        out["gpx_calibration"] = {
            "distance_km": round(cum_m[-1] / 1000.0, 2),
            "elevation_gain_m": round(ele_gain),
            "base_naismith_hours": round(base_hours, 2),
            "actual_hours": round(actual_h, 2),
            "observed_pace_factor": round(observed_pace, 3),
            "alpha": alpha,
            "recommended_pace_factor": recommended_pace,
        }

    if args.min_comfort_c is not None:
        updates["min_comfort_apparent_c"] = args.min_comfort_c
    if args.max_gust_ms is not None:
        updates["max_gust_ms"] = args.max_gust_ms
    if args.sunset_buffer_min is not None:
        updates["sunset_buffer_min"] = args.sunset_buffer_min
    if args.mud_precip_mm is not None:
        updates["mud_precip_48h_mm"] = args.mud_precip_mm
    if args.body_weight_kg is not None:
        if not (25.0 <= args.body_weight_kg <= 200.0):
            raise RuntimeError("--body-weight-kg must be between 25 and 200.")
        updates["body_weight_kg"] = args.body_weight_kg
    alpha_s = max(0.05, min(1.0, args.alpha))
    supply_cal: Dict[str, Any] = {}
    for key, direct, planned, used in (
        ("water_factor", args.water_factor, args.water_planned_l, args.water_used_l),
        ("food_factor", args.food_factor, args.food_planned_g, args.food_used_g),
    ):
        if direct is not None:
            updates[key] = max(0.5, min(2.0, direct))
        elif planned is not None and used is not None:
            if planned <= 0 or used < 0:
                raise RuntimeError("Planned supply must be > 0 and used supply >= 0.")
            # Start from the factor the plan used (sweat-type initial value while uncalibrated)
            old = (resolve_water_factor(profile, load_sweat_type(args.profile))[0]
                   if key == "water_factor" else float(profile.get(key) or 1.0))
            observed = old * used / planned
            new = max(0.5, min(2.0, (1.0 - alpha_s) * old + alpha_s * observed))
            updates[key] = new
            supply_cal[key] = {"previous": old, "observed": round(observed, 2),
                               "alpha": alpha_s, "recommended": round(new, 2)}
        elif planned is not None or used is not None:
            raise RuntimeError("Give both planned and used amounts to calibrate %s." % key)
    if supply_cal:
        out["supply_calibration"] = supply_cal

    out["proposed_updates"] = updates
    if args.apply:
        if not updates:
            raise RuntimeError("No parameter updates specified to apply.")
        if not os.path.isfile(args.profile):
            init_profile_file(args.profile)
        new_params = save_profile_params(args.profile, updates)
        out["applied"] = True
        out["updated_params"] = new_params
    else:
        out["applied"] = False
    return out


# --------------------------------------------------------------------------- #
# Subcommand: spot
# --------------------------------------------------------------------------- #
def _risk_level_from_day(override_alerts: List[str], flags: List[str]) -> str:
    if override_alerts:
        return "NO-GO"
    caution_flags = {
        "HIGH_WIND",
        "HIGH_WIND_FOR_HEAVY_PACK",
        "HYPOTHERMIA_WET_COLD",
        "COLD_BELOW_COMFORT",
        "ICE_RISK",
        "WHITEOUT_POSSIBLE",
        "LOW_VISIBILITY",
        "MODERATE_PRECIP",
        "SNOWFALL",
        "CONVECTIVE_WATCH",
        "LOW_MODEL_AGREEMENT",
        "LOW_VISIBILITY_SINGLE_MODEL",
        "CONVECTIVE_SINGLE_MODEL",
        "FREEZING_PRECIP",
        "HEAT_STRESS",
    }
    if any(f in caution_flags for f in flags):
        return "CAUTION"
    return "GO"


def run_spot(args: argparse.Namespace) -> Dict[str, Any]:
    date_str = args.date or _today().isoformat()
    days_n = max(1, min(14, args.days))
    start_date, forecast_days = validate_forecast_dates(date_str, num_days=days_n)

    profile, profile_loaded = load_profile(args.profile)
    sweat_type = load_sweat_type(args.profile)
    models_req = [m.strip() for m in args.models.split(",") if m.strip()]
    use_cache = not args.no_cache
    cache_dir = args.cache_dir

    ele_source = "user"
    if args.elev is not None:
        ele_m = float(args.elev)
    else:
        ele_m = fetch_dem_elevations([(args.lat, args.lon)], cache_dir=cache_dir, use_cache=use_cache)[0]
        ele_source = "dem_fallback"

    high_altitude = ele_m > 3500.0
    levels = pressure_levels_for_ele(ele_m)

    payloads = fetch_forecasts_batch(
        [(args.lat, args.lon, ele_m)],
        forecast_days=forecast_days,
        models=models_req,
        levels=levels,
        tz=args.tz,
        cache_dir=cache_dir,
        use_cache=use_cache,
    )
    payload = payloads[0]
    actual_models = present_models(payload, models_req)

    past_48h = compute_past_48h(payload, actual_models, date_str, profile, args.party)

    all_overrides: List[str] = []
    days_out: List[Dict[str, Any]] = []

    segment_specs = [
        ("morning", 6, 12, "上午"),
        ("afternoon", 12, 18, "午后"),
        ("night", 18, 29, "夜间"),  # 18:00 to next-day 05:00
    ]

    agree_rank = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    rank_agree = {0: "HIGH", 1: "MEDIUM", 2: "LOW"}

    for offset in range(days_n):
        d = start_date + datetime.timedelta(days=offset)
        ds = d.isoformat()
        daily_info = extract_daily_for_date(payload, actual_models, ds)

        day_overrides: List[str] = []
        day_flags: List[str] = []
        day_scenery: List[str] = []
        worst_agree = 0
        segments_out: Dict[str, Any] = {}

        for seg_key, h1, h2, seg_cn in segment_specs:
            sdt = datetime.datetime(d.year, d.month, d.day, 0, 0) + datetime.timedelta(hours=h1)
            edt = datetime.datetime(d.year, d.month, d.day, 0, 0) + datetime.timedelta(hours=h2)
            # Clamp night end if it runs past last available timestamp
            hourly_times = payload.get("hourly", {}).get("time", [])
            if hourly_times:
                last_avail = datetime.datetime.fromisoformat(hourly_times[-1])
                if edt > last_avail:
                    edt = last_avail

            ev = evaluate_window(
                payload=payload,
                models=actual_models,
                levels=levels,
                ele_m=ele_m,
                start_dt=sdt,
                end_dt=edt,
                profile=profile,
                style=args.style,
                party=args.party,
                high_altitude=high_altitude,
                label="%s %s" % (ds, seg_cn),
            )
            worst_agree = max(worst_agree, agree_rank[ev["model_agreement"]])
            # For day_light, night alerts are informational unless style == heavy_camp
            if seg_key != "night" or args.style == "heavy_camp":
                day_overrides.extend(ev["override_alerts"])
                day_flags.extend(ev["flags"])
            for sc in ev["scenery_info"]:
                if sc not in day_scenery:
                    day_scenery.append(sc)

            seg_obj: Dict[str, Any] = {
                "window": "%s-%s" % (sdt.strftime("%H:%M"), edt.strftime("%H:%M")),
                "median": ev["median"],
                "worst_case": ev["worst_case"],
                "model_agreement": ev["model_agreement"],
                "flags": ev["flags"],
            }
            if ev.get("low_sample_fields"):
                seg_obj["low_sample_fields"] = ev["low_sample_fields"]
            if ev["scenery_info"]:
                seg_obj["scenery_info"] = ev["scenery_info"]
            _copy_ev_extras(ev, seg_obj)
            seg_obj["precip"] = precip_summary_spot(payload, actual_models, sdt, edt)
            segments_out[seg_key] = seg_obj

        all_overrides.extend(day_overrides)
        day_entry: Dict[str, Any] = {
            "date": ds,
            "sunrise": daily_info.get("sunrise"),
            "sunset": daily_info.get("sunset"),
            "risk_level": _risk_level_from_day(day_overrides, day_flags),
            "model_agreement": rank_agree[worst_agree],
            "safety_override_alerts": day_overrides,
            "segments": segments_out,
            "scenery_info": day_scenery,
        }
        if args.hours is not None:
            # Each date is an alternative, not a consecutive trip day: one plan per date
            day_entry["supply_plan"] = build_supply_plan(
                profile, args.style, args.pack_kg,
                [supply_day_stats([segments_out["morning"], segments_out["afternoon"]], 1, args.hours)],
                nights=0,
                high_altitude=high_altitude,
                party=args.party,
                sweat_type=sweat_type,
                reserve_reasons=reserve_reasons_for(args.party, None, None, False),
            )
        days_out.append(day_entry)

    end_date_str = (start_date + datetime.timedelta(days=days_n - 1)).isoformat()
    meta_obj: Dict[str, Any] = {
        "mode": "spot",
        "name": args.name or "未命名山峰",
        "lat": round(args.lat, 5),
        "lon": round(args.lon, 5),
        "ele_m": round(ele_m),
        "ele_source": ele_source,
        "altitude": altitude_info(ele_m),
        "style": args.style,
        "party": args.party,
        "high_altitude": high_altitude,
        "date_range": [date_str, end_date_str],
        "models": actual_models,
        "pressure_levels": levels,
        "profile_loaded": profile_loaded,
    }

    spot_windows: List[Dict[str, Any]] = []
    for d in days_out:
        spot_windows.append(d["segments"]["morning"])
        spot_windows.append(d["segments"]["afternoon"])
        if args.style == "heavy_camp":
            spot_windows.append(d["segments"]["night"])

    spot_supply: Optional[Dict[str, Any]] = None
    if args.hours is not None:
        spot_supply = max((d["supply_plan"] for d in days_out), key=lambda s: s["max_day_water_l"])
    gear_checklist = build_gear_checklist(
        style=args.style,
        party=args.party,
        high_altitude=high_altitude,
        max_ele_m=ele_m,
        past_48h=past_48h,
        windows=spot_windows,
        camp_nights=[],
        required_buffer_min=int(round(profile["sunset_buffer_min"])) + (30 if args.party == "solo" else 0),
        supply=spot_supply,
    )

    return {
        "meta": meta_obj,
        "safety_override_alerts": all_overrides,
        "single_model_alerts": _collect_single_model(
            [dict(seg, label="%s %s" % (d["date"], {"morning": "上午", "afternoon": "午后", "night": "夜间"}[k]))
             for d in days_out for k, seg in d["segments"].items()]
        ),
        "past_48h_ground": past_48h,
        "days": days_out,
        "gear_checklist": gear_checklist,
        "gear_status": reconcile_gear(gear_checklist, load_inventory(args.profile)),
    }


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _add_common_args(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--date", default=None, help="目标/起始日期 YYYY-MM-DD")
    sp.add_argument(
        "--style",
        default="day_light",
        choices=["day_light", "multi_hut", "heavy_camp"],
        help="负重与住宿类型（默认 day_light）",
    )
    sp.add_argument(
        "--party",
        default="group",
        choices=["solo", "group", "beginner"],
        help="队伍构成（默认 group）",
    )
    sp.add_argument(
        "--models",
        default=",".join(DEFAULT_MODELS),
        help="Open-Meteo 模型列表，逗号分隔",
    )
    sp.add_argument(
        "--profile",
        default=os.path.join(DEFAULT_CONFIG_DIR, "profile.md"),
        help="个人画像文件路径",
    )
    sp.add_argument(
        "--cache-dir",
        default=os.path.join(DEFAULT_CONFIG_DIR, "cache"),
        help="本地缓存目录（TTL 2 小时）",
    )
    sp.add_argument("--no-cache", action="store_true", help="跳过本地缓存读取")
    sp.add_argument("--pack-kg", type=float, default=None,
                    help="本次背包总重 kg（含水食）；省略时按 style 默认 6 / 9 / 15 kg")
    sp.add_argument("--tz", default="auto", help="时区（默认 auto）")
    sp.add_argument("--compact", action="store_true", help="输出单行紧凑 JSON")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="hiking-weather-check v1 确定性计算引擎（支持 route / spot 双模式）"
    )
    sub = p.add_subparsers(dest="command", required=True)

    # route
    pr = sub.add_parser("route", help="GPX 轨迹风险与时空节点评估（支持单日与多日营地拆分）")
    pr.add_argument("gpx", help="GPX 文件路径")
    pr.add_argument("--start-time", default="07:30", help="每日计划出发时刻 HH:MM（默认 07:30）")
    pr.add_argument(
        "--coord",
        default="auto",
        choices=["auto", "wgs84", "gcj02"],
        help="坐标系模式：auto（默认按 WGS-84 读并用 DEM 检测，不自动纠偏）/ wgs84 / gcj02",
    )
    pr.add_argument("--pace", type=float, default=None, help="覆盖个人画像配速系数")
    pr.add_argument(
        "--use-gpx-time",
        action="store_true",
        help="若 GPX 自带时间戳，按原实测耗时比例缩放 ETA",
    )
    pr.add_argument(
        "--no-snow-pace",
        action="store_true",
        help="关闭积雪配速修正（默认按前 48h 降雪分档放慢 ETA）",
    )
    pr.add_argument(
        "--camps",
        default=None,
        help="多日营地切分点（逗号分隔的里程 km 或 GPX <wpt> 营地名，优先级最高）",
    )
    pr.add_argument(
        "--days",
        type=int,
        default=None,
        help="显式指定多日行程天数（无 --camps 且无营地 <wpt> 时按天数均分工时切分）",
    )
    pr.add_argument("--name", default=None,
                    help="线路名（写进报备卡；省略时取 GPX 内的轨迹名或文件名）")
    pr.add_argument(
        "--water-sources",
        default=None,
        help="用户确认的途中水源：逗号分隔的里程 km 或 GPX <wpt> 名称（标为已确认）",
    )
    pr.add_argument("--latest-finish", default=None,
                    help="回程交通截止 HH:MM（如末班车）；和日落取更紧的那个算余量与最晚折返（多日只看最后一天）")
    pr.add_argument("--alert-buffer-h", type=float, default=ALERT_BUFFER_H,
                    help="报备卡报警时间 = 预计下山 + 该缓冲小时（默认 2）")
    pr.add_argument(
        "--max-day-hours",
        type=float,
        default=8.0,
        help="自动按工时切分多日行程时的单日工时上限（小时，默认 8.0）",
    )
    _add_common_args(pr)

    # spot
    ps = sub.add_parser("spot", help="单点多日窗口期对比（按上午/午后/夜间分段）")
    ps.add_argument("--lat", type=float, required=True, help="纬度")
    ps.add_argument("--lon", type=float, required=True, help="经度")
    ps.add_argument("--elev", type=float, default=None, help="山顶/最高点海拔(m)，省略则用 DEM 兜底")
    ps.add_argument("--days", type=int, default=3, help="对比天数（默认 3）")
    ps.add_argument("--name", default=None, help="山峰或地点名称")
    ps.add_argument("--hours", type=float, default=None,
                    help="计划行进小时数；给出时按日期分别估算饮水与路粮（days[].supply_plan）")
    _add_common_args(ps)

    # calibrate
    pc = sub.add_parser("calibrate", help="冷启动初始化个人画像，或按实测轨迹行后自校准硬参数")
    pc.add_argument("--init", action="store_true", help="从模板初始化 profile.md（已有时不覆盖）")
    pc.add_argument("--gpx", default=None, help="实测或计划 GPX 文件路径")
    pc.add_argument("--actual-hours", type=float, default=None, help="本次实测总耗时（小时；省略则从 GPX 时间戳计算）")
    pc.add_argument("--alpha", type=float, default=0.5, help="指数平滑权重（默认 0.5）")
    pc.add_argument("--coord", default="wgs84", choices=["wgs84", "gcj02"], help="坐标系（默认 wgs84）")
    pc.add_argument("--min-comfort-c", type=float, default=None, help="更新最低舒适体感温（°C）")
    pc.add_argument("--max-gust-ms", type=float, default=None, help="更新个人耐受最大阵风（m/s）")
    pc.add_argument("--sunset-buffer-min", type=float, default=None, help="更新日落安全缓冲（分钟）")
    pc.add_argument("--mud-precip-mm", type=float, default=None, help="更新泥泞雨量红线（mm）")
    pc.add_argument("--body-weight-kg", type=float, default=None, help="更新体重（kg，用于饮水与路粮估算）")
    pc.add_argument("--water-factor", type=float, default=None, help="直接设定饮水倍率（0.5–2.0）")
    pc.add_argument("--food-factor", type=float, default=None, help="直接设定路粮倍率（0.5–2.0）")
    pc.add_argument("--water-planned-l", type=float, default=None,
                    help="上次简报估算的饮水量 L（supply_plan.days[].water_l 之和，不含余量）")
    pc.add_argument("--water-used-l", type=float, default=None, help="实际喝掉的水 L（不含剩下的）")
    pc.add_argument("--food-planned-g", type=float, default=None,
                    help="上次简报估算的路粮 g（supply_plan.days[].trail_food_g 之和）")
    pc.add_argument("--food-used-g", type=float, default=None, help="实际吃掉的路粮 g")
    pc.add_argument("--apply", action="store_true", help="将计算出的更新安全写回 profile.md 顶部 JSON 块")
    _add_common_args(pc)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "route":
            result = run_route(args)
        elif args.command == "spot":
            result = run_spot(args)
        elif args.command == "calibrate":
            result = run_calibrate(args)
        else:
            raise RuntimeError("Unknown subcommand: %s" % args.command)
    except Exception as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 1

    if args.compact:
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
