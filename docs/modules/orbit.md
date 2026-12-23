# 模块卡：orbit（轨道预警）

| 项目 | 内容 |
|---|---|
| 模块 ID | `orbit` |
| 负责人 | C |
| 标题 / 排序 | 轨道预警 / `order=30` |
| 后端目录 | `backend/app/modules/orbit/`（`cw/` 为纯计算核心，`service.py` 管上游/缓存/映射，`fixtures/demo.json` 为演示数据） |
| 前端目录 | `frontend/src/modules/orbit/`（`index.tsx`、`api.ts`、`pages/OrbitPage.tsx`、`components/`、`__tests__/`） |
| 入口 URL | `/m/orbit`（支持 `satellite_id`、`start_utc`、`end_utc`、`event_id` 深链接；`event_id` 打开对应事件抽屉） |
| API 前缀 | `/api/v1/orbit` |
| 配置文件 | `config/modules/orbit.yaml`（主星、窗口、阈值、分级映射、编目群组、Pc 假设、衰减目标、缓存/上游超时） |

## 接口清单

| 方法 | 路径 | 返回契约 | 说明 |
|---|---|---|---|
| GET | `/api/v1/orbit/overview` | `OrbitOverview`（模块 schema） | 总览：KPI（≤6）、空间天气指数/事件卡片、卫星列表、选中卫星衰减 `ChartSpec`、告警/监测计数、最小距离。参数 `window_days` ∈ {3,5,7}（缺省 7，其他值 400）；`satellite_id` 缺省首颗主星，未知 404 |
| GET | `/api/v1/orbit/decay?satellite_id=` | `ChartSpec` | 选中卫星半长轴高度演化曲线（单 Y 轴 km，UTC；`annotations` 标注地磁暴/耀斑）；未知 `satellite_id` 404 |
| GET | `/api/v1/orbit/conjunctions?window_days=&satellite_id=` | `ConjunctionList`（`ListEnvelope[ConjunctionEvent]` 扩展） | 接近事件列表：`items,total,generated_at_utc,as_of_utc` + `window,demo_mode,threshold_km,notes`；按级别→TCA 排序；`window_days` 非法 400，未知卫星 404 |
| GET | `/api/v1/orbit/conjunctions/{event_id}` | `ConjunctionDetail` | 事件抽屉详情：TCA、主/次目标、最小距离 km、相对速度 km/s、筛选阶段、数据来源与时间、Pc 演示值与免责声明、Markdown 简报；未知事件 404 |

- 摘要与告警不单开 HTTP 接口：由底座注册器调用 `MODULE.summary` / `MODULE.alerts`，经 `/api/v1/platform/overview`、`/api/v1/platform/alerts` 聚合输出；**只读最近结果缓存/fixture，3 秒内返回，不触发全量算法**。无结果时摘要 `status="unavailable"`、告警为空。
- 错误统一 `ProblemDetails`：参数不合法 400；卫星/事件不存在 404；真实上游超时 504（`UPSTREAM_TIMEOUT`）、上游失败/计算失败 502（`UPSTREAM_ERROR`）；无配置主星 503。
- 卫星 ID 体系：`satellite_id` 直接使用 NORAD 号字符串（主星 `"59705"`、`"59706"`，LEO 衰减参考 `"25544"`、`"48274"`、`"20580"`、`"43013"`），不改 `config/catalog/**`（其中 9 颗为模块 B 占位）。

## 输入数据与来源

| 数据 | 来源 | 用途 |
|---|---|---|
| 主星 TLE | `backend/app/modules/orbit/data/tle_59705.txt`、`tle_59706.txt`（用户提供，智慧天网一号 01A/01B；缺失时按 NORAD 查 CelesTrak GP） | SGP4 外推与接近筛查主星 |
| 实时空间天气 | 进程内空间天气适配器（`app/core/env_data.py` 复用 `app/vendor/envsvc` 的 NOAA SWPC + NASA DONKI 适配器，直连上游；**不依赖外部 8101 服务**；DONKI 使用 `.env` 的 `DONKI_API_KEY`） | 当前 Kp/Dst/X 射线/质子/电子/太阳风/Bz、预警事件（CME/耀斑/磁暴） |
| 历史空间天气日值 | GFZ `Kp_ap_Ap_SN_F107_since_1932.txt`（CC BY 4.0） | F10.7/Kp/Ap、地磁暴案例与图表标注 |
| 空间天气历史/事件补充 | GFZ 日值、NOAA SWPC（F10.7、GOES 耀斑）、NASA DONKI（FLR/CME，近 30 天，`api.nasa.gov/DONKI`） | 事件卡片与历史衰减分析 |
| 轨道编目 | CelesTrak GP `gp.php?GROUP=<19 个公开群组>&FORMAT=json`（`active`、`gnss` 等，同目标取较新 EPOCH） | 接近筛查次星；CelesTrak 在本机对 Python TLS 会重置握手，保留 curl 兜底 |
| 历史 TLE 快照 | Bill-Gray/tles 公开镜像（16 期，2023-01→2026-05）+ CelesTrak 当前 GP | 区间衰减率与高度曲线 |
| 外部验证（离线） | CelesTrak SOCRATES Plus、NASA CARA `Pc2D_Foster.m` 官方 Omitron 用例 | 校验记录写入 `docs`/测试；不参与运行期请求 |

- 真实模式缓存与输出写 `ctx.config.data_dir/orbit/`（`backend/var/orbit/`：`last_snapshot.json` 与 `cache/`），不写源码目录、不提交 Git。
- 产物：`artifact_store.write("orbit", "orbit_snapshot", …)` 随快照刷新覆盖写最近一次结果摘要。

## 算法与假设

1. **空间天气标准化**：GFZ 日值（Kp 8×3h、Ap、F10.7obs/adj、81 天滑动均值）→ G 级映射（Kp 5→G1 … 9→G5）；进程内 SWPC/DONKI 实时快照与预警去重；NOAA/DONKI 事件。
2. **轨道衰减（LEO 参考样本）**：`n=MEAN_MOTION×2π/86400`，`a=(μ/n²)^(1/3)`（μ=398600.4418 km³/s²），`h=a−6378.137 km`；相邻 TLE 快照区间 `decay_rate=−(a_end−a_start)/Δt`（km/day，正值=衰减）；`decay_rate<−0.2 km/day` 标记疑似机动并排除出相关统计；与区间 F10.7/Ap 做 Pearson/Spearman 相关（仅统计相关、非因果）。当前主星 01A/01B 为 MEO（约 2 万 km），大气阻力衰减可忽略；其高度曲线见演示数据/真实快照序列。
3. **接近预警**：SGP4 WGS-72 TEME；`now` 只取 `ctx.now_utc()`；窗口 `[now, now+window_days]`；epoch 年龄 ≤30 天 + 近/远地点高度壳层 ±80 km 过滤；60 s 网格同时刻距离粗筛（搜索半径 = 阈值+16 km/s×30 s=485 km）；10 分钟同对聚类 + 精确下界剪枝；`minimize_scalar(method="bounded")` 精求 TCA；同对 10 分钟内去重。**这是 TLE/SGP4 距离初筛，不是碰撞概率预警**。
4. **分级与映射（配置驱动）**：最小距离 `<1 km` 严重 `red→critical`；`1–3 km` 警告 `orange→warning`；`3–5 km` 关注 `yellow→watch`；`5–25 km` 监测 `blue→info`；`≤5 km` 为告警阈值（与 SOCRATES 一致）。
5. **Pc 演示值**：移植 NASA CARA `Pc2D_Foster.m` + `CovRemEigValClip.m`（NOSA），官方 Omitron 用例 3/3 通过（circle 2.86e-6、square 1.93e-14、squareEquArea 1.98e-14 相对误差）；运行期以**假设 RTN 协方差**（主星 1σ 0.3/0.8/0.3 km，次星 0.5/1.5/0.5 km，沿迹随历元年龄每天 +0.25 km，硬体半径 20 m）计算 `pc_demo`，仅演示流程，不可作为避碰决策依据。
6. **告警**：`Alert.id = orbit:conjunction:<event_id>`（空间天气 `orbit:space-weather:geomagnetic`）；`deep_link=/m/orbit?satellite_id=<id>&start_utc=<window start>&end_utc=<window end>&event_id=<event_id>` 可复现页面与抽屉；`valid_from_utc=now`、`valid_to_utc=max(TCA+1h, now+1h)`。
7. **时间与缓存**：业务时间只用 `ctx.now_utc()`/`app.core.timeutil`；真实模式结果 TTL 1800 s，陈旧阈值 7200 s；超过 TTL 时重新计算，失败则回退上次结果并标 `stale`；summary/alerts 仅读内存/持久化最近结果。

## 单位表

| 字段/量 | 单位 | 说明 |
|---|---|---|
| `*_utc`（`generated_at_utc`/`as_of_utc`/`start_utc`/`end_utc`/`tca_utc`/`observed_at_utc`/`epoch_utc`/`data_as_of_utc`） | UTC（`YYYY-MM-DDTHH:mm:ssZ`） | 所有业务时间 |
| `miss_distance_km`、`min_miss_distance_km`、`threshold_km`、`altitude_km`、`primary_altitude_km`、`secondary_altitude_km` | km | 地心距/距离；高度=a−6378.137 km |
| `relative_speed_km_s`、`solar_wind_speed_kms` | km/s | 相对速度/太阳风速度 |
| `f107_sfu`、`*_sfu`（KPI 值） | sfu（10⁻²² W·m⁻²·Hz⁻¹） | 太阳射电通量 |
| `kp`（Kp 指数） | 无量纲（0–9） | GFZ 1/3 步长编码 |
| `dst_nt`、`bz_nt` | nT | 地磁/行星际磁场 |
| `proton_flux_gt10mev_pfu` | pfu | 质子通量 |
| xray `value`（如 `B1.6`）/通量提示 | 等级 / W·m⁻² | GOES 0.1–0.8 nm |
| `pc_demo` | 无量纲 | 假设协方差下的 NASA CARA Foster 2D Pc 演示值（缺失为 `null`） |
| `epoch_age_days`（`*_epoch_age_days`） | 天 | TLE 历元到 TCA 的年龄 |
| `decay_rate_km_per_day` | km/day | 区间衰减率（仅内部/展示用） |

## 阈值表（示例值，来自 `config/modules/orbit.yaml`，由模块 C 维护）

| 配置键 | 值 | 用途 |
|---|---|---|
| `screening.threshold_km` | 5.0 km | 告警阈值（≤ 生成事件简报；与 SOCRATES 一致） |
| `screening.watch_radius_km` | 25.0 km | 监测半径 |
| `screening.levels_km.red / orange / yellow` | 1.0 / 3.0 / 5.0 km | 距离分级 |
| `screening.window_presets_days` | [3, 5, 7] | URL 时间窗（`window_days`） |
| `screening.step_seconds` / `merge_window_minutes` | 60 s / 10 min | 粗筛网格与同对合并 |
| `screening.max_rel_speed_km_s` | 16.0 km/s | 粗筛搜索半径余量 |
| `catalog.groups` | 19 个 CelesTrak 公开群组 | 编目来源；`cache_hours=2`、`max_epoch_age_days=30`、`shell_margin_km=80` |
| `pc_demo.hbr_km` / `primary_sigma_km` / `secondary_sigma_km` | 0.02 km / [0.3,0.8,0.3] / [0.5,1.5,0.5] km | Pc 演示假设 |
| `space_weather.thresholds` | `kp_watch=5, kp_warning=6, kp_critical=7`；`dst_watch_nt=-30, dst_warning_nt=-50, dst_critical_nt=-100`；`proton_watch_pfu=1, proton_warning_pfu=10` | 空间天气指数着色与告警 |

> 阈值均为演示/示例值，由模块负责人核对后再调整；前端不写死阈值。

## 演示数据说明（`demo_mode=true`）

- `fixtures/demo.json` 固定**演示基准时刻 `2026-12-21T01:00:00Z`**，精简自 **2026-12-18 真实运行结果**（主星智慧天网一号 01A/01B，10 起 5–25 km 监测事件，最小 7.6339 km；空间天气快照；LEO 4 颗参考星 + MEO 主星历史高度序列），整体平移时间使预测窗口起点对齐演示基准时刻；事件 TCA 分布在 +2.1 d ~ +6.6 d，切换 3d/5d/7d 分别看到 2 / 6 / 10 起事件。
- 演示模式下所有接口断网可用；页面 Header/KPI/事件卡片及摘要均标注“示例数据/演示数据”，`data_source="示例数据"`，`sources=[SourceRef(name="示例数据")]`。
- 真实模式（`demo_mode=false`）只使用真实上游，不读取 fixture；上游失败抛 `AppError`，无缓存时返回 502/504，有旧缓存时回退并标 `stale`。
- 演示事件为监测级（蓝→info），无 ≤5 km 告警，摘要/告警体现这一真实结果；告警列表含 10 条 info 级监测告警（`orbit:conjunction:<event_id>`），用于验证告警与深链接链路。

## 已知限制

1. TLE 无协方差，接近事件只是基于 SGP4 的距离初筛；`pc_demo` 使用假设协方差，**不是业务级碰撞概率**，真实避碰需 CDM/精密星历协方差与 NASA CARA 完整风险评估流程。
2. 编目仅覆盖 CelesTrak 公开群组（约 1.7 万目标，不含大量碎片）；完整编目需 Space-Track（需个人注册）；衰减历史为周–月快照分辨率，日分辨率需 Space-Track `gp_history`。
3. 主星为 MEO 轨道，大气阻力衰减可忽略；“低轨轨道衰减曲线”使用 LEO 参考样本展示空间天气–衰减关系。
4. 真实模式首次调用需联网获取 GFZ/NOAA/DONKI/CelesTrak（CelesTrak 有 2 小时群组更新限制，可能使用旧缓存并提示）；`SOCIAL` 之外的上游失败会以 ProblemDetails 返回并带 `trace_id`，不泄露完整 URL/密钥。
5. 当前演示 fixture 的次星为 GPS BIII-7 (PRN 01)（NORAD 62339），事件 ID 沿用历史示例编号；真实模式事件 ID 由当次计算生成。
