# hiking-weather-check

English | [简体中文](README.zh-CN.md)

**An Agent Skill for hiking weather risk and gear checks.** Give your AI agent a GPX track (or a peak) and a date. It pulls four Open-Meteo forecast models and returns a `GO / CAUTION / NO-GO` verdict, hour-by-hour precipitation, a latest turnaround time, water and food amounts sized to your body weight, where to refill and when to eat, and a gear check against your own inventory, rendered as a phone-friendly or A4 PDF brief. Solo hikers also get a trip card to forward to someone at home.

Works with Claude Code, Codex, Cursor and other agents that support the [Agent Skills](https://agentskills.io) standard.

> Most mountain accidents don't happen because the forecast was wrong. They happen because a city forecast was used to plan a ridge.

> **Language note:** the skill's prompts, report text and script output are in Simplified Chinese. The agent can translate the brief for you, but field values and the PDF layout are Chinese.

---

## Install

Send this sentence to your AI agent:

```text
Please install this skill: https://github.com/shadowxx789/hiking-weather-check — follow INSTALL.md in the repo.
```

The agent clones the repo, runs the self-checks and checks your environment. The steps are in [`INSTALL.md`](INSTALL.md). To update later, ask it to "update hiking-weather-check".

---

## How it works

1. Send the agent a GPX track (or a peak name + elevation) and the trip date. If you leave out the date, the agent asks for it instead of guessing. Mention anything that limits the day, such as "solo", "there's a spring at the col" or "the last bus leaves at 16:30"; the agent passes it to the script.
2. The agent runs `scripts/analyze_route.py`, which fetches the four models and computes everything the verdict depends on.
3. Before rendering, the agent asks which layout you want: **mobile**, **A4 print**, or both. Your choice is reused for the rest of the conversation and can be saved in `profile.md`.
4. You get a four-line summary in chat (verdict, latest turnaround, one line on precipitation, how much water and food to carry) plus the PDF. Solo hikes also get a plain-text trip card to forward to someone staying behind.
5. After the hike, send the agent your recorded track or actual time, and how much you actually drank and ate. It recalibrates your pace and your water / food factors.

---

## Features

1. **Computation is separate from judgement.** Track smoothing (70 m distance window), DEM-based coordinate check, topology detection (`out_and_back` / `loop` / `traverse`), 5–8 key waypoints, Naismith ETA with a steep-descent correction, four-model median / worst case / spread, hard safety alerts, the precipitation timeline and the gear check are all computed deterministically by `scripts/analyze_route.py`. The agent only writes the conclusions, taking your preferences into account.
2. **No third-party dependencies.** The computation is pure Python 3.9+ standard library: no `pip install`, no API key. PDF rendering uses a locally installed Chrome/Chromium and falls back to Markdown without one.
3. **Four models plus upper air.** One HTTP GET fetches `ecmwf_ifs025`, `gfs_seamless`, `icon_seamless` and `cma_grapes_global`, adds `850hPa` / `700hPa` / `600hPa` wind and temperature based on the route's highest point, and includes `past_days=2` to judge ice, snow cover and mud.
4. **Precipitation broken down by model.** Each hour lists every model's amount, probability, snowfall and phase, matched to where you'll be on the route at that hour. The summary reads like "afternoon: 1 of 4 models reports light snow, GFS 2.7 mm total, ECMWF / ICON 0". Freezing drizzle and freezing rain are flagged separately with the model and hour.
5. **Hard safety alerts can't be overridden.** Personal settings can only tighten thresholds. They can't silence fatal-level alerts: thunderstorms, extreme gusts, severe wet-cold hypothermia, heat stroke (heat index ≥ 41°C in strong sun for ≥ 2 h), visibility < 200 m, flash-flood rainfall, extreme camp nights. For fields only two models provide (visibility, CAPE, freezing level), a single model crossing the line becomes a yellow warning that names the model; it takes two models to trigger a red alert.
6. **Heat and humidity.** The heat index is computed from each model's temperature and dew point. `HEAT_STRESS` (heat index ≥ 32°C) makes the verdict at least `CAUTION` and makes sun protection required; UV index ≥ 6 (`UV_HIGH`, GFS only) is a reminder that doesn't affect the verdict.
7. **Snow cover slows the ETA.** Pace is slowed in tiers based on snowfall in the 48 h before the trip, and the latest turnaround is recalculated. `--no-snow-pace` turns this off.
8. **Gear checked against what you actually own.** Each item in `profile.md` is marked 有 (have) / 暂无 (don't have) / 未写 (not recorded), and the script turns that into ✅ / ⚠️ / ❌. If a required item is "don't have", the verdict is capped at `CAUTION`. On snowy or windy days, gloves and the first-aid kit are listed on their own.
9. **Water and food sized to you and the route.** Body weight + pack, distance, gain and loss, hours on the move, temperature, humidity (via the heat index) and sun give litres of water and grams of trail food (per day on multi-day trips, plus camp water and meals), with reminders for electrolytes, a hot-water flask and refilling on the way. Bottle / bladder capacity is checked as the "水具" gear item. All amounts are per person, for your own body weight; on group trips the brief adds how much to add or subtract per 10 kg so companions can scale to their own weight. Without a body weight in `profile.md`, 70 kg is assumed and the brief says so.
10. **Refills on the way.** Springs, streams, lodges and shops named in the GPX waypoints (or confirmed by you) turn into "start with X L, refill to Z L at km Y".
11. **Eating stops.** Trail food is split into stops every 1–1.5 h, placed on named waypoints where possible.
12. **Reserves that follow the risk.** Solo hikes, a short daylight or return margin, and snow slowdown each add reserve water and emergency food.
13. **Return-transport deadline.** A last bus or booked pickup (`--latest-finish`) is weighed against sunset, and the tighter one sets the latest turnaround.
14. **Trip card for solo hikes.** A plain-text message with route, start point, turnaround, planned finish and "call for help if you haven't heard from me by …".
15. **2500–3500 m reminders.** Altitude-sickness, sleeping-altitude and sun reminders for routes in this band; above 3500 m pace and thresholds are corrected as before.
16. **Multi-day trips and post-hike calibration.** Multi-day routes are split by `--camps` > GPX `<wpt>` camp markers > `--max-day-hours`, and each camp night (20:00–07:00) is evaluated separately. A recorded track recalibrates `pace_factor` with exponential smoothing.

---

## Trip planning details

Weather is only part of the decision. These features cover how much you carry, when you eat, when you must be down and who knows where you are. Example output below is from the Niuwangzhai loop (17 km, +1420 m, 2026-12-19, 07:30 start, 70 kg). The script prints Chinese; translations follow each example.

### Refills on the way

The script reads GPX waypoint names containing 水源 / 取水 / 泉 / 溪 / 山庄 / 小卖部 / 补给 (water source, spring, stream, lodge, shop, supply point) within 300 m of the track. Hot springs (温泉) are ignored. Day water is split across the legs by walking time, and each leg carries the reserve:

```text
出发带 1.7 L，在 km 3.0（柿子林）补到 1.8 L，在 km 8.5（水源）补到 2.3 L（泉水溪水过滤后再喝）
```

"Start with 1.7 L, refill to 1.8 L at km 3.0, refill to 2.3 L at km 8.5 (filter spring and stream water)."

- Sources found only in waypoint names are marked **未确认 (unconfirmed)**, because they may be dry or closed. Until you confirm them, the bottle capacity in the gear check still covers the whole day.
- Tell the agent which sources you know are there, or pass `--water-sources 8.5,柿子林` (km or waypoint names). Confirmed sources shrink the required bottle capacity to the longest leg (2.3 L instead of 3.6 L in the example).
- Springs and streams add "净水片/滤水器" (purification tablets or filter) to the gear check. Lodges and shops are treated as places to buy water.

### Eating stops

The day's trail food is split into stops every 1.0–1.5 h. A stop within 20 min of a named waypoint moves onto it, so it is easy to recognise on the trail. The brief shows one line in the supply section:

```text
进食：08:48 km 1.5 · 10:07 km 4.1 · 11:26 km 7.3 · 12:48 起风尖 · 14:04 临崖 · 15:36 陡降段，每次约 300 kcal（70 g）
```

"Eat at 08:48 (km 1.5), 10:07, 11:26, 12:48 at Qifengjian, 14:04 at Linya, 15:36 at the steep descent; about 300 kcal (70 g) each time."

### Reserves that follow the risk

The base reserve is 0.5 L of water and 400 kcal of emergency food. Each of these adds 0.25 L and 200 kcal, and they stack:

| Trigger | When |
| :--- | :--- |
| Solo | `--party solo` |
| Short daylight margin | Planned finish leaves less than the required margin before sunset |
| Short return margin | `--latest-finish` is the tighter deadline and you'd arrive less than 30 min before it |
| Snow slowdown | Snow in the 48 h before the trip slowed the ETA |

These are the situations where you're most likely to be out longer than planned. The extra reserve doesn't change the planned amounts used for post-hike calibration.

If `profile.md` says **易出汗** (sweats a lot) under 耐寒与出汗体质 and `water_factor` hasn't been calibrated yet, water starts at ×1.2. After your first calibration the measured factor takes over.

### Return-transport deadline

Use this when you have to catch something at the bottom: a rural bus, a shuttle, a booked driver, the last cable car. Tell the agent "last bus 16:30", or pass `--latest-finish 16:30`. The script works out two "arrive by" times and uses the earlier one:

- Sunset: 17:12, minus your sunset margin (60 min, +30 solo).
- Transport: departure time minus 30 min.

On the example route, a group hike turns around at 12:49 by sunset. With a 15:30 bus the latest turnaround moves to 11:37, and the key-number box in the brief changes from "daylight margin" to "return margin". With a late bus (20:00) nothing changes. If you drive or aren't in a hurry after the hike, leave it out.

### Trip card for solo hikes

`trip_card` is a message for someone staying behind. The agent sends it after the summary in a code block, ready to forward. It is required for solo hikes and offered on request for groups:

```text
【出行报备】合肥庐江牛王寨起风尖蝴蝶线
日期：2026-12-19（周六）
人数：独行
起点：柯坦镇虎洞村新时代文明实践站，坐标 31.24659, 117.09312（WGS-84）
出发：07:30，全程 17.0 km
最晚折返：12:19 还没过 km 10.2 就原路下撤
预计下山：16:42（终点）
回程截止：16:30（末班车等）
如果 18:42 还没收到我的消息，先打我电话；联系不上就报警（110，或消防救援 119、急救 120），告诉对方线路名和起点坐标。
```

It lists the route, date, solo or group, trailhead name and coordinates, start time, latest turnaround, planned finish, the return deadline if given, and an alarm time: "if you haven't heard from me by 18:42, call me; if you can't reach me, call the police (110, fire and rescue 119, ambulance 120) and give them the route name and trailhead coordinates."

- The alarm time is the planned finish plus 2 h (`--alert-buffer-h` to change).
- The route name and trailhead come from the GPX (2bulu exports include both); `--name` overrides the route name.
- Inside China it lists 110 / 119 / 120. Elsewhere the agent adds the local emergency number (112 in Europe, 911 in the US).
- Multi-day trips list the planned arrival at each camp.

### 2500–3500 m

Routes topping out in this band get reminders in the risks section: altitude-sickness symptoms and when to stop climbing and descend, the camp's sleeping altitude on overnight trips, and stronger UV. The gear check adds sunscreen, sunglasses and lip balm (recommended). Pace, wind and cold thresholds, and water are **not** adjusted in this band yet, and the brief says so. Above 3500 m the existing corrections for pace, thresholds and water still apply.

### Health information (opt-in)

The skill doesn't ask about health. If you bring it up, the agent adds a "健康信息（仅本地）" section to your local `profile.md` (regular medication, allergies, chronic conditions) and only uses it to remind you to pack medication. It never goes into the script, the PDF, the trip card or `reports/`, and the agent gives no medical advice. Ask the agent to delete it at any time.

---

## The brief

Both the PDF and the Markdown fallback use these seven sections (wind always in `m/s`):

1. **Verdict and key numbers.** `GO` / `CAUTION` / `NO-GO`, a one-line conclusion and up to three reasons; distance/gain, ETA at the finish, latest turnaround, daylight margin (or return margin when a last bus is tighter). The number that drives the verdict is highlighted. Hard safety alerts go on the very first line.
2. **Precipitation.** An hourly per-model table (dry stretches collapsed into one row), an "n of 4 models" summary, freezing-precipitation warnings and any single-model notes (one line per model and field, listing every node it hit).
3. **Waypoints.** Arrival time, worst feels-like temperature, worst gust and ground condition at each node, with an elevation profile marking the turnaround line and icy nodes.
4. **Risks and time limits.** The hardest section, ground conditions in the 48 h before (marked as forecast or observed), the snow pace adjustment, periods where models disagree, altitude reminders at 2500 m and above, and a fixed reminder to check for trail closures and fire bans before leaving.
5. **Supplies.** Per-person total water (including a reserve of 0.5 L, raised for solo / short daylight or return margin / snow) and grams of trail food, a per-day table and camp amounts on multi-day trips, the body weight and pack weight used, a refill line when there are water sources on the way, and one line of eating stops.
6. **Gear check.** Sorted ❌ → ⚠️ → ✅, with a workaround for each gap.
7. **Layering.** When to switch between the moving layer, the ridge wind layer and the static warm layer.

### Layout presets

| Preset | Flag | Layout | Best for |
| :--- | :--- | :--- | :--- |
| Mobile | `--preset mobile` | 120 mm wide, single column, 11 pt body, one long page trimmed to content | Reading on a phone or in a chat app without zooming |
| A4 print | `--preset a4` | A4 portrait, four key numbers in a row, two-column gear list, max 2 pages | Printing |
| Both | `--preset both` | Both files at once | |

---

## Repository layout

```text
hiking-weather-check/
├── INSTALL.md                    # Install and update steps for agents
├── SKILL.md                      # Entry point: workflow, coordinate questions, seven-section brief and PDF layout rules
├── scripts/
│   ├── analyze_route.py          # Deterministic engine (Python 3.9+ stdlib; route / spot / calibrate)
│   └── render_report.py          # Analysis JSON + brief → PDF, mobile / A4 presets (needs local Chrome/Chromium)
├── tests/
│   ├── test_supply.py            # Offline unit tests for the supply model and supply calibration
│   ├── test_render.py            # Offline unit tests for report helpers
│   ├── test_heat.py              # Offline tests for heat index, heat flags, humidity / sun water and sun gear
│   ├── test_phase3.py            # Offline tests for the trip card, refill plan, reserves, eating stops and sweat type
│   ├── test_phase4.py            # Offline tests for the 2500–3500 m band and the return-transport deadline
│   ├── test_fixtures.py          # End-to-end route / spot runs on cached real forecasts (no network)
│   └── fixtures/                 # Gzipped Open-Meteo responses used by test_fixtures.py
└── references/
    ├── risk_matrix.md            # Traffic-light rules, hard alerts, single-model rule, snow pace, scenario factors
    ├── layering_guide.md         # Layering strategy and gear-check rules
    ├── supply_guide.md           # Water and food formulas, coefficients and post-hike calibration
    ├── profile_template.md       # Personal profile template (three-state gear list)
    ├── open-meteo-api.md         # Open-Meteo multi-model API notes and pitfalls
    └── gpx-coordinates.md        # DEM-based GPX datum check and GCJ-02 correction
```

Your private data (shared by every agent, never overwritten by skill updates):

```text
~/.config/hiking-weather-check/
├── profile.md                    # Hard parameters (incl. body weight, supply factors) in a top JSON block + preferences and gear list in Markdown
├── reports/                      # PDF briefs: <date>_<route>_手机版.pdf (mobile) / _A4.pdf, plus the run's <date>_<route>.analysis.json / .brief.json
└── cache/
    ├── forecast/                 # Forecast responses by grid + date + models (TTL 2 h)
    └── dem/                      # DEM elevation lists (TTL 24 h)
```

The gear list in `profile.md` uses one item per line, in a fixed format:

```markdown
- 冰爪：有（12 齿）
- 防风手套：暂无
- 急救包：未写
```

That reads: crampons — have (12-point); windproof gloves — don't have; first-aid kit — not recorded. The full template is in `references/profile_template.md`.

---

## Command line (standalone)

No API key, no dependencies, Python 3.9+.

### 1. GPX route (`route` mode, single-day and multi-day)

```bash
# Day hike, light pack
python3 scripts/analyze_route.py route /path/to/track.gpx \
  --date 2026-12-19 --start-time 07:30 --style day_light --party group

# Solo, with a confirmed spring at km 8.5 and a 16:30 last bus
python3 scripts/analyze_route.py route /path/to/track.gpx \
  --date 2026-12-19 --party solo --water-sources 8.5 --latest-finish 16:30

# Multi-day, heavy pack (camp split priority: --camps km or <wpt> name > GPX <wpt> camp markers > --max-day-hours)
python3 scripts/analyze_route.py route /path/to/multi_day.gpx \
  --date 2026-12-19 --style heavy_camp --party solo --camps 10.5,22.0 --pack-kg 14
```

- Tracks are read as WGS-84 and checked against Open-Meteo's `/v1/elevation` DEM. If the track looks like GCJ-02 (the offset datum used by Chinese map apps), it is **not corrected automatically**: the agent first asks where the track came from, then whether to correct it, and only then reruns with `--coord gcj02`. The original file is never modified.
- Tracks without `<ele>` get elevations from the DEM and are marked `ele_source: "dem_fallback"`.
- If the GPX timestamps differ from your personal-pace estimate by more than 30%, the output sets `gpx_time_suspect`. Planned tracks exported from route-sharing apps often carry fake times.
- If the GPX header `<extensions>` carries `ElevationGain` / `Distance` / `TimeUsed` (2bulu exports via GPSBabel do), they are read into `meta.gpx_extensions` and the report shows one small line comparing them with the script's numbers. The script smooths elevation over a 70 m distance window, so its gain can differ from 2bulu's `ElevationGain` by 3–4%. The script's own numbers are used everywhere; the file values never affect the verdict.
- Common flags: `--style day_light|multi_hut|heavy_camp`, `--party solo|group|beginner`, `--pace` (override the pace factor), `--no-snow-pace` (disable snow slowdown), `--use-gpx-time`, `--pack-kg` (total pack weight for the supply estimate; defaults 6 / 9 / 15 kg), `--name` (route name on the trip card; defaults to the name inside the GPX), `--water-sources 8.5,柿子林` (water sources you have confirmed, as km or `<wpt>` names), `--alert-buffer-h 2` (trip card alarm buffer), `--latest-finish 16:30` (return transport deadline).

Main fields in the `route` output:

| Field | Contents |
| :--- | :--- |
| `safety_override_alerts` | Hard safety alerts; when non-empty they go on the report's first line |
| `single_model_alerts` | Red-line hits from a single model, downgraded to yellow, with the model and the other models' readings |
| `route_summary` | Distance, gain, estimated hours, ETA, daylight margin, `point_of_no_return` (turnaround point and latest time), `snow_pace` |
| `past_48h_ground` | Precipitation, snowfall, minimum temperature and surface flags for the 48 h before; `is_forecast` means it's mostly forecast |
| `precip_timeline` | Hourly per-model precipitation from 06:00 to sunset on the trip day, with position, phase and a summary sentence |
| `waypoints` | Arrival time, median / worst case and risk flags per node; `precip_window_mm` is the total for arrival ±1 h; `heat_index_c` (only from 27°C), `rh_pct`, `shortwave_wm2`; `uv` (GFS only) |
| `supply_plan` | Per-person water and food: per-day energy, litres, grams of trail food, camp amounts, totals with reserves, the basis used and reminders. `per_10kg_body` is the change in water (L) and food (g) per 10 kg of body weight; `planned_for_calibrate` holds the planned amounts that `calibrate --water-planned-l` / `--food-planned-g` expect |
| `supply_plan.refill` | Water sources on the way (`sources`, each with `confirmed`), per-day start carry and refill amounts, the bottle capacity needed (`capacity_l`) and a ready sentence in `text`; `null` without sources |
| `supply_plan.eat_schedule` | Eating stops: time, km, place (`at_node` when it falls on a key node), kcal and grams |
| `supply_plan.reserve_reasons` | Why the reserve was raised (独行 solo / 日落余量不足 short daylight / 回程余量不足 short return margin / 积雪减速 snow slowdown) |
| `route_summary.finish_deadline` | The binding finish deadline (`source`: `sunset` or `latest_finish`), `arrive_by`, margin, and `checks` for both |
| `route_summary.altitude` / `meta.altitude` | Altitude band (`<2500` / `2500-3500` / `>3500`) and reminder sentences |
| `trip_card` | Trip card for the person staying behind: `required` (solo), `alert_at`, `rescue_numbers`, and the full plain text in `text` |
| `gear_checklist` / `gear_status` | Gear list, status against your inventory, and the verdict cap caused by required gaps |
| `meta.gpx_extensions` | Totals written in the GPX file itself: `elevation_gain_m` (m), `distance_m` (m), `time_used_h` (h); `null` when missing or unreadable, `present: false` when none are found. Reference only |

### 2. Single point, compare days (`spot` mode)

```bash
python3 scripts/analyze_route.py spot \
  --lat 30.1328 --lon 118.1637 --elev 1864 \
  --date 2026-12-16 --days 3 --name 黄山 --hours 7
```

`--hours` is optional. With planned hours on the move, each date gets its own `supply_plan`.

Excerpt from a real run (fetched 2026-12-14 for Huangshan at 1864 m, 12-16 to 12-18, four models). Visibility below 200 m came from GFS alone, so it appears in `single_model_alerts` instead of the red alerts. Strings are shown as the script prints them, in Chinese:

```json
{
  "meta": {
    "mode": "spot",
    "name": "黄山",
    "ele_m": 1864,
    "pressure_levels": ["850hPa"],
    "models": ["ecmwf_ifs025", "gfs_seamless", "icon_seamless", "cma_grapes_global"]
  },
  "safety_override_alerts": [],
  "single_model_alerts": [
    "2026-12-17 午后: 能见度 160 m 仅 GFS 单模型触发（CMA 最低 22360 m），降为黄灯",
    "2026-12-18 上午: 能见度 80 m 仅 GFS 单模型触发（CMA 最低 9260 m），降为黄灯"
  ],
  "past_48h_ground": {
    "precip_mm": 8.9,
    "snowfall_cm": 1.0,
    "min_temp_c": -11.1,
    "surface_flags": ["ICE_RISK"],
    "observed_ratio": 0.44,
    "is_forecast": true
  },
  "days": [
    {
      "date": "2026-12-16",
      "risk_level": "CAUTION",
      "model_agreement": "LOW",
      "segments": {
        "morning": {
          "window": "06:00-12:00",
          "median": { "temp_c": -9.6, "apparent_c": -14.1, "gust_ms": 5.7 },
          "precip": { "models_reporting_precip": "4/4", "phase": "snow" }
        },
        "afternoon": {
          "window": "12:00-18:00",
          "median": { "temp_c": -8.8, "apparent_c": -13.2, "gust_ms": 5.5 },
          "precip": {
            "models_reporting_precip": "2/4",
            "phase": "snow",
            "conclusion": "12:00–18:00 2/4 家报雪：ICON 累计 1.7 mm（峰值 0.4 mm/h，概率 89→89%）；CMA 累计 0.43 mm（峰值 0.13 mm/h）；ECMWF ≤0.07 mm/h，GFS 为 0。"
          }
        }
      }
    }
  ],
  "gear_checklist": [
    { "item": "防风/防水手套（双层：薄内衬 + 防风外层）", "priority": "REQUIRED", "needs": ["防风手套"], "status": "gap" },
    { "item": "冰爪 + 登山杖", "priority": "REQUIRED", "needs": ["冰爪", "登山杖"], "status": "ok" }
  ]
}
```

### 3. Render the PDF brief

```bash
python3 scripts/analyze_route.py route track.gpx --date 2026-12-19 > /tmp/analysis.json
python3 scripts/render_report.py /tmp/analysis.json --brief /tmp/brief.json --name my-route --preset mobile
# → ~/.config/hiking-weather-check/reports/2026-12-19_my-route_手机版.pdf
```

- `--preset` is `mobile` (default), `a4` or `both`; `--out-dir` changes the output folder; `--chrome` or the `CHROME_PATH` environment variable sets the browser path.
- The brief is a short JSON the agent writes (verdict, one-line conclusion, reasons, risks, supply advice, gear, layering). Fields and length limits are documented at the top of `scripts/render_report.py`. Without `--brief`, only the data sections are rendered and gear is listed by the script's own status.
- Fields over the length limit are cut and listed in `warnings` in the returned JSON. The A4 preset returns a `warning` if it runs past 2 pages.
- The analysis JSON and brief are copied next to the PDF as `<date>_<route>.analysis.json` / `.brief.json` (paths in `saved`). Post-hike calibration and rerun comparison read the previous run from there. Re-rendering the same date and route overwrites them.
- Without Chrome/Chromium, or if conversion fails, the exit code is 3. The HTML is still written and the agent sends a Markdown brief instead.

### 4. Profile setup and post-hike calibration (`calibrate` mode)

```bash
# Create ~/.config/hiking-weather-check/profile.md (never overwrites an existing one)
python3 scripts/analyze_route.py calibrate --init

# Recalculate pace_factor from a recorded track (only the top JSON block changes; your gear list is kept)
python3 scripts/analyze_route.py calibrate --gpx /path/to/actual.gpx --apply

# Save body weight; smooth water_factor / food_factor from what you actually drank and ate
python3 scripts/analyze_route.py calibrate --body-weight-kg 68 \
  --water-planned-l 2.7 --water-used-l 3.2 --food-planned-g 470 --food-used-g 350 --apply
```

The planned amounts come from `supply_plan.planned_for_calibrate` in the saved `reports/<date>_<route>.analysis.json`.

Offline tests (supply, calibration, heat, rendering, trip card, refills, altitude, return deadline, and end-to-end runs on cached forecasts): `python3 -m unittest discover tests`.

---

## Supported agents and install paths

The skill follows the Agent Skills open standard (`agentskills.io`), uses only the `name` and `description` core fields, and is self-contained. Any agent that supports the standard can use it. Common install paths:

| Agent | Project path | Global path |
| :--- | :--- | :--- |
| **OpenAI Codex** | `.agents/skills/` | `~/.agents/skills/` |
| **OpenCode** | `.agents/skills/` or `.claude/skills/` | `~/.agents/skills/` or `~/.claude/skills/` |
| **Cursor** | `.agents/skills/`, `.cursor/skills/` | `~/.agents/skills/`, `~/.cursor/skills/` |
| **Gemini CLI** | `.agents/skills/` or `.gemini/skills/` | `~/.agents/skills/` or `~/.gemini/skills/` |
| **GitHub Copilot** | `.agents/skills/`, `.github/skills/` | `~/.copilot/skills/` |
| **Claude Code** | `.claude/skills/` | `~/.claude/skills/` |
| **Hermes** | — | `~/.hermes/skills/` |

---

## Limitations and disclaimer

- Model grids are coarse (ECMWF about 9 km, GFS about 13 km), so valley eddies, lee vortices and other terrain effects aren't captured. In `spot` mode, give the measured summit elevation whenever you can.
- The snow pace tiers (5–10 cm ×1.1, 10–20 cm ×1.25, ≥20 cm ×1.4) are provisional and haven't been calibrated against recorded snow hikes yet. The agent asks whether you accept them the first time they apply.
- "GFS often reports low visibility on wet days" is an observation from a few runs, not checked against observations. The single-model rule is based on the fact that only two models report those fields, not on this observation.
- The water and food coefficients are provisional rules of thumb, including the humidity (heat index) and sun factors. They aren't calibrated to you until you report actual consumption after a hike.
- The heat thresholds (32 / 41 / 54°C heat index) follow the NWS heat index categories and haven't been checked against hikes. UV index comes from GFS only.
- At 2500–3500 m the tool only adds reminders; pace and wind / cold thresholds are not adjusted for altitude. The 30 min margin before a return-transport deadline is provisional.
- PDF output needs a local Chrome/Chromium; without one you get a Markdown brief.
- Data: [Open-Meteo](https://open-meteo.com/) (CC-BY 4.0, no key; follow their daily limits for non-commercial use).
- This is decision support only. **It does not replace official weather warnings (typhoon, rainstorm, lightning and wind warnings take priority over this tool), a professional guide, or what you see on the ground.**

## License

MIT © 2026 Eric Wang
