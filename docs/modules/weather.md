# 模块卡：weather（气象态势）

| 项目 | 内容 |
|---|---|
| 模块 ID | `weather` |
| 负责人 | A |
| 状态 | 底座示例模块（契约演示；**不含真实气象算法与真实上游接入**） |
| 后端目录 | `backend/app/modules/weather/` |
| 前端目录 | `frontend/src/modules/weather/` |
| 入口 URL | `/m/weather`（支持 `station_id`、`start_utc`、`end_utc` 深链接） |
| API 前缀 | `/api/v1/weather` |
| 配置文件 | `config/modules/weather.yaml` |

> 本模块当前仅用于证明"文件夹即插件"接入链路、`SituationSummary` / `Alert` / `ChartSpec` / `MapSpec` 契约与演示模式离线可演示。所有数值均为**示例数据**（页面、摘要、产物与简报均标注"示例数据"）。

## 接口清单

| 方法 | 路径 | 返回契约 | 说明 |
|---|---|---|---|
| GET | `/api/v1/weather/demo-series?station_id=&hours=72` | `ChartSpec` | 示例 Ka 雨衰趋势（单 Y 轴 dB、UTC、hour=12 为 `null` 演示断线、含链路余量阈值线与峰值标记）；`hours` 1–72 |
| GET | `/api/v1/weather/station-status` | `MapSpec` | 示例站点状态地图（站点坐标/名称来自主数据 `config/catalog`） |

摘要与告警不另开 HTTP 接口，由底座注册器调用 `MODULE.summary` / `MODULE.alerts`，经 `/api/v1/platform/overview`、`/api/v1/platform/alerts` 聚合输出。

- 非演示模式（`demo_mode=false`）：两个接口返回 502 `UPSTREAM_ERROR`（`retryable=true`），摘要返回 `unavailable`，告警为空列表——提示启用演示模式。

## 输入数据与来源

- 主数据：`config/catalog/{stations,antennas,satellites}.yaml`（通过 `app.core.catalog` 只读访问，不硬编码站点清单）。
- 演示数据：`backend/app/modules/weather/fixtures/demo_fixtures.py`（确定性 fixture，时间相对平台时钟 `ctx.now_utc` 对齐演示基准时刻 `2026-12-21T01:00:00Z`）。
- 真实上游：**未接入**（后续由气象模块真实实现替换 `service.py` 内部，不改接口与页面）。

## 算法与假设

- 无真实算法；`rain_fade_at(h)` / `wind_gust_ms_at(h)` 为演示用确定性函数。
- 假设演示基准时刻固定为 `2026-12-21T01:00:00Z`；雨衰峰值 9.9 dB 出现在 +2 h（03:00 UTC），阵风峰值 16.2 m/s 出现在 +2 h。

## 单位表（本模块字段）

| 字段/量 | 单位 | 说明 |
|---|---|---|
| `time_utc` / `start_utc` / `end_utc` / `as_of_utc` / `raised_at_utc` / `valid_from_utc` / `valid_to_utc` | UTC（`…Z`） | 所有业务时间 |
| 雨衰（`attenuation`、`peak_attenuation_db`、`margin_db`、`rain_margin_db`） | dB | `_db` |
| 降水率（预留） | mm/h | `_mm_h` |
| 阵风/风速（`wind_gust_ms`、`watch_threshold_ms`、`wind_gust_*_ms`） | m/s | `_ms` |
| 温度（预留） | °C | `_c` |
| 站点经纬度/海拔 | ° / m | `_deg` / `_m` |

## 阈值表（示例，来自 `config/modules/weather.yaml`，非真实运控标准）

| 配置键 | 示例值 | 用途 |
|---|---|---|
| `thresholds.rain_margin_db` | 6.0 dB | 链路余量；趋势图阈值线 + 雨衰告警 `margin_db` |
| `thresholds.wind_gust_watch_ms` | 15.0 m/s | 阵风关注阈值（示例告警描述引用） |
| `thresholds.wind_gust_warning_ms` | 18.0 m/s | 预留（示例） |
| `thresholds.wind_gust_critical_ms` | 22.0 m/s | 预留（示例） |
| `default_window_hours` | 72 | 示例默认窗口 |

> 阈值数值须由模块负责人按设备手册核对后更新；当前数值仅用于演示结构。

## 告警（示例）

| 告警 ID | 级别 | 有效期（相对演示时刻） | `deep_link` |
|---|---|---|---|
| `weather:rain-fade:ST-GZ:ANT-GZ-KA-01` | `critical` | `[t0, t0+3h)` | `/m/weather?station_id=ST-GZ&start_utc=…&end_utc=…` |
| `weather:wind-gust:ST-GZ:ANT-GZ-KA-01` | `watch` | `[t0, t0+6h)` | 同上 |

## 演示数据与产物

- 首次聚合摘要时写入产物 `backend/var/artifacts/weather/station_risk.json`（可通过 `GET /api/v1/platform/artifacts/weather/station_risk` 读取）；`summary.json` 由底座写入。
- 前端页面 `/m/weather` 使用 `KpiRow`（来自摘要）、`MapPanel`、`TimeSeriesChart`、`AlertCard/AlertList`、`TimeRangePicker`，并通过 URL 写回 `station_id` / `start_utc` / `end_utc`。

## 已知限制

1. 不含雨衰/阵风真实计算与 24/48/72h 真实数据链路（由模块 A 后续实现替换）。
2. 地图点击站点写回 `station_id` 后，趋势图使用同一 fixture（仅标题副标题随站点名变化），不随站点改变数值。
3. 站点状态严重级为静态示例映射（`ST-GZ=warning`、`ST-SY=watch`、其余 `info`）。
