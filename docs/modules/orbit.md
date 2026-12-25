# 模块卡：orbit（轨道预警）

| 项目 | 内容 |
|---|---|
| 模块 ID | `orbit` |
| 负责人 | C |
| 标题 / 排序 | 轨道预警 / `order=30` |
| 后端目录 | `backend/app/modules/orbit/`（`cw/` 纯计算核心；`service.py` 管上游/缓存/映射；`data/` 为演示用离线 TLE/OMM） |
| 前端目录 | `frontend/src/modules/orbit/`（`index.tsx`、`api.ts`、`utils.ts`、`pages/`、`components/`、`vendor/`、`assets/`、`__tests__/`） |
| 入口 URL | `/m/orbit`（总览）、`/m/orbit/conjunctions`（交会预警）、`/m/orbit/globe`（3D 态势）、`/m/orbit/advisories`（空间天气预警播报，独立页）；支持 `satellite_id`、`start_utc`、`end_utc`、`event_id`、`kind`（`all/debris/payload`）、`alert_only=1` 深链接。低轨衰减分析保留后端接口 `/decay`、`/decay/analysis` 与结构化结果文件，前端不再单列页面（总览保留选中卫星高度曲线） |
| API 前缀 | `/api/v1/orbit` |
| 配置文件 | `config/modules/orbit.yaml`（主星、窗口、阈值、分级、编目群组、Space-Track 壳层、Pc 假设、衰减目标/滞后/高度带、缓存与超时） |

## 接口清单

| 方法 | 路径 | 返回契约 | 说明 |
|---|---|---|---|
| GET | `/api/v1/orbit/overview` | `OrbitOverview` | 总览：`kpis`（≤6：碰撞告警/监测事件数、最小距离、**空间天气预警（官方生效中）**、壳层筛查目标数、主星历元年龄；不重复空间天气指数，空间天气预警数与告警中心同一口径，只统计 NOAA SWPC 官方生效中警报/预警/关注）、空间天气面板（指数 + 近 7 天 Kp 曲线 + 事件）、卫星列表、选中卫星高度曲线（历史实测 + 未来外推）、`screening_stats`。参数 `window_days` ∈ 1–14（缺省 7，越界 400）；`satellite_id` 缺省首颗主星，未知 404 |
| GET | `/api/v1/orbit/decay?satellite_id=&window_days=` | `ChartSpec` | 选中卫星轨道高度曲线：`series[0]=history_altitude_km`（历史 TLE/GP 半长轴高度）、`series[1]=forecast_altitude_km`（SGP4 未来 N 天密切半长轴高度，1 小时步长）；单 Y 轴 km；`annotations` 标注地磁暴/耀斑 |
| GET | `/api/v1/orbit/decay/analysis?satellite_id=` | `DecayAnalysisResponse` | 低轨衰减分析：逐日衰减率曲线 `daily_rate_chart`（m/day，疑似机动日断点 + 竖线）、样本星统计（均值/中位数/极值/机动日/B*）、Pearson/Spearman 相关（合并/逐星 × F10.7/Ap/Kp/SN）、滞后扫描 0–10 天、磁暴叠加历元（−3~+7 天）、逐日与快照区间两类强磁暴倍数、高度分组对比、口径与局限 |
| GET | `/api/v1/orbit/conjunctions?window_days=&satellite_id=` | `ConjunctionList` | 接近事件列表（`items,total,generated_at_utc,as_of_utc,window,demo_mode,threshold_km,stale,stats,sources,notes`）；每起事件含 `components_rtn_km`（径向/沿迹/法向）、双方 `object_type`（PAYLOAD/DEBRIS/ROCKET BODY/…）、`*_epoch_age_days`、`*_epoch_stale`、`fast_approach`；按级别→TCA 排序 |
| GET | `/api/v1/orbit/conjunctions/{event_id}` | `ConjunctionDetail` | 事件抽屉详情：TCA、主/次目标、RTN 三分量、距离/速度、高度、历元年龄/陈旧、筛选阶段、数据来源、Pc 演示值与免责声明、中文 Markdown 简报 |
| GET | `/api/v1/orbit/advisories` | `AdvisoriesResponse` | 空间天气预警播报（独立页）：NOAA SWPC 警报/预警/关注（解析级别/类别/有效期末/是否生效中）、NASA DONKI 事件（GST/FLR/CME/HSS/RBE/SEP，新 CCMC 免 key API）、R/S/G 当前等级与未来 3 天等级（noaa-scales）、Kp 3 天预报（含 ChartSpec）、3 天预报原文、极区活动（OVATION 极光 + D-RAP 极区电离层吸收）、每源获取状态与旧缓存降级；SWPC 条目附带 `title_cn`/`summary_cn` 中文释义（系统整理，非官方翻译），页面默认显示中文并可展开官方英文原文；服务端按 `priority_score/priority_label` 排序（生效中 > 严重级别 > NOAA 尺度 > 类别影响 > 动作，再按发布时间），页面顶部「重点关注」聚焦生效中的关注及以上官方预警 |
| POST | `/api/v1/orbit/refresh?window_days=&satellite_id=` | `OrbitOverview` | 手动刷新：跳过快照 TTL，强制重算真实快照（GP 按 5 分钟节流、包络编目 15 分钟、CelesTrak 群组 2 小时节流；空间天气同步拉新失败回退旧缓存），写快照与结果文件后返回总览；错误映射 502/504 |
| POST | `/api/v1/orbit/advisories/refresh` | `AdvisoriesResponse` | 手动刷新空间天气预警播报：`force=true` 跳过各源缓存重新抓取 NOAA SWPC / NASA DONKI（失败回退旧缓存并标陈旧） |
| GET | `/api/v1/orbit/globe?window_days=&satellite_id=` | `GlobeResponse` | 3D 空间态势（`frame="TEME"` 准惯性系，km）：主星一个轨道周期闭合轨迹与当前位置；窗口内接近事件次星（载荷/残骸/火箭体）在 TCA 的位置、绕 TCA 一个周期轨迹、TCA 处主星位置；`earth_gmst_rad` 供地球网格自转对齐；经纬高为各自时刻 ECEF 大地坐标（WGS-84） |

- 摘要与告警不单开 HTTP 接口：由底座注册器调用 `MODULE.summary` / `MODULE.alerts`，经 `/api/v1/platform/overview`、`/api/v1/platform/alerts` 聚合输出；**只读最近结果缓存/fixture，3 秒内返回，不触发全量算法**。无结果时摘要 `status="unavailable"`、告警为空。
- 错误统一 `ProblemDetails`：参数不合法 400；卫星/事件不存在 404；真实上游超时 504（`UPSTREAM_TIMEOUT`）、上游失败/计算失败 502（`UPSTREAM_ERROR`）；无配置主星 503。
- 卫星 ID 体系：`satellite_id` 直接使用 NORAD 号字符串（主星 `"59705"`、`"59706"`；LEO 衰减样本星 `"25544"`、`"48274"`、`"39452"`、`"20580"`、`"43013"`、`"46984"`），不改 `config/catalog/**`。
- 时间窗：`window_days` 支持 **1–14 天任意整数**（不局限 3/5/7）；一次快照计算固定按 `screening.horizon_days=14` 筛查，页面按所选窗口过滤（前端预设 1d/3d/5d/7d/14d）。

## 输入数据与来源

| 数据 | 来源 | 用途 |
|---|---|---|
| 主星最新 GP | **Space-Track** `class/gp/NORAD_CAT_ID/<id>/format/json`（`.env` 的 `SPACETRACK_USER` / `SPACETRACK_PASSWORD`，缓存 `spacetrack.gp_cache_minutes=60`，遵守 GP 类限流）→ 失败回退 CelesTrak CATNR → 失败回退模块内 `data/tle_59705.txt` / `tle_59706.txt`（离线） | 主星 SGP4 外推与接近筛查；每次快照刷新优先取 Space-Track 最新 GP（实测历元约 0.5 天前，替代原 7 天前的本地 TLE） |
| 编目（全目标） | CelesTrak GP 19 个公开群组（活跃载荷，缓存 12 h，保留 curl 兜底） | 接近筛查次星 |
| 编目（残骸/火箭体/高偏心） | **Space-Track GP 包络查询** `class/gp/PERIAPSIS/0--<peri_max>/APOAPSIS/<apo_min>--500000/orderby/NORAD_CAT_ID/format/json`（边界由主星平均近/远地点 ±（壳层边距+查询裕度）取整 100 km 得到，主星 01A/01B 约 `PERIAPSIS/0--20600/APOAPSIS/19800--500000`，覆盖 GTO/HEO 高偏心目标；`OBJECT_TYPE` = PAYLOAD / DEBRIS / ROCKET BODY / UNKNOWN；缓存 `catalog.spacetrack_shell.cache_hours=12`，手动刷新按 15 分钟节流），与 CelesTrak 合并、同 NORAD 取较新历元 | 把残骸、火箭体、未知目标（含高偏心轨道）纳入接近预警；实测包络返回 2548 个目标、通过历元筛选 1387 个（DEBRIS 596、ROCKET BODY 570、PAYLOAD 210、UNKNOWN 11） |
| 历史 GP（逐日） | **Space-Track `class/gp_history/`**（每颗样本星回溯 `decay.history_days=400` 天，按星落盘 `var/orbit/cache/spacetrack/history_<norad>.json`，默认缓存 7 天，不重复拉取）；同目标并发 4 路 | 逐日衰减率、B*、机动检测、滞后相关、叠加历元、日分辨率磁暴倍数 |
| 历史 TLE 快照（降级/早期） | Bill-Gray/tles 公开镜像 16 期（2023-01→2026-05）+ 最新 GP | 区间级衰减率、覆盖 2024-05 等早期强磁暴事件；gp_history 不可用时的曲线回退 |
| 实时空间天气 | 进程内空间天气适配器（`app/core/env_data.py` 复用 `app/vendor/envsvc` 的 NOAA SWPC + NASA DONKI 适配器，直连上游；**不依赖外部 8101 服务**；DONKI 使用 `.env` 的 `DONKI_API_KEY`） | 当前 Kp/Dst/X 射线/质子/电子/太阳风/Bz、预警事件（CME/耀斑/磁暴） |
| 历史空间天气日值 | GFZ `Kp_ap_Ap_SN_F107_since_1932.txt`（CC BY 4.0，Matzka et al. 2021，需署名） | Ap、F10.7 obs/adj/81 天均值、Kp 3 小时 8 段（近 7 天 Kp 曲线）、SN、地磁暴识别与图表标注 |
| 空间天气预警播报（独立页） | **NOAA SWPC**：`products/alerts.json`（警报/预警/关注，含 Noaa Scale 与有效期）、`products/noaa-scales.json`（R/S/G 当前/昨日/未来 3 天）、`products/noaa-planetary-k-index-forecast.json`、`text/3-day-forecast.txt`、`text/drap_global_frequencies.txt`（D-RAP 极区/全球最高受影响频率 HAF）、`json/ovation_aurora_latest.json`（极光 30 分钟预报）；**NASA DONKI**：`https://ccmc.gsfc.nasa.gov/DONKI-API/get/{GST,FLR,CME,HSS,RBE,SEP}`（2026-09 起新免 key API，旧 api.nasa.gov 仅作带 key 回退） | 预警播报页（`/m/orbit/advisories`）：当前 R/S/G 等级、预警/警报/关注清单、太阳活动/地磁/辐射带/极区活动、未来 3 天 Kp 与预报原文；各源独立磁盘缓存（`var/orbit/cache/advisories/`，失败回退旧缓存并标陈旧）与对轨道/设备影响提示；不改变总览页既有空间天气面板 |
| 3D 地球模型 | ORBITAL 轨道定轨项目 `static/vendor/` 的 `earth.jpg`、`clouds.png`、`lights.png` 与 `three.module.min.js`（three.js r160，MIT，附 `frontend/src/modules/orbit/vendor/three-LICENSE.txt`） | 3D 空间态势地球表面/灯光/云层渲染；仅模块内 vendored 文件，未新增 npm 依赖 |
| 外部验证（离线） | CelesTrak SOCRATES Plus、Space-Track CDM、NASA CARA `Pc2D_Foster.m` 官方 Omitron 用例（原型阶段记录，运行期不调用） | Pc 移植校验（3/3 通过）；外部门限 5 km 对照 |

- 真实模式缓存与输出写 `ctx.config.data_dir/orbit/`（`backend/var/orbit/`：`last_snapshot.json`、`cache/`、`results/`），不写源码目录、不提交 Git。
- 产物：`artifact_store.write("orbit", "orbit_snapshot", …)` 随快照刷新覆盖写最近一次结果摘要。
- **AI 助手产物**（`var/artifacts/orbit/`，每份 data ≤2048 字符）：`orbit_snapshot`（总览统计、主星 GP/高度、空间天气）、`orbit_conjunctions`（默认窗口接近事件、目标类型、RTN 分量）、`orbit_decay_analysis`（6 样本星逐日衰减统计、相关性/滞后、2026-01 逐日与 2024-05 快照磁暴倍数、高度分组），供底座 AI 助手按问题关键词挑选注入上下文。
- **结构化结果文件（需求规格 §7）** 随每次真实快照落盘到 `var/orbit/results/`：`space_weather.json`、`decay_series.json`、`decay_correlation.json`、`orbit_forecast.json`（主星 7 天、1 小时步长）、`conjunction_events.json`、`briefings/<event_id>.json` 与 `.md`（仅告警级事件逐个生成）。

## 算法与假设

1. **空间天气标准化（FR-C1）**：GFZ 日值（Kp 8×3h、ap 8×3h、Ap、F10.7obs/adj、SN、81 天滑动均值）→ G 级映射；`kp_3h` 以 3 小时区间起点 UTC 标注构建近 7 天 Kp 曲线；Ap 日值进入指数卡；缺失值为 `null`，不插值。进程内 SWPC/DONKI 实时快照与预警去重。
2. **主星 GP 优先级**：`fetch_latest_gp` = Space-Track（1 h 缓存）→ CelesTrak（1 h 缓存）→ 本地 TLE 文件；GP 来源写入快照 `primary_prediction.satellites[].gp_source` 并在页面 KPI 提示。主星历元距筛选时刻 > `epoch_stale_days=7` 天时打 `epoch_stale` 并产生 `watch` 级“星历陈旧”告警。
3. **轨道衰减（FR-C2）**：`n=MEAN_MOTION×2π/86400`，`a=(μ/n²)^(1/3)`（μ=398600.4418 km³/s²），高度 `=a−6378.137 km`（半长轴高度）。逐日序列：Space-Track gp_history 相邻 GP 间隔 ≥`min_interval_hours=6 h` 且 ≤5 天，`decay_rate=−Δa/Δt`（km/day，正值=衰减），按结束日聚合；**机动检测**：`Δa>0.05 km`（轨道保持/机动）或 `decay_rate<−0.2 km/day`（净升轨）标记 `maneuver_suspected`，该日不计入自然衰减统计；同时提取最新/平均 `BSTAR` 作阻力旁证；输出均值/中位数/极值/有效天数/机动日期与 `latest_omm`（供视图外推，视图路径零网络）。历史快照区间级分析保留（≥1 天间隔、≥6 h 去重）。
4. **相关性（FR-C3）**：逐日衰减率（剔机动日）对同日 F10.7adj / F10.7 81 天均值 / Ap / Kp_max / SN 做 Pearson 与 Spearman（含 n、p）；**滞后扫描** 0–10 天（步长 1 天，衰减率日 t 对天气指数日 t−lag），输出合并曲线与逐星最佳滞后；**叠加历元分析** 以 Kp≥5 首日（G2+ 磁暴）为 t=0，对齐 −3~+7 天求平均/中位衰减率；**磁暴倍数** 给出逐日（gp_history）与快照区间（覆盖 2024-05 与 2026-01 两次强磁暴）两类“磁暴期/平静期”比值；**高度分组** 按 ≤450 km / 450–800 km / >800 km 对比衰减敏感度；区间级另附 Theil-Sen 稳健斜率。仅统计相关，不作因果结论。
5. **SGP4 外推（FR-C4）**：WGS-72 TEME；外推步长 `forecast_step_seconds=3600`（1 小时）、窗口 1–14 天；高度取**轨道周期平均密切半长轴**：在每个外推时刻对 ±半个轨道周期取 9 点 `a_osc=1/(2/r−v²/μ)` 平均（平滑 J2 短周期振荡，与 TLE 平均半长轴高度同口径；实测主星约 20182.6 km 稳定，ISS 14 天 417.33→416.87 km 缓降）；结构化文件同时给出地心距高度与平均运动。`/api/v1/orbit/globe` 直接返回 TEME 惯性系位置/轨迹（主星与次星各一个完整周期闭合椭圆），并给出 `earth_gmst_rad` 让前端地球网格按 GMST 自转对齐；经纬高按该时刻 GMST（IAU 1982 多项式，UT1≈UTC、忽略极移与岁差章动残差）转 ECEF 后按 WGS-84 椭球求得。闭环回归测试：`omm_to_satrec` 与 `python-sgp4` 官方 `twoline2rv(WGS72)` 在 0–168 h 位置误差 < 1e-3 km。历元新鲜度检查见第 2 条。
6. **接近预警（FR-C5）**：SGP4 WGS-72 TEME；`now` 只取 `ctx.now_utc()`；窗口 `[now, now+14d]`；epoch 年龄 ≤30 天 + 近/远地点高度壳层 ±80 km 过滤；60 s 网格同时刻距离粗筛（搜索半径 = 阈值+16 km/s×30 s）；10 分钟同对聚类 + 精确下界剪枝；`minimize_scalar(method="bounded")` 精求 TCA 后**对齐整秒**并在该整秒重新传播计算距离/速度/RTN/位置，保证报告值可用同一 SGP4 在报告 TCA 严格复现（自动化闭环测试）；同对 10 分钟内去重。输出主星 RTN 坐标下相对位置三分量（径向/沿迹/法向，主星−次星）。**这是 TLE/SGP4 距离初筛，不是碰撞概率预警**。
7. **分级与映射（配置驱动）**：最小距离 `<1 km` 严重 `red→critical`；`1–3 km` 警告 `orange→warning`；`3–5 km` 关注 `yellow→watch`；`5–25 km` 监测 `blue→info`；≤5 km 为告警阈值（与 SOCRATES 一致）。高速接近规则 `speed_escalation`：`相对速度 ≥10 km/s` 且 `距离 ≤10 km` 时监测级升级为关注级（`fast_approach=true`，阈值可配置/可关闭）。
8. **Pc 演示值**：移植 NASA CARA `Pc2D_Foster.m` + `CovRemEigValClip.m`（NOSA），官方 Omitron 用例 3/3 通过；运行期以**假设 RTN 协方差**（主星 1σ 0.3/0.8/0.3 km，次星 0.5/1.5/0.5 km，沿迹随历元年龄每天 +0.25 km，硬体半径 20 m）计算 `pc_demo`，仅演示流程，不可作为避碰决策依据。
9. **简报（FR-C6）**：`build_event_briefing_json` + `build_event_briefing_md`：事件编号、主/次目标（NORAD/COSPAR/类型/编目组）、TCA、最小距离、相对速度、RTN 三分量、TEME 相对位置、双方高度与历元年龄、分级依据、Pc 演示值、建议处置、局限说明。告警级事件落盘 `results/briefings/`，抽屉内可复制/下载 `.md`。
10. **告警**：`Alert.id = orbit:conjunction:<event_id>`（告警级事件逐条，含 RTN 分量与目标类型 metrics）；监测级（蓝）按主星汇总为单条 `orbit:monitoring:<norad>`（metrics：events/debris_events/min_miss_distance_km/watch_radius_km），避免告警中心被大量 info 刷屏；主星星历陈旧 `orbit:ephemeris-stale:<norad>`（watch）；空间天气告警只使用**官方原发通报**：从预警播报磁盘缓存读取 NOAA SWPC 生效中（watch/warning/critical）的警报/预警/关注，逐条输出 `orbit:advisory:<id>`（原文摘要与链接指向官方来源；类别/级别标签与“影响提示”为系统整理并明确标注），**不再根据 Dst/Kp/质子/X 射线观测值自行派生告警**（面板指数仅作观测指标展示）。`deep_link` 可复现页面与抽屉。
11. **3D 空间态势**：后端按事件次星 OMM（快照事件内 `_secondary_omm`；演示用 `data/omm_62339.json`）做 SGP4 外推得到 ECEF 轨迹（主星一个周期 121 点、次星绕 TCA 一个周期 73 点）；前端只渲染（three.js + ORBITAL 地球纹理），**不做任何轨道计算**。
12. **时间与缓存**：业务时间只用 `ctx.now_utc()`/`app.core.timeutil`；真实模式结果 TTL 1800 s，陈旧阈值 7200 s；超过 TTL 时后台单飞刷新并先返回上次结果，失败则保留旧结果并标 `stale`；summary/alerts 仅读内存/持久化最近结果。`decay.run` 的 8 颗星 gp_history 并发拉取，冷启动一次约 20 s（下载后本地缓存 7 天），热刷新约 4 s。

## 单位表

| 字段/量 | 单位 | 说明 |
|---|---|---|
| `*_utc`（`generated_at_utc`/`as_of_utc`/`start_utc`/`end_utc`/`tca_utc`/`observed_at_utc`/`epoch_utc`/`day_utc`/`data_as_of_utc`） | UTC（`YYYY-MM-DDTHH:mm:ssZ`） | 所有业务时间 |
| `miss_distance_km`、`min_miss_distance_km`、`threshold_km`、`altitude_km`、`*_altitude_km`、`components_rtn_km.*`、`maneuver_da_km` | km | 地心距/距离/高度=a−6378.137 km |
| `relative_speed_km_s`、`solar_wind_speed_kms` | km/s | 相对速度/太阳风速度 |
| `decay_rate_km_per_day`、`*_decay_rate_km_per_day` | km/day（图表显示 m/day） | 区间/逐日衰减率，正值为高度衰减 |
| `f107_sfu`、`*_sfu` | sfu（10⁻²² W·m⁻²·Hz⁻¹） | 太阳射电通量 |
| `kp`、`Ap`、`SN` | 无量纲 | GFZ 指数（Kp 0–9；Ap 日值；SN 太阳黑子数） |
| `dst_nt`、`bz_nt` | nT | 地磁/行星际磁场 |
| `proton_flux_gt10mev_pfu` | pfu | 质子通量 |
| xray `value`（如 `B1.6`） | 等级 | GOES 0.1–0.8 nm |
| `pc_demo` / `Pc 演示值` | 无量纲 | 假设协方差下的 NASA CARA Foster 2D Pc 演示值（缺失为 `null`） |
| `epoch_age_days`（`*_epoch_age_days`） | 天 | TLE/GP 历元到 TCA/当前时刻的年龄 |
| `bstar` / `bstar_latest` / `bstar_mean` | 1/地球半径 | TLE B* 阻力项 |
| `lat_deg` / `lon_deg` | deg | WGS-84 大地经纬度（`/globe`） |
| ECEF `Vec3(x_km,y_km,z_km)` | km | 地心地固坐标（TEME + GMST 旋转近似 ITRF） |

## 阈值表（来自 `config/modules/orbit.yaml`，由模块 C 维护）

| 配置键 | 值 | 用途 |
|---|---|---|
| `window_min_days / window_max_days` | 1 / 14 | URL 时间窗（天） |
| `screening.horizon_days` | 14 | 单次快照筛查覆盖的最大窗口 |
| `screening.threshold_km` / `watch_radius_km` | 5.0 / 25.0 km | 告警阈值 / 监测半径 |
| `screening.levels_km.red / orange / yellow` | 1.0 / 3.0 / 5.0 km | 距离分级 |
| `screening.epoch_stale_days` | 7.0 | 历元陈旧标记阈值 |
| `screening.speed_escalation` | 开启：≥10 km/s 且 ≤10 km | 高速接近监测→关注升级 |
| `screening.step_seconds` / `merge_window_minutes` / `max_rel_speed_km_s` | 60 s / 10 min / 16.0 km/s | 粗筛与同对合并 |
| `catalog.groups` / `cache_hours` | 19 群组 / 12 h | CelesTrak 编目 |
| `catalog.spacetrack_shell` | `MEAN_MOTION 1.85–2.15 rev/day`，缓存 12 h | Space-Track 残骸/火箭体壳层编目 |
| `catalog.max_epoch_age_days` / `shell_margin_km` | 30 / 80 km | 编目历元与高度壳层过滤 |
| `spacetrack.gp_cache_minutes` / `history_cache_hours` | 60 min / 168 h | 单星 GP 与 gp_history 缓存 |
| `decay.history_days` / `min_interval_hours` / `lag_max_days` | 400 / 6 h / 10 天 | 逐日衰减与滞后扫描 |
| `decay.maneuver_threshold_km_per_day` / `maneuver_positive_da_km` | −0.2 km/day / 0.05 km | 机动检测 |
| `decay.forecast_step_seconds` / `chart_history_days` | 3600 s / 180 天 | 外推步长与曲线历史长度 |
| `pc_demo.*` | hbr 0.02 km，σ 见上 | Pc 演示假设 |
| `space_weather.thresholds` | Kp 5/6/7；Dst −30/−50/−100 nT；质子（≥10 MeV）1/10 pfu；≥100 MeV 质子 1/10 pfu；≥2 MeV 电子 1000/10000 pfu；Bz −10/−20 nT | 总览空间天气面板指数着色（仅展示指标，不生成告警）；面板指数卡包含 Kp、Ap、Dst、F10.7、X 射线、≥10/≥100 MeV 质子、≥2 MeV 电子、太阳风速度（含质子密度与动压）与行星际磁场 Bz（含 Bt） |

> 阈值为原型默认值，由模块负责人核对后再调整；前端不写死阈值。

## 演示数据说明（`demo_mode=true`）

- `fixtures/demo.json` 固定**演示基准时刻 `2026-12-21T01:00:00Z`**，精简自 2026-12-18 真实运行结果（10 起 5–25 km 监测事件，最小 7.6339 km；空间天气快照；LEO 4 颗参考星 + MEO 主星历史高度序列）。
- 演示模式断网可用：`/globe` 用 `data/tle_59705.txt`、`data/tle_59706.txt` 与 `data/omm_62339.json`（真实 CelesTrak GP 快照）做 SGP4；`/decay/analysis` 返回演示说明 `available=false`，仅展示快照区间统计。
- 页面 Header/KPI/事件/摘要均标注“示例数据”；真实模式（`demo_mode=false`）只使用真实上游，不读取 fixture。
- 演示告警：10 起监测级事件汇总为 1 条 `orbit:monitoring:59705`（info），用于验证告警与深链接链路。

## 验收对照（模块 C 需求规格）

- FR-C1 空间天气标准化：Kp/Ap/Dst/F10.7/X-ray/质子/太阳风指数 + 近 7 天 Kp（3 小时，区间起点标签）；数据源 GFZ/SWPC/DONKI；`space_weather.json` 落盘。另提供独立页 `/m/orbit/advisories`（NOAA SWPC 警报/预警/关注 + NASA DONKI 事件 + R/S/G 等级与 3 天预报 + 极区极光/DRAP 吸收），与总览页空间天气面板分开查看。
- FR-C2 衰减反演：`/decay/analysis` 逐日衰减率曲线、样本统计、机动标记、B*、最小间隔 6 h；6 颗 LEO 样本星覆盖 390–1336 km / 28°–99° 倾角（ISS、天和、Swarm A、HST、NOAA 20、Sentinel-6A）。
- FR-C3 相关性：Pearson/Spearman + n/p、0–10 天滞后扫描、叠加历元、逐日与快照两类磁暴倍数（覆盖 2026-01 与 2024-05）、高度分组。
- FR-C4 SGP4 外推：1 小时步长、1–14 天、轨道周期平均密切半长轴高度（平滑 J2 短周期）、历元陈旧标记、TEME→ECEF/经纬高（GMST）。
- FR-C5 接近筛选：高度壳层 + 时间网格粗筛 + TCA 精筛 + RTN 三分量 + 去重 + 星历历元；残骸/火箭体纳入编目。
- FR-C6 简报：JSON + Markdown（告警级落盘），含局限说明与 RTN 分量，抽屉可复制/下载。
- FR-C7 看板：4 个子页面（总览 / 交会预警 / 3D 态势 / 预警播报），多页子导航保留 URL 上下文；页面零轨道计算；总览与预警播报页提供手动刷新键（强制拉取最新真实数据，节流防滥用），页面每 60 s 轮询。
- 计算/界面解耦、结构化结果文件、UTC 与单位统一、真实数据路径无 fixture 假数据。

## 已知限制

1. TLE/GP 无真实协方差，接近事件只是 SGP4 距离初筛；`pc_demo` 使用假设协方差，**不是业务级碰撞概率**，真实避碰需 CDM/精密星历协方差与完整 CARA 风险评估流程。
2. Space-Track 包络编目用 `PERIAPSIS/APOAPSIS` 高度区间谓词由主星轨道自动推导（`PERIGEE` 谓词不存在）；遇到未预期的响应字段时回退 `MEAN_MOTION` 壳层；无 Space-Track 凭据时仅 CelesTrak 活跃载荷群组，残骸覆盖降级。包络查询一次可返回 2500+ 目标，完整计算耗时随之上升（缓存/节流见配置）。
3. 逐日 gp_history 回溯 400 天，覆盖 2026-01 及之后强磁暴；2024-05 等更早磁暴由 Bill-Gray 周–月快照区间给出（分辨率较粗）。日分辨率无法分辨 3 小时级 Kp 响应，滞后步长 1 天。
4. gp_history 首轮拉取 8 颗星约 15–20 s（本地缓存 7 天）；CelesTrak 有 2 小时群组更新限制时使用旧缓存并提示。
5. TEME→ECEF 只用 GMST 旋转（忽略极移、UT1−UTC、岁差章动剩余项），米级近似，足够 3D 展示，不用于精密定轨。
6. 3D 模型纹理/three.js 来自 ORBITAL 项目静态资源（MIT/公开地球纹理），仅 vendored 在 orbit 模块内；GlobePage 懒加载（约 176 KB gzip），无 WebGL 环境自动降级为文字提示。
7. Space-Track GP 类限流 1 次/小时：单星 GP 缓存 1 h；空间天气与编目刷新周期见配置。上游失败按 ProblemDetails 返回并带 `trace_id`，不泄露完整 URL/密钥。
8. 未在运行期做 SOCRATES/CDM 自动比对（原型阶段离线对照记录见 `C模块/module_c` 交付材料）；SGP4 已纳入 `omm_to_satrec` 对 `python-sgp4` 官方 `twoline2rv` 的等价性测试与“报告 TCA 整秒复现”闭环测试，但尚未与独立实现（Skyfield/Orekit）做自动交叉验证。
9. 项目未新增任何第三方依赖：three.js 为模块内 vendored 文件；Python 侧仅使用既有 sgp4/scipy/numpy/httpx。
10. 预警播报页为官方通报的只读转载与结构化整理（SWPC 报文为英文原文，DONKI 事件经新 CCMC API 获取）；各源更新频率不同（SWPC alerts 约分钟级/缓存 10 分钟，DONKI 缓存 30 分钟，OVATION 缓存 15 分钟），首次加载需联网约 3–5 s，之后走磁盘缓存；“轨道/设备影响”为工程提示，具体处置以官方原文与业务规程为准。
