# hiking-weather-check

**徒步天气决策 skill** —— 不告诉你天气，告诉你**去还是不去**。

> 大多数户外事故不是因为预报不准，而是因为拿山下的预报决定了山上的行程。

## 它解决什么

你查了明天的天气：多云，8°C，微风。听起来不错。

但你要走的是海拔 1864 m 的山脊。那里的同一时刻是 **−9°C，阵风 40 km/h，能见度 800 m，正在结冰**。

同一份预报，两个世界。这个工具做的事很简单：

1. **按路线最高点取数**，不是城市、不是山脚（Open-Meteo `elevation=` 降尺度）
2. **多模型取中位数**，并把模型之间的分歧度标出来——分歧大就说明这份预报不足以定生死
3. **跑一套预先钉死的阈值**，输出 `BLOCK / WARN / INFO`，而不是「风力较大」
4. **给出折返时钟**——日落减下撤耗时，到点无论走到哪，掉头

最终判定仍是人的事。它只保证证据不被漏看、阈值不被现场打折。

## 快速开始

无需 API key、无需安装依赖、Python 3.8+。

```bash
git clone https://github.com/shadowxx789/hiking-weather-check.git
cd hiking-weather-check

python3 scripts/hike_weather.py \
  --lat 30.1328 --lon 118.1637 \
  --elev 1864 \
  --date 2026-12-15 \
  --window 08:00-16:00 \
  --exposure ridge \
  --descent-hours 3 \
  --name 黄山
```

输出：

```markdown
# 徒步天气判定 · 黄山

- 坐标 30.1328, 118.1637 ｜ 取数海拔 **1864 m**（路线最高点，不是山下城市）
- 日期 2026-12-15 ｜ 时段 08:00-16:00 ｜ 地形暴露度 ridge ｜ 下撤耗时 3.0 h
- 模型 ecmwf_ifs025, gfs_seamless, icon_seamless（取中位数；分歧度单独标注）

## 判定：可行，但必须改条件

- ⚠️ COLD 2026-12-15T09:00 体感 -13.4°C —— 需备厚抓绒/羽绒，缩短暴露。
- ⚠️ CLOUD_BASE 2026-12-15T09:00 云底约 1914 m，你自己就在 1864 m —— 大概率走在云里，白墙风险。
- ⚠️ MODEL_SPREAD 模型分歧大（气温 ±0.4°C，降水概率 ±49%）—— 此预报不足以定生死，临行前 12h 复跑。
- ⚠️ ICE 2026-12-15T12:00 低温降水/冻雨 —— 石阶、铁链、树根结冰，滑坠风险陡增。需冰爪，或改走土路。

## 折返时钟

- 日出 06:55 ｜ 日落 17:08（可用日照 10.2 h）
- **建议折返点：12:38**（日落 17:08 − 下撤 3.0h）
- 绝对底线：14:08。到点无论走到哪，掉头。
```

（中间省略逐小时表，实际输出里有时段每个小时的温度、体感、降水、风、阵风、能见度、CAPE、云底、天气码。）

## 常用姿势

**这周哪天最合适**

```bash
python3 scripts/hike_weather.py --lat 27.4561 --lon 114.1763 --elev 1918 \
  --name 武功山 --scan 7
```

出逐日判定表，直接排序挑日子。

**机器可读**

```bash
python3 scripts/hike_weather.py ... --json
```

## 参数

| 参数 | 说明 | 默认 |
|---|---|---|
| `--lat` `--lon` | 路线最高点或中心坐标 | 必填 |
| `--elev` | 路线最高点海拔（米）。**填实测值**，别用 DEM 返回值 | 自动查 DEM |
| `--date` | `YYYY-MM-DD` | 首日（今天） |
| `--window` | `HH:MM-HH:MM` 实际上山时段 | `06:00-17:00` |
| `--exposure` | `trail` / `ridge` / `alpine` 地形暴露度 | `ridge` |
| `--descent-hours` | 从最高点撤到安全处的小时数 | `2.0` |
| `--scan N` | 扫未来 N 天，逐日判定 | 关 |
| `--models` | Open-Meteo 模型列表 | `ecmwf_ifs025,gfs_seamless,icon_seamless` |
| `--json` | JSON 输出 | 关 |

## 判定口径

排序即权重，前面一项足够否决后面全部：

**雷暴 → 风 → 失温 → 能见度/白墙 → 结冰 → 累计降水**

阈值表和依据见 [`references/decision-rules.md`](references/decision-rules.md)。装备增量的映射见 [`references/gear-matrix.md`](references/gear-matrix.md)。

几条硬规矩：

- **超过 72 小时的预报只给倾向，不给结论。** 必须写「临行前 12h 复跑」。
- **脚本不查官方预警。** 台风、暴雨、雷电预警必须自己去查，查到就压过一切本地计算。
- **阈值不许现场改。** 「就这一次」正是阈值存在的理由。

## 作为 Hermes skill 使用

这个仓库本身就是一个 skill。装进 Hermes：

```bash
ln -s "$(pwd)" ~/.hermes/skills/hiking-weather-check
```

之后直接问「这周末黄山能去吗」，agent 会读 `SKILL.md` 并按流程跑脚本、写判定书。

非 Hermes 用户也能用：`SKILL.md` 就是一份人可读的决策流程，脚本是独立的命令行工具。

## 已知局限

- 地形分辨率：ECMWF ~9 km、GFS ~13 km，真实山脊可能比网格平均高几百米
- `--elev` 填错，整份判定全错。这是唯一的强依赖
- 微地形（沟谷涡流、背风涡）无法从网格预报得到
- 不覆盖雪崩、落石、涉水、岩壁保护——这些不是气象问题

## 数据来源

天气预报来自 [Open-Meteo](https://open-meteo.com/)，CC-BY 4.0，免费无 key。请遵守其使用条款（非商业用途限 10,000 次/日）。

## 免责声明

这是决策辅助工具，不是安全保证。山里的天气比预报快，云在长就是征兆，不用等它长完。任何输出都不替代官方气象预警、专业向导和你的实地判断。

## License

MIT © 2026 Eric Wang

---

<sub>English: A hiking weather decision skill. Fetches forecasts **at your route's high point** (not the city), takes a multi-model median with disagreement scoring, runs fixed go/no-go thresholds, and computes a turnaround clock. Not a weather app — a decision gate. `SKILL.md` is the agent playbook; `scripts/hike_weather.py` is a standalone CLI. Data: Open-Meteo (CC-BY 4.0).</sub>
