# AGENTS.md — SOADS 运控辅助决策工作台

你是该仓库的 AI 编程助手。开始前先读：
1. `README.md`
2. `docs/底座设计规格.md`（唯一实现规格，v2.0）
3. `docs/AI开发提示词.md`（分阶段提示词与常见错误）
4. 与本任务相关的模块卡 `docs/modules/<id>.md`（如有）

文档冲突时优先级：`backend/app/contracts/` 的 Pydantic 定义与 `docs/底座设计规格.md` 第 4、5 章 >
其他文档 > 你的个人习惯。不要自行发明字段、单位、时间格式、目录或接口路径。

## 项目
- 3 人协同：气象态势 + 底座（A）、多星调度（B）、轨道预警（C）。
- React + FastAPI + Python；单仓库、单应用；模块即插即用（文件夹即插件）。
- 所有业务时间 UTC；数值字段名带单位后缀；缺失为 `null`；禁止 NaN/Infinity。
- 前端只调用 `/api/v1`；后端模块由注册器自动发现，前端模块由 `import.meta.glob` 自动发现。

## 技术基线（不擅自更换）
- 后端：Python 3.12、FastAPI、Pydantic v2、pydantic-settings、PyYAML、httpx；测试 pytest（可选 respx）。
- 前端：React 18.3 + TypeScript 5 + Vite 5、React Router 6、TanStack Query 5、openapi-fetch、
  openapi-typescript、Ant Design 5（深色主题）+ @ant-design/icons、ECharts 5、dayjs(utc)、react-markdown；
  测试 Vitest + @testing-library/react + jsdom。
- 不用：Tailwind、lucide-react、Redux/Zustand、axios、SQLite、openai SDK、APScheduler、微前端、登录系统；
  SSE 仅用于 AI 助手流式端点（`/assistant/chat/stream`、`/assistant/brief/stream`，见 `docs/底座设计规格.md` 第 9 章）。
- 模块 ID 固定：`weather`（气象态势）、`schedule`（多星调度）、`orbit`（轨道预警）。

## 命令
- 后端测试：`cd backend && pytest`
- 后端启动（8100）：`cd backend && uvicorn app.main:app --reload --port 8100`
- 前端检查 / 构建：`cd frontend && npm run check`、`npm run build`
- 类型同步：`python scripts/export_openapi.py`，再 `cd frontend && npm run gen:api`
- 模块一致性：`python scripts/check_modules.py`

## 目录与修改范围
- 模块任务只能改：`backend/app/modules/<id>/**`、`frontend/src/modules/<id>/**`、
  `config/modules/<id>.yaml`、`docs/modules/<id>.md` 与对应测试。
- 不得改：`backend/app/core/**`、`backend/app/contracts/**`、`backend/app/platform/**`、
  `backend/app/main.py`、`frontend/src/platform/**`、`frontend/src/assets/**`、
  `frontend/src/main.tsx`、`frontend/src/App.tsx`、其他模块、`pyproject.toml`、`package.json`、锁文件。
- 若确实缺少底座能力：停止实现，列出缺口、影响与最小补丁建议，等待 A 确认；不要在模块里复制壳或组件。
- 禁止跨模块 import；跨模块联动只用 URL 参数（`start_utc`/`end_utc`/`station_id`/`satellite_id`）与平台契约。

## 不可协商的规则
- 时间：UTC `YYYY-MM-DDTHH:mm:ssZ`；字段以 `_utc` 结尾；业务时间只用平台时钟 `now_utc()`。
  禁止 `datetime.now()`、`new Date()` 做业务时间；禁止输出本地时间或 `+08:00` 偏移。
- 单位：字段名带后缀（`_db`、`_km`、`_m`、`_ms`、`_mm_h`、`_deg`、`_ghz`、`_sfu`、`_pfu`、`_nt`、`_km_s`、`_utc` 等）；
  前端不做单位换算；`null` 显示为 `—`，不显示 0。
- 契约：先改 Pydantic 模型 / 生成类型，再写 service、router、页面；成功响应直接返回资源对象，不套 `data`；
  错误统一 ProblemDetails（`code/title/status/detail/trace_id/retryable/field_errors`）；列表用 `items/total/generated_at_utc/as_of_utc`。
- 图表：只用底座 `TimeSeriesChart(ChartSpec)`、`GanttChart(GanttSpec)`、`MapPanel(MapSpec)`；**单 Y 轴**；模块不写 ECharts option。
- 页面：只用 `@/platform/ui`、`@/platform/charts`、`@/platform/context` 与设计令牌；不新造颜色、图表主题、时间格式；
  用 `QueryState` 覆盖 加载/空/错/陈旧，空值显示 `—`。
- 告警：只允许 `info` / `watch` / `warning` / `critical`；必须"图标 + 中文级别 + 颜色"同时出现（`SeverityBadge` / `AlertCard`）。
- 外部数据：只在后端 service 调用；设置超时/重试/降级；错误抛 `AppError`；不打印密钥、完整上游 URL、Authorization。
- 演示数据：fixture 只在 `demo_mode` 使用并在页面/摘要标注"示例数据"；生产路径禁止假数据；
  演示基准时刻 `2026-12-21T01:00:00Z`；禁止硬编码站点/卫星列表（从主数据取）。
- AI：只读；模型固定本地 Ollama + Qwen3-4B（OpenAI 兼容接口，httpx 直连，不引入 openai SDK）；上下文只来自 `summary.json`、有效告警、产物摘要与小体量产物 data（每产物 ≤1600 字符，不含大表）；不新增写操作；没有 LLM 配置时规则版简报必须可用。
- 不新增依赖、不升级大版本；不删除或跳过测试；不关闭校验、不硬编码数据或吞异常来让检查通过。

## 工作方式
1. 先复述理解：要改哪些文件、遵守哪些契约、如何验收（≤ 15 行）。
2. 小步实现：先一个纵向切片（契约 → service → route → 页面 → 测试）。
3. 每步运行相关检查；失败先修复，不隐藏。
4. 完成后报告：改动文件、命令与结果、已知限制、需要人工确认的问题。
5. 不要声称"应该通过"；没有运行就说没有运行。

## 完成定义
- 接口符合契约，时间/单位正确；摘要、告警、页面数字一致。
- 页面覆盖 加载/空/错/陈旧 状态；能从 URL 深链接恢复筛选。
- 模块出现在导航与首页摘要；`demo_mode` 离线可演示。
- `pytest`、`npm run check`、`python scripts/check_modules.py` 通过。
- 未修改共享文件；未提交 `.env`、密钥、`backend/var/`、缓存。

## 当前模块
- `weather`：A（气象态势 + 底座）— `/m/weather`、`/api/v1/weather`
- `schedule`：B（气象感知多星多站调度）— `/m/schedule`、`/api/v1/schedule`
- `orbit`：C（轨道衰减与接近预警）— `/m/orbit`、`/api/v1/orbit`
