import { useMemo, useState } from "react";
import { Button, Select, Segmented, message } from "antd";
import { useMutation } from "@tanstack/react-query";
import {
  DataTable,
  DemoBadge,
  InfoBanner,
  PageHeader,
  QueryState,
  SectionCard,
  SeverityBadge,
  UtcTime,
} from "@/platform/ui";
import { TimeSeriesChart } from "@/platform/charts";
import { refreshOrbitAdvisories, useOrbitAdvisories } from "../api";
import type { AdvisoryItem, ScaleDay } from "../api";
import { OrbitNav } from "../components/OrbitNav";
import { numText } from "../utils";

const SCALE_TEXT_CN: Record<string, string> = {
  none: "无",
  minor: "小",
  moderate: "中等",
  strong: "强",
  severe: "严重",
  extreme: "极端",
};

const KIND_LABELS: Record<string, string> = {
  observed: "昨日观测",
  current: "当前",
  forecast: "预报",
};

const SOURCE_STATUS_LABELS: Record<string, string> = {
  ok: "实时获取",
  cache: "本地缓存",
  stale_cache: "旧缓存（上游不可达）",
  failed: "获取失败",
};

function scaleCn(letter: string, scale: number | null | undefined, text: string | null | undefined): string {
  const n = scale ?? 0;
  const t = text ? SCALE_TEXT_CN[text.toLowerCase()] ?? text : "—";
  return `${letter}${n}（${t}）`;
}

function ScaleCard({
  letter,
  title,
  scale,
  text,
  severity,
  hint,
}: {
  letter: string;
  title: string;
  scale: number | null | undefined;
  text: string | null | undefined;
  severity: "info" | "watch" | "warning" | "critical";
  hint?: string | null;
}) {
  const n = scale ?? 0;
  const c = `var(--level-${severity})`;
  return (
    <div
      style={{
        border: "1px solid var(--border)",
        borderLeft: `4px solid ${c}`,
        borderRadius: "var(--radius)",
        background: "var(--bg-elevated)",
        padding: "12px 14px",
        display: "grid",
        gap: 6,
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
        <span style={{ color: "var(--text-secondary)", fontSize: 12 }}>
          {letter} · {title}
        </span>
        <SeverityBadge severity={severity} />
      </div>
      <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
        <span style={{ color: c, fontSize: 30, fontWeight: 700, lineHeight: 1.1 }}>
          {letter}
          {n}
        </span>
        <span style={{ color: "var(--text-primary)", fontSize: 13 }}>
          {text ? SCALE_TEXT_CN[text.toLowerCase()] ?? text : "无"}
        </span>
      </div>
      {hint ? <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{hint}</div> : null}
    </div>
  );
}

const SCALE_COLUMNS = [
  {
    title: "日期（UTC）",
    key: "day",
    width: 130,
    render: (_: unknown, r: ScaleDay) => r.day_utc.slice(0, 10),
  },
  {
    title: "类型",
    dataIndex: "kind",
    key: "kind",
    width: 100,
    render: (v: string) => KIND_LABELS[v] ?? v,
  },
  {
    title: "R 无线电中断",
    key: "r",
    render: (_: unknown, r: ScaleDay) => (
      <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
        <SeverityBadge severity={r.r_severity} />
        <span>{scaleCn("R", r.r_scale, r.r_text)}</span>
        {r.r_minor_prob_pct !== null && r.r_minor_prob_pct !== undefined ? (
          <span style={{ color: "var(--text-muted)", fontSize: 11 }}>
            R1–R2 概率 {r.r_minor_prob_pct}% / R3+ {r.r_major_prob_pct ?? "—"}%
          </span>
        ) : null}
      </span>
    ),
  },
  {
    title: "S 太阳辐射风暴",
    key: "s",
    render: (_: unknown, r: ScaleDay) => (
      <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
        <SeverityBadge severity={r.s_severity} />
        <span>{scaleCn("S", r.s_scale, r.s_text)}</span>
        {r.s_prob_pct !== null && r.s_prob_pct !== undefined ? (
          <span style={{ color: "var(--text-muted)", fontSize: 11 }}>S1+ 概率 {r.s_prob_pct}%</span>
        ) : null}
      </span>
    ),
  },
  {
    title: "G 地磁暴",
    key: "g",
    render: (_: unknown, r: ScaleDay) => (
      <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
        <SeverityBadge severity={r.g_severity} />
        <span>{scaleCn("G", r.g_scale, r.g_text)}</span>
      </span>
    ),
  },
];

function sortByPriority(list: AdvisoryItem[]): AdvisoryItem[] {
  return [...list].sort(
    (a, b) =>
      (b.priority_score ?? 0) - (a.priority_score ?? 0) ||
      Date.parse(b.issued_at_utc) - Date.parse(a.issued_at_utc),
  );
}

function AdvisoryRow({ item, highlight = false }: { item: AdvisoryItem; highlight?: boolean }) {
  return (
    <li
      style={{
        listStyle: "none",
        border: `1px solid ${highlight ? "var(--border-strong)" : "var(--border)"}`,
        borderLeft: `${highlight ? 4 : 3}px solid var(--level-${item.severity})`,
        borderRadius: "var(--radius)",
        background: highlight || item.is_active ? "var(--bg-elevated)" : "transparent",
        padding: "10px 12px",
        display: "grid",
        gap: 5,
      }}
    >
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <SeverityBadge severity={item.severity} />
        <span style={{ color: "var(--text-primary)", fontSize: 13, fontWeight: 600 }}>{item.category_label}</span>
        {item.action_label ? (
          <span
            style={{
              fontSize: 11,
              padding: "1px 6px",
              borderRadius: 4,
              border: "1px solid var(--border-strong)",
              color: "var(--text-secondary)",
            }}
          >
            {item.action_label}
          </span>
        ) : null}
        {item.noaa_scale ? (
          <span style={{ fontSize: 12, fontWeight: 600, color: `var(--level-${item.severity})` }}>
            {item.noaa_scale}
          </span>
        ) : null}
        {item.is_active ? (
          <span style={{ fontSize: 11, padding: "1px 6px", borderRadius: 4, color: "var(--level-warning)", border: "1px solid var(--level-warning)" }}>
            生效中
          </span>
        ) : null}
        {item.is_active && item.priority_label ? (
          <span style={{ fontSize: 11, padding: "1px 6px", borderRadius: 4, color: `var(--level-${item.severity})`, border: `1px solid var(--level-${item.severity})` }}>
            {item.priority_label}
          </span>
        ) : null}
        <span style={{ color: "var(--text-muted)", fontSize: 11 }}>{item.source_name}</span>
        <span style={{ marginLeft: "auto", color: "var(--text-muted)", fontSize: 11 }}>
          发布 <UtcTime value={item.issued_at_utc} />
          {item.valid_to_utc ? (
            <>
              {" "}· 有效至 <UtcTime value={item.valid_to_utc} />
            </>
          ) : null}
        </span>
      </div>
      <div style={{ color: "var(--text-primary)", fontSize: 14 }}>
        {item.title_cn || item.title}
      </div>
      {item.summary_cn ? (
        <div style={{ color: "var(--text-secondary)", fontSize: 12, lineHeight: 1.7, wordBreak: "break-word" }}>
          {item.summary_cn}
        </div>
      ) : null}
      {item.title_cn || item.summary_cn ? (
        <details style={{ fontSize: 12, color: "var(--text-muted)" }}>
          <summary style={{ cursor: "pointer" }}>查看官方原文（英文）</summary>
          <div style={{ marginTop: 4, color: "var(--text-secondary)", lineHeight: 1.7, wordBreak: "break-word" }}>
            <div>官方标题：{item.title}</div>
            {item.summary ? <div>官方内容：{item.summary}</div> : null}
          </div>
        </details>
      ) : item.summary ? (
        <div style={{ color: "var(--text-secondary)", fontSize: 12, lineHeight: 1.7, wordBreak: "break-word" }}>
          {item.summary}
        </div>
      ) : null}
      {item.orbit_impact ? (
        <div style={{ color: "var(--text-muted)", fontSize: 12 }}>
          <span style={{ color: "var(--text-secondary)" }}>轨道/设备影响（系统整理，非官方原文）：</span>
          {item.orbit_impact}
        </div>
      ) : null}
      {item.source_url ? (
        <a href={item.source_url} target="_blank" rel="noreferrer" style={{ fontSize: 12 }}>
          查看原始来源 ↗
        </a>
      ) : null}
    </li>
  );
}

export default function AdvisoriesPage() {
  const query = useOrbitAdvisories();
  const [messageApi, messageContext] = message.useMessage();
  const refreshMutation = useMutation({
    mutationFn: refreshOrbitAdvisories,
    onSuccess: (data) => {
      void query.refetch();
      messageApi.success(`已重新抓取：${data.as_of_utc ?? ""}`);
    },
    onError: () => messageApi.error("刷新失败，请稍后重试"),
  });
  const [sourceFilter, setSourceFilter] = useState<"all" | "noaa_swpc" | "nasa_donki">("all");
  const [category, setCategory] = useState<string | undefined>(undefined);
  const [activeOnly, setActiveOnly] = useState<"all" | "active">("all");
  const [visibleCount, setVisibleCount] = useState(20);

  const data = query.data;
  const items = data?.items ?? [];
  const categories = useMemo(() => {
    const m = new Map<string, string>();
    for (const it of items) m.set(it.category, it.category_label);
    return Array.from(m, ([value, label]) => ({ value, label }));
  }, [items]);
  const filtered = useMemo(
    () =>
      sortByPriority(
        items.filter((it) => {
          if (sourceFilter !== "all" && it.source_key !== sourceFilter) return false;
          if (category && it.category !== category) return false;
          if (activeOnly === "active" && !it.is_active) return false;
          return true;
        }),
      ),
    [items, sourceFilter, category, activeOnly],
  );
  // 重点关注：当前生效中的关注及以上官方预警，按危害/紧迫度优先级排列，快速决策先看这里
  const focusItems = useMemo(
    () =>
      sortByPriority(
        items.filter((it) => it.is_active && it.severity !== "info"),
      ).slice(0, 4),
    [items],
  );
  const current = data?.scales?.find((s) => s.kind === "current");
  const polar = data?.polar;
  const hasPolar =
    polar &&
    (polar.north_max_prob_pct !== null && polar.north_max_prob_pct !== undefined ||
      polar.drap_max_haf_mhz !== null && polar.drap_max_haf_mhz !== undefined);
  const activeCount = items.filter((i) => i.is_active).length;

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="空间天气预警播报"
        subtitle="NOAA SWPC 警报/预警/关注 · NASA DONKI 事件 · 极区吸收/极光 · R/S/G 等级与 3 天预报（中文释义为系统整理，非官方翻译）"
        asOfUtc={data?.as_of_utc}
        actions={
          <>
            {messageContext}
            <DemoBadge />
            <Button
              type="primary"
              onClick={() => refreshMutation.mutate()}
              loading={refreshMutation.isPending || query.isFetching}
            >
              刷新播报
            </Button>
          </>
        }
      />
      <OrbitNav />
      {data?.demo_mode ? (
        <InfoBanner type="info" message="示例数据：演示模式不加载在线空间天气预警播报，仅展示示例条目。" />
      ) : null}
      {data?.stale ? <InfoBanner type="warning" message="部分来源上游不可达，显示本地旧缓存。" /> : null}
      {data?.degraded && data?.notes ? <InfoBanner type="warning" message={data.notes} /> : null}
      <QueryState query={query} isEmpty={() => false}>
        {(d) => (
          <>
            <SectionCard
              title={`重点关注（${focusItems.length}）`}
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  生效中官方预警 · 按危害程度与紧迫度排序
                </span>
              }
            >
              {focusItems.length ? (
                <ul style={{ margin: 0, padding: 0, display: "grid", gap: 8 }}>
                  {focusItems.map((it) => (
                    <AdvisoryRow key={`focus-${it.id}`} item={it} highlight />
                  ))}
                </ul>
              ) : (
                <div style={{ color: "var(--text-muted)", fontSize: 12 }}>
                  当前没有生效中的关注及以上级别官方空间天气预警（可查看下方历史通报与预报）。
                </div>
              )}
            </SectionCard>

            <SectionCard
              title="当前空间天气等级（NOAA 官方 R / S / G 三大等级）"
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  仅 3 个官方综合等级 · 辐射带/极区/耀斑/CME 等专项指标见下方与总览空间天气面板
                </span>
              }
            >
              {current ? (
                <div
                  style={{
                    display: "grid",
                    gap: 12,
                    gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
                    marginBottom: 12,
                  }}
                >
                  <ScaleCard
                    letter="R"
                    title="无线电中断"
                    scale={current.r_scale}
                    text={current.r_text}
                    severity={current.r_severity}
                    hint="X 射线耀斑导致日照侧短波吸收；影响测控/导航链路"
                  />
                  <ScaleCard
                    letter="S"
                    title="太阳辐射风暴"
                    scale={current.s_scale}
                    text={current.s_text}
                    severity={current.s_severity}
                    hint="高能质子通量升高；影响星上电子设备与极区航电"
                  />
                  <ScaleCard
                    letter="G"
                    title="地磁暴"
                    scale={current.g_scale}
                    text={current.g_text}
                    severity={current.g_severity}
                    hint="由 Kp 派生（Kp≥5 起）；热层加热 → LEO 阻力/轨道衰减加快"
                  />
                </div>
              ) : (
                <div style={{ color: "var(--text-muted)", fontSize: 12 }}>暂无 R/S/G 等级数据</div>
              )}
              <DataTable<ScaleDay>
                columns={SCALE_COLUMNS}
                dataSource={(d.scales ?? []).filter((s) => s.kind !== "current")}
                rowKey={(r) => `${r.kind}-${r.day_utc}`}
                pagination={false}
                emptyText="暂无等级预报"
              />
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 10, lineHeight: 1.8 }}>
                NOAA 官方只发布 R（无线电中断）、S（太阳辐射风暴）、G（地磁暴）三类综合等级；其余空间天气影响不单独设等级卡：
                辐射带高能电子/质子见总览空间天气指数与下方预警、极区吸收/极光见下方「极区活动」、太阳耀斑/CME/高速太阳风
                属于驱动事件与预警通报（见下方播报清单）。G 级由 Kp 派生：Kp=5→G1、6→G2、7→G3、8→G4、9→G5；
                Kp 单独按 3 小时粒度展示观测与未来 3 天预报，用于看峰值、起止时间与趋势，并作为轨道衰减/热层分析输入。
              </div>
            </SectionCard>

            <SectionCard
              title="极区活动（极光 OVATION · D-RAP 极区电离层吸收）"
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  极区 = |纬度| ≥ 60° · HAF = 最高受影响频率 MHz
                </span>
              }
            >
              {hasPolar ? (
                <div style={{ display: "grid", gap: 14, gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))" }}>
                  <div style={{ display: "grid", gap: 6 }}>
                    <div style={{ fontSize: 13, fontWeight: 600, color: "var(--text-primary)" }}>
                      极光活动（NOAA OVATION 30 分钟预报）
                    </div>
                    <div style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.9 }}>
                      <div>
                        北半球最大概率 <strong>{polar?.north_max_prob_pct ?? "—"}%</strong> · 南半球最大概率{" "}
                        <strong>{polar?.south_max_prob_pct ?? "—"}%</strong>
                      </div>
                      <div>
                        极区（|lat|≥60°）≥10% 概率格点占比{" "}
                        <strong>
                          {polar?.polar_ge10_cell_pct !== null && polar?.polar_ge10_cell_pct !== undefined
                            ? `${polar.polar_ge10_cell_pct}%`
                            : "—"}
                        </strong>
                      </div>
                      <div>
                        极光带赤道向边界：北半球{" "}
                        {polar?.north_equatorward_lat_deg !== null && polar?.north_equatorward_lat_deg !== undefined
                          ? `${polar.north_equatorward_lat_deg.toFixed(1)}°N`
                          : "—"}{" "}
                        · 南半球{" "}
                        {polar?.south_equatorward_lat_deg !== null && polar?.south_equatorward_lat_deg !== undefined
                          ? `${Math.abs(polar.south_equatorward_lat_deg).toFixed(1)}°S`
                          : "—"}
                      </div>
                      <div style={{ color: "var(--text-muted)" }}>
                        观测 <UtcTime value={polar?.aurora_observed_at_utc ?? null} /> · 预报{" "}
                        <UtcTime value={polar?.aurora_forecast_at_utc ?? null} />
                      </div>
                    </div>
                  </div>
                  <div style={{ display: "grid", gap: 6 }}>
                    <div style={{ fontSize: 13, fontWeight: 600, color: "var(--text-primary)" }}>
                      极区电离层吸收（NOAA D-RAP）
                    </div>
                    <div style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.9 }}>
                      <div>
                        X 射线：<strong>{polar?.drap_xray_message ?? "—"}</strong>；质子：
                        <strong>{polar?.drap_proton_message ?? "—"}</strong>
                      </div>
                      <div>
                        全球最大 HAF <strong>{numText(polar?.drap_max_haf_mhz, 2)} MHz</strong>（北极{" "}
                        {numText(polar?.drap_north_polar_max_haf_mhz, 2)} / 南极{" "}
                        {numText(polar?.drap_south_polar_max_haf_mhz, 2)} MHz）
                      </div>
                      <div>预计恢复时间：{polar?.drap_recovery_time ?? "—"}</div>
                      <div style={{ color: "var(--text-muted)" }}>
                        有效时间 <UtcTime value={polar?.drap_valid_at_utc ?? null} /> · 质子事件（S 级）时极区吸收显著
                      </div>
                    </div>
                  </div>
                </div>
              ) : (
                <div style={{ color: "var(--text-muted)", fontSize: 12 }}>暂无极区活动数据</div>
              )}
            </SectionCard>

            {d.kp_forecast_chart ? (
              <SectionCard
                title="Kp 指数：近期观测 + 未来 3 天预报"
                extra={
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                    NOAA SWPC 3 小时 Kp · Kp≥5 为 G1 起；G 等级由 Kp 派生，Kp 序列看峰值/趋势并用于轨道衰减分析
                  </span>
                }
              >
                <TimeSeriesChart spec={d.kp_forecast_chart} />
                <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 8 }}>
                  {d.kp_forecast_chart.subtitle ?? ""}
                </div>
              </SectionCard>
            ) : null}

            <SectionCard
              title={`预警播报（NOAA SWPC + NASA DONKI，共 ${items.length} 条）`}
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  生效中 {activeCount} 条 · 按优先级排序（生效中 → 严重程度 → 尺度/类别 → 发布时间）
                </span>
              }
            >
              <div style={{ display: "flex", gap: 10, flexWrap: "wrap", marginBottom: 12, alignItems: "center" }}>
                <Segmented
                  options={[
                    { label: "全部来源", value: "all" },
                    { label: "NOAA SWPC", value: "noaa_swpc" },
                    { label: "NASA DONKI", value: "nasa_donki" },
                  ]}
                  value={sourceFilter}
                  onChange={(v) => {
                    setSourceFilter(v as "all" | "noaa_swpc" | "nasa_donki");
                    setVisibleCount(20);
                  }}
                  aria-label="按来源筛选"
                />
                <Select
                  allowClear
                  placeholder="全部类别"
                  style={{ minWidth: 190 }}
                  options={categories}
                  value={category}
                  onChange={(v) => {
                    setCategory(v);
                    setVisibleCount(20);
                  }}
                  aria-label="按类别筛选"
                />
                <Segmented
                  options={[
                    { label: "全部", value: "all" },
                    { label: "仅生效中", value: "active" },
                  ]}
                  value={activeOnly}
                  onChange={(v) => {
                    setActiveOnly(v as "all" | "active");
                    setVisibleCount(20);
                  }}
                  aria-label="按生效状态筛选"
                />
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  当前显示 {Math.min(visibleCount, filtered.length)}/{filtered.length} 条
                </span>
              </div>
              {filtered.length ? (
                <>
                  <ul style={{ margin: 0, padding: 0, display: "grid", gap: 8 }}>
                    {filtered.slice(0, visibleCount).map((it) => (
                      <AdvisoryRow key={it.id} item={it} />
                    ))}
                  </ul>
                  {filtered.length > visibleCount ? (
                    <div style={{ marginTop: 10, textAlign: "center" }}>
                      <Button onClick={() => setVisibleCount((n) => n + 20)}>
                        加载更多（剩余 {filtered.length - visibleCount} 条）
                      </Button>
                    </div>
                  ) : null}
                </>
              ) : (
                <div style={{ color: "var(--text-muted)", fontSize: 12 }}>当前筛选条件下没有预警条目</div>
              )}
              <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 8 }}>
                排序规则：生效中 → 严重程度（严重/警告/关注/提示）→ NOAA 尺度（G/R/S 等级）→ 类别影响 → 发布时间；
                生效中同源同类别同尺度的重复通报已合并保留最新一条，历史通报保留全部。
              </div>
            </SectionCard>

            {d.forecast_text ? (
              <SectionCard
                title="NOAA 3 天空间天气预报（原文）"
                extra={
                  d.forecast_issued_at_utc ? (
                    <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      发布 <UtcTime value={d.forecast_issued_at_utc} />
                    </span>
                  ) : null
                }
              >
                <pre
                  style={{
                    margin: 0,
                    whiteSpace: "pre-wrap",
                    wordBreak: "break-word",
                    fontSize: 12,
                    lineHeight: 1.65,
                    color: "var(--text-secondary)",
                    fontFamily: "ui-monospace, SFMono-Regular, Consolas, monospace",
                    maxHeight: 460,
                    overflowY: "auto",
                  }}
                >
                  {d.forecast_text}
                </pre>
              </SectionCard>
            ) : null}

            <SectionCard title="数据来源与获取状态">
              <div style={{ display: "grid", gap: 4, fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.8 }}>
                {(d.source_statuses ?? []).map((st) => (
                  <div key={st.key}>
                    {st.name}：
                    <span
                      style={{
                        color:
                          st.status === "failed"
                            ? "var(--level-critical)"
                            : st.status === "stale_cache"
                              ? "var(--level-warning)"
                              : "var(--text-primary)",
                      }}
                    >
                      {SOURCE_STATUS_LABELS[st.status] ?? st.status}
                    </span>
                    {st.fetched_at_utc ? (
                      <>
                        {" "}· 获取 <UtcTime value={st.fetched_at_utc} />
                      </>
                    ) : null}
                    {st.note ? ` · ${st.note}` : ""}
                  </div>
                ))}
                <div style={{ color: "var(--text-muted)", marginTop: 4 }}>
                  本页为官方空间天气通报（NOAA SWPC、NASA DONKI/CCMC、D-RAP、OVATION）的只读转载与结构化整理，以原始页面为准；
                  “轨道/设备影响”为面向运控辅助决策的工程提示。预警数据与总览页空间天气指数独立缓存、独立展示。
                </div>
              </div>
            </SectionCard>
          </>
        )}
      </QueryState>
    </div>
  );
}
