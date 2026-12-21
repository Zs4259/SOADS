import { useMemo } from "react";
import { Select } from "antd";
import {
  AlertList,
  InfoBanner,
  KpiRow,
  PageHeader,
  QueryState,
  SectionCard,
  TimeRangePicker,
} from "@/platform/ui";
import { MapPanel, TimeSeriesChart } from "@/platform/charts";
import { usePatchContext, usePlatformContext } from "@/platform/context";
import { useAlerts, useCatalog, useOverview } from "@/platform/api/hooks";
import { useDemoSeries, useStationStatus } from "../api";

const PRESETS = [
  { label: "24h", hours: 24 },
  { label: "48h", hours: 48 },
  { label: "72h", hours: 72 },
];

export default function WeatherOverview() {
  const ctx = usePlatformContext();
  const patch = usePatchContext();
  const catalog = useCatalog();
  const overview = useOverview();
  const statusQuery = useStationStatus();
  const seriesQuery = useDemoSeries(ctx.stationId);
  const alertsQuery = useAlerts({ module_id: "weather" });

  const weatherModule = overview.data?.modules.find((m) => m.module_id === "weather");
  const summary = weatherModule?.summary;

  const stationOptions = useMemo(
    () =>
      (catalog.data?.stations ?? []).map((s) => ({
        value: s.id,
        label: `${s.name}（${s.id}）`,
      })),
    [catalog.data],
  );

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="气象态势监测"
        subtitle="示例模块 · 多站雨衰/阵风态势（示例数据，非真实预报）"
        asOfUtc={overview.data?.as_of_utc}
        actions={
          <>
            <Select
              allowClear
              placeholder="选择站点"
              style={{ minWidth: 190 }}
              options={stationOptions}
              value={ctx.stationId}
              onChange={(value) => patch({ station_id: value ?? null })}
              aria-label="选择站点"
            />
            <TimeRangePicker presets={PRESETS} />
          </>
        }
      />
      <InfoBanner type="info">
        示例模块仅演示底座契约链路：数据为确定性示例数据，非真实观测或预报。
      </InfoBanner>
      {weatherModule?.status === "unavailable" ? (
        <InfoBanner type="warning" message={weatherModule.error ?? "模块摘要暂不可用"} />
      ) : null}
      {summary ? <KpiRow items={summary.kpis ?? []} /> : null}
      <div
        style={{
          display: "grid",
          gap: 16,
          gridTemplateColumns: "repeat(auto-fit, minmax(420px, 1fr))",
        }}
      >
        <SectionCard title="站点与天线状态">
          <QueryState
            query={statusQuery}
            isEmpty={(d) => (d.markers ?? []).length === 0}
            emptyText="暂无站点状态数据"
          >
            {(spec) => (
              <MapPanel
                spec={spec}
                height={360}
                onMarkerClick={(marker) => patch({ station_id: marker.id })}
              />
            )}
          </QueryState>
        </SectionCard>
        <SectionCard title="当前告警" extra={<span>按级别排序</span>}>
          <QueryState
            query={alertsQuery}
            isEmpty={(d) => d.items.length === 0}
            emptyText="当前无气象告警"
          >
            {(data) => <AlertList alerts={data.items} />}
          </QueryState>
        </SectionCard>
      </div>
      <SectionCard title="趋势">
        <QueryState
          query={seriesQuery}
          isEmpty={(d) => (d.series ?? []).every((s) => (s.points ?? []).length === 0)}
          emptyText="暂无趋势数据"
        >
          {(spec) => <TimeSeriesChart spec={spec} />}
        </QueryState>
      </SectionCard>
    </div>
  );
}
