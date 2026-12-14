---
name: hiking-weather-check
description: 户外徒步气象风控与装备决策：基于 GPX 轨迹或单点坐标，拉取 Open-Meteo 四模型与高空气压层预报，输出 GO/CAUTION/NO-GO 裁决、最晚折返点、时空节点速览与个人装备对账单。Use when 用户询问某条轨迹或某座山某天能不能去、挑窗口期、装备穿衣建议、山上下撤判断，或行后复盘校准配速与装备档案。
---

# hiking-weather-check

基于 **Open-Meteo 四模型**与 **GPX 轨迹**的户外徒步气象风控 Skill。遵循「计算与推理分离」原则：轨迹平滑、坐标系检测、Naismith ETA、多模型中位数/最坏值/离散度与硬安全红线全部由 `scripts/analyze_route.py` 确定性算出；你负责结合 `~/.config/hiking-weather-check/profile.md` 中的个人偏好与真实装备库存，输出清晰可执行的四段简报。

## When to Use

- 用户提供 GPX 轨迹，问某天能不能去、几点最晚折返、该带什么装备
- 用户暂无 GPX，想对比某座山未来 3–7 天哪天窗口期最佳
- 用户已在山上犹豫是否下撤——此时只给**折返时刻 + 一条最硬的证据**，不要发完整四段报告
- 用户行后反馈实际耗时、体感或新购装备，需要更新个人画像自校准

---

## 执行流程

### 1. 提取上下文与最小化追问

优先从用户原话和 GPX 自动提取信息：
- **必填核心**：有 GPX 文件路径（走 `route`），或有山峰坐标 + 实测最高海拔（走 `spot`）；以及目标日期（或对比天数）。
- **单次出行场景（`trip_context`）**：`--style`（`day_light` / `multi_hut` / `heavy_camp`）、`--party`（`solo` / `group` / `beginner`）、`--start-time`（默认 `07:30`）。
- **最小化追问策略**：仅在强影响结论的关键变量缺失时（如既无 GPX 也无坐标、或日期完全未知），用**一句话**确认；其余走默认值，并在报告顶部透明标注本次默认假设。

### 2. 读取个人画像

检查是否存在 `~/.config/hiking-weather-check/profile.md`：
- 若存在：读取其中的**软偏好、一票否决项与真实装备库存清单**（顶部 JSON 硬参数由脚本自动读取）。
- 若不存在：不要阻断本次评估，先按默认基线跑完并出报告，最后执行「冷启动自动建档」。

### 3. 调用计算脚本

使用 Python 3（仅标准库，无第三方依赖）运行 `scripts/analyze_route.py`：

- **GPX 轨迹模式（`route`）**：
  ```bash
  # 单日路线
  python3 scripts/analyze_route.py route /path/to/track.gpx \
    --date 2026-12-19 --start-time 07:30 --style day_light --party group

  # 多日重装/小屋（营地拆分优先级：--camps > GPX <wpt> 营地标记 > 按每日工时自动切分）
  python3 scripts/analyze_route.py route /path/to/multi_day.gpx \
    --date 2026-12-19 --style heavy_camp --party solo --camps 10.5,22.0
  ```
- **单点多日对比模式（`spot`）**：
  ```bash
  python3 scripts/analyze_route.py spot --lat 30.1328 --lon 118.1637 --elev 1864 \
    --date 2026-12-15 --days 3 --name 黄山
  ```
- **冷启动建档 / 行后配速自校准（`calibrate`）**：
  ```bash
  # 初始化默认画像（不会覆盖已有文件）
  python3 scripts/analyze_route.py calibrate --init

  # 用实测轨迹校准配速并安全写回顶部 JSON（保留下方 Markdown 装备库）
  python3 scripts/analyze_route.py calibrate --gpx /path/to/actual.gpx --apply
  ```

若脚本报错退出（如超出 Open-Meteo 15 天预报上限、断网或 429 耗尽），**直接如实报告错误原因，绝不编造数据或输出半份判定**。

### 4. 检查坐标系检测结果（`meta.coord_check`）

脚本默认按 WGS-84 读取并通过 DEM 海拔对照法检测坐标系，**检测到疑似 GCJ-02 时绝不自动纠偏**，而是照原样输出并在 `meta.coord_check` 中给出判定与误差证据（`as_is` 与 `if_gcj02` 的中位误差和相关系数 `r`）。

当 `meta.coord_check.detected == "suspected_gcj02"` 时，必须向用户展示两种假设下的 DEM 误差与 `r`，并**严格按以下顺序**发问：
1. **先问**：这条轨迹是从哪里导出的（哪个 App 或设备）？
2. **再问**：要不要按 GCJ-02 纠偏重算？（说明不会修改原 GPX 文件）

仅在用户明确同意后，追加 `--coord gcj02` 重跑脚本。

### 5. 输出标准化四段简报

严格按以下四段结构输出（手机可读、短句直给、数字带单位、风速用 **m/s**）：

> **硬安全护栏（Safety Floor）**：只要 `safety_override_alerts` 数组**非空**，必须在整份报告的**第一行**用醒目警示列出所有触发红线，严禁被个人偏好淡化或覆盖。

#### 一、顶部裁决
- 明确给出：`GO（绿灯）` / `CAUTION（黄灯，附条件出行）` / `NO-GO（红灯，建议改期）`。
- 用 **2 句话**说明决定性原因，**明确区分「安全风险」与「体验/偏好落空」**（例如安全可行但大概率白墙无景，须讲清属于体验落空而非致命风险）。
- **装备适配联动规则**：若第四段核查发现存在未解决的 `REQUIRED` 必备装备缺口（如触发 `ICE_RISK` 却无冰爪、日落余量不足却无头灯、重装露营却无达标睡袋/帐篷），即使气象本身未触及红灯，顶部裁决也**必须**相应降级为 `CAUTION（补齐装备后可行）` 或 `NO-GO`。
- 一行透明标注本次默认假设（出发时间、负重、队伍、模型组合、是否已加载 `profile.md`）。

#### 二、关键风险与时间卡点
- 最差路段与核心风控 `flags`（依据 `references/risk_matrix.md`）。
- 过去 48h 地面状态（`past_48h_ground`：暗冰 `ICE_RISK` / 泥泞 `MUD_RISK` / 积雪 `SNOW_COVER`）。
- 多模型分歧点（`model_agreement` 为 `MEDIUM`/`LOW` 的时段，或 `POST_MIDPOINT_SPREAD` 后半程分歧；超过 72h 预报必须标注「临行前 12h 复跑」）。
- **最晚折返时间**（`point_of_no_return.latest_turnaround`）与日落余量（`daylight_buffer_min`）；若 `topology_uncertain` 为真，注明「拓扑存疑」。
- 如有 `scenery_info`（雾凇/云海/白化弱信号），作为 **INFO 景观看点**单列一句，注明不参与裁决（云海/白化须说明接口无云顶高度）。

#### 三、时空节点速览表
- **`route` 单日模式**：按时间顺序展示 `起点 → 垭口/山顶 → 折返临界点 → 终点`（重装加 `营地夜间`）的 **中位数预期值** 与 **最坏值（含高空风 `upper_wind_ms`）** 及模型一致性。
- **`route` 多日模式**：按 `Day 1 → Camp 1 夜间 → Day 2 → ...` 逐日列出每日里程/爬升/日落余量、关键航点与**每一夜营地独立评估**（最低温、体感最低、最坏阵风、降雪与营地 flags）。
- **`spot` 模式**：按日期横向对比每日风险等级、上午/午后/夜间三段的关键指标、模型一致性与景观看点，并给出首选日期。
- 若存在 `low_sample_fields`（如仅两家模型有值的 `visibility`、`freezing_level_height`），在表下用一句话注明「样本偏少」；若 `meta.ele_source == "dem_fallback"`，注明轨迹缺海拔已由 90 m DEM 补全。

#### 四、装备适配性核查（Checklist）与穿着策略
综合脚本输出的 `gear_checklist`（已结合线路距离/爬升/日落余量 + 气象/路面/营地最坏值确定性生成）、`references/layering_guide.md` 与 `profile.md` 真实库存，拆分为两小块：

1. **装备适配性核查 Checklist**（逐项对照 `gear_checklist` 与个人库存，明确给出「够不够」结论）：
   - `- [x] ✅ 已适配`：库存明确覆盖该项规格（点名具体带哪件，如「700 蓬厚羽绒服」「3L 硬壳 + 雨裤」「冰爪 + 雪套」）。
   - `- [ ] ⚠️ 需确认 / 边界适配`：库存未写明关键规格（如鞋防水/防滑等级、冰爪齿型、头灯流明与备用电池）或接近温标/防风边界，行前必须二次确认。
   - `- [ ] ❌ 装备缺口`：库存缺失 `REQUIRED` 必带项（须标明缺口风险；存在未解决的 `REQUIRED` 缺口时须联动顶部裁决降级）。
2. **动态 / 静态穿着切换策略**：明确行进层、暴露山脊防风层、停歇/垭口/营地静态保暖层的切换时机。

> 末尾用一句话提醒：本判定不替代当地气象台官方预警（台风/暴雨/雷电/大风预警压过本地计算）与实地观察。

---

## 闭环机制

### 冷启动自动建档
当 `meta.profile_loaded == false` 时，先完整输出本次评估报告，然后在文末用 **3–4 个简短问题**引导用户建立本地档案：
1. 平时配速节奏偏快、标准还是偏慢（含拍照休息）？希望日落前至少留多少分钟余量？
2. 个人舒适体感最低温和能接受的最大阵风大概是多少？有没有体验级一票否决项（如排斥白墙、泥泞或淋雨）？
3. 常用核心服装与技术装备有哪些（硬壳、羽绒克重、冰爪、登山杖、露营睡袋温标等）？

用户回复后，先运行 `python3 scripts/analyze_route.py calibrate --init`（或按 `references/profile_template.md`）生成 `~/.config/hiking-weather-check/profile.md`，再用 `calibrate --apply` 写入硬参数，并在下方 Markdown 填入软偏好与装备清单。

### 行后复盘自校准
当用户爬完后反馈实际耗时、实测 GPX、体感冷暖或新购装备时：
- 运行 `python3 scripts/analyze_route.py calibrate --gpx <track.gpx> [--actual-hours H] --apply` 自动按指数平滑更新 `pace_factor`（及其他明确调整的硬参数），脚本只会替换顶部 JSON 代码块、完整保留下方 Markdown。
- 如有新购或淘汰装备，同步更新下方 Markdown 装备库存清单，并简短确认变更项。

---

## 文件索引

- `scripts/analyze_route.py` —— 确定性计算引擎（Python 3.9+ 标准库，`route` / `spot` 双模式）
- `references/risk_matrix.md` —— 四层风控红绿灯标准、硬安全护栏与场景修正系数表
- `references/layering_guide.md` —— 按温区、阵风（m/s）、降水/暗冰的分层穿衣策略
- `references/profile_template.md` —— 冷启动建档用的个人画像模板
- `references/open-meteo-api.md` —— Open-Meteo 接口约定与实测注意事项
- `references/gpx-coordinates.md` —— GPX 坐标系 DEM 对照判定法与 GCJ-02 纠偏公式
