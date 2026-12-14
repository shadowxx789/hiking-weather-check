# hiking-weather-check

**跨 Agent 户外徒步气象风控 Skill** —— 基于 **Open-Meteo 四模型 + 高空气压层** 与 **GPX 轨迹**，输出 `GO / CAUTION / NO-GO` 裁决、最晚折返点、时空节点速览与**综合线路+天气的装备适配性核查 Checklist**。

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
3. 本 Skill 仅依赖 Python 3.9+ 标准库（无需 pip install，无需 Open-Meteo API key）。请运行自检确认脚本可执行：
   python3 <TARGET_SKILL_DIR>/scripts/analyze_route.py --help
4. 阅读 <TARGET_SKILL_DIR>/SKILL.md 了解完整触发条件、六节简报结构、PDF 渲染、坐标系两问流程与装备适配性核查规则。
5. 检查 ~/.config/hiking-weather-check/profile.md 是否存在：
   - 若不存在，请告诉我可以用 `python3 <TARGET_SKILL_DIR>/scripts/analyze_route.py calibrate --init` 初始化个人画像，或先直接评估路线并在结束后引导我建档。
6. 完成后向我汇报安装路径、Python 自检结果，以及接下来我直接发 GPX 轨迹或山峰名称即可开始使用。
```

---

## 核心特点

1. **计算与推理分离**：轨迹去噪平滑（70 m 距离窗口）、DEM 坐标系对照检测、拓扑识别（`out_and_back` / `loop` / `traverse`）、5–8 关键航点抽稀、Naismith + 陡降修正 ETA、四模型中位数/最坏值/分歧度、硬安全红线与**装备适配性核查清单（`gear_checklist`）**全部由 `scripts/analyze_route.py` 确定性计算，输出紧凑 JSON；Agent 只负责结合 `profile.md` 真实库存与个人偏好做综合研判。
2. **零第三方依赖**：纯 Python 3.9+ 标准库（无需 `pip install`、无需 API key），适配各类受限 Agent 沙箱环境。PDF 渲染额外使用本机已装的 Chrome/Chromium，没有时退回 Markdown。
3. **四模型 + 高空气压层**：一次 HTTP GET 批量拉取 `ecmwf_ifs025`、`gfs_seamless`、`icon_seamless`、`cma_grapes_global`，按最高海拔自动附加 `850hPa` / `700hPa` / `600hPa` 高空风温，并固定附带 `past_days=2` 判断暗冰、积雪与泥泞。
4. **防呆安全护栏（Safety Floor）**：个人偏好可收紧舒适阈值，但严禁静默覆盖致命级气象红线（强雷暴、暴露极端阵风、强湿冷失温、能见度 < 200 m、暴雨山洪、营地夜间极端天气）。只有两家模型给值的字段（能见度、CAPE、冻结层），单家越线降为黄灯并注明是哪家，两家都越线才算红线。
5. **装备适配性核查 Checklist 与联动裁决**：综合线路里程/爬升/日落余量/海拔 + 天气与路面最坏值生成 `REQUIRED` / `RECOMMENDED` 装备核查清单，与个人库存逐项对账（`✅ 已适配` / `⚠️ 需确认` / `❌ 装备缺口`）；若存在未解决的 `REQUIRED` 必备缺口，顶部裁决必须相应降级。
6. **多日营地拆分与行后自校准**：支持按 `--camps` > GPX `<wpt>` 营地标记 > `--max-day-hours` 三级优先级拆分多日行程并逐夜独立评估 20:00–07:00 营地气象；支持用实测轨迹一键平滑校准 `pace_factor`。

---

## 简报结构（默认 A4 PDF）

Agent 调用脚本后写一份 brief，由 `scripts/render_report.py` 渲染成 PDF（Chrome headless），聊天里只发三行：裁决、最晚折返时间、降水一句话。版式有两个预设，渲染前 Agent 会先问你要哪个：

- **手机版**（`--preset mobile`）：120 mm 宽单栏长页，正文 11 pt，手机上不用缩放。
- **A4 打印版**（`--preset a4`）：A4 两页，适合打印。
- 两份都要时用 `--preset both`。

本机没有 Chrome/Chromium 时退回 Markdown，结构相同：

1. **裁决与关键数**：`GO` / `CAUTION` / `NO-GO` 与决定性原因；距离/爬升、预计到终点、最晚折返、日落余量。命中 `safety_override_alerts` 时首行强警示；存在 `REQUIRED` 装备缺口时联动降级。
2. **降水**：逐小时逐模型降水表（对上你几点在哪个节点），「n/4 家报了」的结论句，冻毛毛雨/冻雨单独提示。
3. **节点速览**：各航点的中位数、最坏值与模型一致性，以及海拔剖面图（标折返线、暗冰点）。
4. **风险与时间卡点**：最差路段、行前 48 h 地面状态、积雪配速修正、多模型分歧。
5. **装备核查**：对照 `profile.md` 三态库存（有 / 暂无 / 未写）给出 ✅ / ⚠️ / ❌。
6. **穿法**：行进层、山脊防风层、停歇保暖层的切换时机。

---

## 目录结构

```text
hiking-weather-check/
├── SKILL.md                      # 核心入口：开放标准元数据、执行流程、两问纠偏与六节简报模板
├── scripts/
│   ├── analyze_route.py          # 确定性计算引擎（纯 Python 3.9+ 标准库，route / spot / calibrate）
│   └── render_report.py          # JSON + brief → PDF，手机版 / A4 两个预设（标准库 + 本机 Chrome headless，可选）
└── references/
    ├── risk_matrix.md            # 四层风控红绿灯标准、硬安全护栏与场景修正系数表
    ├── layering_guide.md         # 分层穿衣策略与装备适配性核查 Checklist 映射标准
    ├── profile_template.md       # 冷启动建档用的默认个人画像模板
    ├── open-meteo-api.md         # Open-Meteo 多模型接口实测要点与坑位记录
    └── gpx-coordinates.md        # GPX 坐标系 DEM 对照判定法与 GCJ-02 纠偏公式
```

用户私有数据（跨 Agent 共享，不随 Skill 更新覆盖）：

```text
~/.config/hiking-weather-check/
├── profile.md                    # 顶部 JSON 硬参数 + 下方 Markdown 软偏好与三态装备库存清单
├── reports/                      # 渲染出的 PDF 简报（<日期>_<线路名>.pdf）
└── cache/
    ├── forecast/                 # 按「网格 + 日期 + 模型」缓存的预报响应（TTL 2 小时）
    └── dem/                      # DEM 高程列表（TTL 24 小时）
```

---

## 命令行用法（独立运行）

无需 API key、无需安装依赖、Python 3.9+：

### 1. GPX 轨迹评估（`route` 模式，支持单日与多日营地拆分）

```bash
# 单日轻装
python3 scripts/analyze_route.py route /path/to/track.gpx \
  --date 2026-12-19 --start-time 07:30 --style day_light --party group

# 多日重装（营地拆分优先级：--camps 里程或 <wpt> 名 > GPX <wpt> 营地标记 > --max-day-hours 自动切分）
python3 scripts/analyze_route.py route /path/to/multi_day.gpx \
  --date 2026-12-19 --style heavy_camp --party solo --camps 10.5,22.0
```

- 默认按 WGS-84 读取并通过 Open-Meteo `/v1/elevation` 做 DEM 海拔对照检测坐标系；检测到疑似 GCJ-02 时**不自动纠偏**，由 Agent 按顺序确认导出源与是否纠偏后再加 `--coord gcj02` 重跑（绝不修改原文件）。
- 若 GPX 缺失 `<ele>`，自动调用 Open-Meteo `/v1/elevation` 补全海拔并标注 `ele_source: "dem_fallback"`。
- 支持 `--style day_light|multi_hut|heavy_camp`、`--party solo|group|beginner` 与 `--use-gpx-time`。

### 2. 无轨迹单点多日挑窗口（`spot` 模式）

```bash
python3 scripts/analyze_route.py spot \
  --lat 30.1328 --lon 118.1637 --elev 1864 \
  --date 2026-12-16 --days 3 --name 黄山
```

实测输出摘要（2026-12-14 拉取 12-16 ~ 12-18 黄山 1864 m 四模型，风速单位 `m/s`；能见度只有 GFS 一家低于 200 m，按单模型规则降为黄灯）：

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
    "min_temp_c": -11.7,
    "surface_flags": ["ICE_RISK"]
  },
  "days": [
    {
      "date": "2026-12-16",
      "risk_level": "CAUTION",
      "model_agreement": "LOW",
      "segments": {
        "morning":   { "window": "06:00-12:00", "median": { "temp_c": -9.6, "apparent_c": -14.1, "gust_ms": 5.5 } },
        "afternoon": { "window": "12:00-18:00", "median": { "temp_c": -8.8, "apparent_c": -13.2, "gust_ms": 5.1 } },
        "night":     { "window": "18:00-05:00", "median": { "temp_c": -9.3, "apparent_c": -13.2, "gust_ms": 4.7 } }
      }
    }
  ],
  "gear_checklist": [
    { "item": "3L 防水硬壳冲锋衣 + 防水雨裤 + 密封袋装备用干内层/干袜 + 背包防雨罩", "category": "clothing", "priority": "REQUIRED" },
    { "item": "高蓬厚羽绒服（静态保暖）+ 双层防风手套 + 护耳保暖帽/面罩 + 保温杯热水", "category": "clothing", "priority": "REQUIRED" },
    { "item": "冰爪 + 登山杖", "category": "footwear_traction", "priority": "REQUIRED" }
  ]
}
```

### 3. 渲染 PDF 简报

```bash
python3 scripts/analyze_route.py route track.gpx --date 2026-12-19 > /tmp/analysis.json
python3 scripts/render_report.py /tmp/analysis.json --brief /tmp/brief.json --name 线路名 --preset mobile
# → ~/.config/hiking-weather-check/reports/2026-12-19_线路名_手机版.pdf；--preset a4 / both；无 Chrome 时退出码 3
```

brief JSON 的字段和字数上限见 `scripts/render_report.py` 文件头，超长字段会被截断并在 `warnings` 里列出。

### 4. 冷启动建档与行后自校准（`calibrate` 模式）

```bash
# 初始化 ~/.config/hiking-weather-check/profile.md（已有时不覆盖）
python3 scripts/analyze_route.py calibrate --init

# 根据实测轨迹自动计算并平滑更新 pace_factor（安全保留下方 Markdown 装备库）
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

- 气象模型网格分辨率有限（ECMWF ~9 km、GFS ~13 km），微地形沟谷涡流或背风涡无法从网格预报获取；`spot` 模式请尽量提供实测山顶海拔。
- 数据来源：[Open-Meteo](https://open-meteo.com/)（CC-BY 4.0，免 key，非商业用途请遵守其日额度条款）。
- 本工具仅作决策辅助，**不替代当地气象台官方预警（台风/暴雨/雷电/大风预警压过本地计算）、专业向导与实地观察**。

## License

MIT © 2026 Eric Wang

---

<sub>English: A cross-agent hiking weather risk & gear suitability skill (`agentskills.io` compatible, zero dependencies, Python 3.9+ stdlib). Parses GPX routes (elevation smoothing, DEM coordinate check, topology detection, multi-day camp splitting, Naismith ETA) or single peaks, fetches 4 Open-Meteo models + pressure-level upper winds + 48h ground state, enforces hard safety guardrails, and generates a route+weather Gear Suitability Checklist reconciled against your local `profile.md`. Data: Open-Meteo (CC-BY 4.0).</sub>
