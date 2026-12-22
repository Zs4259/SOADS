# 模块卡：weather（气象态势）

| 项目 | 内容 |
|---|---|
| 模块 ID | `weather` |
| 负责人 | A |
| 状态 | 真实数据版本（ENV Gateway：降雨 / 阵风 / 短临 Ka 雨衰 / 雷达）；`demo_mode` 仍可用确定性 fixture 离线演示 |
| 后端目录 | `backend/app/modules/weather/` |
| 前端目录 | `frontend/src/modules/weather/` |
| 入口 URL | `/m/weather`（支持 `station_id`、`start_utc`、`end_utc` 深链接） |
| API 前缀 | `/api/v1/weather` |
| 配置文件 | `config/modules/weather.yaml` |
| 主数据 | `config/catalog/stations.yaml`（KSH 喀什 / HS 海事 / JMS 佳木斯 / HN 海南）、`antennas.yaml` |

## 接口清单

| 方法 | 路径 | 返回契约 | 说明 |
|---|---|---|---|
| GET | `/api/v1/weather/overview` | `WeatherOverview` | 站点实况 + 24h 预报峰值（`stations`）、KPI（≤6）、`map: MapSpec`、告警计数、来源与数据状态 |
| GET | `/api/v1/weather/series?station_id=&metric=rain_rate\|wind_gust\|rain_fade` | `ChartSpec` | 单 Y 轴趋势：降雨率 mm/h、阵风 m/s（24h 逐小时预报）；Ka 雨衰 dB（30 GHz，最长 6h 短临） |
| GET | `/api/v1/weather/radar/frames` | `RadarFrames` | RainViewer 雷达帧列表（`frame_id`、`time_utc`、经后端代理的瓦片 URL 模板）；演示模式 `available=false` |
| GET | `/api/v1/weather/radar/tiles/{frame_id}/{z}/{x}/{y}` | image/png | 雷达瓦片代理（RainViewer，内存 LRU 缓存） |
| GET | `/api/v1/weather/radar/basemap/{z}/{x}/{y}` | image/jpeg | 底图瓦片代理（Esri Dark Gray Canvas） |

摘要与告警由 `MODULE.summary` / `MODULE.alerts` 提供，经 `/api/v1/platform/overview`、`/api/v1/platform/alerts` 输出；`alerts` 只读缓存/已落盘结果，不触发抓取。
错误统一 ProblemDetails：上游超时 504 `UPSTREAM_TIMEOUT`、上游失败 502 `UPSTREAM_ERROR`（`retryable=true`）；未知站点 404；非法 `metric` 422。上游失败且存在缓存/已落盘结果时降级返回上次结果并标记 `stale=true`。

## 输入数据与来源

地址取平台配置 `SPACE_WEATHER_SERVICE_URL`（默认 `http://127.0.0.1:8101`，即 ENV Gateway）。实况与预报均通过 **1 次批量 POST** 覆盖全部站点：

| 用途 | ENV Gateway 端点 | 说明 |
|---|---|---|
| 实况 | `POST /api/v1/weather/batch` `{"kind":"current","fill_missing":true}` | 国内默认路由：彩云实况（`precip_rate_mm_h` 等）+ Open-Meteo 补齐 `wind_gust_ms`/`freezing_level_m_asl`（`field_sources` 记录来源） |
| 24h 预报 | `POST /api/v1/weather/batch` `{"kind":"forecast","minutes":1440,"step_minutes":60,"sources":["open_meteo"]}` | 仅 `open_meteo` 预报提供阵风字段（网关默认和风 24h 预报阵风为 null）；ENV Gateway 预报上限 24h，无 48/72h |
| 短临 Ka 雨衰 | `GET /api/v1/risk/rain-forecast?lat&lon&minutes=360&step=60&station_altitude_m_asl=&elevation_deg=30&frequencies=20,30&sources=open_meteo` | ITU-R P.838/P.618 简化模型（单程斜路径 dB）；传 `sources=open_meteo` 取真实 0°C 层雨顶高度；上游 `warnings`（如“雨顶不高于站址，雨衰按 0 处理”）追加到图表副标题 |
| 雷达 | `https://api.rainviewer.com/public/weather-maps.json` + `https://tilecache.rainviewer.com{path}/256/{z}/{x}/{y}/4/1_1.png` | 与 ENV Gateway `/dashboard` 雷达视图同源；帧列表缓存 300s、瓦片内存缓存；主机白名单 + `path` 正则 `^/v2/radar/[0-9a-f]+$` 校验；底图 `server.arcgisonline.com` Dark Gray（Esri） |
| 主数据 | `config/catalog/{stations,antennas}.yaml` | 站点坐标/海拔/天线数量（Ka、S）均从主数据读取，不硬编码 |

网络说明：模块内 `httpx.Client(trust_env=False)` —— 本机系统代理会把 `127.0.0.1:8101` 也转发出去导致 502。
轮询与配额：结果内存缓存 `cache_ttl_s=300` 并落盘 `backend/var/weather/last_snapshot.json`；前端 60s 刷新命中后端缓存，实际对网关约 5 分钟 1 轮（4 站合并批量），符合网关配额建议。

## 算法与假设

- **无自研预报算法**：降雨率、阵风、雨衰均取自 ENV Gateway；模块只做取数、缓存、阈值分级、告警/摘要/图表映射。
- 站点风险级别 = 实况与 24h 预报峰值中较严重者：`rain_severity(降雨率 mm/h)` 与 `gust_severity(阵风 m/s)` 取最大（阈值见下表）。
- 预报峰值取 24h 逐小时预报点中的最大值及其 UTC 时刻。
- Ka 雨衰曲线取 30 GHz 波段的 `attenuation_db`；0°C 层 / 雨顶高度来自网关（Open-Meteo），缺失时由网关给出 warning。
- 雷达仅作态势可视化参考（RainViewer 10 分钟一帧、约 2h 历史），**不是 mm/h 真值**；数据署名 “Weather data by RainViewer”，底图 © Esri。
- 前端不直连外网：底图与雷达瓦片全部经 `/api/v1/weather/radar/*` 代理。

## 单位表（本模块字段）

| 字段/量 | 单位 | 说明 |
|---|---|---|
| `*_utc`（`observed_at_utc`、`forecast_max_gust_at_utc` 等） | UTC（`…Z`） | 所有业务时间 |
| `precip_rate_mm_h`、`forecast_max_rain_mm_h` | mm/h | 降雨率 |
| `wind_gust_ms`、`wind_speed_ms`、`forecast_max_gust_ms` | m/s | 阵风 / 风速 |
| `temperature_c` | °C | 气温 |
| `freezing_level_m_asl`、`alt_m` | m | 0°C 层高度 / 站址海拔（ASL） |
| 雨衰（`attenuation` ChartSpec、`rain_margin_db`） | dB | 30 GHz 单程斜路径雨衰 |
| `kp`、`dst_nt`、`f107_sfu`、`proton_flux_gt10mev_pfu` 等 | — / nT / sfu / pfu | 本模块不展示；见 `orbit` 模块卡 |
| `lat_deg`、`lon_deg` | ° | 站点经纬度 |

## 阈值表（`config/modules/weather.yaml`，ENV Gateway `/api/v1/meta` 工程阈值，须按链路预算/天线规程标定）

| 配置键 | 当前值 | 用途 |
|---|---|---|
| `thresholds.rain_rate_watch_mm_h` | 2.5 mm/h | 降雨关注（≥） |
| `thresholds.rain_rate_warning_mm_h` | 10.0 mm/h | 降雨警告（≥） |
| `thresholds.rain_rate_critical_mm_h` | 25.0 mm/h | 降雨严重（≥） |
| `thresholds.wind_gust_watch_ms` | 10.0 m/s | 阵风关注（≥） |
| `thresholds.wind_gust_warning_ms` | 17.0 m/s | 阵风警告（≥） |
| `thresholds.wind_gust_critical_ms` | 25.0 m/s | 阵风严重（≥） |
| `thresholds.rain_margin_db` | 6.0 dB | Ka 雨衰曲线链路余量参考线（示例） |

告警规则：`weather:rain-rate:<station_id>` 与 `weather:wind-gust:<station_id>`（`id` 稳定）；`severity` 取实况与 24h 预报峰值较严重者；`valid_to_utc = max(峰值时刻+1h, 当前+1h)`；`deep_link = /m/weather?station_id=<id>&start_utc=…&end_utc=…`（指向当前 24h 预报窗口）。演示 fixture 下产生 4 条告警：`ST-HN` 降雨 critical（31.5 mm/h）、阵风 warning（21.4 m/s），`ST-JMS` 降雨/阵风 watch。

## 演示数据说明（`demo_mode=true`）

- `fixtures/demo_fixtures.py`：4 站确定性示例值（KSH 平静、HS 平静、JMS 关注、HN 降雨严重/阵风警告），时间对齐演示基准 `2026-12-21T01:00:00Z` 逐小时生成；页面、摘要、产物均标注“示例数据”。
- 演示模式不加载在线雷达/底图：`/radar/frames` 返回 `available=false, note="演示模式不加载在线雷达"`，瓦片接口返回 404，前端地图以离线示意底图展示站点。
- 产物：首次聚合时写 `backend/var/artifacts/weather/station_risk.json`（`GET /api/v1/platform/artifacts/weather/station_risk`）；`summary.json` 由底座写入。
- 页面 `/m/weather`：KPI 行、站点与雷达地图（点击选站 / 拖动平移 / 缩放 / 雷达帧播放）、当前告警、站点实况与 24h 峰值表（点击行选站）、趋势（降雨率 / 阵风 / Ka 雨衰切换）；`station_id` 写回 URL。

## 已知限制

1. **预报仅 24h**：ENV Gateway `/weather/forecast` 上限 1440 分钟（Open-Meteo 适配器也只取 2 天）；48/72h 需要网关侧改造。Ka 雨衰短临仅 6h（网关上限 360 分钟）。
2. 阵风预报只来自 Open-Meteo（网关默认和风预报无阵风）；实况阵风由网关自动用 Open-Meteo 补齐。数值为模式/反演值，不是站点实测。
3. 雨衰模型为简化 ITU-R P.838/P.618（瞬时雨强代替 R0.01，仅 20/30 GHz），工程量级估算；站址海拔 ≥ 0°C 层时雨衰按 0 处理，图表副标题会带出网关 warning。
4. 雷达为 RainViewer 免费档：past 约 13 帧（10 分钟一帧、2h），无 nowcast；单片上游耗时 0.7–3.8s，首次加载较慢；需遵守其署名与合理缓存要求。
5. 未接入 NMC 气象预警（`/api/v1/alerts`）与 0–24h go/no-go 评估（`/api/v1/mission/assessment`），可后续作为预警卡片/任务评估扩展。
6. 站点编目中“3 物理”的含义与各面天线口径未给出，`diameter_m` 留空待确认；天线数量按清单（每站 2 Ka；S 面 KSH 3、其余 2）。
7. 真实模式上游失败且无任何缓存时，页面显示 502 错误卡片与 `trace_id`；有旧结果时显示上次结果并提示“已陈旧”。
