# GPX 坐标系判定与纠偏

国内轨迹可能是 WGS-84（GPS 原始坐标）或 GCJ-02（火星坐标，偏 300–700 m）。偏移对天气几乎无影响（预报网格 9 km+），但会让 DEM 补海拔在山脊上错几百米，也会让计划轨迹和实际轨迹对不上。

## 规则

1. **按文件判定，不按来源 App 写死。** 网上关于「某 App 导出是哪套坐标」的说法常常互相矛盾，且不同产品线（如 Zepp 与 Zepp Life）结论不同。只信对用户真实文件的实测。
2. **默认按 WGS-84 读，不改原文件。** 保留 `--coord wgs84|gcj02` 手动覆盖。
3. **检测到疑似 GCJ-02 也不自动纠偏。** 脚本只在 `meta.coord_check` 里报告结果，照原样继续算。agent 先问用户轨迹是从哪里导出的，再问要不要纠偏；用户同意后加 `--coord gcj02` 重跑。
4. **主判据用 DEM 海拔对照，不用 OSM 路网。** 国内山区 OSM 常只有山下公路、没有步道，轨迹点离最近道路几百米，两种假设都判不出来。
5. 文件缺 `<ele>` 时无法用 DEM 判定：按 WGS-84 读，并在报告 `meta.coord_check` 里标「未判定」。
6. 用户的真实轨迹含行程位置与时间，只在本地 scratch 测试，不进公开仓库；要做公开样本须先去时间戳、平移坐标并再问一次。

## DEM 对照法（已验证有效）

1. 从轨迹均匀抽 ~90 个带 `<ele>` 的点（Open-Meteo `/v1/elevation` 单次最多 100 个坐标）。
2. 分两次请求 DEM：A = 原样坐标；B = 每点做 GCJ→WGS 反算后的坐标。两次请求之间 sleep 几秒，429 时按 15s×n 退避重试。
3. 对每种假设算：轨迹海拔与 DEM 的中位绝对差、相关系数 r。
4. 判定：正确的那个假设通常 |Δ| ≈ 15–20 m、r > 0.98；错误的那个 |Δ| 上百米、r ≈ 0.5。差距这么大时直接判定；两者接近（地形平坦）时报「不确定」。

辅助判据：同一路线两条轨迹互相比对（点到折线的中位距离）。同坐标系时 ~5 m、98% 在 20 m 内；一条转换后变成 ~200 m。它只能证明「两条同系」，不能单独证明是哪一系，需配合 DEM 法。

## 已实测的来源

- Amazfit T-Rex 3 Pro 手表记录、Zepp App 导出 GPX：WGS-84（每秒一点，自带气压海拔和时间戳）。
- 两步路安卓版下载的他人轨迹（GPSBabel 生成）：WGS-84。
- 上述两者无需纠偏。其他来源（高德、行者、Zepp Life、百度）未实测，遇到就按 DEM 法测。

## GCJ-02 公式（纯标准库）

```python
import math
A, EE = 6378245.0, 0.00669342162296594323
def _tlat(x, y):
    r = -100.0 + 2.0*x + 3.0*y + 0.2*y*y + 0.1*x*y + 0.2*math.sqrt(abs(x))
    r += (20.0*math.sin(6.0*x*math.pi) + 20.0*math.sin(2.0*x*math.pi)) * 2.0/3.0
    r += (20.0*math.sin(y*math.pi) + 40.0*math.sin(y/3.0*math.pi)) * 2.0/3.0
    r += (160.0*math.sin(y/12.0*math.pi) + 320*math.sin(y*math.pi/30.0)) * 2.0/3.0
    return r
def _tlon(x, y):
    r = 300.0 + x + 2.0*y + 0.1*x*x + 0.1*x*y + 0.1*math.sqrt(abs(x))
    r += (20.0*math.sin(6.0*x*math.pi) + 20.0*math.sin(2.0*x*math.pi)) * 2.0/3.0
    r += (20.0*math.sin(x*math.pi) + 40.0*math.sin(x/3.0*math.pi)) * 2.0/3.0
    r += (150.0*math.sin(x/12.0*math.pi) + 300.0*math.sin(x/30.0*math.pi)) * 2.0/3.0
    return r
def wgs2gcj(lat, lon):
    dlat, dlon = _tlat(lon-105.0, lat-35.0), _tlon(lon-105.0, lat-35.0)
    rl = math.radians(lat); m = 1 - EE*math.sin(rl)**2; sm = math.sqrt(m)
    dlat = dlat*180.0 / ((A*(1-EE))/(m*sm)*math.pi)
    dlon = dlon*180.0 / (A/sm*math.cos(rl)*math.pi)
    return lat+dlat, lon+dlon
def gcj2wgs(lat, lon):          # 迭代反算，误差厘米级
    wl, wn = lat, lon
    for _ in range(30):
        gl, gn = wgs2gcj(wl, wn); dl, dn = gl-lat, gn-lon
        wl -= dl; wn -= dn
        if abs(dl) < 1e-10 and abs(dn) < 1e-10: break
    return wl, wn
```

自检：任一点 `hav(p, wgs2gcj(*p))` 在国内应为 300–700 m；不在这个范围说明公式抄错了。
