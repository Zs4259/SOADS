# SOADS — 卫星运控辅助决策原型系统

统一 Web 运控工作台（React 18 + FastAPI + Ant Design 5 深色 + ECharts 5），三人协同开发：气象态势（A，含公共底座）、多星调度（B）、轨道预警（C）。

- **单一事实源**：`backend/app/contracts/` 的 Pydantic 契约 → 导出 `openapi.json` → `openapi-typescript` 生成 `frontend/src/platform/api/schema.d.ts`。
- **模块即插即用**：后端 `pkgutil` 自动发现 `backend/app/modules/*` 的 `MODULE`；前端 `import.meta.glob` 自动发现 `frontend/src/modules/*/index.tsx`。接入模块不改底座代码。
- **时间/单位**：接口时间一律 UTC `YYYY-MM-DDTHH:mm:ssZ`，字段以 `_utc` 结尾；数值字段名带单位后缀；缺失用 `null`；禁止 `NaN`/`Infinity`。

## 开发交接文档

| 文件 | 用途 |
|---|---|
| [docs/底座设计规格.md](docs/底座设计规格.md) | **唯一实现规格（v2.0）**：架构、契约、接口、视觉规范、组件清单、模块接入、AI 助手、验收清单、排期 |
| [docs/AI开发提示词.md](docs/AI开发提示词.md) | 交给 AI 编程工具的分阶段提示词（底座 → 模块 → 助手 → 验收）与常见错误清单 |
| [AGENTS.md](AGENTS.md) | 仓库级开发规则（`CLAUDE.md` 通过 `@AGENTS.md` 引用） |
| [docs/modules/weather.md](docs/modules/weather.md) | `weather` 示例模块卡（接口、单位、示例阈值、已知限制） |
| [docs/modules/orbit.md](docs/modules/orbit.md) | `orbit` 轨道预警模块卡（空间天气、轨道衰减、交会接近初筛；接口、来源、单位、阈值、已知限制） |
| `frontend/src/assets/geo/world-110m.geojson` | 已预置的离线世界底图（Natural Earth 公共领域数据），供 `MapPanel` 使用，不要删除或改为在线瓦片 |

## 10 分钟跑通

前置：Python ≥ 3.11（推荐 3.12）、Node 20+（推荐 22 LTS）、npm。

### 1. 后端依赖与配置

```powershell
cd SOADS
Copy-Item .env.example .env          # 无 LLM Key 也能启动；演示模式配置见下
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1         # 若被策略阻止：直接用 .\.venv\Scripts\python.exe -m ...
python -m pip install -e ".[dev]"
```

> Git Bash：`source backend/.venv/Scripts/activate`（或直接用 `backend/.venv/Scripts/python.exe`）。

### 2. 开发模式（前后端分离，无需 CORS）

```powershell
# 终端 1：后端 8100
cd backend
uvicorn app.main:app --reload --port 8100        # 接口文档 http://127.0.0.1:8100/api/docs

# 终端 2：前端 5173（Vite 代理 /api → 127.0.0.1:8100）
cd frontend
npm install
npm run dev                                      # http://127.0.0.1:5173
```

### 3. 演示模式（离线，无需前期服务/外网）

编辑仓库根 `.env`：

```dotenv
SATOPS_DEMO_MODE=1
SATOPS_DEMO_AS_OF_UTC=2026-12-21T01:00:00Z
```

重启后端。此时：

- 平台时钟固定为 `2026-12-21T01:00:00Z`（`now_utc()` / `nowUtc()`），顶栏显示 **演示数据** 标签与 **演示时钟**；
- `weather` 气象态势与 `orbit` 轨道预警模块返回确定性 fixture 并标注"示例数据"（示例模式不加载上游数据 / 雷达 / 底图）；
- 首页、告警中心、`/m/weather`、`/m/orbit`、`/system`、AI 助手规则版简报均可在断网下演示。

> `SATOPS_DEMO_MODE=1` 而缺少 `SATOPS_DEMO_AS_OF_UTC` 时后端会启动失败并给出清晰提示。

### 4. 单端口演示

```powershell
cd frontend
npm run build                                    # 输出 frontend/dist
cd ..\backend
uvicorn app.main:app --port 8100                 # 访问 http://127.0.0.1:8100
```

FastAPI 托管 `frontend/dist`：`/api/*` 走接口，其余路径回退 `index.html`（`/m/schedule/compare` 等深链接刷新不 404）；`/assets/*` 长缓存，`index.html` 不缓存。

> 环境变量优先于 `config/platform.yaml`；改配置后重启后端（不做热加载）。

## 常用命令（仓库根）

| 目的 | 命令 |
|---|---|
| 后端测试 | `cd backend && pytest`（或 `backend/.venv/Scripts/python.exe -m pytest`） |
| 后端开发启动（8100） | `cd backend && uvicorn app.main:app --reload --port 8100` |
| 前端检查（类型 + 单测） | `cd frontend && npm run check` |
| 前端构建 | `cd frontend && npm run build` |
| 导出 OpenAPI（写 `openapi.json`） | `python scripts/export_openapi.py` |
| 生成前端 TS 类型 | `cd frontend && npm run gen:api` |
| 模块一致性检查 | `python scripts/check_modules.py` |
| 一键同步（契约 + 自检 + 提交 + 拉取变基 + 推送） | `backend/.venv/Scripts/python.exe scripts/sync.py "提交说明"`（不传说明用默认文案；github.com DNS 异常时自动换备用 IP） |

契约变更流程：改 `backend/app/contracts/` → `python scripts/export_openapi.py` → `cd frontend && npm run gen:api` → 跑契约测试 → 通知 B/C。

## 配置分层

| 配置类型 | 位置 | 入 Git |
|---|---|---|
| 平台配置 | `config/platform.yaml`（模块开关、刷新周期、演示模式默认值、功能开关） | 是 |
| 模块配置 | `config/modules/<id>.yaml`（阈值、默认窗口） | 是 |
| 主数据 | `config/catalog/{stations,antennas,satellites}.yaml`（4 站 KSH/HS/JMS/HN / 17 天线 / 9 星） | 是 |
| 环境变量 / 密钥 | 仓库根 `.env`（从 `.env.example` 复制；`LLM_*`、`SATOPS_*`、上游地址、`SPACETRACK_USER/PASSWORD`） | 否 |
| 运行时数据 | `backend/var/`（`artifacts/<id>/*.json`、`briefs/`） | 否 |

优先级：**环境变量 > `platform.yaml` > 代码默认值**。`GET /api/v1/platform/config` 只输出白名单字段，密钥永不出现。

## 目录说明

```
SOADS/
├─ config/                  platform.yaml、catalog/*.yaml、modules/<id>.yaml
├─ backend/
│  ├─ app/
│  │  ├─ main.py            create_app()：装配、静态托管、SPA 回退
│  │  ├─ core/              config、timeutil、errors、logging、cache、catalog、module、registry、
│  │  │                     artifacts、alerts、summary、assistant（规则版简报 + LLM 问答）
│  │  ├─ contracts/         Pydantic 契约：common、summary、alert、visual、catalog、artifact、assistant、platform
│  │  ├─ platform/          平台路由 /api/v1/platform/* 与快照服务（30 s TTL 缓存）
│  │  ├─ vendor/envsvc/     进程内环境数据适配器（复用 ENV Gateway 核心源码：彩云/和风/Open-Meteo/SWPC/DONKI 适配器 + 路由缓存）
│  │  └─ modules/           业务模块：weather、orbit（C：轨道预警）、schedule（B）
│  │      ├─ weather/       MODULE + router + service + summary + alerts + schemas + fixtures/
│  │      ├─ orbit/         MODULE + router + service + summary + alerts + schemas + cw/ 算法包 + fixtures/
│  │      └─ schedule/      MODULE + router + summary（只读摘要/产物）+ B 模块调度中心
│  ├─ tests/               底座与示例模块测试（注册器、时间、摘要/告警聚合、产物安全、简报、FAQ…）
│  └─ var/                  运行期产物（gitignore）
├─ frontend/
│  └─ src/
│     ├─ main.tsx           预取 /platform/config 后再渲染 App（失败显示全屏错误 + 重试）
│     ├─ App.tsx            ConfigProvider(zhCN + 深色令牌) + 路由
│     ├─ platform/          module.ts / modules.ts、api/（client、queryClient、hooks、schema.d.ts）、
│     │                     shell/（AppShell、Sidebar、TopBar、PageHeader、ModuleBoundary）、
│     │                     pages/（Overview、Alerts、PlatformStatus、NotFound）、context/、
│     │                     ui/（QueryState 等共享组件）、charts/（TimeSeriesChart、GanttChart、MapPanel）、
│     │                     assistant/（AssistantDrawer）、styles/、utils/
│     └─ modules/
│        ├─ weather/        index.tsx（defineModule）+ pages/WeatherOverview + api.ts
│        └─ orbit/          index.tsx（defineModule）+ pages/OrbitPage + components/ + api.ts
├─ scripts/                 export_openapi.py、check_modules.py
├─ docs/                    规格、提示词、模块卡 docs/modules/{weather,orbit}.md
├─ openapi.json             由 scripts/export_openapi.py 生成（提交）
└─ .env.example  .gitignore
```

## 平台 API 一览（详见 `/api/docs`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/platform/config` | 前端启动公开配置（无密钥） |
| GET | `/api/v1/platform/status` | 版本、模块清单/能力/健康、加载失败 `failures` |
| GET | `/api/v1/platform/catalog` | 站点 / 天线 / 卫星主数据 |
| GET | `/api/v1/platform/overview` | 首页概览：模块摘要 + 有效告警 + 四级计数（30 s 缓存，落盘 `var/artifacts/<id>/summary.json`） |
| GET | `/api/v1/platform/alerts?module_id=&severity=&limit=&offset=` | 有效告警列表与筛选（`counts` 为全局计数） |
| GET | `/api/v1/platform/artifacts/{module_id}/{name}` | 读取结构化产物（模块/名称白名单，拒绝路径穿越） |
| GET | `/api/v1/platform/logs?level=&limit=` | 后端运行日志（内存环形缓冲最近 500 条，时间 UTC） |
| GET | `/api/v1/platform/endpoints` | 后端接口清单（由 OpenAPI 生成，供 `/system` 接口与日志页展示） |
| GET | `/api/v1/platform/assistant/capabilities` | 助手能力：`brief_available`、`llm_configured`、推荐问题 |
| POST | `/api/v1/platform/assistant/brief` | 规则版中文态势简报（不依赖 LLM） |
| POST | `/api/v1/platform/assistant/chat` | LLM 上下文问答（P1；未配置返回 503 `LLM_NOT_CONFIGURED`） |
| POST | `/api/v1/platform/assistant/chat/stream` | 同上，SSE 流式（status/delta/done/error） |
| POST | `/api/v1/platform/assistant/brief/stream` | 中文态势简报 SSE 流式（模板段 + AI 两段短文；未配置为规则版） |
| GET | `/api/v1/orbit/advisories` | 模块C 空间天气预警播报（NOAA SWPC 警报/预警/关注、NASA DONKI 事件、R/S/G 等级、D-RAP 极区吸收、OVATION 极光、Kp 3 天预报）；独立页 `/m/orbit/advisories` |

错误统一为 `application/problem+json`：`{code,title,status,detail,trace_id,retryable,field_errors}`；每个响应带 `X-Request-ID`。

## AI 助手（规则版简报 + 本地 Ollama 流式问答）

- **模型固定本地**：Ollama + Qwen3-4B Instruct（`qwen3:4b-instruct`，Qwen3-4B-Instruct-2507 Q4_K_M，非思考模式；OpenAI 兼容 `http://127.0.0.1:11434/v1`），不调云端 API、不引入 openai SDK（httpx 直连）；`.env` 默认已给出 `LLM_BASE_URL` / `LLM_API_KEY=ollama` / `LLM_MODEL=qwen3:4b-instruct` / `LLM_TIMEOUT_S=180`（移除 `LLM_*` 即回到纯规则版）。不要用带思考的 `qwen3:4b` 标签：本机 CPU 实测单问 90s+ 且 `max_tokens=800` 会被思考耗尽；服务端 `OLLAMA_CONTEXT_LENGTH=8192`（已通过用户环境变量设置）。
- **规则版简报**：固定四段结构（总体态势 / 关键风险 / 建议动作 / 数据说明），只使用快照中已有事实与数字，不调用 LLM；演示模式标题标注"（示例数据）"。
- **模板 + AI 简报（hybrid）**：`POST /assistant/brief/stream` 先推送规则骨架，LLM 只写【重点分析】【处置建议】两段（每段 ≤150 字，`temperature=0.2`、`max_tokens=420`）；未配置 LLM 或调用失败自动回退规则版；前端导出 `.md`。
- **流式问答（SSE）**：`POST /assistant/chat/stream` 依次推送 status/delta/done/error；规则优先意图路由（weather/orbit/schedule，支持多模块与平台级问题用全部模块）按问题挑选上下文；上下文 = 各模块摘要 + 有效告警 ≤20 条（含 metrics）+ 产物索引 + 按关键词挑选的小体量产物 data（≤2048 字符/产物：weather `station_risk`；orbit `orbit_snapshot` / `orbit_conjunctions`（接近事件、残骸类型、RTN）/ `orbit_decay_analysis`（逐日衰减率、相关性/滞后、2026-01 与 2024-05 磁暴倍数）；schedule `schedule_state` / `schedule_resources`（按站天线清单、Ka 频率/极化/余量）），总量 16000 字符；系统提示注入 SOADS 项目知识（页面/模块/数据源/术语/只读口径），few-shot 放用户消息以复用 Ollama 前缀缓存；答案 ≤240 字（`max_tokens=280`）；请求带 `think:false` 并剥离 Qwen3 `<think>` 块；只读护栏与引用依据提示词保留。
- 未配置 LLM 时助手入口保留，输入框禁用并提示"未配置大模型，可使用规则版简报"；超时 / 429 / 5xx 映射为 504 / 502 ProblemDetails（`retryable=true`）。

## 接入新业务模块（B/C）

1. 后端建 `backend/app/modules/<id>/`：`__init__.py` 导出 `MODULE`（`id` 必须等于目录名），`router.py` 挂在 `/api/v1/<id>`，可选 `service.py`、`summary.py`、`alerts.py`、`schemas.py`、`fixtures/`。
   - 路由中用 `ctx: PlatformContext = Depends(get_context)` 获取平台时钟与配置（`from app.core.deps import get_context`）。
   - 写产物用 `from app.core.artifacts import artifact_store`；读主数据用 `from app.core.catalog import get_catalog`；错误抛 `AppError`（`from app.core.errors import AppError`）。
2. 前端建 `frontend/src/modules/<id>/index.tsx`：默认导出 `defineModule({...})`，页面用 `lazy()` 引入；只导入 `@/platform/ui`、`@/platform/charts`、`@/platform/context`、`@/platform/api`。
3. 新增 `config/modules/<id>.yaml` 与 `docs/modules/<id>.md`。
4. 重启后端、刷新前端即可；`python scripts/check_modules.py` 校验前后端目录一致；在 `config/platform.yaml` 的 `modules.enabled` 中移除 ID 即可禁用。

业务模块参考：`backend/app/modules/weather/` 与 `frontend/src/modules/weather/`（真实数据 + 雷达代理）、`backend/app/modules/orbit/` 与 `frontend/src/modules/orbit/`（轨道预警）。

## 当前实现范围

**已完成（P0 底座 + weather 气象态势（真实数据）+ orbit 轨道预警模块 + 接口与日志页）**

- 仓库骨架、配置与主数据、Pydantic 契约（含 OpenAPI 额外契约模型 GanttSpec / ArtifactEnvelope / ProblemDetails）、`openapi.json` 与 `schema.d.ts` 同步。
- 后端：配置/主数据/平台时钟（演示时钟）、错误 ProblemDetails、request_id 日志（内存环形缓冲 + `/api/v1/platform/logs`）、模块注册器（自动发现、隔离、`STRICT_MODULES`、3 s 超时）、摘要/告警聚合、产物存储（路径白名单 + 原子写入）、平台接口（含 `/logs`、`/endpoints`）、规则版简报 + 本地 Ollama 流式问答/混合简报。
- 前端：应用壳（可折叠侧边栏、顶栏 UTC 时钟/刷新/告警徽标/演示标签/AI 入口）、模块自动发现、模块级 Suspense + ErrorBoundary、统一 API 客户端与 hooks、约 18 个共享组件、三个标准图表组件（TimeSeriesChart 单 Y 轴 / GanttChart CSS 时间轴 / MapPanel 离线 ECharts geo）、首页、告警中心、平台状态页、接口与日志页 `/system`（OpenAPI 接口清单 + 运行日志）、AI 助手抽屉、404。
- `weather` 气象态势模块（A，真实数据版本）：`/api/v1/weather/{overview,series,radar/frames,radar/tiles/…,radar/basemap/…}`。站点主数据更新为 KSH 喀什 / HS 海事 / JMS 佳木斯 / HN 海南（2 Ka + S，S 面 KSH 3、其余 2）；上游数据由后端**进程内直连**（`app/core/env_data.py` + `app/vendor/envsvc`，复用原 ENV Gateway 适配器，不再依赖 8101 服务）：实况=彩云（需 `CAIYUN_TOKEN`，缺省回退 Open-Meteo）+ Open-Meteo 补阵风/0°C 层，24h 预报=Open-Meteo，短临 Ka 雨衰=进程内 ITU-R P.838/P.618（30 GHz，最长 6h），雷达/底图=RainViewer 帧/瓦片 + Esri 深色底图（后端代理，演示模式不加载）。`/m/weather` 页面：KPI、站点与雷达地图（拖动/缩放/帧播放/点击选站）、当前告警、站点实况与 24h 峰值表、降雨率/阵风/Ka 雨衰趋势。
- `orbit` 轨道预警模块（C）：`/api/v1/orbit/{overview,decay,decay/analysis,conjunctions,conjunctions/{event_id},globe,advisories,refresh,advisories/refresh}`、摘要与交会告警 + 官方空间天气通报告警（只取 NOAA SWPC 原发警报/预警/关注，不用观测指数自行派生）、产物 `orbit_snapshot`、多页面 `/m/orbit`（总览 / 交会预警 / 3D 态势 / 预警播报；URL 写回 `satellite_id`、时间窗、`event_id`；总览与预警播报支持强制刷新键）。算法包 `orbit/cw/`（SGP4 外推、Space-Track 高度包络编目含残骸/火箭体、壳层粗筛→TCA 整秒自洽精筛、NASA CARA Foster 2D Pc 演示、历史 TLE 衰减分析）；3D 使用 ORBITAL 地球纹理与 TEME 惯性系闭合轨道；预警播报接入 NOAA SWPC 与 NASA DONKI 新免 key API；演示模式读确定性 fixture，真实模式经 httpx/curl 调上游并缓存到 `backend/var/orbit/`。新增依赖 `numpy`、`scipy`、`sgp4`。
- 测试：后端 150 项（注册器、时间、摘要/告警聚合、产物安全、配置脱敏、简报/上下文/LLM 假上游、SSE 流式/混合简报/意图路由/think 剥离、schedule 摘要与产物、Space-Track GP 适配/回退、平台 API、SPA 回退、模块约定、脚本、orbit 核心与接口、weather 真实模式 mock 上游与雷达代理）；前端 44 项（time/format、模块发现、QueryState、ApiError、moduleLink、SSE 解析、orbit 页面、weather 雷达地图与过期帧刷新、接口与日志页）。

**未做 / P1 可裁剪项**

- 本地模型 AI：流式问答、模板+AI 简报、意图路由、站级上下文适配已实现并带 fake LLM 测试；平台状态页（P1）已实现。
- Docker 单容器构建、简报另存 `backend/var/briefs/` 未做（P1 可裁剪项）。
- `schedule`（B）、`weather`（A）、`orbit`（C）均已接入，`modules.enabled` 已预置三者 ID。
- `weather`/`orbit` 真实数据由后端直连上游（彩云/和风/Open-Meteo/NOAA SWPC/GFZ/NASA DONKI/CelesTrak/Bill-Gray/RainViewer/Esri），**不需要 8101 服务**；密钥放仓库根 `.env`（`CAIYUN_TOKEN`、`QWEATHER_KEY`、`QWEATHER_HOST`、`DONKI_API_KEY`，以及可选的 `SPACETRACK_USER`、`SPACETRACK_PASSWORD`，从 `.env.example` 复制；不填时对应上游自动跳过/回退 CelesTrak）。配置 Space-Track 后 `orbit` 主星/衰减样本星 GP 与历史 `gp_history` 优先走 Space-Track（失败回退 CelesTrak/本地 TLE），编目 = CelesTrak 19 群组 + Space-Track MEO 壳层（含残骸/火箭体）；天气趋势与 Ka 雨衰支持 24~72h（可选天线/仰角）；上游不可达时无缓存返回 502，有旧结果则降级显示并标记陈旧；`orbit` 结果过期时后台刷新、不阻塞页面。
- 世界底图经 Vite `?raw` 内联后运行时 `JSON.parse` 并注册 ECharts geo，构建产物提示单 chunk > 500 kB（原型可接受，后续可按需拆包）。
