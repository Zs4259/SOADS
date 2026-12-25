import { useMemo } from "react";
import { Select } from "antd";
import { useSearchParams } from "react-router-dom";
import {
  DemoBadge,
  InfoBanner,
  PageHeader,
  QueryState,
  SectionCard,
  SeverityBadge,
  TimeRangePicker,
  UtcTime,
  type TimeRangePreset,
} from "@/platform/ui";
import { usePlatformContext } from "@/platform/context";
import { useOrbitEventDetail, useOrbitGlobe, useOrbitOverview } from "../api";
import { Globe3D } from "../components/Globe3D";
import { EventDrawer } from "../components/EventDrawer";
import { OrbitNav } from "../components/OrbitNav";
import { PRESETS, isDebrisLike, numText, objectTypeLabel, windowDaysFromContext } from "../utils";

const RANGE_PRESETS: TimeRangePreset[] = PRESETS;

export default function GlobePage() {
  const ctx = usePlatformContext();
  const [searchParams, setSearchParams] = useSearchParams();
  const eventId = searchParams.get("event_id");
  const windowDays = windowDaysFromContext(ctx.startUtc, ctx.endUtc);

  const overviewQuery = useOrbitOverview(windowDays, ctx.satelliteId);
  const globeQuery = useOrbitGlobe(windowDays, ctx.satelliteId);
  const detailQuery = useOrbitEventDetail(eventId);

  const patchParam = (key: string, value: string | null) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value === null || value === "") next.delete(key);
        else next.set(key, value);
        return next;
      },
      { replace: true },
    );
  };

  const satellites = overviewQuery.data?.satellites ?? [];
  const primaryOptions = useMemo(
    () =>
      satellites
        .filter((s) => s.role === "primary")
        .map((s) => ({ value: s.satellite_id, label: `${s.label}（${s.satellite_id}）` })),
    [satellites],
  );
  const selectedId = ctx.satelliteId ?? overviewQuery.data?.selected_satellite_id;

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="3D 空间态势"
        subtitle="惯性系地球模型 + 主星闭合轨道 + 接近目标/残骸在 TCA 时刻的位置与一个周期轨道（真实 SGP4 外推）"
        asOfUtc={globeQuery.data?.as_of_utc ?? overviewQuery.data?.as_of_utc}
        actions={
          <>
            <DemoBadge />
            <Select
              style={{ minWidth: 250 }}
              options={primaryOptions}
              value={selectedId}
              onChange={(value) => {
                setSearchParams(
                  (prev) => {
                    const next = new URLSearchParams(prev);
                    if (value) next.set("satellite_id", value);
                    next.delete("event_id");
                    return next;
                  },
                  { replace: true },
                );
              }}
              aria-label="选择主星"
            />
            <TimeRangePicker presets={RANGE_PRESETS} />
          </>
        }
      />
      <OrbitNav />
      {globeQuery.data?.demo_mode ? (
        <InfoBanner type="info" message="示例数据：演示模式；次星轨道为演示星历 SGP4 外推，非实时预报。" />
      ) : null}
      {globeQuery.data?.stale ? (
        <InfoBanner type="warning" message="当前显示的是上次计算结果（已陈旧）。" />
      ) : null}
      <QueryState query={globeQuery} isEmpty={() => false}>
        {(data) => {
          const events = data.events ?? [];
          const groupMap = new Map<number, { closest: (typeof events)[number]; count: number; minMiss: number; maxMiss: number; ids: string[] }>();
          for (const ev of events) {
            const g = groupMap.get(ev.secondary_norad_id);
            if (!g) {
              groupMap.set(ev.secondary_norad_id, {
                closest: ev, count: 1, minMiss: ev.miss_distance_km, maxMiss: ev.miss_distance_km, ids: [ev.event_id],
              });
            } else {
              g.count += 1;
              g.minMiss = Math.min(g.minMiss, ev.miss_distance_km);
              g.maxMiss = Math.max(g.maxMiss, ev.miss_distance_km);
              g.ids.push(ev.event_id);
              if (ev.miss_distance_km < g.closest.miss_distance_km) g.closest = ev;
            }
          }
          const groups = Array.from(groupMap.values()).sort((a, b) => a.closest.miss_distance_km - b.closest.miss_distance_km);
          return (
          <div
            style={{
              display: "grid",
              gap: 16,
              gridTemplateColumns: "minmax(0, 1.6fr) minmax(300px, 1fr)",
              alignItems: "start",
            }}
          >
            <SectionCard
              title={`${data.primary.name} · 3D 接近态势`}
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  主星当前 {data.primary.lat_deg.toFixed(1)}°, {data.primary.lon_deg.toFixed(1)}° · 高度{" "}
                  {numText(data.primary.alt_km, 0)} km · 窗口 {windowDays} 天
                </span>
              }
            >
              <Globe3D
                data={data}
                selectedEventId={eventId}
                onSelectEvent={(id) => patchParam("event_id", id)}
              />
            </SectionCard>
            <SectionCard
              title={`接近目标（${groups.length}）`}
              extra={<span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                共 {events.length} 次接近 · 点击查看最近一次
              </span>}
            >
              {groups.length ? (
                <div style={{ display: "grid", gap: 6, maxHeight: 520, overflowY: "auto" }}>
                  {groups.map((g) => {
                    const ev = g.closest;
                    const selected = g.ids.includes(eventId ?? "");
                    const kind = ev.secondary_object_type;
                    return (
                      <button
                        key={ev.secondary_norad_id}
                        type="button"
                        onClick={() => patchParam("event_id", ev.event_id)}
                        style={{
                          textAlign: "left",
                          display: "grid",
                          gap: 4,
                          padding: "8px 10px",
                          borderRadius: "var(--radius)",
                          border: `1px solid ${selected ? "var(--accent)" : "var(--border)"}`,
                          background: selected ? "var(--bg-elevated)" : "transparent",
                          color: "var(--text-primary)",
                          cursor: "pointer",
                        }}
                      >
                        <span style={{ display: "flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
                          <SeverityBadge severity={ev.severity} />
                          <span style={{ fontSize: 13 }}>{ev.secondary_name}</span>
                          <span
                            style={{
                              fontSize: 11,
                              color: isDebrisLike(kind) ? "var(--level-warning)" : "var(--text-muted)",
                            }}
                          >
                            {objectTypeLabel(kind)}
                          </span>
                          {ev.fast_approach ? (
                            <span style={{ fontSize: 11, color: "var(--level-warning)" }}>高速</span>
                          ) : null}
                        </span>
                        <span style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                          最近 TCA <UtcTime value={ev.tca_utc} /> · 距离 {numText(ev.miss_distance_km, 3)} km · 相对速度{" "}
                          {numText(ev.relative_speed_km_s, 3)} km/s
                        </span>
                        {g.count > 1 ? (
                          <span style={{ fontSize: 11, color: "var(--text-muted)" }}>
                            窗口内 {g.count} 次接近（{numText(g.minMiss, 2)}–{numText(g.maxMiss, 2)} km）
                          </span>
                        ) : null}
                      </button>
                    );
                  })}
                </div>
              ) : (
                <div style={{ color: "var(--text-muted)", fontSize: 12 }}>当前窗口内无接近事件</div>
              )}
              <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 10 }}>
                残骸/火箭体在 3D 场景中以八面体标记，卫星以球体标记，颜色对应四级告警；主星与接近目标的轨道均以各自当前/TCA
                时刻为中心展示一个完整周期（闭合椭圆，TEME 惯性系）。选中事件后黄色连线为主星与次星在 TCA
                时刻的相对位置连线。同一接近目标在窗口内多次接近时合并为一项，取最近一次 TCA 展示；完整逐次事件见交会预警页。
              </div>
            </SectionCard>
          </div>
          );
        }}
      </QueryState>
      <EventDrawer eventId={eventId} query={detailQuery} onClose={() => patchParam("event_id", null)} />
    </div>
  );
}
