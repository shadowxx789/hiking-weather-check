# hiking-weather-check

**跨 Agent 户外徒步气象风控 Skill** —— 基于 **Open-Meteo 四模型 + 高空气压层** 与 **GPX 轨迹**，输出 `GO / CAUTION / NO-GO` 裁决、最晚折返点、时空节点速览与个人装备对账单。

> 大多数户外事故不是因为预报不准，而是因为拿山下城市的预报决定了山脊上的行程。

## 核心特点

1. **计算与推理分离**：轨迹去噪平滑、DEM 坐标系检测、拓扑识别、5–8 关键航点抽稀、Naismith ETA、四模型中位数/最坏值/分歧度、硬安全红线与**综合线路+天气的装备适配性核查清单（`gear_checklist`）**全部由 `scripts/analyze_route.py` 确定性计算，输出紧凑 JSON；Agent 结合 `profile.md` 真实库存逐项核查装备是否足够。
2. **零第三方依赖**：纯 Python 3.9+ 标准库（无需 `pip install`、无需 API key），适配各类受限 Agent 沙箱环境。
3. **四模型 + 高空气压层**：一次 HTTP GET 批量拉取 `ecmwf_ifs025`、`gfs_seamless`、`icon_seamless`、`cma_grapes_global`，按最高海拔自动附加 `850hPa` / `700hPa` / `600hPa` 高空风温，并附带 `past_days=2` 判断暗冰与泥泞。
4. **防呆安全护栏（Safety Floor）**：个人偏好可收紧舒适阈值，但严禁静默覆盖致命级气象红线（强雷暴、暴露极端阵风、强湿冷失温、能见度 < 200 m、暴雨山洪、营地夜间极端天气）。

## 目录结构

```text
hiking-weather-check/
├── SKILL.md                      # 核心入口：开放标准元数据、执行流程与四段简报模板
├── scripts/
│   └── analyze_route.py          # 确定性计算引擎（纯 Python 标准库，支持 route / spot 双模式）
└── references/
    ├── risk_matrix.md            # 分级风控红绿灯标准、硬安全护栏与场景修正系数表
    ├── layering_guide.md         # 按温区、阵风（m/s）、降水/暗冰的分层穿衣参考
    ├── profile_template.md       # 冷启动建档用的默认个人画像模板
    ├── open-meteo-api.md         # Open-Meteo 多模型接口实测要点与坑位记录
    └── gpx-coordinates.md        # GPX 坐标系 DEM 对照判定法与 GCJ-02 纠偏公式
```

用户私有数据（跨 Agent 共享，不随 Skill 更新覆盖）：

```text
~/.config/hiking-weather-check/
├── profile.md                    # 顶部 JSON 硬参数 + 下方 Markdown 软偏好与装备库存清单
└── cache/                        # 按「网格 + 日期 + 模型」本地缓存（TTL 2 小时）
```

## 快速开始

无需 API key、无需安装依赖、Python 3.9+：

```bash
git clone https://github.com/shadowxx789/hiking-weather-check.git
cd hiking-weather-check
```

### 1. GPX 轨迹评估（`route` 模式，支持单日与多日营地拆分）

```bash
# 单日轻装
python3 scripts/analyze_route.py route /path/to/track.gpx \
  --date 2026-12-19 --start-time 07:30 --style day_light --party group

# 多日重装（按 --camps 指定里程/营地名；省略则按 GPX <wpt> 营地标记或每日工时自动切分）
python3 scripts/analyze_route.py route /path/to/multi_day.gpx \
  --date 2026-12-19 --style heavy_camp --party solo --camps 10.5,22.0
```

- 默认按 WGS-84 读取并通过 Open-Meteo `/v1/elevation` 做 DEM 海拔对照检测坐标系；检测到疑似 GCJ-02 时**不自动纠偏**，由 Agent 向用户确认来源后再加 `--coord gcj02` 重跑（不修改原文件）。
- 若 GPX 缺失 `<ele>`，自动调用 Open-Meteo `/v1/elevation` 补全海拔并标注 `ele_source: "dem_fallback"`。
- 支持 `--style day_light|multi_hut|heavy_camp` 与 `--party solo|group|beginner` 动态叠加场景修正；多日行程按营地拆分并逐夜独立评估 20:00–07:00 营地低温、阵风与降雪。

### 2. 无轨迹单点多日挑窗口（`spot` 模式）

```bash
python3 scripts/analyze_route.py spot \
  --lat 30.1328 --lon 118.1637 --elev 1864 \
  --date 2026-12-16 --days 3 --name 黄山
```

实测输出摘要（2026-12-14 拉取 12-16 ~ 12-18 黄山 1864 m 四模型，风速单位 m/s）：

```json
{
  "meta": {
    "mode": "spot",
    "name": "黄山",
    "ele_m": 1864,
    "pressure_levels": ["850hPa"],
    "models": ["ecmwf_ifs025", "gfs_seamless", "icon_seamless", "cma_grapes_global"]
  },
  "safety_override_alerts": [
    "2026-12-17 午后: 能见度低于 200 m（160 m）——导航失效红线。",
    "2026-12-18 上午: 能见度低于 200 m（80 m）——导航失效红线。"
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
  ]
}
```

### 3. 冷启动建档与行后自校准（`calibrate` 模式）

```bash
# 初始化 ~/.config/hiking-weather-check/profile.md（已有时不覆盖）
python3 scripts/analyze_route.py calibrate --init

# 根据实测轨迹自动计算并平滑更新 pace_factor（安全保留下方 Markdown 装备库）
python3 scripts/analyze_route.py calibrate --gpx /path/to/actual.gpx --apply
```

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

## 已知局限与免责声明

- 气象模型网格分辨率有限（ECMWF ~9 km、GFS ~13 km），微地形沟谷涡流或背风涡无法从网格预报获取；`spot` 模式请尽量提供实测山顶海拔。
- 数据来源：[Open-Meteo](https://open-meteo.com/)（CC-BY 4.0，免 key，非商业用途请遵守其日额度条款）。
- 本工具仅作决策辅助，**不替代当地气象台官方预警（台风/暴雨/雷电/大风预警压过本地计算）、专业向导与实地观察**。

## License

MIT © 2026 Eric Wang
