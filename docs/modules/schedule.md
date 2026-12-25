# 模块卡：schedule（多星调度）

| 项目 | 内容 |
|---|---|
| 模块 ID | `schedule` |
| 负责人 | B |
| 标题 / 排序 | 多星调度 / `order=20`（气象态势之后、轨道预警之前） |
| 后端目录 | `backend/app/modules/schedule/`；模块 B 的完整应用收在 `bmodule/` |
| 前端目录 | `frontend/src/modules/schedule/`（仅底座契约要求的薄包装，页面用 iframe 载入模块 B 前端） |
| 入口 URL | `/m/schedule` |
| API / UI 前缀 | `/api/v1/schedule`（UI 入口 `/api/v1/schedule/`） |
| 配置文件 | `config/modules/schedule.yaml` |

## 接入方式

- 模块 B 原本是独立的 FastAPI + 原生 HTML/CSS/JS 应用（调度中心：综合态势、站点与天线、卫星与建链、过境窗口、智能调度、动态重排）。
- 本仓库把模块 B 的 `backend/app`、`frontend/`、`data/`（不含 `.venv`、`.e2e`、数据备份、`mysql.json`）复制到 `backend/app/modules/schedule/bmodule/`，**所有 B 模块文件集中在这个文件夹**，便于随 SOADS 一起提交与更新。
- `router.py` 在模块导入时调用模块 B 的 `create_app()`，并通过 `Mount` 把整个 B 应用挂到 `/api/v1/schedule`；底座没有改动。
- 为适配挂载路径，B 后端 6 个路由前缀从 `/api/v1` 改为相对于挂载点的前缀（`/planning`、`/orbit`、`/history`、`/replan`；原 `/api/v1/schedule` 变为空前缀，根路由 `/api/v1` 变为空前缀）。
- B 前端请求路径由 `bridge.js` 统一重写：`/api/v1/xxx` → `/api/v1/schedule/xxx`（已经是 `/api/v1/schedule` 的保持不变）；静态资源改为 `/api/v1/schedule/static/...`。
- 历史计划库默认使用 SQLite，不依赖 MySQL；运行时数据（资源、卫星与建链、气象缓存、历史计划）首次启动时从 `bmodule/data/` 播种到 `backend/var/schedule/`（已由底座 `.gitignore` 忽略），之后由页面写入运行时目录，模块文件夹保持干净，便于随 Git 更新。
- 页面在 SOADS 外壳中通过 iframe 嵌入；嵌入模式下模块 B 自己的左侧栏改为顶部横向页签（保留六个页面），顶部栏压暗以衔接底座的深色外壳。
- 嵌入模式全部页面使用与底座一致的深色主题（`bmodule/frontend/embed.css` 覆盖模块 B 的浅色样式与弹窗、表格、表单、甘特图等组件）；直接打开 `/api/v1/schedule/` 时仍保留模块 B 原始界面。

## 页面（模块 B 全部内容）

| 页面 | 模块 B 内路由 |
|---|---|
| 综合态势（三维地球 / 2D 平铺） | `#/situation` |
| 站点与天线 | `#/resources` |
| 卫星与建链 | `#/task-plan` |
| 过境窗口 | `#/windows` |
| 智能调度（每日单段连续建链 / 覆盖模型 v2） | `#/schedule` |
| 动态重排 | `#/replan` |

## 入口接口（均位于 `/api/v1/schedule` 之下）

- 资源：`GET /state`、`/health`、站点/天线 CRUD、维护区间 CRUD
- 计划：`GET /planning/state`、卫星/每日建链需求/任务接口
- 态势：`GET /orbit/scene`
- 调度：`GET /weather`、`POST /weather/refresh`、`GET /coverage-rules`、`POST /solve`、`GET /current`
- 历史：`GET /history` 及版本载入/重命名/删除
- 重排：`POST /replan/execute`

## 依赖与数据

- 额外依赖（不在底座 `pyproject.toml` 中，需装到运行环境，见 `bmodule/requirements-extra.txt`）：`jpype1`、`orekit-jpype`、`ortools`、`pymoo`、`PyMySQL`。
- 三维态势优先用 Orekit（需要 JDK 17 与 `OREKIT_DATA`），不可用时自动回退 SGP4。
- 初始数据：`bmodule/data/resources.json`、`planning.json`、`weather.json`、`schedule_history.sqlite3`（只读种子）；运行期副本在 `backend/var/schedule/`。
- 气象缓存在线刷新失败时保留已有缓存；离线可设 `SATMODB_WEATHER_OFFLINE=1`。

## 已知限制

- 模块 B 使用自己的响应/错误格式，没有改造为底座 `ProblemDetails`；其接口不参与底座 `openapi.json`（子应用挂载，不进入底座 schema）。
- 底座侧接入层 `backend/app/modules/schedule/summary.py` 只读 `backend/var/schedule/` 运行时数据（`planning.json` / `resources.json`），提供 `SituationSummary` 摘要与产物 `var/artifacts/schedule/schedule_state.json`（卫星/任务/站点/天线计数与任务窗口）及 `schedule_resources.json`（按站分组的站址坐标、天线清单、频段/启用状态与 Ka 频率/极化/余量默认参数，每份 data ≤2048 字符），供首页概览、AI 简报与问答使用；运行时数据首次启动从 `bmodule/data` 播种；不修改 `bmodule/`、不触发调度求解。模块不提供告警提供者，告警中心暂无 schedule 告警。
- 业务时间沿用模块 B 原有 UTC 处理，不跟随底座演示时钟。
- 时间与版本以 `bmodule/` 内模块 B 的既有实现为准，本次接入不改业务算法。
