import { useMemo } from "react";
import { Button, Select, message } from "antd";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router-dom";
import {
  DemoBadge,
  InfoBanner,
  KpiRow,
  PageHeader,
  QueryState,
  SectionCard,
  TimeRangePicker,
  type TimeRangePreset,
} from "@/platform/ui";
import { TimeSeriesChart } from "@/platform/charts";
import { usePlatformContext } from "@/platform/context";
import { refreshOrbit, useOrbitConjunctions, useOrbitEventDetail, useOrbitOverview } from "../api";
import type { ConjunctionEvent } from "../api";
import { SpaceWeatherPanel } from "../components/SpaceWeatherPanel";
import { ConjunctionTable } from "../components/ConjunctionTable";
import { EventDrawer } from "../components/EventDrawer";
import { OrbitNav } from "../components/OrbitNav";
import { PRESETS, windowDaysFromContext } from "../utils";

const RANGE_PRESETS: TimeRangePreset[] = PRESETS;

export default function OrbitPage() {
  const ctx = usePlatformContext();
  const [searchParams, setSearchParams] = useSearchParams();
  const eventId = searchParams.get("event_id");
  const windowDays = windowDaysFromContext(ctx.startUtc, ctx.endUtc);

  const overviewQuery = useOrbitOverview(windowDays, ctx.satelliteId);
  const detailQuery = useOrbitEventDetail(eventId);
  const queryClient = useQueryClient();
  const [messageApi, messageContext] = message.useMessage();
  const refreshMutation = useMutation({
    mutationFn: () => refreshOrbit(windowDays, ctx.satelliteId),
    onSuccess: (data) => {
      queryClient.setQueryData(["orbit", "overview", windowDays, ctx.satelliteId ?? ""], data);
      void queryClient.invalidateQueries({ queryKey: ["orbit"] });
      void queryClient.invalidateQueries({ queryKey: ["platform"] });
      messageApi.success(`已更新：${data.generated_at_utc ?? data.as_of_utc ?? ""}`);
    },
    onError: (error: { title?: string; detail?: string }) => {
      messageApi.error(error?.detail || error?.title || "刷新失败，请稍后重试");
    },
  });

  // 切换卫星时一次写完 URL（satellite_id + 移除 event_id）：同一个 tick 里连续两次
  // setSearchParams 时第二次会用旧参数覆盖第一次，导致切换无效
  const selectSatellite = (value: string | null) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set("satellite_id", value);
        else next.delete("satellite_id");
        next.delete("event_id");
        return next;
      },
      { replace: true },
    );
  };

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
  const selectedOption = overview?.satellites?.find((s) => s.satellite_id === selectedSatelliteId);
  // 选中主星（01A/01B）时事件表跟随该主星；选中 LEO 参考星时显示全部主星事件
  const conjunctionSatelliteId =
    selectedOption?.role === "primary" ? selectedOption.satellite_id : undefined;
  const conjQuery = useOrbitConjunctions(windowDays, conjunctionSatelliteId);
  const conjItems = conjQuery.data?.items ?? [];
  // 同一接近目标在窗口内可能多次接近：Top 5 按目标合并，取窗口内距离最近的一次
  const topEvents = useMemo(() => {
    const best = new Map<number, ConjunctionEvent>();
    for (const ev of conjItems) {
      const key = ev.secondary.norad_id;
      const prev = best.get(key);
      if (!prev || ev.miss_distance_km < prev.miss_distance_km) best.set(key, ev);
    }
    return Array.from(best.values())
      .sort((a, b) => a.miss_distance_km - b.miss_distance_km)
      .slice(0, 5);
  }, [conjItems]);
  const searchSuffix = searchParams.toString() ? `?${searchParams.toString()}` : "";

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="轨道预警总览"
        subtitle="空间天气监测 · 交会接近预警（含残骸/火箭体与高偏心目标编目 · TCA 距离初筛）· 选中卫星轨道高度曲线"
        asOfUtc={overview?.as_of_utc}
        actions={
          <>
            {messageContext}
            <DemoBadge />
            <Select
              allowClear={false}
              placeholder="选择卫星"
              style={{ minWidth: 250 }}
              options={satelliteOptions}
              value={selectedSatelliteId}
              onChange={(value) => selectSatellite(value ?? null)}
              aria-label="选择卫星"
            />
            <Button
              type="primary"
              loading={refreshMutation.isPending || overviewQuery.isFetching}
              onClick={() => refreshMutation.mutate()}
            >
              刷新数据
            </Button>
            <TimeRangePicker presets={RANGE_PRESETS} />
          </>
        }
      />
      <OrbitNav />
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
                gridTemplateColumns: "repeat(auto-fit, minmax(460px, 1fr))",
                alignItems: "start",
              }}
            >
              <SpaceWeatherPanel panel={data.space_weather} />
              <div style={{ display: "grid", gap: 16 }}>
                <SectionCard
                  title="选中卫星轨道高度曲线（历史实测 + 未来外推）"
                >
                  <TimeSeriesChart spec={data.decay_chart} />
                  <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 8 }}>
                    {data.decay_chart.subtitle ?? ""}
                  </div>
                </SectionCard>
                <SectionCard
                  title="最近接近目标 Top 5（每个目标取最近一次）"
                  extra={
                    <Link to={`/m/orbit/conjunctions${searchSuffix}`} style={{ fontSize: 12 }}>
                      查看全部交会预警 →
                    </Link>
                  }
                >
                  <QueryState
                    query={conjQuery}
                    isEmpty={(d) => (d.items ?? []).length === 0}
                    emptyText={
                      conjunctionSatelliteId ? "该主星在当前时间窗内无接近事件" : "当前时间窗内无接近事件"
                    }
                  >
                    {() => <ConjunctionTable events={topEvents} onSelect={setEventId} compact />}
                  </QueryState>
                  <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 8 }}>
                    点击行查看事件详情与简报。同一接近目标在不同 TCA 会重复出现，本表按目标合并取窗口内最近一次；
                    全部逐次事件见“交会预警”。结果为公开 TLE/SGP4 距离初筛，不是碰撞概率预警；Pc 演示值为假设协方差下的
                    NASA CARA Foster 2D 结果，不可作为避碰决策依据。
                  </div>
                </SectionCard>
                <SectionCard title="3D 空间态势">
                  <div style={{ fontSize: 12, color: "var(--text-secondary)", marginBottom: 8 }}>
                    真实地球模型 + 主星闭合轨道 + 接近目标/残骸在 TCA 时刻的位置与一个周期轨道（TEME 惯性系，SGP4 外推）。
                  </div>
                  <Link to={`/m/orbit/globe${searchSuffix}`}>打开 3D 空间态势 →</Link>
                </SectionCard>
              </div>
            </div>
          </>
        )}
      </QueryState>
      <EventDrawer eventId={eventId} query={detailQuery} onClose={() => setEventId(null)} />
    </div>
  );
}
