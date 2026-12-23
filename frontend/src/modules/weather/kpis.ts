import type { KpiItem, Severity } from "@/platform/api/types";
import type { ChartSpec, StationWeather } from "./api";

const SEVERITY_RANK: Record<Severity, number> = {
  info: 0,
  watch: 1,
  warning: 2,
  critical: 3,
};

/** 按图表阈值（来自后端配置）计算某个值的级别。 */
export function severityFromThresholds(
  value: number | null | undefined,
  spec: ChartSpec | undefined,
): Severity {
  if (value === null || value === undefined || !spec) return "info";
  let result: Severity = "info";
  for (const threshold of spec.thresholds ?? []) {
    if (value >= threshold.value && SEVERITY_RANK[threshold.severity] > SEVERITY_RANK[result]) {
      result = threshold.severity;
    }
  }
  return result;
}

/** 把全局 KPI 中“全站最大值”的四张卡替换为当前选中站点的数据。 */
export function buildStationKpis(
  base: KpiItem[],
  station: StationWeather | undefined,
  rainSpec: ChartSpec | undefined,
  gustSpec: ChartSpec | undefined,
): KpiItem[] {
  if (!station) return base;
  return base.map((item) => {
    let value: number | null | undefined;
    let severity: Severity | undefined;
    switch (item.key) {
      case "max_wind_gust":
        value = station.wind_gust_ms;
        severity = station.gust_severity;
        break;
      case "max_precip_rate":
        value = station.precip_rate_mm_h;
        severity = station.rain_severity;
        break;
      case "forecast_max_gust":
        value = station.forecast_max_gust_ms;
        severity = severityFromThresholds(station.forecast_max_gust_ms, gustSpec);
        break;
      case "forecast_max_rain":
        value = station.forecast_max_rain_mm_h;
        severity = severityFromThresholds(station.forecast_max_rain_mm_h, rainSpec);
        break;
      default:
        return item;
    }
    const hint =
      typeof item.hint === "string"
        ? item.hint.replace(/^[^·]*站(?= ·)/, `${station.name}站`)
        : item.hint;
    return { ...item, value: value ?? null, severity, hint };
  });
}
