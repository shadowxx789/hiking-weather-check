# 分级风控红绿灯标准与场景修正系数表

本文档与 `scripts/analyze_route.py` 的四层风控规则完全同步。所有风速统一采用 **m/s**（参考：5 级 8.0–10.7 m/s，6 级 10.8–13.8 m/s，7 级 13.9–17.1 m/s，8 级 17.2–20.7 m/s）。

## 一、四层修正体系

最终阈值按以下四层叠加，**顺序决定优先级**：

1. **基线层**：通用山地风控基准阈值。
2. **个人画像层**（`~/.config/hiking-weather-check/profile.md` 顶部 JSON）：可**收紧**舒适与风险阈值（如降低个人耐受阵风、提高最低舒适体感温、调低泥泞雨量红线），**不可放宽超过硬安全护栏**。
3. **场景修正层**（单次对话 `trip_context`）：按负重住宿、队伍构成、路线拓扑与海拔层级动态叠加。
4. **硬安全护栏层**（`safety_override_alerts`，不可覆盖）：命中任一条致命级红线时，脚本独立输出告警数组，LLM 必须在报告首行显式警示并原则上给出 `NO-GO`。

---

## 二、红绿灯判定口径

| 裁决档位 | 触发条件 | 建议含义 |
| :--- | :--- | :--- |
| **`NO-GO`（红灯）** | 命中任意一条 `safety_override_alerts` 硬安全红线；或队伍/装备存在致命缺口无法兜底 | 建议改期或更换低风险路线 |
| **`CAUTION`（黄灯）** | 未命中硬安全红线，但存在风控 `flags`（大风、低温、暗冰、白化、中大雨、模型分歧大、日落余量不足等）或触发个人画像一票否决项 | 附条件出行：明确必须满足的装备、折返时间或改线条件；明确区分「安全风险」与「体验/偏好落空」 |
| **`GO`（绿灯）** | 无硬安全红线、无显著风险 `flags`、日落余量充足、模型一致性良好 | 可按计划出行，仍须遵守常规折返时刻与实地观察 |

---

## 三、硬安全护栏（Safety Floor，不可覆盖）

命中以下任一条件即写入 `safety_override_alerts`：

| 维度 | 硬红线判据（基于多模型 `worst_case`） | 原因说明 |
| :--- | :--- | :--- |
| **雷暴** | WMO 天气码 $\ge 95$；或 `CAPE >= 800 J/kg` 且小时降水 $\ge 0.5\text{ mm/h}$ | 一票否决，山地最快致死因子 |
| **极端阵风** | 常规路线阵风 $\ge 20.0\text{ m/s}$；重装或高海拔（$> 3500\text{ m}$）阵风 $\ge 17.2\text{ m/s}$；或对应气压层高空风 $\ge 22.0\text{ m/s}$ 且地面阵风 $\ge 14.0\text{ m/s}$ | 7–8 级以上暴露山脊易失衡，背包成风帆 |
| **强失温叠加** | 气温 $0\text{–}10^\circ\text{C}$ 同时降水 $\ge 1.5\text{ mm/h}$ 且阵风 $\ge 12.0\text{ m/s}$；或最坏体感 $\le -15^\circ\text{C}$（$> 3500\text{ m}$ 为 $\le -12^\circ\text{C}$） | 湿冷大风与极寒是山地失温主因 |
| **导航物理失效** | 能见度 $< 200\text{ m}$（单模型规则见下） | 离线轨迹无法替代脚下地形与断崖辨识 |
| **暴雨山洪** | 行程窗口最坏累计降水 $\ge 40\text{ mm}$ | 溪流暴涨、塌方与失温三重叠加 |
| **中暑** | 同一窗口内至少 2 h 满足：热指数 $\ge 41^\circ\text{C}$ 且短波辐射中位数 $\ge 600\text{ W/m}^2$（日照强）；或热指数 $\ge 54^\circ\text{C}$（不论日照） | NWS「危险」档叠加暴晒，持续行进极易热衰竭、热射病 |
| **营地夜间极端** | `heavy_camp` 营地 20:00–07:00 最低温 $\le -15^\circ\text{C}$，或阵风 $\ge 15.0\text{ m/s}$，或降雪 $\ge 10\text{ cm}$ | 超出常规三季重装帐篷与睡袋安全边界 |

---

### 单模型字段不能单独触发红线

`visibility`（GFS/CMA）、`cape`（四家有值，但雷暴判据常只有一家越线时需同规则）、`freezing_level_height`（GFS/ICON）在多模型下常只有两家给值。规则：

- 该字段有值模型 $\le 2$ 家，且越过红线阈值的只有 1 家：不写入 `safety_override_alerts`，改打黄灯标签（`LOW_VISIBILITY_SINGLE_MODEL` / `CONVECTIVE_SINGLE_MODEL`），并在 `single_model_alerts` 写明是哪家、其余模型读数。
- $\ge 2$ 家同时越线：照常触发红线。
- 有值模型 $\ge 3$ 家的字段：维持「最坏值越线即红线」。

依据：2026-12 的几次实测中，能见度红线全部由 GFS 单家触发（例如某条轨迹 7 个节点全部报红，GFS 给 20–120 m，同时段 CMA 多为 3.8–30 km）。「GFS 降水天能见度偏低」目前只是这几次观察，未用实况或历史数据核对，不能当作已证实的模型偏差。

## 四、基线预警阈值（`flags`）

| 标志 | 默认触发条件 | 对应行动 |
| :--- | :--- | :--- |
| `CONVECTIVE_WATCH` | `CAPE >= 500 J/kg` 且降水 $\ge 0.2\text{ mm/h}$ | 避开午后暴露山脊，盯天随时下撤 |
| `HIGH_WIND` / `HIGH_WIND_FOR_HEAVY_PACK` | 最坏阵风 $\ge \min(13.9, \text{profile.max\_gust\_ms})$（再叠加场景扣减） | 全程硬壳防风，收紧织带，评估是否避开暴露垭口 |
| `HYPOTHERMIA_WET_COLD` | 气温 $\le 8^\circ\text{C}$ 且（降水 $\ge 0.5\text{ mm/h}$ 叠阵风 $\ge 8\text{ m/s}$，或体感 $\le 3^\circ\text{C}$ 叠降水） | 全套防水 + 密封备用干内层，禁止停滞受风 |
| `COLD_BELOW_COMFORT` | 最坏体感 $\le \max(-8.0, \text{profile.min\_comfort\_apparent\_c})$（再叠加场景收紧） | 加强静态保暖层，缩短山顶停留 |
| `ICE_RISK` | 冻雨天气码（56/57/66/67）；或气温 $\le 0.5^\circ\text{C}$ 伴降水；或过去 48h 最低温 $\le 0.5^\circ\text{C}$ 且有雨雪（`solo` 收紧至 $\le 1.5^\circ\text{C}$） | 冰爪 + 登山杖，石阶/树根/陡降段重点防滑坠 |
| `MUD_RISK` | 过去 48h 累计降水 $\ge \text{profile.mud\_precip\_48h\_mm}$（默认 15 mm）且未持续封冻 | 泥泞湿滑，防滑鞋 + 登山杖 + 雪套，耗时上浮 |
| `WHITEOUT_POSSIBLE` | 低云量 $\ge 75\%$（`solo` 为 $\ge 65\%$）且云底 LCL 接近海拔 | 离线轨迹 + 指北针，不散队 |
| `LOW_VISIBILITY` | 能见度 $< 1000\text{ m}$（样本少时结合低云与湿度交叉判断） | 导航三件套齐备方可出行 |
| `LOW_VISIBILITY_SINGLE_MODEL` | 能见度 $< 200\text{ m}$ 但只有 1 家有值模型越线（见上） | 黄灯；报告注明单模型 + 另一家读数，导航三件套齐备 |
| `CONVECTIVE_SINGLE_MODEL` | `CAPE >= 800 J/kg` 且降水 $\ge 0.5\text{ mm/h}$ 只有 1 家越线、且该字段有值 $\le 2$ 家 | 黄灯；避开午后暴露山脊 |
| `FREEZING_PRECIP` | 任一模型 WMO 天气码 56/57（冻毛毛雨）或 66/67（冻雨）；同时计入 `ICE_RISK` | 窗口里 `freezing_precip` 列出哪家、几点；进入该路段**之前**穿好冰爪 |
| `HEAT_STRESS` | 最坏热指数 $\ge 32^\circ\text{C}$（NWS「极度注意」）；`beginner` 或 `heavy_camp` 收紧到 $\ge 29^\circ\text{C}$。达到中暑红线时同时写入 `safety_override_alerts` | 早出发、避开正午暴露路段、多歇在阴处；遮阳帽 + 防晒衣升为 `REQUIRED`，饮水按热指数提档 |
| `UV_HIGH` | 紫外线指数 $\ge 6$（WHO「高」）。只有 GFS 给值 | **只作提醒，不参与裁决**；防晒装备列为 `RECOMMENDED` |
| `MODERATE_PRECIP` | 窗口最坏累计降水（`precip_window_mm`）$\ge 15\text{ mm}$ | 雨裤 + 防雨罩 + 涉水段评估 |
| `LOW_MODEL_AGREEMENT` | 模型一致性 `LOW`（气温跨度 $\ge 5^\circ\text{C}$、阵风跨度 $\ge 6\text{ m/s}$、降水概率跨度 $\ge 40\%$ 或降水量跨度 $\ge 5\text{ mm}$） | 预报不确定性高，临行前 12 小时必须复跑 |
| `POST_MIDPOINT_SPREAD` | `loop` 或 `traverse` 后半程模型一致性为 `MEDIUM` 或 `LOW` | 严格执行折返临界点检查，切勿赌后半程转好 |

---

### 高温阈值的依据

- 热指数（`heat_index_c`）按每家模型的气温和露点用 NWS 公式算，四家都有值，所以照常用最坏值，不走单模型规则。$27^\circ\text{C}$ 以下不输出。
- 32 / 41 / 54°C 取自 NWS 热指数分档（极度注意 / 危险 / 极度危险），是暂定值，没有用个人实测校准。
- 热指数默认在阴处，暴晒时体感最多再高约 8°C。所以 41°C 红线要求日照强且持续 ≥ 2 h，不让一个小时的峰值或阴天直接判 `NO-GO`。
- `UV_HIGH` 只有 GFS 一家，按单模型字段处理：只提醒，不进裁决。

## 五、场景修正系数表（`trip_context`）

| 场景维度 | 取值 | 配速倍率 | 阈值与窗口修正 |
| :--- | :--- | :--- | :--- |
| **负重与住宿** (`style`) | `day_light` | $\times 1.00$ | 基线 |
| | `multi_hut` | $\times 1.15$ | 基线 |
| | `heavy_camp` | $\times 1.25$ | 阵风预警线收紧 $2.5\text{ m/s}$；硬红线阵风降至 $17.2\text{ m/s}$；强制拉取营地夜间（20:00–07:00）低温/阵风/降雪；`HEAT_STRESS` 预警线收紧 $3^\circ\text{C}$ |
| **队伍构成** (`party`) | `group` | $\times 1.00$ | 基线 |
| | `solo` | $\times 1.00$ | 日落安全缓冲 $+30\text{ min}$；暗冰与白化阈值收紧 |
| | `beginner` | $\times 1.30$ | 阵风预警线收紧 $2.0\text{ m/s}$；低温预警线收紧 $+3^\circ\text{C}$；`HEAT_STRESS` 预警线收紧 $3^\circ\text{C}$ |
| **路线拓扑** (`topology`) | `out_and_back` | — | 以最高点作为折返参考 |
| | `loop` / `traverse` | — | 标记约 60% 里程处为折返临界点（PNR）；后半程模型分歧加严 |
| **海拔层级** (`high_altitude`) | $\le 3500\text{ m}$ | $\times 1.00$ | `< 2000 m` 附 `850hPa`；`2000–3500 m` 附 `700hPa` |
| | $2500\text{–}3500\text{ m}$ | $\times 1.00$ | 只加提醒（`route_summary.altitude` / `meta.altitude`）：高反症状与下撤条件、营地睡眠海拔、紫外线；装备加「防晒霜 + 墨镜 + 唇膏」（推荐）。配速、阵风 / 低温阈值、饮水**不修正**（暂定，待讨论） |
| | $> 3500\text{ m}$ | $\times [1.15 + 0.1 \times \frac{H-3500}{500}]$ | 附 `700hPa` + `600hPa`；阵风预警收紧 $2.0\text{ m/s}$、硬红线 $17.2\text{ m/s}$；低温预警收紧 $+3^\circ\text{C}$、硬红线 $-12^\circ\text{C}$ |

---

## 五点五、积雪配速修正

`route` 按 `past_48h_ground.snowfall_cm` 再乘一层配速系数，最晚折返时间与日落余量随之重算：

| 前 48 h 降雪 | ETA 倍率 |
| :--- | :--- |
| $< 5\text{ cm}$ | $\times 1.00$ |
| $5\text{–}10\text{ cm}$ | $\times 1.10$ |
| $10\text{–}20\text{ cm}$ | $\times 1.25$ |
| $\ge 20\text{ cm}$ | $\times 1.40$ |

系数是 2026-12-14 规格评审时给的暂定值，尚未用雪天实测轨迹校准。`--no-snow-pace` 关闭修正，此时报告须注明「未计入积雪减速」。

出行日距今 $\ge 2$ 天时，「过去 48 h」窗口大部分是预报值：`past_48h_ground.observed_ratio` 给出已发生小时的占比，`is_forecast` 为真时报告写成「行前 48 h（预报）」。

## 六、多模型聚合与空值降级

- **默认模型**：`ecmwf_ifs025`、`gfs_seamless`、`icon_seamless`、`cma_grapes_global`。
- **中位数 vs. 最坏值**：常规预期用中位数（`median`），风控判定一律用最坏值（`worst_case`），不用平均数掩盖单家极端预报。单模型字段的红线例外见第三节。
- **窗口降水口径**：`median.precip_window_mm` / `worst_case.precip_window_mm` 是节点到达前后各 1 h（起点为出发后 2 h）的逐模型累计值，分别取中位数和最湿的一家。全天逐小时逐模型降水在 `precip_timeline`。
- **高空风位置**：`850hPa` / `700hPa` / `600hPa` 风速只进入 `worst_case.upper_wind_ms`，不混入地面中位数。
- **样本少标记**：`freezing_level_height`（仅 GFS/ICON 有值）与 `visibility`（仅 GFS/CMA 有值）只有两家模型时，脚本在 `low_sample_fields` 中标注，提醒样本偏少。
- **空值降级**：若全部模型缺失 `freezing_level_height`，按标准直减率 $0.65^\circ\text{C}/100\text{ m}$ 估算冻结高度并标注 `freezing_level_est_m`。

---

## 七、景观参考信号（仅 `INFO`，不参与裁决）

- **`INFO:RIME_LIKELY`（雾凇）**：气温 $-12^\circ\text{C}$ 至 $-1^\circ\text{C}$、相对湿度 $\ge 85\%$、持续风速 $< 6.0\text{ m/s}$。判据较可靠。
- **`INFO:SEA_OF_CLOUDS_WEAK`（云海弱信号）**：低云量 $\ge 50\%$、山顶相对干燥（$T - T_d \ge 2^\circ\text{C}$）且海拔 $\ge 800\text{ m}$。接口不提供云顶高度，仅作弱参考。
- **`INFO:WHITEOUT_WEAK`（云雾弱信号）**：低云量 $\ge 75\%$ 且估算云底（LCL）距海拔 $\le 150\text{ m}$。
