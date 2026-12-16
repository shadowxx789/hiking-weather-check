# hiking-weather-check

[English](README.md) | 简体中文

**户外徒步气象风控 Agent Skill。** 把 GPX 轨迹或一座山和出行日期交给你的 AI Agent，它会拉取 Open-Meteo 四家模型预报，给出 `GO / CAUTION / NO-GO` 裁决、逐小时降水、最晚折返时间、按体重估算的饮水与路粮、途中在哪补水和几点吃东西，以及对照你个人库存的装备核查，并生成手机版或 A4 版 PDF 简报。独行时另给一张可以转发给家人的报备卡。

适用于 Claude Code、Codex、Cursor 等支持 [Agent Skills](https://agentskills.io) 标准的 Agent。

> 大多数户外事故不是因为预报不准，而是因为拿山下城市的预报决定了山脊上的行程。

---

## 安装

把这句话发给你的 AI Agent：

```text
请安装这个 Skill：https://github.com/shadowxx789/hiking-weather-check ，按仓库里的 INSTALL.md 操作。
```

Agent 会自己完成克隆、自检和环境检查，具体步骤写在 [`INSTALL.md`](INSTALL.md)。以后要更新，就让它「更新 hiking-weather-check」。

---

## 使用流程

1. 把 GPX 轨迹（或山峰名称 + 海拔）和出行日期发给 Agent。没给日期时，Agent 会先问一句，不会自己猜。有影响行程的情况顺口说一句就行，比如「一个人去」「垭口有泉水」「末班车 16:30」，Agent 会传给脚本。
2. Agent 运行 `scripts/analyze_route.py` 拉取四家模型预报并算出裁决依据。
3. 渲染前 Agent 会问你要哪种版式：**手机版**、**A4 打印版**，或两份都要。选过一次后同一对话里沿用，也可以记进 `profile.md`。
4. 聊天里收到四行摘要（裁决、最晚折返时间、降水一句话、带多少水和路粮）和 PDF。独行时另附一段报备卡，可以直接转发给留守的人。
5. 行后把实测轨迹或耗时、实际喝了多少水吃了多少路粮发给 Agent，它会校准你的个人配速和补给倍率。

---

## 核心特点

1. **计算与推理分离**：轨迹平滑（70 m 距离窗口）、DEM 坐标系检测、拓扑识别（`out_and_back` / `loop` / `traverse`）、5–8 个关键航点、Naismith + 陡降修正 ETA、四模型中位数/最坏值/分歧度、硬安全红线、降水时间线和装备核查全部由 `scripts/analyze_route.py` 确定性计算。Agent 只负责结合你的偏好写结论。
2. **零第三方依赖**：计算部分是纯 Python 3.9+ 标准库，无需 `pip install`、无需 API key。PDF 渲染使用本机已装的 Chrome/Chromium，没有时退回 Markdown。
3. **四模型 + 高空气压层**：一次 HTTP GET 批量拉取 `ecmwf_ifs025`、`gfs_seamless`、`icon_seamless`、`cma_grapes_global`，按最高海拔附加 `850hPa` / `700hPa` / `600hPa` 高空风温，并附带 `past_days=2` 判断暗冰、积雪与泥泞。
4. **降水逐模型拆开看**：按小时列出四家各自的降水量、概率、降雪和相态，对上你那一小时走到哪个节点，结论写成「午后 1/4 家报小雪，GFS 累计 2.7 mm，ECMWF / ICON 为 0」。冻毛毛雨、冻雨单独标出是哪家、几点报的。
5. **硬安全红线不可覆盖**：个人偏好只能收紧阈值，不能放过致命级红线（强雷暴、极端阵风、强湿冷失温、中暑（热指数 ≥ 41°C 且日照强，持续 ≥ 2 h）、能见度 < 200 m、暴雨山洪、营地夜间极端天气）。能见度、CAPE、冻结层这类只有两家模型给值的字段，单家越线降为黄灯并注明是哪家，两家都越线才算红线。
6. **高温与湿度**：用各家模型的气温和露点算热指数。`HEAT_STRESS`（热指数 ≥ 32°C）让裁决至少为 `CAUTION`，防晒装备升为必带；紫外线指数 ≥ 6（`UV_HIGH`，只有 GFS 给值）只作提醒，不参与裁决。
7. **积雪减速计入 ETA**：按行前 48 h 降雪分档放慢配速，最晚折返时间随之重算；也可以用 `--no-snow-pace` 关闭。
8. **装备对照你的真实库存**：`profile.md` 里每件装备标「有 / 暂无 / 未写」，脚本据此给出 ✅ / ⚠️ / ❌。必带项是「暂无」时，裁决最高只能是 `CAUTION`。积雪或大风天会把手套、急救包单独列出。
9. **补给按体重和线路估算**：按体重 + 负重、距离、爬升下降、行进时长、气温、湿度（热指数）和日照，算出要带多少水、多少克路粮（多日逐日列出，另算营地用水和正餐），并提示电解质、保温杯热水和途中补水。水壶/水袋总容量作为「水具」进入装备核查。所有用量都是按你本人体重算的每人用量；结伴时附「每重 / 轻 10 kg 增减多少」，同伴按自己体重换算。`profile.md` 没填体重时按 70 kg 估算并注明。
10. **途中补水**：GPX 航点里的泉、溪、山庄、小卖部（或你确认过的水源）算成「出发带 X L，在 km Y 补到 Z L」。
11. **进食时间**：路粮按每 1–1.5 h 一次排开，尽量落在有名字的节点上。
12. **余量跟着风险走**：独行、日落或回程余量不足、积雪减速时，备用水和应急粮各上调一档。
13. **回程交通截止**：末班车、约好的接驳（`--latest-finish`）和日落比较，取更紧的那个倒推最晚折返。
14. **独行报备卡**：一段纯文本，写明线路、起点、折返、预计下山和「几点没消息就报警」。
15. **2500–3500 m 提醒**：这个海拔段加高反、睡眠海拔和防晒提醒；3500 m 以上照旧修正配速和阈值。
16. **多日营地拆分与行后自校准**：按 `--camps` > GPX `<wpt>` 营地标记 > `--max-day-hours` 的优先级拆分多日行程，逐夜评估 20:00–07:00 营地气象；可用实测轨迹平滑校准 `pace_factor`。

---

## 行程细节

天气只是一半。下面这些功能管的是带多少、几点吃、几点必须下山、谁知道你在哪。示例来自牛王寨蝴蝶线（17 km，爬升 1420 m，2026-12-19，07:30 出发，体重 70 kg）。

### 途中补水

脚本读取 GPX 航点名称里含「水源、取水、泉、溪、山庄、小卖部、补给」、离轨迹 300 m 以内的点，「温泉」不算。当天饮水按行进时间分到每一段，每段都带上备用水：

```text
出发带 1.7 L，在 km 3.0（柿子林）补到 1.8 L，在 km 8.5（水源）补到 2.3 L（泉水溪水过滤后再喝）
```

- 只从航点名识别出来的水源标「**未确认**」，因为可能干涸或关门。确认之前，装备核查里的水具容量仍按全天准备。
- 你知道哪里确定有水，就告诉 Agent，或者加 `--water-sources 8.5,柿子林`（里程 km 或航点名）。确认过的水源让水具只需装下最长的一段（示例里从 3.6 L 降到 2.3 L）。
- 泉、溪会在装备核查里加「净水片/滤水器」；山庄、小卖部按能买水处理。

### 进食时间

当天路粮按每 1.0–1.5 h 一次分开吃。某次离有名字的节点不到 20 min，就挪到那个节点上，方便在路上认。补给节里只占一行：

```text
进食：08:48 km 1.5 · 10:07 km 4.1 · 11:26 km 7.3 · 12:48 起风尖 · 14:04 临崖 · 15:36 陡降段，每次约 300 kcal（70 g）
```

### 余量跟着风险走

基础余量是备用水 0.5 L、应急粮 400 kcal。下面每一条各加 0.25 L 和 200 kcal，可以叠加：

| 条件 | 什么时候算 |
| :--- | :--- |
| 独行 | `--party solo` |
| 日落余量不足 | 预计下山距日落少于要求的余量 |
| 回程余量不足 | `--latest-finish` 比日落更紧，预计到达离截止不到 30 min |
| 积雪减速 | 行前 48 h 降雪让 ETA 变慢 |

这几种情况最容易在山上多待几个小时。上调只加在余量上，不影响行后校准用的计划量。

`profile.md` 的「耐寒与出汗体质」写了「**易出汗**」、`water_factor` 又还没校准时，饮水按 ×1.2 起算。第一次校准之后，以实测的倍率为准。

### 回程交通截止

下山后还要赶车时用：乡村公交、景区接驳、约好的司机、索道末班。跟 Agent 说「末班车 16:30」，或加 `--latest-finish 16:30`。脚本算两个「最晚到达时间」，取更早的那个：

- 日落：17:12 减去你的日落余量（60 min，独行再加 30）；
- 回程：发车时间减 30 min。

示例线路结伴走，按日落最晚 12:49 折返；末班车 15:30 时提前到 11:37，简报关键数里的「日落余量」换成「回程余量」。末班车很晚（比如 20:00）时结果不变。自驾或下山后不赶时间，就不用加。

### 独行报备卡

`trip_card` 是给留守的人的一段话。Agent 在四行摘要后面用代码块发出来，可以直接转发。独行必给，结伴要了才给：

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

- 报警时间 = 预计下山 + 2 h，用 `--alert-buffer-h` 可改。
- 线路名和起点名从 GPX 里读（两步路导出的文件都有），`--name` 可以改线路名。
- 国内写 110 / 119 / 120；国外由 Agent 补当地急救电话（欧洲 112、美国 911）。
- 多日行程逐日列出预计到达每个营地的时间。

### 2500–3500 m

最高点在这个范围的线路，风险节会加几条提醒：高反症状和什么时候停止上升、下撤；过夜时营地的睡眠海拔；紫外线更强。装备核查加「防晒霜 + 墨镜 + 唇膏」（推荐）。这一档的配速、阵风和低温阈值、饮水**暂不修正**，简报会写明。3500 m 以上照旧按已有系数修正配速、阈值和饮水。

### 健康信息（可选）

Skill 不会主动问健康情况。你提起时，Agent 才会在本机 `profile.md` 里加一节「健康信息（仅本地）」，写常用药、过敏、慢性病，只用来提醒你带药。这些内容不进脚本计算，不写进 PDF、报备卡和 `reports/`，Agent 也不给用药建议。随时可以让 Agent 删掉。

---

## 简报结构

PDF 和 Markdown 降级版都按下面七节输出（风速统一 `m/s`）：

1. **裁决与关键数**：`GO` / `CAUTION` / `NO-GO`、一句话结论和最多三条原因；距离/爬升、预计到终点、最晚折返、日落余量（末班车更紧时换成回程余量），决定裁决的那个数会高亮。命中硬安全红线时排在全文第一行。
2. **降水**：逐小时逐模型降水表（连续无降水的时段合并成一行）、「n/4 家报了」的结论句、冻毛毛雨/冻雨提示，以及单模型触发的说明（同一家模型、同一字段合并成一行，列出全部节点）。
3. **节点速览**：各节点的到达时间、最坏体感、最坏阵风和路面状态，配海拔剖面图（标折返线和暗冰节点）。
4. **风险与时间卡点**：最难路段、行前 48 h 地面状态（是预报还是实况会注明）、积雪配速修正、模型分歧大的时段、2500 m 以上的海拔提醒，以及固定一句「出发前确认是否封山、是否禁止用火」。
5. **补给**：每人饮水总量（含 0.5 L 余量，独行 / 日落或回程余量不足 / 积雪时上调）与路粮克数，多日逐日表和营地用量，估算依据（体重、负重），途中有水源时一句补水安排，以及一行进食时间点。
6. **装备核查**：按 ❌ → ⚠️ → ✅ 排序，缺口附替代方案。
7. **穿法**：行进层、山脊防风层、停歇保暖层的切换时机。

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
├── INSTALL.md                    # 给 Agent 看的安装与更新步骤
├── SKILL.md                      # 核心入口：执行流程、坐标系两问、七节简报与 PDF 版式规则
├── scripts/
│   ├── analyze_route.py          # 确定性计算引擎（纯 Python 3.9+ 标准库，route / spot / calibrate）
│   └── render_report.py          # 分析 JSON + brief → PDF，手机版 / A4 两个预设（需本机 Chrome/Chromium）
├── tests/
│   ├── test_supply.py            # 补给估算与补给校准的离线单元测试
│   ├── test_render.py            # 报告渲染辅助函数的离线单元测试
│   ├── test_heat.py              # 热指数、高温标签、湿度日晒补给与防晒装备的离线测试
│   ├── test_phase3.py            # 报备卡、补水计划、余量、进食时间与出汗体质的离线测试
│   ├── test_phase4.py            # 2500–3500 m 海拔档与回程截止的离线测试
│   ├── test_fixtures.py          # 用缓存的真实预报跑 route / spot 全流程（不联网）
│   └── fixtures/                 # test_fixtures.py 用的 Open-Meteo 响应（gzip）
└── references/
    ├── risk_matrix.md            # 红绿灯标准、硬安全红线、单模型规则、积雪配速与场景修正系数
    ├── layering_guide.md         # 分层穿衣策略与装备核查口径
    ├── supply_guide.md           # 饮水与路粮估算公式、系数与行后校准
    ├── profile_template.md       # 冷启动建档用的个人画像模板（三态装备清单）
    ├── open-meteo-api.md         # Open-Meteo 多模型接口实测要点与坑位记录
    └── gpx-coordinates.md        # GPX 坐标系 DEM 对照判定法与 GCJ-02 纠偏公式
```

用户私有数据（所有 Agent 共用，不随 Skill 更新覆盖）：

```text
~/.config/hiking-weather-check/
├── profile.md                    # 顶部 JSON 硬参数（含体重、补给倍率）+ 下方 Markdown 偏好与三态装备清单
├── reports/                      # PDF 简报：<日期>_<线路名>_手机版.pdf / _A4.pdf，以及同名 .analysis.json / .brief.json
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

# 独行，km 8.5 有确认的泉水，末班车 16:30
python3 scripts/analyze_route.py route /path/to/track.gpx \
  --date 2026-12-19 --party solo --water-sources 8.5 --latest-finish 16:30

# 多日重装（营地拆分优先级：--camps 里程或 <wpt> 名 > GPX <wpt> 营地标记 > --max-day-hours 自动切分）
python3 scripts/analyze_route.py route /path/to/multi_day.gpx \
  --date 2026-12-19 --style heavy_camp --party solo --camps 10.5,22.0 --pack-kg 14
```

- 默认按 WGS-84 读取，并用 Open-Meteo `/v1/elevation` 做 DEM 海拔对照检测坐标系。检测到疑似 GCJ-02 时**不自动纠偏**，由 Agent 先问轨迹来源、再问是否纠偏，确认后加 `--coord gcj02` 重跑（不修改原文件）。
- GPX 缺 `<ele>` 时自动用 DEM 补全海拔，并标注 `ele_source: "dem_fallback"`。
- GPX 自带时间与按个人配速的估算相差超过 30% 时，标注 `gpx_time_suspect`。两步路等平台的计划轨迹常带假时间。
- GPX 文件头 `<extensions>` 自带 `ElevationGain` / `Distance` / `TimeUsed`（两步路 GPSBabel 导出）时，读入 `meta.gpx_extensions`，报告关键数下方并列一行「轨迹自带 vs 脚本自算」。脚本爬升按 70 m 距离窗口平滑，和两步路自带值可差 3–4%；以自算值为准，文件值不参与裁决。
- 常用参数：`--style day_light|multi_hut|heavy_camp`、`--party solo|group|beginner`、`--pace`（临时覆盖配速系数）、`--no-snow-pace`（关闭积雪减速）、`--use-gpx-time`、`--pack-kg`（本次背包总重，用于补给估算；默认 6 / 9 / 15 kg）、`--name`（报备卡上的线路名，默认取 GPX 内的轨迹名）、`--water-sources 8.5,柿子林`（用户确认的途中水源，里程 km 或 `<wpt>` 名称）、`--alert-buffer-h 2`（报备卡报警缓冲小时）、`--latest-finish 16:30`（回程交通截止）。

`route` 输出里的主要字段：

| 字段 | 内容 |
| :--- | :--- |
| `safety_override_alerts` | 硬安全红线，非空时报告第一行警示 |
| `single_model_alerts` | 只有一家模型越过红线阈值、已降为黄灯的项，写明是哪家和其他家读数 |
| `route_summary` | 距离、爬升、预计耗时、到终点时间、日落余量、`point_of_no_return`（折返点与最晚折返时间）、`snow_pace` |
| `past_48h_ground` | 行前 48 h 降水、降雪、最低温、路面标签；`is_forecast` 表示这段大部分是预报 |
| `precip_timeline` | 出行日 06:00 到日落的逐小时逐模型降水，含位置、相态和结论句 |
| `waypoints` | 各节点到达时间、中位数/最坏值、风险标签；`precip_window_mm` 是到达前后各 1 h 的累计降水；`heat_index_c`（热指数，≥ 27°C 才有值）、`rh_pct`、`shortwave_wm2`；`uv`（紫外线，只有 GFS） |
| `supply_plan` | 每人饮水与路粮：逐日能量、水量、路粮克数，营地用量，总量与余量，估算依据和提醒。`per_10kg_body` 是体重每增减 10 kg 水（L）和食物（g）的增减量；`planned_for_calibrate` 是 `calibrate --water-planned-l` / `--food-planned-g` 要的计划量 |
| `supply_plan.refill` | 途中水源（`sources`，各带 `confirmed`）、逐日出发带水量与补水量、需要的水具容量（`capacity_l`），`text` 是现成的一句话；没有水源时为 `null` |
| `supply_plan.eat_schedule` | 进食时间点：时间、km、地点（落在关键节点时 `at_node` 为真）、kcal 和克数 |
| `supply_plan.reserve_reasons` | 余量上调的原因（独行 / 日落余量不足 / 回程余量不足 / 积雪减速） |
| `route_summary.finish_deadline` | 起作用的下山截止（`source`：`sunset` 日落或 `latest_finish` 回程），`arrive_by`、余量，以及两者各自的 `checks` |
| `route_summary.altitude` / `meta.altitude` | 海拔档（`<2500` / `2500-3500` / `>3500`）和提醒句 |
| `trip_card` | 给留守人的报备卡：`required`（独行为真）、`alert_at`、`rescue_numbers`，完整纯文本在 `text` |
| `gear_checklist` / `gear_status` | 装备清单、对照库存的状态，以及必带缺口导致的裁决上限 |
| `meta.gpx_extensions` | GPX 文件自带的 `elevation_gain_m`（m）、`distance_m`（m）、`time_used_h`（h），读不到为 `null`，三项全无时 `present: false`；只作对照 |

### 2. 无轨迹单点多日挑窗口（`spot` 模式）

```bash
python3 scripts/analyze_route.py spot \
  --lat 30.1328 --lon 118.1637 --elev 1864 \
  --date 2026-12-16 --days 3 --name 黄山 --hours 7
```

`--hours` 可选：给了计划行进小时数，才会在每个日期下输出 `supply_plan`。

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
- brief 是 Agent 写的一份短 JSON（裁决、一句话结论、原因、风险、补给建议、装备、穿法），字段和字数上限见 `scripts/render_report.py` 文件头。不传 `--brief` 时只渲染数据部分，装备按脚本判定的状态列出。
- 超长字段会被截断，并在返回 JSON 的 `warnings` 里列出。A4 版超过 2 页时返回 `warning`。
- 分析 JSON 和 brief 会复制到 PDF 旁边，命名为 `<日期>_<线路名>.analysis.json` / `.brief.json`（路径在返回 JSON 的 `saved`）。行后校准和复跑对比从这里读上一版；同日期同线路再渲染会覆盖。
- 找不到 Chrome/Chromium 或转换失败时退出码为 3，HTML 仍会写出，Agent 改发 Markdown 简报。

### 4. 冷启动建档与行后自校准（`calibrate` 模式）

```bash
# 初始化 ~/.config/hiking-weather-check/profile.md（已有时不覆盖）
python3 scripts/analyze_route.py calibrate --init

# 根据实测轨迹计算并平滑更新 pace_factor（只改顶部 JSON，保留下方装备清单）
python3 scripts/analyze_route.py calibrate --gpx /path/to/actual.gpx --apply

# 写入体重；按实际喝掉的水、吃掉的路粮平滑更新 water_factor / food_factor
python3 scripts/analyze_route.py calibrate --body-weight-kg 68 \
  --water-planned-l 2.7 --water-used-l 3.2 --food-planned-g 470 --food-used-g 350 --apply
```

计划量取自 `reports/<日期>_<线路名>.analysis.json` 里的 `supply_plan.planned_for_calibrate`。

离线测试（补给、校准、高温、渲染、报备卡、补水、海拔、回程截止，以及用缓存预报跑的全流程）：`python3 -m unittest discover tests`。

---

## 支持的 Agent 与安装路径

本 Skill 遵循 Agent Skills 开放标准（`agentskills.io`），只用 `name`、`description` 两个核心字段，目录自包含。支持这个标准的 Agent 都能用，常见的安装路径如下：

| 主流 Agent | 项目级路径 | 全局个人路径 |
| :--- | :--- | :--- |
| **OpenAI Codex** | `.agents/skills/` | `~/.agents/skills/` |
| **OpenCode** | `.agents/skills/` 或 `.claude/skills/` | `~/.agents/skills/` 或 `~/.claude/skills/` |
| **Cursor** | `.agents/skills/`、`.cursor/skills/` | `~/.agents/skills/`、`~/.cursor/skills/` |
| **Gemini CLI** | `.agents/skills/` 或 `.gemini/skills/` | `~/.agents/skills/` 或 `~/.gemini/skills/` |
| **GitHub Copilot** | `.agents/skills/`、`.github/skills/` | `~/.copilot/skills/` |
| **Claude Code** | `.claude/skills/` | `~/.claude/skills/` |
| **Hermes** | — | `~/.hermes/skills/` |

---

## 已知局限与免责声明

- 气象模型网格分辨率有限（ECMWF 约 9 km、GFS 约 13 km），沟谷涡流、背风涡等微地形效应无法从网格预报获取；`spot` 模式请尽量提供实测山顶海拔。
- 积雪配速系数（5–10 cm ×1.1、10–20 cm ×1.25、≥20 cm ×1.4）是暂定值，还没有用雪天实测轨迹校准。Agent 首次触发时会问你是否认可。
- 「GFS 在降水天常报偏低能见度」目前只是几次实测的观察，没有用实况数据核对过。单模型降级规则是按「样本只有两家」设计的，不依赖这个判断。
- 饮水与路粮系数是暂定经验值（含湿度/热指数和日晒系数），没有用个人实测校准。行后用实际消耗校准 `water_factor` / `food_factor`。
- 高温阈值（热指数 32 / 41 / 54°C）取自 NWS 热指数分档，没有用徒步实测核对；紫外线指数只有 GFS 一家给值。
- 2500–3500 m 只加提醒，配速和风、冷阈值没有按海拔修正；回程截止要求提前 30 min 到达是暂定值。
- PDF 渲染依赖本机 Chrome/Chromium；没有时只能拿到 Markdown 简报。
- 数据来源：[Open-Meteo](https://open-meteo.com/)（CC-BY 4.0，免 key，非商业用途请遵守其日额度条款）。
- 本工具仅作决策辅助，**不替代当地气象台官方预警（台风/暴雨/雷电/大风预警压过本地计算）、专业向导与实地观察**。

## License

MIT © 2026 Eric Wang
