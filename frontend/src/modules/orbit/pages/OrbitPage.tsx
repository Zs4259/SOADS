import { useMemo } from "react";
import { Select } from "antd";
import { useSearchParams } from "react-router-dom";
import {
  DemoBadge,
  InfoBanner,
  KpiRow,
  PageHeader,
  QueryState,
  SectionCard,
  TimeRangePicker,
  UtcTime,
  type TimeRangePreset,
} from "@/platform/ui";
import { TimeSeriesChart } from "@/platform/charts";
import { usePatchContext, usePlatformContext } from "@/platform/context";
import { useOrbitConjunctions, useOrbitEventDetail, useOrbitOverview } from "../api";
import { SpaceWeatherPanel } from "../components/SpaceWeatherPanel";
import { ConjunctionTable } from "../components/ConjunctionTable";
import { EventDrawer } from "../components/EventDrawer";

const PRESETS: TimeRangePreset[] = [
  { label: "3d", hours: 72 },
  { label: "5d", hours: 120 },
  { label: "7d", hours: 168 },
];

/** 由 URL 时间窗时长（72/120/168 h）确定预测窗口天数；缺省 7 天。 */
function windowDaysFromContext(startUtc?: string, endUtc?: string): number {
  if (!startUtc || !endUtc) return 7;
  const ms = Date.parse(endUtc) - Date.parse(startUtc);
  if (!Number.isFinite(ms) || ms <= 0) return 7;
  const hours = ms / 3_600_000;
  if (Math.abs(hours - 72) < 0.01) return 3;
  if (Math.abs(hours - 120) < 0.01) return 5;
  return 7;
}

export default function OrbitPage() {
  const ctx = usePlatformContext();
  const patch = usePatchContext();
  const [searchParams, setSearchParams] = useSearchParams();
  const eventId = searchParams.get("event_id");
  const windowDays = windowDaysFromContext(ctx.startUtc, ctx.endUtc);

  const overviewQuery = useOrbitOverview(windowDays, ctx.satelliteId);
  const conjQuery = useOrbitConjunctions(windowDays);
  const detailQuery = useOrbitEventDetail(eventId);

  const setEventId = (id: string | null) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (id) next.set("event_id", id);
        else next.delete("event_id");
        return next;
      },
      { replace: true },
    );
  };

  const overview = overviewQuery.data;
  const satelliteOptions = useMemo(
    () =>
      (overview?.satellites ?? []).map((s) => ({
        value: s.satellite_id,
        label: `${s.label}（${s.satellite_id}）`,
      })),
    [overview],
  );
  const selectedSatelliteId = ctx.satelliteId ?? overview?.selected_satellite_id;
  const selectedSatelliteLabel =
    overview?.satellites?.find((s) => s.satellite_id === selectedSatelliteId)?.name ??
    selectedSatelliteId ??
    "—";

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="轨道衰减与接近预警"
        subtitle="空间天气监测 · 轨道高度衰减 · 交会接近预警（TCA 距离初筛）"
        asOfUtc={overview?.as_of_utc}
        actions={
          <>
            <DemoBadge />
            <Select
              allowClear={false}
              placeholder="选择卫星"
              style={{ minWidth: 250 }}
              options={satelliteOptions}
              value={selectedSatelliteId}
              onChange={(value) => {
                patch({ satellite_id: value ?? null });
                setEventId(null);
              }}
              aria-label="选择卫星"
            />
            <TimeRangePicker presets={PRESETS} />
          </>
        }
      />
      {overview?.demo_mode ? (
        <InfoBanner
          type="info"
          message="示例数据：演示模式，源自历史运行示例并平移至演示基准时刻，非实时预报。"
        />
      ) : null}
      {overview?.stale ? (
        <InfoBanner
          type="warning"
          message="当前显示的是上次计算结果（已陈旧）；上游刷新失败时保留历史结果，请以状态标记为准。"
        />
      ) : null}
      {overview?.space_weather?.degraded ? (
        <InfoBanner type="warning" message="空间天气实时主源降级，部分指标可能缺失（空值显示为 —）。" />
      ) : null}
      <QueryState query={overviewQuery} isEmpty={() => false}>
        {(data) => (
          <>
            <KpiRow items={data.kpis ?? []} />
            <div
              style={{
                display: "grid",
                gap: 16,
                gridTemplateColumns: "repeat(auto-fit, minmax(420px, 1fr))",
              }}
            >
              <SpaceWeatherPanel panel={data.space_weather} />
              <SectionCard
                title="选中卫星高度衰减曲线"
                extra={
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                    {selectedSatelliteLabel}
                  </span>
                }
              >
                <TimeSeriesChart spec={data.decay_chart} />
                <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 8 }}>
                  切换上方卫星可更新曲线；竖线标注为地磁暴/耀斑事件。主星为 MEO 轨道（大气阻力衰减可忽略），
                  LEO 参考样本用于展示空间天气–衰减关系。
                </div>
              </SectionCard>
            </div>
            <SectionCard
              title="接近事件（TCA 距离初筛）"
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  窗口 <UtcTime value={data.window.start_utc} /> ~{" "}
                  <UtcTime value={data.window.end_utc} /> · 告警 {data.alert_event_count} / 监测{" "}
                  {data.monitor_event_count}
                </span>
              }
            >
              <QueryState
                query={conjQuery}
                isEmpty={(d) => (d.items ?? []).length === 0}
                emptyText="当前时间窗内无接近事件"
              >
                {(list) => <ConjunctionTable events={list.items ?? []} onSelect={setEventId} />}
              </QueryState>
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 8 }}>
                点击行查看事件详情与简报。结果仅为 TLE/SGP4 距离初筛，不是碰撞概率预警；Pc
                演示值为假设协方差下的 NASA CARA Foster 2D 结果，不可作为避碰决策依据。
              </div>
            </SectionCard>
          </>
        )}
      </QueryState>
      <EventDrawer eventId={eventId} query={detailQuery} onClose={() => setEventId(null)} />
    </div>
  );
}
