# Open-Meteo 取数与维护要点

`scripts/analyze_route.py` 依赖的接口约定，以及改这个脚本时会踩的坑。数据源免费、免 key，所以这些约定基本不会被账号问题打断，但会被参数细节打断。

## 接口

```
https://api.open-meteo.com/v1/forecast
https://api.open-meteo.com/v1/elevation   # 单独端点，只回地面高程
```

关键参数：`latitude` `longitude` `elevation` `hourly` `daily` `models` `past_days` `forecast_days` `timezone` `wind_speed_unit=ms`。

## 坑 1：`models=` 会给 hourly 和 daily 的每个字段加后缀

加了 `models=ecmwf_ifs025,gfs_seamless,icon_seamless` 之后，返回键变成：

- hourly：`temperature_2m_ecmwf_ifs025`、`precipitation_gfs_seamless` …
- **daily 也一样**：`sunrise_ecmwf_ifs025`、`temperature_2m_min_icon_seamless` …

daily 这一条最容易漏。症状是按裸键取 daily 时抛 `KeyError: 'temperature_2m_min'`，而此时 hourly 一切正常——因为 hourly 的聚合代码已经处理了后缀，daily 的没有。取 daily 也必须先按模型后缀剥一层，再取中位数（日出日落取首个，数值取 median）。

## 坑 2：`elevation=` 是真的在重算，不是在贴标签

`elevation=1864` 会把整个预报场降尺度到该高度：气温、气压、湿度、风一起调整。同一个基准点、同一时刻，只换 `elevation=`（黄山 30.1328/118.1637，三模型中位数）：

```bash
for E in 103 1864; do
  curl -s "https://api.open-meteo.com/v1/forecast?latitude=30.1328&longitude=118.1637&elevation=$E&hourly=temperature_2m&models=ecmwf_ifs025,gfs_seamless,icon_seamless&timezone=Asia%2FShanghai" \
  | python3 -c "import sys,json,statistics as s;d=json.load(sys.stdin);h=d['hourly'];print(d['elevation'],round(s.median([h[k][0] for k in h if k.startswith('temperature_2m_')]),1),'°C')"
done
```

某次快照的读数：103 m → 2.4°C，1864 m → −9.0°C。差 11.4°C，折合 0.65°C/100 m，正是标准大气递减率。（具体温度随日期变化，稳定不变的是这个递减幅度。）

但这不代表可以拿 API 回的地面高程当路线高度：ECMWF 网格约 9 km、GFS 约 13 km，网格平均高度比真实山脊低几百米是常态。**永远让用户填实测最高点海拔**，API 高程只作兜底并提示「可能偏低」。

## 坑 3：`forecast_days` 默认 1，日期过滤会静默变空

传了 `--date` 指向后天而请求仍只取 1 天时，不会报错——按日期裁剪小时后得到空列表，报告只剩标题和「无触发项」。这比报错更危险，因为看起来像「天气很好」。

做法：先由目标日期反推 `forecast_days = (target - today).days + 2`，并夹在 1..16；渲染时若小时序列为空，显式打印「时间窗内没有数据」而不是渲染一份空报告。

## 坑 4：`weather_code` 不能取中位数

天气码是有序类别，不是数值。三家模型给 0（晴）、45（雾）、95（雷暴）时，中位数会算出 45——一个谁都没预报的结论。取 `max()`，即最坏情况，宁可高估恶劣程度。

## 坑 5：`apparent_temperature` 已含风寒

失温判断直接用 `apparent_temperature`，不要再自己套风寒公式叠加，否则体感被重复扣一次。湿冷额外加成可以用独立规则表达（温度 ≤ 0.5°C 且有降水 → 结冰/失温加档），不要乘进温度里。

## 坑 6：字段名和模型覆盖要先探测再写进代码

- 低云是 `cloud_cover_low`（同理 `_mid` `_high`）。写成 `low_cloud_cover` 时整个请求返回 `{"error": true, "reason": "Invalid value ..."}`，不是只缺这一列。
- 多模型下部分字段整列为 null，聚合必须按「每字段实际有值的模型」投票并带上样本数：
  - `freezing_level_height`：ECMWF、CMA 为 null；GFS、ICON 有值。
  - `visibility`：ECMWF、ICON 为 null；GFS、CMA 有值。只剩两家投票时，分歧度要标「样本少」，不能和气温分歧同等对待。
- `cma_grapes_global`（中国气象局）、气压层 `temperature_850hPa` / `wind_speed_700hPa`、`past_days=2` 均可用。
- 新增字段或模型前，先用一条 curl 拉 `forecast_days=1` 并打印每个键的非空计数，再写聚合代码。

## 湿度、热指数与日照（阶段 2 实测）

2026-12-16 用四模型探测了三亚（18.30, 109.50, 400 m）、黄山（1864 m）、香港（300 m）、达尔文与爱丽斯泉（南半球夏季）未来 3 天，逐字段数非空：

| 字段 | ECMWF | GFS | ICON | CMA | 结论 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `uv_index` / `uv_index_clear_sky` / daily `uv_index_max` | null | 有 | null | null | **只有 GFS 有值**，只能作单模型提醒 |
| `shortwave_radiation`（W/m²） | 有 | 有 | 有 | 有 | 四家都有，用来判日照强弱 |
| `relative_humidity_2m` | 有 | 有 | 有 | 有 | 可直接取，但脚本不需要 |
| `dew_point_2m`、`temperature_2m` | 有 | 有 | 有 | 有 | 已在请求里 |

- **相对湿度**用已有的气温和露点按 Magnus 公式算（`relative_humidity_pct`），不多请求 `relative_humidity_2m`。三亚 72 h × 四家对照：和接口给的 `relative_humidity_2m` 最大差 0.6 个百分点。
- **热指数**用 NWS 公式（Steadman 简式，均值 ≥ 80°F 时换 Rothfusz 回归并做低湿 / 高湿修正），按每家模型自己的气温和露点算，再取中位数和最坏值。对照 NWS 热指数表 5 个点，误差 ≤ 1°F。27°C 以下热指数没有意义，输出为 `null`。
- 热指数假设在阴处、微风。阳光直射下体感可再高最多约 8°C，所以红线另外要求同一小时日照强（短波辐射中位数 ≥ 600 W/m²）。
- 脚本把 `shortwave_radiation` 和 `uv_index` 加进了 `BASE_HOURLY_VARS`；缓存键带变量列表的哈希，旧缓存不会被误用。

复现：

```bash
curl -s "https://api.open-meteo.com/v1/forecast?latitude=18.30&longitude=109.50&elevation=400&hourly=uv_index,shortwave_radiation,relative_humidity_2m,temperature_2m,dew_point_2m&models=ecmwf_ifs025,gfs_seamless,icon_seamless,cma_grapes_global&forecast_days=3&timezone=Asia%2FShanghai" \
| python3 -c "import sys,json;h=json.load(sys.stdin)['hourly'];[print(k,sum(v is not None for v in h[k])) for k in sorted(h) if k!='time']"
```

## 逐模型拆解

`route` 输出的 `precip_timeline`（`spot` 为 `segments.*.precip`）已经按小时列出四家的降水、概率、降雪、天气码和相态，`single_model_alerts` 已写明单模型红线是哪家触发的。正常出报告不需要再翻缓存。

需要看其他字段（如逐模型能见度）时，原始响应缓存在 `~/.config/hiking-weather-check/cache/forecast/*.json`（DEM 高程列表单独放在 `cache/dem/`，不会混进来）。按 mtime 取最新几份；每个航点海拔一份，用 `elevation` 键去重：

```bash
cd ~/.config/hiking-weather-check/cache/forecast && python3 - <<'EOF'
import json,glob,os
D='2026-12-17'; ms=['ecmwf_ifs025','gfs_seamless','icon_seamless','cma_grapes_global']; seen=set()
for f in sorted(glob.glob('*.json'),key=os.path.getmtime)[-8:]:
    x=json.load(open(f)); x=x[0] if isinstance(x,list) else x
    h=x.get('hourly',{}); t=h.get('time',[]); e=x.get('elevation')
    if e in seen or 'precipitation_gfs_seamless' not in h: continue
    seen.add(e); print('== ele',e)
    for i,tt in enumerate(t):
        if tt.startswith(D) and 6<=int(tt[11:13])<=17:
            g=lambda k:[h.get(f'{k}_{m}',[None]*len(t))[i] for m in ms]
            print(tt[11:16],'P',g('precipitation'),'prob',g('precipitation_probability'),'snow',g('snowfall'),'wmo',g('weather_code'),'vis',g('visibility'))
EOF
```

`precipitation_probability` 对 CMA 为 null。

## 多点批量

`latitude` `longitude` `elevation` 都可传逗号分隔列表，一次 GET 返回一个 JSON **数组**（每点一个对象，顺序与输入一致）。航点评估用一次请求，不要逐点请求。

`/v1/elevation` 单次最多 100 个坐标，连发容易 429：请求间隔几秒，429 时退避重试（15s×n 量级）。

## 常用字段（实测均非 null）

hourly：`temperature_2m` `apparent_temperature` `dew_point_2m` `precipitation` `precipitation_probability` `weather_code` `cloud_cover` `wind_speed_10m` `wind_gusts_10m` `wind_direction_10m` `visibility` `cape` `snowfall` `shortwave_radiation`；`uv_index` 只有 GFS 有值（见上节）

daily：`sunrise` `sunset` `daylight_duration` `precipitation_sum` `wind_speed_10m_max` `wind_gusts_10m_max` `temperature_2m_max` `temperature_2m_min`

`visibility` 要除 1000 成 km 再展示；`snowfall` 单位是 cm 水当量，不是 mm。

## 云底估算

```
LCL(m) ≈ 125 × (T − Td)           # 抬升凝结高度，相对当前取数海拔
云底海拔 ≈ 取数海拔 + LCL
```

干绝热递减率（9.8°C/km）与露点递减率（1.8°C/km）之差的经典近似，误差约 ±20%，够做「是不是在云里」的判断，不够做航空用途。

## 稳健性

- 请求失败重试 3 次，退避 1.5s × (n+1)；仍失败就明确报错退出，不要输出半份判定。
- 免费非商业额度约 10,000 次/日（以 Open-Meteo 当前条款为准）。一次判定 1 个请求，`--scan 16` 也是 1 个请求——不要把逐日拆成逐次请求。
- 只依赖标准库（urllib/json/statistics）。加第三方依赖会让这个 skill 在没有干净环境的机器上跑不起来。

## 改脚本时的验收

1. 三种地形档各跑一次（`trail` / `ridge` / `alpine`），确认判定会分化——全绿或全红说明阈值没生效。
2. 跑一次 `--scan`，确认逐日表里出现不同的触发项组合。
3. 阈值改动必须同步 `references/risk_matrix.md` 的依据段落；两处不同步，文档就在骗下一个读者。
4. 文档里的任何实测数字，都是从当场运行里抄出来的，并留下复现命令。先写正文后补测量，留下的就是编造的数字。
