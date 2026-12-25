import { InfoBanner, SectionCard, SeverityBadge, UtcTime } from "@/platform/ui";
import { TimeSeriesChart } from "@/platform/charts";
import type { SpaceWeatherEvent, SpaceWeatherIndex, SpaceWeatherPanel as Panel } from "../api";

const KIND_LABELS: Record<string, string> = {
  alert: "官方预警",
  flare: "耀斑",
  cme: "CME",
  storm: "地磁暴",
};

function formatIndexValue(index: SpaceWeatherIndex): string {
  if (index.value === null || index.value === undefined) return "—";
  if (typeof index.value === "number") {
    return Number.isFinite(index.value) ? String(Math.round(index.value * 100) / 100) : "—";
  }
  return index.value === "" ? "—" : index.value;
}

function IndexCard({ index }: { index: SpaceWeatherIndex }) {
  return (
    <div
      style={{
        border: "1px solid var(--border)",
        borderRadius: "var(--radius)",
        background: "var(--bg-elevated)",
        padding: "10px 12px",
        display: "grid",
        gap: 4,
        minWidth: 0,
      }}
    >
      <div style={{ display: "flex", justifyContent: "space-between", gap: 6, alignItems: "center" }}>
        <span style={{ color: "var(--text-secondary)", fontSize: 12 }}>{index.label}</span>
        <SeverityBadge severity={index.severity} />
      </div>
      <div style={{ color: "var(--text-primary)", fontSize: 22, fontWeight: 600, lineHeight: 1.2 }}>
        <span>{formatIndexValue(index)}</span>
        {index.unit && index.value !== null && index.value !== undefined ? (
          <span style={{ fontSize: 12, marginLeft: 4, color: "var(--text-secondary)", fontWeight: 400 }}>
            {index.unit}
          </span>
        ) : null}
      </div>
      {index.hint ? <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{index.hint}</div> : null}
      <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
        观测：<UtcTime value={index.observed_at_utc} />
      </div>
    </div>
  );
}

function EventRow({ event }: { event: SpaceWeatherEvent }) {
  return (
    <li
      style={{
        listStyle: "none",
        padding: "8px 0",
        borderBottom: "1px solid var(--border)",
        display: "grid",
        gap: 4,
      }}
    >
      <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
        <SeverityBadge severity={event.severity} />
        <span style={{ color: "var(--text-secondary)", fontSize: 12 }}>
          {KIND_LABELS[event.kind] ?? event.kind}
        </span>
        <span style={{ color: "var(--text-primary)", fontSize: 13 }}>{event.title}</span>
      </div>
      <div style={{ fontSize: 11, color: "var(--text-muted)", display: "flex", gap: 10, flexWrap: "wrap" }}>
        <span>
          <UtcTime value={event.start_utc} />
          {event.end_utc ? (
            <>
              {" ~ "}
              <UtcTime value={event.end_utc} />
            </>
          ) : null}
        </span>
        <span>来源：{event.source_name}</span>
        {event.detail ? (
          <span>{event.detail.length > 60 ? `${event.detail.slice(0, 60)}…` : event.detail}</span>
        ) : null}
      </div>
    </li>
  );
}

/** 空间天气指数/事件卡片（指数四级着色、近 7 天 Kp 曲线、事件按时间倒序）。 */
export function SpaceWeatherPanel({ panel }: { panel: Panel }) {
  const events = panel.events ?? [];
  return (
    <SectionCard
      title="空间天气指数与事件"
      extra={<span style={{ fontSize: 12, color: "var(--text-muted)" }}>空间天气官方事件 · 四级：提示/关注/警告/严重</span>}
    >
      <div style={{ display: "grid", gap: 12 }}>
        {panel.degraded ? (
          <InfoBanner type="warning">空间天气实时主源降级，部分指标可能缺失（空值显示为 —）。</InfoBanner>
        ) : null}
        <div
          style={{
            display: "grid",
            gap: 10,
            gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))",
          }}
        >
          {(panel.indices ?? []).map((index) => (
            <IndexCard key={index.key} index={index} />
          ))}
        </div>
        {panel.kp_chart ? <TimeSeriesChart spec={panel.kp_chart} /> : null}
        {events.length ? (
          <ul style={{ margin: 0, padding: 0 }}>
            {events.slice(0, 8).map((event) => (
              <EventRow key={event.event_id} event={event} />
            ))}
          </ul>
        ) : (
          <div style={{ color: "var(--text-muted)", fontSize: 12 }}>暂无空间天气事件</div>
        )}
      </div>
    </SectionCard>
  );
}
