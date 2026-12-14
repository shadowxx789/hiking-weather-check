# hiking-weather-check

**跨 Agent 户外徒步气象风控 Skill**：基于 **Open-Meteo 四模型 + 高空气压层** 与 **GPX 轨迹**，给出 `GO / CAUTION / NO-GO` 裁决、逐小时逐模型降水、最晚折返时间、节点速览和对照你个人库存的装备核查，并渲染成手机版或 A4 版 PDF 简报。

> 大多数户外事故不是因为预报不准，而是因为拿山下城市的预报决定了山脊上的行程。

---

## 一键让你的 Agent 安装（Copy 给 AI Agent）

直接复制下面这段内容发给你的 AI Agent（Claude Code、Codex、OpenCode、Cursor、Gemini CLI、GitHub Copilot、Hermes 等），它会自动完成安装、自检并准备好帮你评估路线：

```text
请帮我安装并配置开源徒步气象风控 Skill：https://github.com/shadowxx789/hiking-weather-check

按以下步骤执行：
1. 根据你当前所在的 Agent 环境选择对应的全局 Skill 目录（如果只需要在当前项目生效，可使用项目级路径）：
   - Claude Code:     ~/.claude/skills/hiking-weather-check
   - OpenAI Codex:    ~/.agents/skills/hiking-weather-check
   - OpenCode:        ~/.agents/skills/hiking-weather-check 或 ~/.claude/skills/hiking-weather-check
   - Cursor:          ~/.agents/skills/hiking-weather-check 或 ~/.cursor/skills/hiking-weather-check
   - Gemini CLI:      ~/.agents/skills/hiking-weather-check 或 ~/.gemini/skills/hiking-weather-check
   - GitHub Copilot:  ~/.copilot/skills/hiking-weather-check
   - Hermes:          ~/.hermes/skills/hiking-weather-check（也可克隆到别处后软链到此路径）
2. 克隆仓库到所选目录（若目录已存在且是该仓库，则执行 git pull 更新到最新）：
   git clone https://github.com/shadowxx789/hiking-weather-check.git <TARGET_SKILL_DIR>
3. 本 Skill 的计算部分仅依赖 Python 3.9+ 标准库（无需 pip install，无需 Open-Meteo API key）。请运行自检确认脚本可执行：
   python3 <TARGET_SKILL_DIR>/scripts/analyze_route.py --help
   python3 <TARGET_SKILL_DIR>/scripts/render_report.py --help
   PDF 简报需要本机已安装 Chrome 或 Chromium；没有也能用，Agent 会改发 Markdown 简报。请告诉我本机是否找到了 Chrome/Chromium。
4. 阅读 <TARGET_SKILL_DIR>/SKILL.md 了解完整触发条件、六节简报结构、PDF 版式预设、坐标系两问流程与装备核查规则。
5. 检查 ~/.config/hiking-weather-check/profile.md 是否存在：
   - 若不存在，请告诉我可以用 `python3 <TARGET_SKILL_DIR>/scripts/analyze_route.py calibrate --init` 初始化个人画像，或先直接评估路线并在结束后引导我建档。
6. 完成后向我汇报安装路径、Python 自检结果、是否找到 Chrome，以及接下来我直接发 GPX 轨迹（或山峰名称）和出行日期即可开始使用。
```

---

## 使用流程

1. 把 GPX 轨迹（或山峰名称 + 海拔）和出行日期发给 Agent。没给日期时，Agent 会先问一句，不会自己猜。
2. Agent 运行 `scripts/analyze_route.py` 拉取四家模型预报并算出裁决依据。
3. 渲染前 Agent 会问你要哪种版式：**手机版**、**A4 打印版**，或两份都要。选过一次后同一对话里沿用，也可以记进 `profile.md`。
4. 聊天里收到三行摘要（裁决、最晚折返时间、降水一句话）和 PDF。
5. 行后把实测轨迹或耗时发给 Agent，它会校准你的个人配速。

---

## 核心特点

1. **计算与推理分离**：轨迹平滑（70 m 距离窗口）、DEM 坐标系检测、拓扑识别（`out_and_back` / `loop` / `traverse`）、5–8 个关键航点、Naismith + 陡降修正 ETA、四模型中位数/最坏值/分歧度、硬安全红线、降水时间线和装备核查全部由 `scripts/analyze_route.py` 确定性计算。Agent 只负责结合你的偏好写结论。
2. **零第三方依赖**：计算部分是纯 Python 3.9+ 标准库，无需 `pip install`、无需 API key。PDF 渲染使用本机已装的 Chrome/Chromium，没有时退回 Markdown。
3. **四模型 + 高空气压层**：一次 HTTP GET 批量拉取 `ecmwf_ifs025`、`gfs_seamless`、`icon_seamless`、`cma_grapes_global`，按最高海拔附加 `850hPa` / `700hPa` / `600hPa` 高空风温，并附带 `past_days=2` 判断暗冰、积雪与泥泞。
4. **降水逐模型拆开看**：按小时列出四家各自的降水量、概率、降雪和相态，对上你那一小时走到哪个节点，结论写成「午后 1/4 家报小雪，GFS 累计 2.7 mm，ECMWF / ICON 为 0」。冻毛毛雨、冻雨单独标出是哪家、几点报的。
5. **硬安全红线不可覆盖**：个人偏好只能收紧阈值，不能放过致命级红线（强雷暴、极端阵风、强湿冷失温、能见度 < 200 m、暴雨山洪、营地夜间极端天气）。能见度、CAPE、冻结层这类只有两家模型给值的字段，单家越线降为黄灯并注明是哪家，两家都越线才算红线。
6. **积雪减速计入 ETA**：按行前 48 h 降雪分档放慢配速，最晚折返时间随之重算；也可以用 `--no-snow-pace` 关闭。
7. **装备对照你的真实库存**：`profile.md` 里每件装备标「有 / 暂无 / 未写」，脚本据此给出 ✅ / ⚠️ / ❌。必带项是「暂无」时，裁决最高只能是 `CAUTION`。积雪或大风天会把手套、急救包单独列出。
8. **多日营地拆分与行后自校准**：按 `--camps` > GPX `<wpt>` 营地标记 > `--max-day-hours` 的优先级拆分多日行程，逐夜评估 20:00–07:00 营地气象；可用实测轨迹平滑校准 `pace_factor`。

---

## 简报结构

PDF 和 Markdown 降级版都按下面六节输出（风速统一 `m/s`）：

1. **裁决与关键数**：`GO` / `CAUTION` / `NO-GO`、一句话结论和最多三条原因；距离/爬升、预计到终点、最晚折返、日落余量，决定裁决的那个数会高亮。命中硬安全红线时排在全文第一行。
2. **降水**：逐小时逐模型降水表（连续无降水的时段合并成一行）、「n/4 家报了」的结论句、冻毛毛雨/冻雨提示，以及单模型触发的说明。
3. **节点速览**：各节点的到达时间、最坏体感、最坏阵风和路面状态，配海拔剖面图（标折返线和暗冰节点）。
4. **风险与时间卡点**：最难路段、行前 48 h 地面状态（是预报还是实况会注明）、积雪配速修正、模型分歧大的时段。
5. **装备核查**：按 ❌ → ⚠️ → ✅ 排序，缺口附替代方案。
6. **穿法**：行进层、山脊防风层、停歇保暖层的切换时机。

### 两个版式预设

| 预设 | 参数 | 版面 | 适合 |
| :--- | :--- | :--- | :--- |
| 手机版 | `--preset mobile` | 120 mm 宽单栏，正文 11 pt，整份是一张按内容裁高的长页 | 在手机或聊天软件里看，不用缩放 |
| A4 打印版 | `--preset a4` | A4 竖版，关键数四格并排、装备两栏，最多 2 页 | 打印带走 |
| 两份都要 | `--preset both` | 同时输出上面两份 | |

---

## 目录结构

```text
hiking-weather-check/
├── SKILL.md                      # 核心入口：执行流程、坐标系两问、六节简报与 PDF 版式规则
├── scripts/
│   ├── analyze_route.py          # 确定性计算引擎（纯 Python 3.9+ 标准库，route / spot / calibrate）
│   └── render_report.py          # 分析 JSON + brief → PDF，手机版 / A4 两个预设（需本机 Chrome/Chromium）
└── references/
    ├── risk_matrix.md            # 红绿灯标准、硬安全红线、单模型规则、积雪配速与场景修正系数
    ├── layering_guide.md         # 分层穿衣策略与装备核查口径
    ├── profile_template.md       # 冷启动建档用的个人画像模板（三态装备清单）
    ├── open-meteo-api.md         # Open-Meteo 多模型接口实测要点与坑位记录
    └── gpx-coordinates.md        # GPX 坐标系 DEM 对照判定法与 GCJ-02 纠偏公式
```

用户私有数据（跨 Agent 共享，不随 Skill 更新覆盖）：

```text
~/.config/hiking-weather-check/
├── profile.md                    # 顶部 JSON 硬参数 + 下方 Markdown 偏好与三态装备清单
├── reports/                      # PDF 简报：<日期>_<线路名>_手机版.pdf / _A4.pdf
└── cache/
    ├── forecast/                 # 按「网格 + 日期 + 模型」缓存的预报响应（TTL 2 小时）
    └── dem/                      # DEM 高程列表（TTL 24 小时）
```

`profile.md` 的装备清单每行一项，格式固定：

```markdown
- 冰爪：有（12 齿）
- 防风手套：暂无
- 急救包：未写
```

完整模板见 `references/profile_template.md`。

---

## 命令行用法（独立运行）

无需 API key、无需安装依赖、Python 3.9+。

### 1. GPX 轨迹评估（`route` 模式，支持单日与多日营地拆分）

```bash
# 单日轻装
python3 scripts/analyze_route.py route /path/to/track.gpx \
  --date 2026-12-19 --start-time 07:30 --style day_light --party group

# 多日重装（营地拆分优先级：--camps 里程或 <wpt> 名 > GPX <wpt> 营地标记 > --max-day-hours 自动切分）
python3 scripts/analyze_route.py route /path/to/multi_day.gpx \
  --date 2026-12-19 --style heavy_camp --party solo --camps 10.5,22.0
```

- 默认按 WGS-84 读取，并用 Open-Meteo `/v1/elevation` 做 DEM 海拔对照检测坐标系。检测到疑似 GCJ-02 时**不自动纠偏**，由 Agent 先问轨迹来源、再问是否纠偏，确认后加 `--coord gcj02` 重跑（不修改原文件）。
- GPX 缺 `<ele>` 时自动用 DEM 补全海拔，并标注 `ele_source: "dem_fallback"`。
- GPX 自带时间与按个人配速的估算相差超过 30% 时，标注 `gpx_time_suspect`。两步路等平台的计划轨迹常带假时间。
- 常用参数：`--style day_light|multi_hut|heavy_camp`、`--party solo|group|beginner`、`--pace`（临时覆盖配速系数）、`--no-snow-pace`（关闭积雪减速）、`--use-gpx-time`。

`route` 输出里的主要字段：

| 字段 | 内容 |
| :--- | :--- |
| `safety_override_alerts` | 硬安全红线，非空时报告第一行警示 |
| `single_model_alerts` | 只有一家模型越过红线阈值、已降为黄灯的项，写明是哪家和其他家读数 |
| `route_summary` | 距离、爬升、预计耗时、到终点时间、日落余量、`point_of_no_return`（折返点与最晚折返时间）、`snow_pace` |
| `past_48h_ground` | 行前 48 h 降水、降雪、最低温、路面标签；`is_forecast` 表示这段大部分是预报 |
| `precip_timeline` | 出行日 06:00 到日落的逐小时逐模型降水，含位置、相态和结论句 |
| `waypoints` | 各节点到达时间、中位数/最坏值、风险标签；`precip_window_mm` 是到达前后各 1 h 的累计降水 |
| `gear_checklist` / `gear_status` | 装备清单、对照库存的状态，以及必带缺口导致的裁决上限 |

### 2. 无轨迹单点多日挑窗口（`spot` 模式）

```bash
python3 scripts/analyze_route.py spot \
  --lat 30.1328 --lon 118.1637 --elev 1864 \
  --date 2026-12-16 --days 3 --name 黄山
```

实测输出节选（2026-12-14 拉取 12-16 ~ 12-18 黄山 1864 m 四模型）。能见度低于 200 m 的读数只来自 GFS，所以没有进红线，而是列在 `single_model_alerts`：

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

### 3. 渲染 PDF 简报

```bash
python3 scripts/analyze_route.py route track.gpx --date 2026-12-19 > /tmp/analysis.json
python3 scripts/render_report.py /tmp/analysis.json --brief /tmp/brief.json --name 线路名 --preset mobile
# → ~/.config/hiking-weather-check/reports/2026-12-19_线路名_手机版.pdf
```

- `--preset` 可选 `mobile`（默认）、`a4`、`both`；`--out-dir` 改输出目录；`--chrome` 或环境变量 `CHROME_PATH` 指定浏览器路径。
- brief 是 Agent 写的一份短 JSON（裁决、一句话结论、原因、风险、装备、穿法），字段和字数上限见 `scripts/render_report.py` 文件头。不传 `--brief` 时只渲染数据部分，装备按脚本判定的状态列出。
- 超长字段会被截断，并在返回 JSON 的 `warnings` 里列出。A4 版超过 2 页时返回 `warning`。
- 找不到 Chrome/Chromium 或转换失败时退出码为 3，HTML 仍会写出，Agent 改发 Markdown 简报。

### 4. 冷启动建档与行后自校准（`calibrate` 模式）

```bash
# 初始化 ~/.config/hiking-weather-check/profile.md（已有时不覆盖）
python3 scripts/analyze_route.py calibrate --init

# 根据实测轨迹计算并平滑更新 pace_factor（只改顶部 JSON，保留下方装备清单）
python3 scripts/analyze_route.py calibrate --gpx /path/to/actual.gpx --apply
```

---

## 跨 Agent 兼容与部署路径

本 Skill 仅使用开放标准（`agentskills.io`）核心字段（`name`、`description`），目录完全自包含，可直接拷贝或安装到主流 Agent：

| 主流 Agent | 项目级路径 | 全局个人路径 |
| :--- | :--- | :--- |
| **OpenAI Codex** | `.agents/skills/` | `~/.agents/skills/` |
| **OpenCode** | `.agents/skills/` 或 `.claude/skills/` | `~/.agents/skills/` 或 `~/.claude/skills/` |
| **Cursor** | `.agents/skills/`、`.cursor/skills/` | `~/.agents/skills/`、`~/.cursor/skills/` |
| **Gemini CLI** | `.agents/skills/` 或 `.gemini/skills/` | `~/.agents/skills/` 或 `~/.gemini/skills/` |
| **GitHub Copilot** | `.agents/skills/`、`.github/skills/` | `~/.copilot/skills/` |
| **Claude Code** | `.claude/skills/` | `~/.claude/skills/` |
| **Hermes** | — | `~/.hermes/skills/`（可用软链 `ln -s "$(pwd)" ~/.hermes/skills/hiking-weather-check`，软链在仓库外，不破坏目录自包含） |

---

## 已知局限与免责声明

- 气象模型网格分辨率有限（ECMWF 约 9 km、GFS 约 13 km），沟谷涡流、背风涡等微地形效应无法从网格预报获取；`spot` 模式请尽量提供实测山顶海拔。
- 积雪配速系数（5–10 cm ×1.1、10–20 cm ×1.25、≥20 cm ×1.4）是暂定值，还没有用雪天实测轨迹校准。Agent 首次触发时会问你是否认可。
- 「GFS 在降水天常报偏低能见度」目前只是几次实测的观察，没有用实况数据核对过。单模型降级规则是按「样本只有两家」设计的，不依赖这个判断。
- PDF 渲染依赖本机 Chrome/Chromium；没有时只能拿到 Markdown 简报。
- 数据来源：[Open-Meteo](https://open-meteo.com/)（CC-BY 4.0，免 key，非商业用途请遵守其日额度条款）。
- 本工具仅作决策辅助，**不替代当地气象台官方预警（台风/暴雨/雷电/大风预警压过本地计算）、专业向导与实地观察**。

## License

MIT © 2026 Eric Wang

---

<sub>English: A cross-agent hiking weather risk & gear skill (`agentskills.io` compatible, Python 3.9+ stdlib, no API key). Parses GPX routes (elevation smoothing, DEM coordinate check, topology detection, multi-day camp splitting, Naismith ETA with snow-cover slowdown) or single peaks, fetches 4 Open-Meteo models + pressure-level upper winds + 48 h ground state, and outputs an hourly per-model precipitation timeline, hard safety alerts (single-model hits in low-sample fields are downgraded to warnings), turnaround time and a gear checklist reconciled against a three-state inventory in your local `profile.md`. Renders the brief as a mobile or A4 PDF via local headless Chrome, with a Markdown fallback. Data: Open-Meteo (CC-BY 4.0).</sub>
