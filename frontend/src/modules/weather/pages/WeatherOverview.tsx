import { useEffect, useMemo, useRef, useState } from "react";
import { Button, InputNumber, Segmented, Select } from "antd";
import type { ColumnsType } from "antd/es/table";
import { ReloadOutlined } from "@ant-design/icons";
import { useQueryClient } from "@tanstack/react-query";
import {
  AlertList,
  DataTable,
  InfoBanner,
  KpiRow,
  PageHeader,
  QueryState,
  SectionCard,
  SeverityBadge,
  UtcTime,
} from "@/platform/ui";
import { TimeSeriesChart } from "@/platform/charts";
import { usePatchContext, usePlatformContext } from "@/platform/context";
import { nowUtc, toIsoZ } from "@/platform/utils/time";
import { useAlerts } from "@/platform/api/hooks";
import {
  useRadarFrames,
  useRefreshWeather,
  useWeatherOverview,
  useWeatherSeries,
  type WeatherMetric,
} from "../api";
import type { StationWeather } from "../api";
import { RadarMap } from "../components/RadarMap";
import { WeatherNav } from "../components/WeatherNav";
import { buildStationKpis } from "../kpis";
import { resolveTrendWindow, TREND_WINDOWS, windowChartSpec } from "../trend";

type AntennaStatusRow = NonNullable<StationWeather["antenna_status"]>[number];

const METRIC_OPTIONS: { label: string; value: WeatherMetric }[] = [
  { label: "降雨率 mm/h", value: "rain_rate" },
  { label: "阵风 m/s", value: "wind_gust" },
  { label: "Ka 雨衰 dB", value: "rain_fade" },
];

function num(value: number | null | undefined, digits: number): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
}

export default function WeatherOverview() {
  const ctx = usePlatformContext();
  const patch = usePatchContext();
  const overviewQuery = useWeatherOverview();
  const framesQuery = useRadarFrames();
  const alertsQuery = useAlerts({ module_id: "weather" });
  const queryClient = useQueryClient();
  const refreshWeather = useRefreshWeather();
  const [refreshError, setRefreshError] = useState<string | null>(null);
  const [metric, setMetric] = useState<WeatherMetric>("rain_rate");
  const [fadeAntennaId, setFadeAntennaId] = useState<string | undefined>(undefined);
  const [fadeElevation, setFadeElevation] = useState<number>(30);
  const fadeStationRef = useRef<string | null>(null);

  const handleRefresh = () => {
    setRefreshError(null);
    refreshWeather.mutate(undefined, {
      onSuccess: async () => {
        await queryClient.invalidateQueries();
      },
      onError: (error) => {
        setRefreshError(error instanceof Error ? error.message : "补数据失败，请稍后重试");
      },
    });
  };

  const stations = overviewQuery.data?.stations ?? [];
  const selected =
    stations.find((s) => s.station_id === ctx.stationId) ?? stations[0] ?? undefined;
  const selectedId = selected?.station_id;
  const fadeAntennas = useMemo(
    () =>
      (selected?.antenna_status ?? []).filter((antenna) => {
        const mode = (antenna.band_mode ?? "").toUpperCase();
        return mode === "KA" || mode === "KAS";
      }),
    [selected],
  );
  useEffect(() => {
    if (!selected) return;
    const isNewStation = fadeStationRef.current !== selected.station_id;
    const currentExists =
      Boolean(fadeAntennaId) && fadeAntennas.some((a) => a.antenna_id === fadeAntennaId);
    if (!isNewStation && currentExists) return;
    if (isNewStation) {
      fadeStationRef.current = selected.station_id;
      setFadeElevation(selected.rain_fade_elevation_deg ?? 30);
    }
    const preferred = selected.rain_fade_antenna_id ?? undefined;
    const preferredAvailable =
      preferred && fadeAntennas.some((a) => a.antenna_id === preferred) ? preferred : undefined;
    const firstEnabled = fadeAntennas.find((a) => a.enabled !== false);
    setFadeAntennaId(
      preferredAvailable ?? firstEnabled?.antenna_id ?? fadeAntennas[0]?.antenna_id,
    );
  }, [selected, fadeAntennas, fadeAntennaId]);
  const fadeAntennaOptions = useMemo(
    () =>
      fadeAntennas.map((a) => ({
        value: a.antenna_id,
        label: `${a.name ?? a.antenna_id}${a.enabled === false ? "（停用）" : ""} · ${
          a.band_mode ?? "—"
        } · ${a.ka_frequency_ghz ?? "—"} GHz · ${a.ka_polarization ?? "—"}`,
      })),
    [fadeAntennas],
  );
  const selectedFadeAntennaId =
    fadeAntennaId && fadeAntennas.some((a) => a.antenna_id === fadeAntennaId)
      ? fadeAntennaId
      : undefined;
  const rainSeriesQuery = useWeatherSeries(selectedId, "rain_rate");
  const gustSeriesQuery = useWeatherSeries(selectedId, "wind_gust");
  const fadeSeriesQuery = useWeatherSeries(selectedId, "rain_fade", metric === "rain_fade", {
    antennaId: selectedFadeAntennaId,
    elevationDeg: fadeElevation,
  });
  const seriesQuery =
    metric === "rain_rate" ? rainSeriesQuery : metric === "wind_gust" ? gustSeriesQuery : fadeSeriesQuery;
  const trendWindow = resolveTrendWindow(ctx.startUtc, ctx.endUtc, nowUtc().valueOf());
  const applyTrendWindow = (hours: number) => {
    const start = nowUtc();
    patch({ start_utc: toIsoZ(start), end_utc: toIsoZ(start.add(hours, "hour")) });
  };
  useEffect(() => {
    if (!trendWindow.fromContext) applyTrendWindow(trendWindow.hours);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trendWindow.fromContext, trendWindow.hours]);
  const windowedSeries = useMemo(() => {
    const spec = seriesQuery.data;
    if (!spec) return undefined;
    return windowChartSpec(spec, trendWindow.startMs, trendWindow.endMs, trendWindow.hours);
  }, [seriesQuery.data, metric, trendWindow.startMs, trendWindow.endMs, trendWindow.hours]);
  const fadeWindowValues = useMemo(() => {
    if (metric !== "rain_fade") return [];
    return (windowedSeries?.series ?? [])
      .flatMap((item) => item.points ?? [])
      .map((point) => point.value)
      .filter((value): value is number => typeof value === "number");
  }, [metric, windowedSeries]);
  const fadeAllZero =
    metric === "rain_fade" &&
    fadeWindowValues.length > 0 &&
    fadeWindowValues.every((value) => value <= 0);
  const stationKpis = useMemo(
    () =>
      buildStationKpis(
        overviewQuery.data?.kpis ?? [],
        selected,
        rainSeriesQuery.data,
        gustSeriesQuery.data,
      ),
    [overviewQuery.data?.kpis, selected, rainSeriesQuery.data, gustSeriesQuery.data],
  );

  const stationOptions = useMemo(
    () =>
      stations.map((s) => ({
        value: s.station_id,
        label: `${s.name}（${s.station_id}）`,
      })),
    [stations],
  );

  const columns: ColumnsType<StationWeather> = [
    {
      title: "站点",
      key: "station",
      render: (_, s) => (
        <span>
          <strong>{s.name}</strong>{" "}
          <span style={{ color: "var(--text-muted)", fontSize: 12 }}>{s.station_id}</span>
        </span>
      ),
    },
    {
      title: "天线",
      key: "antennas",
      render: (_, s) => `${s.antennas?.ka ?? 0} Ka / ${s.antennas?.s ?? 0} S`,
    },
    {
      title: "实况降雨 mm/h",
      dataIndex: "precip_rate_mm_h",
      key: "precip_rate_mm_h",
      align: "right",
      render: (v: number | null) => num(v, 1),
    },
    {
      title: "实况阵风 m/s",
      dataIndex: "wind_gust_ms",
      key: "wind_gust_ms",
      align: "right",
      render: (v: number | null) => num(v, 1),
    },
    {
      title: "24h 最大降雨 mm/h",
      dataIndex: "forecast_max_rain_mm_h",
      key: "forecast_max_rain_mm_h",
      align: "right",
      render: (v: number | null) => num(v, 1),
    },
    {
      title: "24h 最大阵风 m/s",
      dataIndex: "forecast_max_gust_ms",
      key: "forecast_max_gust_ms",
      align: "right",
      render: (v: number | null) => num(v, 1),
    },
    {
      title: "风险级别",
      key: "severity",
      width: 96,
      render: (_, s) => <SeverityBadge severity={s.severity} />,
    },
    {
      title: "站址 / 天线状态",
      key: "facility_status",
      render: (_, s) => (
        <span>
          {s.station_enabled ? "站启用" : "站停用"}
          {s.station_outage_now ? " · 维护中" : ""}
          {" · "}
          {s.antennas_enabled ?? 0}/{s.antennas_total ?? s.antennas?.total ?? 0} 天线启用
          {(s.antenna_status ?? []).some((a) => a.unavailable_now) ? " · 有天线维护" : ""}
        </span>
      ),
    },
    {
      title: "24h 最大雨衰 dB",
      dataIndex: "rain_fade_max_24h_db",
      key: "rain_fade_max_24h_db",
      align: "right",
      render: (v: number | null) => num(v, 1),
    },
    {
      title: "Ka 余量 dB",
      dataIndex: "rain_fade_remaining_margin_db",
      key: "rain_fade_remaining_margin_db",
      align: "right",
      render: (v: number | null) => num(v, 1),
    },
    {
      title: "实况来源",
      key: "source",
      render: (_, s) => s.source_name ?? "—",
    },
  ];

  const antennaColumns: ColumnsType<AntennaStatusRow> = [
    {
      title: "天线",
      key: "antenna",
      render: (_, a) => `${a.name ?? a.antenna_id}（${a.band_mode ?? "—"}）`,
    },
    {
      title: "状态",
      key: "antenna_status",
      render: (_, a) => (!a.enabled ? "停用" : a.unavailable_now ? "维护中" : "启用"),
    },
    {
      title: "Ka 频率 GHz",
      dataIndex: "ka_frequency_ghz",
      key: "ka_frequency_ghz",
      align: "right",
      render: (v: number | null | undefined) => num(v, 1),
    },
    {
      title: "极化",
      dataIndex: "ka_polarization",
      key: "ka_polarization",
      render: (v: string | null | undefined) => v ?? "—",
    },
    {
      title: "晴空余量 dB",
      dataIndex: "clear_sky_margin_db",
      key: "clear_sky_margin_db",
      align: "right",
      render: (v: number | null | undefined) => num(v, 1),
    },
    {
      title: "维护记录",
      dataIndex: "maintenance_count",
      key: "maintenance_count",
      align: "right",
    },
  ];

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="气象态势监测"
        subtitle="多站降雨 / 阵风 / Ka 雨衰监测与分级告警（站点/天线来自调度中心；实况/预报来自 Open-Meteo；雷达 RainViewer）"
        asOfUtc={overviewQuery.data?.as_of_utc}
        actions={
          <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
            <Button
              icon={<ReloadOutlined />}
              loading={refreshWeather.isPending}
              disabled={overviewQuery.data?.demo_mode}
              onClick={handleRefresh}
              title={
                overviewQuery.data?.demo_mode
                  ? "演示模式使用内置示例数据，不抓取上游"
                  : "忽略缓存，重新抓取 Open-Meteo 实况与 72h 预报"
              }
            >
              {refreshWeather.isPending ? "补数据中…" : "补数据"}
            </Button>
            <Select
              allowClear
              placeholder="选择站点"
              style={{ minWidth: 190 }}
              options={stationOptions}
              value={ctx.stationId}
              onChange={(value) => patch({ station_id: value ?? null })}
              aria-label="选择站点"
            />
          </div>
        }
      />
      <WeatherNav />
      {overviewQuery.data?.demo_mode ? (
        <InfoBanner type="info">
          示例数据：演示模式（SATOPS_DEMO_MODE=1），非真实观测或预报；雷达与在线底图不加载。
        </InfoBanner>
      ) : null}
      {overviewQuery.data?.stale ? (
        <InfoBanner type="warning">
          当前显示的是上次抓取结果（已陈旧）；上游暂不可用时保留历史结果。
        </InfoBanner>
      ) : null}
      {overviewQuery.data?.degraded ? (
        <InfoBanner type="warning" message={overviewQuery.data?.notes ?? "部分气象数据缺失（空值显示为 —）"} />
      ) : null}
      {refreshError ? <InfoBanner type="error" message={`补数据失败：${refreshError}`} /> : null}
      {overviewQuery.data && !overviewQuery.data.demo_mode && !overviewQuery.data.degraded && overviewQuery.data.notes ? (
        <InfoBanner type="warning" message={overviewQuery.data.notes} />
      ) : null}
      <QueryState query={overviewQuery} isEmpty={(d) => (d.stations ?? []).length === 0} emptyText="暂无站点气象数据">
        {(data) => (
          <>
            <KpiRow items={stationKpis} />
            <div
              style={{
                display: "grid",
                gap: 16,
                gridTemplateColumns: "repeat(auto-fit, minmax(420px, 1fr))",
              }}
            >
              <SectionCard
                title="站点与雷达地图"
                extra={
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                    {framesQuery.data?.available
                      ? "RainViewer 雷达 · Esri 底图（经后端代理）"
                      : framesQuery.data?.note ?? "雷达加载中…"}
                  </span>
                }
              >
                <RadarMap
                  markers={data.map.markers ?? []}
                  frames={framesQuery.data}
                  selectedId={selectedId}
                  onSelect={(id) => patch({ station_id: id })}
                  onTileError={() => {
                    // RainViewer 帧约每 10 分钟轮换一次；旧帧过期返回 404 时刷新帧列表并回到最新帧
                    void framesQuery.refetch();
                  }}
                  height={380}
                />
                <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 8 }}>
                  点击圆点或拖动地图查看；雷达帧为实况回波（RainViewer），仅作态势参考，不是 mm/h 真值。
                </div>
              </SectionCard>
              <SectionCard title="当前告警" extra={<span style={{ fontSize: 12, color: "var(--text-muted)" }}>按级别排序</span>}>
                <QueryState
                  query={alertsQuery}
                  isEmpty={(d) => d.items.length === 0}
                  emptyText="当前无气象告警"
                >
                  {(alerts) => <AlertList alerts={alerts.items} />}
                </QueryState>
              </SectionCard>
            </div>
            <SectionCard
              title="站点实况与 24h 预报峰值"
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  点击行选中站点 · 实况 {data.sources?.[0]?.name ?? "—"}
                </span>
              }
            >
              <DataTable<StationWeather>
                rowKey="station_id"
                columns={columns}
                dataSource={data.stations ?? []}
                emptyText="暂无站点气象数据"
                onRow={(record) => ({
                  onClick: () => patch({ station_id: record.station_id }),
                  style: {
                    cursor: "pointer",
                    background:
                      record.station_id === selectedId ? "var(--bg-elevated)" : undefined,
                  },
                })}
              />
            </SectionCard>
            <SectionCard
              title="站址与天线状态"
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  {selected ? `${selected.name}（${selected.station_id}）` : "—"}
                </span>
              }
            >
              {selected ? (
                <div style={{ display: "grid", gap: 12 }}>
                  <div
                    style={{
                      display: "flex",
                      flexWrap: "wrap",
                      gap: "8px 18px",
                      fontSize: 12,
                      color: "var(--text-secondary)",
                    }}
                  >
                    <span>
                      站址：{selected.lat_deg.toFixed(4)}, {selected.lon_deg.toFixed(4)}
                    </span>
                    <span>海拔：{selected.alt_m ?? "—"} m</span>
                    <span>
                      站址状态：{selected.station_enabled ? "启用" : "停用"}
                      {selected.station_outage_now ? "（维护中）" : ""}
                      {selected.station_outage_count ? ` · 维护记录 ${selected.station_outage_count}` : ""}
                    </span>
                    <span>
                      天线：{selected.antennas_enabled ?? 0}/
                      {selected.antennas_total ?? selected.antennas?.total ?? 0} 启用（Ka{" "}
                      {selected.antennas?.ka ?? 0} / S {selected.antennas?.s ?? 0}，含停用）
                    </span>
                    {selected.rain_fade_max_24h_db !== null &&
                    selected.rain_fade_max_24h_db !== undefined ? (
                      <span>
                        24h 最大 Ka 雨衰：{num(selected.rain_fade_max_24h_db, 1)} dB（
                        {selected.rain_fade_frequency_ghz ?? "—"} GHz，余量
                        {num(selected.rain_fade_remaining_margin_db, 1)} dB）
                      </span>
                    ) : null}
                  </div>
                  <DataTable<AntennaStatusRow>
                    rowKey="antenna_id"
                    columns={antennaColumns}
                    dataSource={selected.antenna_status ?? []}
                    emptyText="暂无天线数据"
                  />
                </div>
              ) : (
                <span style={{ color: "var(--text-muted)" }}>—</span>
              )}
            </SectionCard>
            <SectionCard
              title="趋势"
              extra={
                <div style={{ display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                    {selected ? `${selected.name}（${selected.station_id}）` : "—"}
                    {selected?.forecast_max_gust_at_utc ? (
                      <>
                        {" · 阵风峰值 "}
                        <UtcTime value={selected.forecast_max_gust_at_utc} />
                      </>
                    ) : null}
                  </span>
                  <Segmented
                    options={TREND_WINDOWS.map((hours) => ({ label: `${hours}h`, value: hours }))}
                    value={trendWindow.hours}
                    onChange={(value) => applyTrendWindow(Number(value))}
                    aria-label="趋势时间窗"
                  />
                  <Segmented
                    options={METRIC_OPTIONS}
                    value={metric}
                    onChange={(v) => setMetric(v as WeatherMetric)}
                  />
                </div>
              }
            >
              {metric === "rain_fade" ? (
                <div
                  style={{
                    display: "flex",
                    gap: 8,
                    alignItems: "center",
                    flexWrap: "wrap",
                    marginBottom: 12,
                  }}
                >
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>雨衰重算</span>
                  <Select
                    size="small"
                    style={{ minWidth: 280 }}
                    value={selectedFadeAntennaId}
                    options={fadeAntennaOptions}
                    placeholder="选择 Ka/KAS 天线"
                    onChange={(value) => setFadeAntennaId(value)}
                    aria-label="雨衰天线"
                  />
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>仰角</span>
                  <InputNumber
                    size="small"
                    min={5}
                    max={90}
                    step={1}
                    value={fadeElevation}
                    onChange={(value) => {
                      if (typeof value === "number" && Number.isFinite(value)) {
                        setFadeElevation(Math.min(90, Math.max(5, value)));
                      }
                    }}
                    style={{ width: 88 }}
                    aria-label="雨衰仰角"
                  />
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>°</span>
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                    仅可选 KA/KAS 天线；极化、频率与余量取自调度中心
                  </span>
                </div>
              ) : null}
              {fadeAllZero ? (
                <div style={{ marginBottom: 12 }}>
                  <InfoBanner
                    type="info"
                    message="所选时段 Ka 雨衰均为 0 dB：按当前模型，站点上方没有有效液态降雨（0°C 层低于站址时按 0 处理，降水可能为雪/冰相态），或预报降雨率为 0；曲线为 0 基线，不是数据缺失。"
                  />
                </div>
              ) : null}
              <QueryState
                query={seriesQuery}
                isEmpty={(d) =>
                  (windowedSeries?.series ?? d.series ?? []).every(
                    (s) => (s.points ?? []).length === 0,
                  )
                }
                emptyText="暂无趋势数据"
              >
                {(spec) => <TimeSeriesChart spec={windowedSeries ?? spec} />}
              </QueryState>
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 8 }}>
                降雨率/阵风/Ka 雨衰均为未来 24~72 小时逐小时趋势（Open-Meteo 预报；趋势区可切换
                24/48/72h 时间窗）。Ka 雨衰采用 ITU-R P.838/P.618 简化模型，按所选 KA/KAS
                天线的频率、极化、晴空余量与速率档重算，仰角可输入；24h 峰值表与告警仍按默认最坏天线和配置仰角。
              </div>
            </SectionCard>
          </>
        )}
      </QueryState>
    </div>
  );
}
