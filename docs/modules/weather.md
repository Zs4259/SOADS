# 模块卡：weather（气象态势）

| 项目 | 内容 |
|---|---|
| 模块 ID | `weather` |
| 负责人 | A |
| 状态 | 真实数据版本（站点/天线/Ka 天线参数取自模块 B 运行时数据；实况与 24~72h 预报统一 Open-Meteo；24~72h Ka 雨衰趋势、站址/天线状态监测、分级告警、RainViewer 雷达；不依赖外部 8101 服务）；`demo_mode` 仍可用确定性 fixture 离线演示 |
| 后端目录 | `backend/app/modules/weather/` |
| 前端目录 | `frontend/src/modules/weather/` |
| 入口 URL | `/m/weather`（态势总览）、`/m/weather/warnings`（极端天气预警，独立子页）；支持 `station_id`、`start_utc`、`end_utc` 深链接 |
| API 前缀 | `/api/v1/weather` |
| 配置文件 | `config/modules/weather.yaml` |
| 站点/天线来源 | 优先只读模块 B 的运行时 `backend/var/schedule/resources.json`（站点、天线、频段能力随 B 页面维护实时更新）；文件不可用时回退 `config/catalog/{stations,antennas}.yaml` |

## 接口清单

| 方法 | 路径 | 返回契约 | 说明 |
|---|---|---|---|
| GET | `/api/v1/weather/overview` | `WeatherOverview` | 站点实况 + 24h 预报峰值（`stations`）、KPI（≤6）、`map: MapSpec`、告警计数、来源与数据状态 |
| POST | `/api/v1/weather/refresh` | `WeatherOverview` | 手动补数据：忽略快照缓存 TTL，立即重新抓取 Open-Meteo 实况与 72h 预报，成功后覆盖缓存与落盘快照（演示模式返回示例数据，不访问网络）；失败保留上次结果并返回 ProblemDetails |
| GET | `/api/v1/weather/series?station_id=&metric=rain_rate\|wind_gust\|rain_fade&antenna_id=&elevation_deg=` | `ChartSpec` | 单 Y 轴趋势：降雨率 mm/h、阵风 m/s、Ka 雨衰 dB 均返回未来最多 72h 逐小时序列，页面按 URL 时间窗裁剪为 24/48/72h；`rain_fade` 可选 `antenna_id`（仅 KA/KAS 天线）与 `elevation_deg`（5~90°）实时重算，缺省取启用 Ka 天线最坏情况与配置仰角 |
| GET | `/api/v1/weather/extreme-warnings` | `ExtremeWarningsResponse` | 极端天气预警（子页 `/m/weather/warnings`）：抓取 **中央气象台 NMC 预警信号公开列表**（`http://www.nmc.cn/rest/findAlarm`，与 ORBITAL / ENV Gateway 预警页同源，由本模块后端直接抓取并缓存，不依赖 8101）；仅保留配置 `extreme_warnings.regions`（默认：喀什 ST-KSH、海事/上海 ST-HS、佳木斯 ST-JMS、海南 ST-HN）且 `extreme_warnings.types`（暴雨/暴雪/台风/雷雨大风/大风/海上大风/海区大风/强季风/冰雹/沙尘暴；雷电、寒潮、低温、道路结冰、大雾、高温、干旱等已排除）内的预警，其余地区/类型隐藏；返回 `items`、`regions`（命中计数）、`types`、`total/source_total/excluded_count`、四级计数、`kpis`、`sources`、`demo_mode/stale`；颜色映射：红→严重、橙→警告、黄→关注、蓝→提示；内存缓存 10 分钟 + 磁盘缓存 `var/weather/extreme_warnings_cache.json`，上游失败回退旧缓存并标 stale |
| POST | `/api/v1/weather/extreme-warnings/refresh` | `ExtremeWarningsResponse` | 手动刷新极端天气预警：忽略缓存重新抓取 NMC 预警列表并按配置过滤；失败且无缓存返回 502/504 |
| GET | `/api/v1/weather/radar/frames` | `RadarFrames` | RainViewer 雷达帧列表（`frame_id`、`time_utc`、经后端代理的瓦片 URL 模板）；演示模式 `available=false` |
| GET | `/api/v1/weather/radar/tiles/{frame_id}/{z}/{x}/{y}` | image/png | 雷达瓦片代理（RainViewer，内存 LRU 缓存） |
| GET | `/api/v1/weather/radar/basemap/{z}/{x}/{y}` | image/jpeg | 底图瓦片代理（Esri Dark Gray Canvas） |

摘要与告警由 `MODULE.summary` / `MODULE.alerts` 提供，经 `/api/v1/platform/overview`、`/api/v1/platform/alerts` 输出；`alerts` 只读缓存/已落盘结果，不触发抓取。
错误统一 ProblemDetails：上游超时 504 `UPSTREAM_TIMEOUT`、上游失败 502 `UPSTREAM_ERROR`（`retryable=true`）；未知站点 404；非法 `metric` 422。上游失败且存在缓存/已落盘结果时降级返回上次结果并标记 `stale=true`。

## 输入数据与来源

所有上游均由 **SOADS 后端进程内直连**：`app/core/env_data.py` 复用内嵌的 ENV Gateway 核心适配器（`app/vendor/envsvc`，Open-Meteo 等适配器 + 路由缓存逻辑），**不再依赖外部 8101 服务**，也不再使用彩云/和风实况。实际运行状态（缓存/额度/调用记录）落在 `<data_dir>/envsvc/envsvc.db`（`backend/var/envsvc/`，gitignored）。

| 用途 | 上游 | 说明 |
|---|---|---|
| 实况 | Open-Meteo（免密钥） | 固定 `current_sources=open_meteo`，降雨率/阵风/0°C 层均来自 Open-Meteo 实况；envsvc 缓存 600s |
| 24~72h 预报 | Open-Meteo（逐小时，含阵风/0°C 层） | 固定 `forecast_sources=open_meteo`；实况经内嵌 envsvc，72h 预报由本模块自己的 Open-Meteo 取数链路获取（`forecast_horizon_hours=72`，快照缓存 300s）。概览/告警峰值仍取前 24h（`forecast_hours=24`），趋势区可切换 24/48/72h 并将 `start_utc`/`end_utc` 写回 URL |
| Ka 雨衰 24~72h | 本模块 ITU-R P.838/P.618 简化模型（`rain_fade.py`，承接前期原型逻辑） | 基于 Open-Meteo 逐小时降水与 0°C 层，按模块 B 天线（只读）的频率/极化/晴空余量/最低剩余余量/速率档计算逐小时雨衰、剩余余量与可用速率；趋势区可选站点下任一 KA/KAS 天线并输入仰角实时重算，缺省取启用 Ka 天线最坏情况与配置仰角 30°；B 无可用配置时回退 `weather.yaml` 默认 30 GHz 圆极化、链路余量 6 dB |
| 极端天气预警 | 中央气象台 NMC `http://www.nmc.cn/rest/findAlarm`（分页抓取当前生效预警，字段：`alertid/issuetime/url/title`；本地缓存 10 分钟；`config/modules/weather.yaml` 的 `extreme_warnings.regions` / `types` 白名单过滤） | 子页 `/m/weather/warnings`：只显示关注地区（4 个地面站所在省/地区）的极端天气预警，展示官方标题、类型、颜色、发布单位、UTC 时间并可点击查看 NMC 原文；不改变模块既有气象态势总览 |
| 雷达/底图 | RainViewer `https://api.rainviewer.com/public/weather-maps.json` + `https://tilecache.rainviewer.com{path}/256/{z}/{x}/{y}/4/1_1.png`、Esri Dark Gray 底图 | 后端代理：帧列表缓存 300s、瓦片 LRU 缓存、主机白名单 + `path` 正则 `^/v2/radar/[0-9a-f]+$`；前端不直连外网 |
| 站点/天线 | 模块 B 的 `<data_dir>/schedule/resources.json`（只读） | 站点 ID/名称/经纬度/海拔/启用状态/维护区间，以及天线的启用/维护状态、频段、Ka 频率/极化/晴空余量/最低剩余余量/速率档取自 B 配置；表格“天线”列按 B 天线清单统计 KA/KAS/S 能力（含停用天线，口径与 B 站点列表一致），“站址/天线状态”列另显示启用/总数；B 文件缺失时回退 `config/catalog`，不硬编码站点列表 |

缓存与降级：模块结果缓存 `cache_ttl_s=300` 并落盘 `<data_dir>/weather/last_snapshot.json`；前端 60s 刷新命中后端缓存，实际对上游约 5 分钟 1 轮（4 站并发）。上游超时/部分站点失败时，快照会标注 `degraded` 并在 `notes` 中列出失败站点（例如某轮 Open-Meteo 实况请求超时），此时页面 KPI/表为空值但 72h 预报仍可用；`degraded` 快照自动缩短为 30s 重试（`degraded_retry_s`），也可点击页面“补数据”按钮立即重抓。刷新失败且存在缓存/已落盘结果时返回上次结果并标记 `stale=true`，否则 502/504 ProblemDetails。本机系统代理会把 `127.0.0.1` 也转发，模块内直连客户端的 `httpx.Client(trust_env=False)` 避开该问题（外部适配器由 envsvc `JsonHttpClient` 直连）。

## 算法与假设

- **无自研预报算法**：降雨率、阵风、雨衰均由进程内上游适配器与 ITU-R 模型计算；本模块只做取数、缓存、阈值分级、告警/摘要/图表映射。
- 站点风险级别 = 实况/24h 预报降雨、阵风与 Ka 雨衰分级中较严重者：`rain_severity(降雨率 mm/h)`、`gust_severity(阵风 m/s)` 与按 B 天线速率档映射的雨衰级别取最大（阈值见下表）；站点与天线来自模块 B（`station_id` 形如 `st-hn`，兼容旧 `/m/weather?station_id=ST-HN` 形式的等码别名查询）。
- 预报峰值取快照内前 24h 逐小时预报点中的最大值及其 UTC 时刻；趋势图展示未来 24~72h，前端按 URL 的 `start_utc`/`end_utc` 时间窗（24/48/72h）裁剪并重算峰值标注。
- 24h 最大 Ka 雨衰 / 余量 / 可用速率取“启用且具备 Ka 能力的天线中最坏情况”，频率/极化/速率档来自 B；雨衰分级：最高速率可达为 `info`，降一档为 `watch`，降两档及以上为 `warning`，低于最低剩余余量（不可用）为 `critical`。0°C 层 / 雨顶高度来自 Open-Meteo。趋势区选择天线/仰角后由同一模型按该天线极化/频率重新计算，仅影响趋势；概览 24h 峰值、表和告警仍用默认最坏情况与配置仰角。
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

## 阈值表（`config/modules/weather.yaml`，工程初值，须按链路预算/天线规程标定）

| 配置键 | 当前值 | 用途 |
|---|---|---|
| `thresholds.rain_rate_watch_mm_h` | 2.5 mm/h | 降雨关注（≥） |
| `thresholds.rain_rate_warning_mm_h` | 10.0 mm/h | 降雨警告（≥） |
| `thresholds.rain_rate_critical_mm_h` | 25.0 mm/h | 降雨严重（≥） |
| `thresholds.wind_gust_watch_ms` | 10.0 m/s | 阵风关注（≥） |
| `thresholds.wind_gust_warning_ms` | 17.0 m/s | 阵风警告（≥） |
| `thresholds.wind_gust_critical_ms` | 25.0 m/s | 阵风严重（≥） |
| `thresholds.rain_margin_db` | 6.0 dB | Ka 雨衰曲线链路余量参考线（示例） |

告警规则：`weather:rain-rate:<station_id>`、`weather:wind-gust:<station_id>` 与 `weather:rain-fade:<station_id>:<antenna_id>`（`id` 稳定）；`severity` 取实况/24h 预报峰值较严重者；`valid_to_utc = max(峰值时刻+1h, 当前+1h)`；`deep_link = /m/weather?station_id=<id>&start_utc=…&end_utc=…`（指向当前 24h 预报窗口）。演示 fixture 下 `ST-HN` 降雨 critical/阵风 warning、`ST-JMS` 降雨/阵风 watch，无 B 天线配置时回退默认 30 GHz 参数会额外产生雨衰 critical 告警。

## 演示数据说明（`demo_mode=true`）

- `fixtures/demo_fixtures.py`：4 站确定性示例值（KSH 平静、HS 平静、JMS 关注、HN 降雨严重/阵风警告），时间对齐演示基准 `2026-12-21T01:00:00Z` 逐小时生成；页面、摘要、产物均标注“示例数据”。
- 演示模式不加载在线雷达/底图：`/radar/frames` 返回 `available=false, note="演示模式不加载在线雷达"`，瓦片接口返回 404，前端地图以离线示意底图展示站点。
- 产物：每次聚合/概览刷新覆盖写 `backend/var/artifacts/weather/station_risk.json`（`GET /api/v1/platform/artifacts/weather/station_risk`）：items 含各站实况与 24h 预报峰值，以及 `forecast_max_rain_fade_db` / `forecast_max_rain_fade_at_utc`（由快照逐小时预报离线按 ITU-R P.838/P.618 计算，不访问网络；data 顶层带 `rain_fade_frequency_ghz`、`forecast_window_hours`；有效载荷控制 ≤1600 字符供 AI 上下文读取），`summary.json` 由底座写入。
- 页面 `/m/weather`：KPI 行（四张站点卡片随当前选中站点切换）、站点与雷达地图（点击选站 / 拖动平移 / 缩放 / 雷达帧播放）、当前告警、站点实况与 24h 峰值表（含 24h 最大雨衰、Ka 余量与站址/天线状态，点击行选站）、站址与天线状态面板（坐标/海拔/启用/维护/各天线 Ka 频率、极化、晴空余量）、趋势（降雨率 / 阵风 / Ka 雨衰切换；趋势区 24h/48h/72h 时间窗，已过期的 URL 窗口自动重置为当前时刻起的同长度窗口；选择 Ka 雨衰时可选仅 KA/KAS 天线并输入仰角实时重算，所选窗口全为 0 dB 时显示原因提示）、页头“补数据”按钮（手动触发 `POST /api/v1/weather/refresh`）；`station_id` 与 `start_utc`/`end_utc` 写回 URL。

## 已知限制

1. **概览/告警仍按 24h**：概览 KPI、峰值表和告警保持 24h 窗口；趋势（降雨、阵风、Ka 雨衰）均支持未来 24/48/72h（本模块自建 Open-Meteo 取数链路，绕开内置适配器 2 天限制）。趋势区雨衰仰角可输入（5~90°，默认取配置 30°），仍为工程假设、非实时卫星指向；概览峰值/告警固定使用默认仰角。B 天线频率需为模型支持的 20/30 GHz，否则该天线不参与雨衰计算。
2. 阵风预报只来自 Open-Meteo（网关默认和风预报无阵风）；实况阵风由网关自动用 Open-Meteo 补齐。数值为模式/反演值，不是站点实测。
3. 雨衰模型为简化 ITU-R P.838/P.618（瞬时雨强代替 R0.01，仅 20/30 GHz），工程量级估算；站址海拔 ≥ 0°C 层时雨衰按 0 处理；不改变调度模块自己的雨衰计算。
4. 雷达为 RainViewer 免费档：past 约 13 帧（10 分钟一帧、2h），无 nowcast；单片上游耗时 0.7–3.8s，首次加载较慢；需遵守其署名与合理缓存要求。
5. 已接入中央气象台 NMC 极端天气预警（仅关注地区 + 极端类型白名单，见子页 `/m/weather/warnings`）；尚未接入 0–24h go/no-go 评估（内嵌 envsvc 未拷入 mission 服务），可后续扩展。
6. 站点/天线主数据由模块 B 维护（ID 形如 `st-ksh`；天线启用、维护区间与 Ka 链路参数随 B 更新），本模块只读使用；B 数据缺失时回退底座 `config/catalog`。天线口径等未配置字段不参与气象计算。
7. 真实模式上游失败且无任何缓存时，页面显示 502 错误卡片与 `trace_id`；有旧结果时显示上次结果并提示“已陈旧”。
8. 若站点 0°C 层（雨顶）低于站址高度（如冬季高海拔的喀什，站址 1289 m 高于预报 0°C 层约 610~850 m），按模型无液态雨衰，曲线为 0 dB 基线而非数据缺失；实况获取失败提示（如 `NoSourceAvailable`）只影响实况字段，不影响基于预报的雨衰曲线。
