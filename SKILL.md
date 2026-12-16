---
name: hiking-weather-check
description: 户外徒步气象风控与装备决策：基于 GPX 轨迹或单点坐标，拉取 Open-Meteo 四模型与高空气压层预报，输出 GO/CAUTION/NO-GO 裁决、逐模型降水时间线、最晚折返点、时空节点速览、按体重估算的饮水与路粮量和个人装备对账单，默认渲染为 A4 PDF 简报。Use when 用户询问某条轨迹或某座山某天能不能去、挑窗口期、装备穿衣建议、带多少水和吃的、山上下撤判断，或行后复盘校准配速、补给量与装备档案。
---

# hiking-weather-check

基于 **Open-Meteo 四模型**与 **GPX 轨迹**的户外徒步气象风控 Skill。遵循「计算与推理分离」原则：轨迹平滑、坐标系检测、Naismith ETA、多模型中位数/最坏值/离散度与硬安全红线全部由 `scripts/analyze_route.py` 确定性算出；你负责结合 `~/.config/hiking-weather-check/profile.md` 中的个人偏好与真实装备库存，写出裁决与建议，再交给 `scripts/render_report.py` 渲染成 PDF。

## When to Use

- 用户提供 GPX 轨迹，问某天能不能去、几点最晚折返、该带什么装备
- 用户暂无 GPX，想对比某座山未来 3–7 天哪天窗口期最佳
- 用户已在山上犹豫是否下撤——此时只给**折返时刻 + 一条最硬的证据**，不要发完整报告
- 用户行后反馈实际耗时、体感或新购装备，需要更新个人画像自校准

---

## 执行流程

### 1. 提取上下文与最小化追问

优先从用户原话和 GPX 自动提取信息：
- **必填核心**：有 GPX 文件路径（走 `route`），或有山峰坐标 + 实测最高海拔（走 `spot`）；以及目标日期（或对比天数）。
- **单次出行场景（`trip_context`）**：`--style`（`day_light` / `multi_hut` / `heavy_camp`）、`--party`（`solo` / `group` / `beginner`）、`--start-time`（默认 `07:30`）、`--pack-kg`（本次背包总重，含水食；不给时按 style 默认 6 / 9 / 15 kg）。
- **补给相关**：用户提到途中水源、山庄、小卖部时，用 `--water-sources`（里程 km 或 GPX 航点名，逗号分隔）传给脚本，标为已确认；说不出位置的只写进补给节建议。不要为此单独追问。`spot` 模式用户说了计划走几小时时加 `--hours`，否则不出补给估算。
- **日期缺失**：只发 GPX 不说日期时，先用一句话问出行日期，不要自己猜周末去跑。用户给了日期就按该日跑；换日期时整份重跑，不沿用旧日期结论。
- **GPX 自带时间**：两步路等平台的计划轨迹时间戳常不可信，以脚本 `naismith_est_hours`（已乘 `pace_factor` 和积雪修正）为准，`gpx_recorded_hours` 仅作对照。`meta.gpx_time_suspect == true`（两者差 >30%）时，在报告里用一句话说明「轨迹自带时间不可信，已按个人配速估算」。
- **GPX 自带里程/爬升**：两步路（GPSBabel 导出）等平台会在文件头 `<extensions>` 写 `ElevationGain`（m）、`Distance`（m）、`TimeUsed`（ms），脚本读到 `meta.gpx_extensions`（`elevation_gain_m` / `distance_m` / `time_used_h`，缺失或格式不对为 `null`；三项全缺时 `present: false`）。脚本爬升按 70 m 距离窗口平滑后累加，和两步路自带 `ElevationGain` 可差 3–4%。以 `route_summary` 的自算值为准；`gpx_extensions` 只在报告关键数下方并列一行对照，不参与裁决、配速和补给。用户问「为什么和两步路不一样」时用这句解释，不要改用文件值。
- **回程交通**：用户提到末班车、包车约定时间、景区索道末班或下山后要赶的车时，用 `--latest-finish HH:MM` 传给脚本；不要为此单独追问。
- **最小化追问策略**：仅在强影响结论的关键变量缺失时（如既无 GPX 也无坐标、或日期完全未知），用**一句话**确认；其余走默认值，并在报告顶部透明标注本次默认假设。

### 2. 读取个人画像

检查是否存在 `~/.config/hiking-weather-check/profile.md`：
- 若存在：读取其中的**软偏好、一票否决项与真实装备库存清单**（顶部 JSON 硬参数由脚本自动读取，含体重 `body_weight_kg` 与补给倍率）。
- 若顶部 JSON 的 `body_weight_kg` 为 `null` 或缺失：照常出报告（补给按 70 kg 估算并注明），在文末用一句话问体重，答复后 `calibrate --body-weight-kg <kg> --apply` 写入并重算补给数。只问一次，用户不想说就不再问。
- 若不存在：不要阻断本次评估，先按默认基线跑完并出报告，最后执行「冷启动自动建档」。

### 3. 调用计算脚本

使用 Python 3（仅标准库，无第三方依赖）运行 `scripts/analyze_route.py`：

- **GPX 轨迹模式（`route`）**：
  ```bash
  # 单日路线
  python3 scripts/analyze_route.py route /path/to/track.gpx \
    --date 2026-12-19 --start-time 07:30 --style day_light --party group

  # 独行 + 用户确认的途中水源（km 或 GPX 航点名）；--name 是报备卡上的线路名
  python3 scripts/analyze_route.py route /path/to/track.gpx \
    --date 2026-12-19 --party solo --water-sources 8.5,柿子林 --name 牛王寨蝴蝶线

  # 多日重装/小屋（营地拆分优先级：--camps > GPX <wpt> 营地标记 > 按每日工时自动切分）
  python3 scripts/analyze_route.py route /path/to/multi_day.gpx \
    --date 2026-12-19 --style heavy_camp --party solo --camps 10.5,22.0
  ```
- **单点多日对比模式（`spot`）**：
  ```bash
  python3 scripts/analyze_route.py spot --lat 30.1328 --lon 118.1637 --elev 1864 \
    --date 2026-12-15 --days 3 --name 黄山 --hours 7   # --hours 可选，给了才按日期估算补给
  ```
- **冷启动建档 / 行后配速自校准（`calibrate`）**：
  ```bash
  # 初始化默认画像（不会覆盖已有文件）
  python3 scripts/analyze_route.py calibrate --init

  # 用实测轨迹校准配速并安全写回顶部 JSON（保留下方 Markdown 装备库）
  python3 scripts/analyze_route.py calibrate --gpx /path/to/actual.gpx --apply
  ```

若脚本报错退出（如超出 Open-Meteo 15 天预报上限、断网或 429 耗尽），**直接如实报告错误原因，绝不编造数据或输出半份判定**。

**回程截止（`--latest-finish`）**：脚本把日落（要求余量 = `sunset_buffer_min`，独行 +30）和回程截止（要求提前 30 min 到，暂定）各算一遍，取「最晚到达时间」更早的那个作为 `route_summary.finish_deadline`，最晚折返时间按它重算（`point_of_no_return.based_on` 写明依据）。`finish_deadline.source == "latest_finish"` 时，关键数里的「日落余量」换成「回程余量」，报告写「最晚折返按 16:30 末班车倒推」。`finish_deadline.short` 为真时和日落余量不足一样处理：在风险节写明，考虑提前出发或改短线路。多日行程只看最后一天。

**积雪配速修正**：`route` 默认按 `past_48h_ground.snowfall_cm` 分档放慢 ETA（5–10 cm ×1.1，10–20 cm ×1.25，≥20 cm ×1.4），最晚折返时间和日落余量随之重算。结果在 `route_summary.snow_pace`。分档系数是暂定值，首次触发时告诉用户系数并问是否合适；用户不认可时加 `--no-snow-pace` 重跑，报告里注明「未计入积雪减速」。

### 4. 检查坐标系检测结果（`meta.coord_check`）

脚本默认按 WGS-84 读取并通过 DEM 海拔对照法检测坐标系，**检测到疑似 GCJ-02 时绝不自动纠偏**，而是照原样输出并在 `meta.coord_check` 中给出判定与误差证据（`as_is` 与 `if_gcj02` 的中位误差和相关系数 `r`）。

当 `meta.coord_check.detected == "suspected_gcj02"` 时，必须向用户展示两种假设下的 DEM 误差与 `r`，并**严格按以下顺序**发问：
1. **先问**：这条轨迹是从哪里导出的（哪个 App 或设备）？
2. **再问**：要不要按 GCJ-02 纠偏重算？（说明不会修改原 GPX 文件）

仅在用户明确同意后，追加 `--coord gcj02` 重跑脚本。

### 5. 写简报并渲染 PDF

产出 PDF 简报，聊天里只发四行摘要 + PDF（独行时再附报备卡，见下文「出行报备卡」）。版式有两个预设（手机版 / A4 打印版），渲染前先问用户要哪个，见下文「渲染 PDF」。PDF 和 Markdown 降级版共用下面的七节结构（短句直给、数字带单位、风速用 **m/s**）。

> **硬安全护栏（Safety Floor）**：只要 `safety_override_alerts` 数组**非空**，必须在整份报告的**第一行**用醒目警示列出所有触发红线，严禁被个人偏好淡化或覆盖。
>
> **单模型触发（`single_model_alerts`）**：`visibility`、`cape`、`freezing_level_height` 只有两家模型给值。脚本规定：有值模型 ≤2 家且只有 1 家越过红线阈值时，不进 `safety_override_alerts`，改打黄灯标签（`LOW_VISIBILITY_SINGLE_MODEL` / `CONVECTIVE_SINGLE_MODEL`），并在 `single_model_alerts` 写明是哪家、另一家读数多少。报告里照录这句话，不要自行升回红线，也不要省略。同一字段、同一家模型在多个节点（或多个时段）触发时合并成一行：列出全部节点、该模型最低读数和另一家读数范围（PDF 渲染时自动合并，Markdown 版照此写）。≥2 家同时越线才是红线。

> **用户口头补充装备时**：直接 patch `profile.md` 下方「真实装备库存清单」对应行（顶部 JSON 不动），格式固定为 `- 名称：有 / 暂无 / 未写（备注）`，名称用清单里已有的固定词。回复里一句话列出改动，并按新库存重跑脚本判装备缺口与裁决。

#### 一、裁决与关键数
- 明确给出：`GO（绿灯）` / `CAUTION（黄灯，附条件出行）` / `NO-GO（红灯，建议改期）`。
- 用 **2 句话**说明决定性原因，**明确区分「安全风险」与「体验/偏好落空」**（例如安全可行但大概率白墙无景，须讲清属于体验落空而非致命风险）。
- **装备适配联动规则**：`gear_status.verdict_cap == "CAUTION"`（存在 `REQUIRED` 项库存为「暂无」）时，即使气象本身未触及红灯，裁决也**必须**降级为 `CAUTION（补齐装备后可行）` 或 `NO-GO`。
- 一行透明标注本次默认假设（出发时间、负重、体重是否为默认值、队伍、模型组合、是否已加载 `profile.md`、是否计入积雪减速）。
- 关键数：距离/爬升、预计到终点（`eta_finish`）、**最晚折返时间**（`point_of_no_return.latest_turnaround`）、日落余量（`daylight_buffer_min`）。若 `topology_uncertain` 为真，注明「拓扑存疑」。

#### 二、降水（紧跟裁决，不得省略）
直接用 `precip_timeline`（`route`）或 `days[].segments.*.precip`（`spot`），不要再去翻缓存：
- 结论句照用 `conclusion` 的口径：时段、`models_reporting_precip`（n/4 家报了）、各家累计与峰值 mm/h、概率变化、其余几家读数。全为 0 也要写「全天干」。
- 对上用户 ETA：用 `hours[].where` 说明「几点在哪个节点撞上降水」。
- 相态看 `phase`；`freezing_precip_hours` 非空（`FREEZING_PRECIP` 标签）时单列一条：哪家模型、几点报冻毛毛雨/冻雨，并固定写动作建议「进入该路段**之前**就穿好冰爪」。
- 注明取的是哪个格点（`grid_point`）。

#### 三、节点速览表
- **`route` 单日模式**：按时间顺序展示 `起点 → 垭口/山顶 → 折返临界点 → 终点`（重装加 `营地夜间`）的 **中位数预期值** 与 **最坏值（含高空风 `upper_wind_ms`）** 及模型一致性。
- **`route` 多日模式**：按 `Day 1 → Camp 1 夜间 → Day 2 → ...` 逐日列出每日里程/爬升/日落余量、关键航点与**每一夜营地独立评估**（最低温、体感最低、最坏阵风、降雪与营地 flags）。
- **`spot` 模式**：按日期横向对比每日风险等级、上午/午后/夜间三段的关键指标、模型一致性与景观看点，并给出首选日期。
- 若存在 `low_sample_fields`（如仅两家模型有值的 `visibility`、`freezing_level_height`），在表下用一句话注明「样本偏少」；若 `meta.ele_source == "dem_fallback"`，注明轨迹缺海拔已由 90 m DEM 补全。
- `median/worst_case.precip_window_mm` 是到达该节点前后各 1 h 的累计降水（中位 / 最湿的一家），不是全天量。
- 高温时看 `heat_index_c`（热指数，≥ 27°C 才有值）、`rh_pct`（相对湿度）、`shortwave_wm2`（日照）。PDF 节点表在热指数有值时用它代替体感最低温。

#### 四、风险与时间卡点
- 最差路段与核心风控 `flags`（依据 `references/risk_matrix.md`）。
- 地面状态（`past_48h_ground`：暗冰 `ICE_RISK` / 泥泞 `MUD_RISK` / 积雪 `SNOW_COVER`）。`is_forecast == true`（`observed_ratio` < 0.5）时写成「行前 48 h（预报）」，不要说成实况。
- 配速：`snow_pace.applied` 时写明乘了多少；没乘时写「未计入积雪减速」。
- 折返规则：到 `latest_turnaround` 还没过 `point_of_no_return.km` 就原路下撤。
- 多模型分歧点（`model_agreement` 为 `MEDIUM`/`LOW` 的时段，或 `POST_MIDPOINT_SPREAD` 后半程分歧；超过 72h 预报必须标注「临行前 12h 复跑」）。
- **高温**：`HEAT_STRESS` 时写最坏热指数和在哪个节点 / 时段；建议早出发、正午 11:00–15:00 避开暴露路段（依据 `references/layering_guide.md`「高温与高湿」）。热指数达到中暑红线时它在 `safety_override_alerts` 里，按硬安全护栏处理。
- `UV_HIGH`（紫外线指数 ≥ 6）只有 GFS 一家给值，写成提醒「紫外线强（GFS），注意防晒」，不参与裁决，不要因此降级。
- **海拔 2500–3500 m**（`route_summary.altitude.band` / `meta.altitude.band == "2500-3500"`）：把 `altitude.reminders` 写进本节（高反症状和下撤条件必写；有营地时写睡眠海拔那条）。注明 `not_adjusted`：配速和风、冷阈值没有按海拔修正。不要自己加系数，也不要因此降级裁决。用户问「要不要放慢配速」时，回答这一档还没定，建议按实测轨迹校准。`> 3500 m` 照旧，脚本已修正。
- 如有 `scenery_info`（雾凇/云海/白化弱信号），作为 **INFO 景观看点**单列一句，注明不参与裁决（云海/白化须说明接口无云顶高度）。
- **封山 / 防火期**：每份简报固定写一句「出发前确认是否封山、是否禁止用火」，放在本节最后一条（PDF 写进 brief `risks` 的最后一条；`risks` 已满 5 条时删掉一条不那么要紧的，不要删这句）。脚本拿不到封山和防火信息，这句话不能省，也不要改写成「已确认」。

#### 五、补给（饮水与食物）
数字只用 `supply_plan`（`route`）或 `days[].supply_plan`（`spot` 加了 `--hours` 时），不要自己估。算法和系数见 `references/supply_guide.md`。
- 所有水量和克数都是**每人**用量，按用户本人体重算。写成「每人，按你的 70 kg」（体重取 `body_weight_kg`）；不要写成全队总量。
- `--party group` / `beginner` 时，`notes` 里有一条同伴换算提示（按 `per_10kg_body`：每重 / 轻 10 kg 水和食物各增减多少），照录，提醒同伴按自己体重换算。
- 写出总量：饮水 `totals.water_l`（含 `reserve_water_l` 余量）、食物 `totals.food_g` 与 `food_kcal`（含 400 kcal 应急）。单日再给一个每小时喝多少（`water_l_per_h`）。
- 多日：按 `days[]` 逐日列水和路粮；`camp` 非空时另列营地用水（L/晚）和正餐（g/晚）。
- 注明估算依据：体重、负重。`body_weight_assumed` 或 `pack_assumed` 为真时写「按默认值估算」。
- `notes` 照录（电解质、保温杯热水、≥ 3 L 时确认途中补水等）。
- **余量**：`reserve_reasons` 非空时（独行、日落余量不足、回程余量不足、积雪减速），备用水和应急粮已经上调。写一句「余量按独行上调到 X L / Y kcal」，不要自己再加。
- **途中补水**：`supply_plan.refill.text` 非空时照录（「出发带 X L，在 km Y 补到 Z L」）。标「未确认」的水源取自轨迹航点名，原样保留「未确认」，并提醒确认前水具按全天容量准备。用户确认后加 `--water-sources` 重跑。`refill` 为 `null` 时写「沿线没有已知水源，水全程自带」。
- **进食时间**：`supply_plan.eat_schedule` 是按节点 ETA 每 1–1.5 h 一次的进食点（时间、地点、kcal）。PDF 由脚本自动渲染成一行；Markdown 版写成一行「几点在哪儿吃约多少 kcal」，不另开章节。
- **出汗体质**：`water_factor_source == "sweat_type"` 时，饮水按档案「易出汗」×1.2 起算，`notes` 里有说明，照录。已经校准过（`profile`）就不提。
- 你能补充的只有线路相关的事：正午暴晒路段（建议在阴处歇、在那之前喝够；湿度和日晒已经算进饮水量，不要再额外加量）、脚本没识别到但用户提过的补水点。推测的水源要写「未确认」。
- 水具容量已作为 `gear_checklist` 中的「水具」项进入装备核查（有已确认水源时只要求装下最长一段），不要在补给节重复判 ✅ / ❌。
- 补给不参与裁决，但单日饮水超过水具容量且途中无水源时，在风险节写一句。

#### 六、装备核查
脚本已把 `gear_checklist` 每项的 `needs` 对上 `profile.md` 的三态库存，给出 `status` 和汇总 `gear_status`：
- `heavy_camp` 带炉具（清单有「炉具」项）时，装备节加一条：「炉具：确认当地是否禁止用火」（PDF 写进 brief `gear`，`mark: confirm`）。
- `ok` → `✅ 已适配`：点名具体带哪件（取 `inventory_notes`，如「700 蓬厚羽绒服」）。「有」只代表拥有，规格存疑时仍可改标 ⚠️（如鞋防水等级、冰爪与鞋的适配）。
- `confirm` → `⚠️ 需确认`：有一项是「未写」或库存里没有，行前清点。
- `gap` → `❌ 装备缺口`：有一项是「暂无」。`REQUIRED` 的缺口必须联动裁决降级（见 `gear_status.required_gaps`）；有 `fallback` 时照写替代方案（如防风手套缺时「至少带两副普通手套轮换」）。
- 不要把同一件装备这次打 ⚠️、下次打 ❌：以脚本的 `status` 为准，只能往更严的方向调，并说明原因。

#### 七、穿法
动态 / 静态切换：行进层、暴露山脊防风层、停歇/垭口/营地静态保暖层分别在什么时候穿脱（依据 `references/layering_guide.md`）。

> 末尾用一句话提醒：本判定不替代当地气象台官方预警（台风/暴雨/雷电/大风预警压过本地计算）与实地观察。

#### 出行报备卡（`trip_card`）
`route` 输出里的 `trip_card.text` 是一段给留守人的纯文本：线路、日期、人数、起点名和坐标、出发时间、最晚折返、预计下山，以及「几点还没收到消息就报警」（`alert_at` = 预计下山 + `--alert-buffer-h`，默认 2 h，暂定）。
- **独行**（`trip_card.required == true`）：必须给。在聊天里四行摘要之后，单独放进一个代码块，说明「转发给留守的家人或朋友」。不放进 PDF。
- **结伴**：可选。四行摘要后加半句「需要报备卡就说一声」，用户要了再发。
- **救援电话**：起点在国内时文本里已写 110 / 119 / 120。`rescue_numbers_needed == true`（起点在国外）时，按当地补一个急救电话（如欧洲 112、美国 911），插在报警那一句里。景区有救援电话且你确实知道时可以加一行，不确定就不加。
- 文本照录，不改时间。只改两处：线路名不对时用 `--name` 重跑；起点名只是「起点」时，可以按用户说的停车点或村名补上。
- 裁决是 NO-GO 时仍然给报备卡，但在代码块前写一句「建议改期；如果坚持出发，用下面这段报备」。
- `spot` 模式没有轨迹，不出报备卡；用户要时，按计划出发时间、行进小时和 `days[].sunset` 照上面的格式手写，并注明「按估算时长」。

#### 渲染 PDF
1. **先问版式**：渲染前用一句话问用户要哪种，不要自己替用户选：
   - `mobile` 手机版：120 mm 宽单栏长页，正文 11 pt，在手机上不用缩放就能读，适合在聊天软件里发送。
   - `a4` 打印版：A4 两页，关键数四格并排、装备两栏，适合打印带走。
   - `both`：两份都出。

   用户在当前对话里已经选过，就沿用，不要每次都问。用户说「照旧」「和上次一样」时，用 `profile.md`「出行偏好」里记下的版式；没记过就再问一次，答复后把它写进 `profile.md`，格式为 `- 报告版式：mobile / a4 / both`。
2. 把分析 JSON 存成文件，再写一份 brief JSON（字段和字数上限见 `scripts/render_report.py` 文件头）。brief 要短，裁决块才不会撑大：
   - `verdict_tag` ≤ 10 字，放在裁决徽章旁，例如「补装备 + 时间压线」。
   - `headline` ≤ 40 字，一句话结论。
   - `reasons` ≤ 3 条，每条 ≤ 40 字，不要重复 headline。
   - `key_metric` 指定要高亮的关键数（通常是决定裁决的那个，比如日落余量）。不填时，日落余量不足会自动高亮。
   - `gear` 每条 ≤ 40 字，`mark` 用 `gap` / `confirm` / `ok`，渲染时按 ❌ → ⚠️ → ✅ 排序。
   - `supply` ≤ 3 条，每条 ≤ 50 字，只写线路相关的补给建议（水源、山庄、何时吃）。总量、逐日表和 `notes` 由脚本从 `supply_plan` 自动渲染，不要重写。

   超长的字段会被截断，并在返回 JSON 的 `warnings` 里列出。看到 `warnings` 就改短 brief 再渲染一次，不要把带「…」的版本发出去。
3. 运行：
   ```bash
   python3 scripts/analyze_route.py route track.gpx --date 2026-12-17 > /tmp/analysis.json
   python3 scripts/render_report.py /tmp/analysis.json --brief /tmp/brief.json --name 示例环线 --preset mobile
   ```
   输出到 `~/.config/hiking-weather-check/reports/<日期>_<线路名>_手机版.pdf` 或 `_A4.pdf`。手机版是一张按内容裁高的长页，没有页数限制。A4 版在返回 JSON 里出现 `warning`（超过 2 页）时精简 brief 后重渲染。

   渲染时脚本把分析 JSON 和 brief 复制到同一目录，命名为 `<日期>_<线路名>.analysis.json` / `.brief.json`（路径在返回 JSON 的 `saved`）。同日期同线路再渲染会覆盖，只留最新一版。`--name` 每次用同一个线路名，下次才找得到。

   **用户要求重新生成时**：先读 `reports/` 里同名的 `.analysis.json` 作为上一版（见下文「读取上一版结果」），再加 `--no-cache` 重跑分析。缓存 TTL 2 h，过期前会拿到旧数据。重跑后，在回复里列出和上一版不同的数（积雪、降水时段、阵风、折返时间）。
4. 聊天里只发四行，再附 PDF：
   - 裁决（含一句原因）
   - 最晚折返时间（含折返点 km）
   - 降水一句话（几家报了、什么时段、什么相态）
   - 补给一句话（每人带多少水、多少克路粮，写成「每人，按你的 70 kg」；体重未填时写「每人，按默认 70 kg 估算」；结伴时加半句「同伴按自己体重换算」）
   - 封山 / 防火一句话：「出发前确认是否封山、是否禁止用火」
   - 独行时，最后附报备卡代码块（见「出行报备卡」）
5. **降级**：脚本退出码为 3（找不到 Chrome/Chromium 或转换失败）时，不发 PDF，改在聊天里按上面七节输出 Markdown 简报。用户明确要文字版时也走 Markdown。

### 6. 行前复跑
用户确认出行日期且距出发 ≥ 2 天时，问一句是否要在出发前一晚 20:00 自动复跑。用户同意后，用当前 Agent 环境支持的一次性定时任务（cron / 定时提醒）重跑同一命令，把新结果和 `reports/` 里保存的上一版 `.analysis.json` 比较，只推送变化项：裁决、降水结论、最晚折返时间、饮水总量（变化 ≥ 0.5 L 才算）。没有变化就发一句「复跑无变化」。不支持定时任务的环境，改为提醒用户出发前一晚自己发一次。

---

## 闭环机制

### 健康信息（可选，默认不收集）
只有用户主动提起，或明确同意时，才在 `profile.md` 下方加一节「健康信息（仅本地）」，写常用药、过敏、慢性病。规则：
- 只存在本机 `profile.md`，不进脚本计算，不写进 brief、PDF、报备卡，也不复制到 `reports/`。
- 用途只有一个：装备核查时提醒「带上常用药（如哮喘喷雾、降压药）」「过敏药 / 肾上腺素笔」。写进聊天回复，不写进 PDF。
- 不评估病情，不给用药建议。高海拔、高温、极寒行程碰上慢性病时，只说一句「出发前问一下医生」。
- 用户要求删除时，整节删掉，并确认已删。

### 冷启动自动建档
当 `meta.profile_loaded == false` 时，先完整输出本次评估报告，然后在文末用 **3–4 个简短问题**引导用户建立本地档案：
1. 平时配速节奏偏快、标准还是偏慢（含拍照休息）？希望日落前至少留多少分钟余量？体重大概多少 kg（用来算带多少水和吃的）？比一般人容易出汗吗？
2. 个人舒适体感最低温和能接受的最大阵风大概是多少？有没有体验级一票否决项（如排斥白墙、泥泞或淋雨）？
3. 常用核心服装与技术装备有哪些（硬壳、羽绒克重、冰爪、登山杖、水壶/水袋总容量、露营睡袋温标等）？

用户回复后，先运行 `python3 scripts/analyze_route.py calibrate --init`（或按 `references/profile_template.md`）生成 `~/.config/hiking-weather-check/profile.md`，再用 `calibrate --apply` 写入硬参数（体重用 `--body-weight-kg`），并在下方 Markdown 填入软偏好与装备清单（装备按 `- 名称：有 / 暂无 / 未写（备注）` 三态逐行写）。

### 读取上一版结果
行后校准和复跑对比都要用上一版的数字。按下面的顺序找，不要凭记忆或重新估：
1. 在 `~/.config/hiking-weather-check/reports/` 里找 `<日期>_<线路名>.analysis.json`（`ls -t reports/*.analysis.json` 按时间倒序）。用户说了线路名或日期就按名字匹配；只说「上次」就取最新一份，并在回复里说明用的是哪一份（日期 + 线路名）。同名 `.brief.json` 是当时写的裁决和建议。
2. 读不到（没有文件，或匹配到多份分不清）时，用一句话问用户：是哪次出行，或者当时计划带多少水、多少路粮。

### 行后复盘自校准
当用户爬完后反馈实际耗时、实测 GPX、体感冷暖或新购装备时：
- 运行 `python3 scripts/analyze_route.py calibrate --gpx <track.gpx> [--actual-hours H] --apply` 自动按指数平滑更新 `pace_factor`（及其他明确调整的硬参数），脚本只会替换顶部 JSON 代码块、完整保留下方 Markdown。
- 用户说了实际喝了多少水、吃了多少路粮（或「水带少了/剩了一半」这类可换算成数的话）时，按「读取上一版结果」找到上次的 `.analysis.json`，取 `supply_plan.planned_for_calibrate` 的 `water_l` / `food_g` 作计划量（`spot` 取出行那天的 `days[].supply_plan`），运行 `calibrate --water-planned-l P --water-used-l U --food-planned-g P --food-used-g U --apply` 更新 `water_factor` / `food_factor`（计划量取法见 `references/supply_guide.md`）。只有一项就只传那一项；换算不出数字时先问一句。`water_factor` 还没校准时，脚本从出汗体质的初始值（易出汗 1.2）开始平滑。
- 用户说自己「特别能出汗」「比别人喝得多」但还没有实测数时，把档案「耐寒与出汗体质」改成「易出汗」，不要直接写 `water_factor`。有了实测再用 `calibrate` 写数字。
- 体重变了用 `calibrate --body-weight-kg <kg> --apply` 更新。
- 如有新购或淘汰装备，同步更新下方 Markdown 装备库存清单，并简短确认变更项。

---

## 文件索引

- `scripts/analyze_route.py` —— 确定性计算引擎（Python 3.9+ 标准库，`route` / `spot` / `calibrate`）
- `scripts/render_report.py` —— 把分析 JSON + brief 渲染成 PDF，含手机版 / A4 打印版两个预设（标准库 + 本机 Chrome headless；无 Chrome 时退回 Markdown）
- `tests/` —— 离线测试（`test_supply.py` 补给估算与校准，`test_render.py` 报告辅助函数，`test_heat.py` 高温与湿度，`test_phase3.py` 报备卡、补水、余量与进食时间，`test_phase4.py` 海拔档与回程截止，`test_fixtures.py` 用 `fixtures/` 里缓存的真实预报跑 route / spot 全流程；`python3 -m unittest discover tests`）
- `references/risk_matrix.md` —— 四层风控红绿灯标准、硬安全护栏与场景修正系数表
- `references/layering_guide.md` —— 按温区（含 ≥ 25°C / 高湿）、阵风（m/s）、降水/暗冰的分层穿衣策略
- `references/supply_guide.md` —— 按体重、负重、线路强度与气温估算饮水和食物的公式、系数，余量档位、途中补水、进食时间与行后校准
- `references/profile_template.md` —— 冷启动建档用的个人画像模板
- `references/open-meteo-api.md` —— Open-Meteo 接口约定与实测注意事项
- `references/gpx-coordinates.md` —— GPX 坐标系 DEM 对照判定法与 GCJ-02 纠偏公式
