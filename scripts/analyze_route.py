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
}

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
    return os.path.join(cache_dir, digest + ".json")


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
        os.makedirs(cache_dir, exist_ok=True)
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

    # All points missing <ele>: fetch up to 90 points from DEM and interpolate
    sample_n = min(90, len(pts))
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
        if not nm or _DIRECTION_WPT_RE.match(nm):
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
    # Grid quantization: 0.05 deg (~5 km), 50 m elevation, today's date
    glat = round(lat / 0.05) * 0.05
    glon = round(lon / 0.05) * 0.05
    gele = int(round(ele_m / 50.0) * 50)
    today_s = datetime.date.today().isoformat()
    return "fc:%s:%.2f:%.2f:%d:d%d:%s:%s:%s" % (
        today_s,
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

    return {
        "precip_mm": precip_mm,
        "snowfall_cm": snowfall_cm,
        "min_temp_c": min_temp_c,
        "surface_flags": surface_flags,
    }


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

    worst_apparent: Optional[float] = None
    worst_gust: Optional[float] = None
    worst_upper_wind: Optional[float] = None
    worst_wmo = 0
    worst_cape = 0.0
    worst_vis: Optional[float] = None
    worst_precip_hr = 0.0
    worst_freezing_m: Optional[float] = None
    freezing_fallback_used = False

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
    prefix = ("%s: " % label) if label else ""

    # 1. Hard Safety Floor: Thunderstorm
    if worst_wmo >= 95:
        flags.append("THUNDER_RISK")
        override_alerts.append("%s预报雷暴（WMO %d）——致命红线，禁止上山/立即下撤。" % (prefix, worst_wmo))
    elif worst_cape >= 800.0 and worst_precip_hr >= 0.5:
        flags.append("THUNDER_RISK")
        override_alerts.append(
            "%s高雷暴位能（CAPE %.0f J/kg 且降水 %.1f mm/h）——强对流致命红线。"
            % (prefix, worst_cape, worst_precip_hr)
        )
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

    # 4. Visibility & Whiteout
    if worst_vis is not None:
        if worst_vis < 200.0:
            flags.append("LOW_VISIBILITY")
            override_alerts.append("%s能见度低于 200 m（%.0f m）——导航失效红线。" % (prefix, worst_vis))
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

    median_obj = {
        "temp_c": round(statistics.median(med_temps), 1) if med_temps else None,
        "apparent_c": round(min(med_apparents), 1) if med_apparents else None,
        "gust_ms": round(max(med_gusts), 1) if med_gusts else None,
        "precip_mm": round(med_precip_total, 1),
        "low_cloud_pct": round(max(med_low_clouds)) if med_low_clouds else None,
    }
    worst_obj = {
        "apparent_c": round(worst_apparent, 1) if worst_apparent is not None else None,
        "gust_ms": round(worst_gust, 1) if worst_gust is not None else None,
        "precip_mm": round(worst_precip_total, 1),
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
    if low_sample_fields:
        res["low_sample_fields"] = low_sample_fields
    if freezing_fallback_used and worst_freezing_m is not None:
        res["freezing_level_est_m"] = round(worst_freezing_m)
    return res


def evaluate_camp_night(
    payload: Dict[str, Any],
    models: List[str],
    ele_m: float,
    date_str: str,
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

    if not idxs:
        return {
            "ele_m": round(ele_m),
            "min_temp_c": None,
            "worst_gust_ms": None,
            "total_snowfall_cm": None,
        }, []

    temps = []
    gusts = []
    snow_totals = []
    for m in models:
        s_sum = 0.0
        s_any = False
        for i in idxs:
            tv = _series_val(hourly, "temperature_2m", m, i)
            if tv is not None:
                temps.append(tv)
            gv = _series_val(hourly, "wind_gusts_10m", m, i)
            if gv is not None:
                gusts.append(gv)
            sv = _series_val(hourly, "snowfall", m, i)
            if sv is not None:
                s_sum += sv
                s_any = True
        if s_any:
            snow_totals.append(s_sum)

    min_t = round(min(temps), 1) if temps else None
    max_g = round(max(gusts), 1) if gusts else None
    max_snow = round(max(snow_totals), 1) if snow_totals else 0.0

    alerts: List[str] = []
    if min_t is not None and min_t <= -15.0:
        alerts.append("营地夜间极端低温 %.1f°C —— 重装露营防失温红线。" % min_t)
    if max_g is not None and max_g >= 15.0:
        alerts.append("营地夜间极端阵风 %.1f m/s —— 帐篷抗风红线。" % max_g)
    if max_snow >= 10.0:
        alerts.append("营地夜间大雪 %.1f cm —— 帐篷积雪压塌与次日路迹掩埋风险。" % max_snow)

    return {
        "ele_m": round(ele_m),
        "min_temp_c": min_t,
        "worst_gust_ms": max_g,
        "total_snowfall_cm": max_snow,
    }, alerts


# --------------------------------------------------------------------------- #
# Date Validation
# --------------------------------------------------------------------------- #
def validate_forecast_dates(start_date_str: str, num_days: int = 1) -> Tuple[datetime.date, int]:
    """Validate requested date(s) against Open-Meteo allowed range; return (start_date, forecast_days)."""
    try:
        start_d = datetime.date.fromisoformat(start_date_str.strip())
    except ValueError:
        raise RuntimeError("Invalid --date format (expected YYYY-MM-DD): %s" % start_date_str)

    today = datetime.date.today()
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
def run_route(args: argparse.Namespace) -> Dict[str, Any]:
    date_str = args.date or (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    extra_days = 2 if args.style == "heavy_camp" else 1
    target_date, forecast_days = validate_forecast_dates(date_str, num_days=extra_days)
    start_h, start_m = _parse_hhmm(args.start_time)

    profile, profile_loaded = load_profile(args.profile)
    models_req = [m.strip() for m in args.models.split(",") if m.strip()]
    use_cache = not args.no_cache
    cache_dir = args.cache_dir

    # 1. Parse GPX
    pts, wpts = parse_gpx(args.gpx)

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
        if 0.15 <= dur_h <= 72.0:
            gpx_recorded_h = round(dur_h, 2)
            if args.use_gpx_time and pts[0]["time"] is not None and pts[-1]["time"] is not None:
                # Scale ETA timeline proportionally to recorded GPX timestamps
                scale = (dur_h * pace_factor * style_mult * party_mult) / max(0.01, dur_h)
                t0 = pts[0]["time"]
                cum_hours = [
                    ((p["time"] - t0).total_seconds() / 3600.0) * scale
                    if p["time"] is not None else cum_hours[i]
                    for i, p in enumerate(pts)
                ]

    # 6. Select 5-8 key waypoints
    waypoints_raw, pnr_idx = select_key_waypoints(pts, cum_m, sm_eles, wpts, topology)

    # 7. Batch fetch Open-Meteo for all waypoints in a single HTTP GET
    levels = pressure_levels_for_ele(max_ele)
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

    # 8. Sunset & Daylight buffer
    start_dt = datetime.datetime(target_date.year, target_date.month, target_date.day, start_h, start_m)
    finish_dt = start_dt + datetime.timedelta(hours=cum_hours[-1])
    daily_end = extract_daily_for_date(payloads[-1], actual_models, date_str)
    sunset_str = daily_end.get("sunset")
    daylight_buffer_min: Optional[int] = None
    if sunset_str:
        sunset_dt = datetime.datetime.fromisoformat(sunset_str)
        daylight_buffer_min = int(round((sunset_dt - finish_dt).total_seconds() / 60.0))

    req_sunset_buf = int(round(profile["sunset_buffer_min"])) + (30 if args.party == "solo" else 0)

    # Point of No Return
    pnr_km = round(cum_m[pnr_idx] / 1000.0, 1)
    pnr_eta_dt = start_dt + datetime.timedelta(hours=cum_hours[pnr_idx])
    pnr_obj: Dict[str, Any] = {
        "km": pnr_km,
        "eta": pnr_eta_dt.strftime("%H:%M"),
    }
    if sunset_str:
        sunset_dt = datetime.datetime.fromisoformat(sunset_str)
        rem_hours = max(0.5, cum_hours[-1] - cum_hours[pnr_idx])
        latest_turn_dt = sunset_dt - datetime.timedelta(hours=rem_hours, minutes=req_sunset_buf)
        pnr_obj["latest_turnaround"] = latest_turn_dt.strftime("%H:%M")

    # 9. Past 48h ground condition (use highest waypoint payload)
    high_wp_i = max(range(len(waypoints_raw)), key=lambda i: waypoints_raw[i]["ele_m"])
    past_48h = compute_past_48h(payloads[high_wp_i], actual_models, date_str, profile, args.party)

    # 10. Evaluate each waypoint over its ETA window
    all_overrides: List[str] = []
    waypoints_out: List[Dict[str, Any]] = []
    half_dist_km = (cum_m[-1] / 1000.0) / 2.0

    for wp, payload in zip(waypoints_raw, payloads):
        arr_dt = start_dt + datetime.timedelta(hours=cum_hours[wp["idx"]])
        # Align ETA window to whole hours around arrival (+/- 1 hour)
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
        wp_entry: Dict[str, Any] = {
            "label": wp["label"],
            "km": wp["km"],
            "ele_m": wp["ele_m"],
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
        waypoints_out.append(wp_entry)

    # 11. Camp night (when style == heavy_camp)
    camp_night_obj: Optional[Dict[str, Any]] = None
    if args.style == "heavy_camp":
        camp_wp_i = len(waypoints_raw) // 2
        camp_night_obj, camp_alerts = evaluate_camp_night(
            payloads[camp_wp_i],
            actual_models,
            float(waypoints_raw[camp_wp_i]["ele_m"]),
            date_str,
        )
        all_overrides.extend(camp_alerts)

    # Assemble JSON strictly matching design_v1.md 4.1 contract
    meta_obj: Dict[str, Any] = {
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
    }
    if topology_uncertain:
        meta_obj["topology_uncertain"] = True
    if dem_ele_filled:
        meta_obj["ele_source"] = "dem_fallback"

    route_summary: Dict[str, Any] = {
        "distance_km": round(cum_m[-1] / 1000.0, 2),
        "elevation_gain_m": round(ele_gain),
        "max_ele_m": round(max_ele),
        "eta_finish": finish_dt.strftime("%Y-%m-%dT%H:%M"),
        "sunset": sunset_str,
        "daylight_buffer_min": daylight_buffer_min,
        "required_buffer_min": req_sunset_buf,
        "point_of_no_return": pnr_obj,
    }
    if gpx_recorded_h is not None:
        route_summary["gpx_recorded_hours"] = gpx_recorded_h
        route_summary["naismith_est_hours"] = round(cum_hours[-1], 2)

    out: Dict[str, Any] = {
        "meta": meta_obj,
        "safety_override_alerts": all_overrides,
        "route_summary": route_summary,
        "past_48h_ground": past_48h,
        "waypoints": waypoints_out,
    }
    if camp_night_obj is not None:
        out["camp_night"] = camp_night_obj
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
    }
    if any(f in caution_flags for f in flags):
        return "CAUTION"
    return "GO"


def run_spot(args: argparse.Namespace) -> Dict[str, Any]:
    date_str = args.date or datetime.date.today().isoformat()
    days_n = max(1, min(14, args.days))
    start_date, forecast_days = validate_forecast_dates(date_str, num_days=days_n)

    profile, profile_loaded = load_profile(args.profile)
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
            segments_out[seg_key] = seg_obj

        all_overrides.extend(day_overrides)
        days_out.append({
            "date": ds,
            "sunrise": daily_info.get("sunrise"),
            "sunset": daily_info.get("sunset"),
            "risk_level": _risk_level_from_day(day_overrides, day_flags),
            "model_agreement": rank_agree[worst_agree],
            "safety_override_alerts": day_overrides,
            "segments": segments_out,
            "scenery_info": day_scenery,
        })

    end_date_str = (start_date + datetime.timedelta(days=days_n - 1)).isoformat()
    meta_obj: Dict[str, Any] = {
        "mode": "spot",
        "name": args.name or "未命名山峰",
        "lat": round(args.lat, 5),
        "lon": round(args.lon, 5),
        "ele_m": round(ele_m),
        "ele_source": ele_source,
        "style": args.style,
        "party": args.party,
        "high_altitude": high_altitude,
        "date_range": [date_str, end_date_str],
        "models": actual_models,
        "pressure_levels": levels,
        "profile_loaded": profile_loaded,
    }

    return {
        "meta": meta_obj,
        "safety_override_alerts": all_overrides,
        "past_48h_ground": past_48h,
        "days": days_out,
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
    sp.add_argument("--tz", default="auto", help="时区（默认 auto）")
    sp.add_argument("--compact", action="store_true", help="输出单行紧凑 JSON")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="hiking-weather-check v1 确定性计算引擎（支持 route / spot 双模式）"
    )
    sub = p.add_subparsers(dest="command", required=True)

    # route
    pr = sub.add_parser("route", help="GPX 轨迹风险与时空节点评估")
    pr.add_argument("gpx", help="GPX 文件路径")
    pr.add_argument("--start-time", default="07:30", help="计划出发时刻 HH:MM（默认 07:30）")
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
    _add_common_args(pr)

    # spot
    ps = sub.add_parser("spot", help="单点多日窗口期对比（按上午/午后/夜间分段）")
    ps.add_argument("--lat", type=float, required=True, help="纬度")
    ps.add_argument("--lon", type=float, required=True, help="经度")
    ps.add_argument("--elev", type=float, default=None, help="山顶/最高点海拔(m)，省略则用 DEM 兜底")
    ps.add_argument("--days", type=int, default=3, help="对比天数（默认 3）")
    ps.add_argument("--name", default=None, help="山峰或地点名称")
    _add_common_args(ps)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "route":
            result = run_route(args)
        elif args.command == "spot":
            result = run_spot(args)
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
