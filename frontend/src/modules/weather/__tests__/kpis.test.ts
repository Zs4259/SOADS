import { describe, expect, it } from "vitest";
import type { KpiItem } from "@/platform/api/types";
import type { ChartSpec, StationWeather } from "../api";
import { buildStationKpis, severityFromThresholds } from "../kpis";

const STATION = {
  station_id: "st-hn",
  name: "海南",
  lat_deg: 20.06,
  lon_deg: 110.32,
  wind_gust_ms: 11.7,
  precip_rate_mm_h: 0.12,
  gust_severity: "watch",
  rain_severity: "info",
  forecast_max_gust_ms: 12.5,
  forecast_max_rain_mm_h: 1.2,
} as StationWeather;

const BASE_KPIS: KpiItem[] = [
  {
    key: "max_wind_gust",
    label: "最大阵风（实况）",
    value: 99,
    unit: "m/s",
    severity: "critical",
    hint: "喀什站 · 关注≥10 / 警告≥17 m/s",
  },
  {
    key: "max_precip_rate",
    label: "最大降雨率（实况）",
    value: 88,
    unit: "mm/h",
    severity: "critical",
    hint: "喀什站 · 关注≥2.5 / 警告≥10 mm/h",
  },
  {
    key: "forecast_max_gust",
    label: "24h 最大阵风（预报）",
    value: 77,
    unit: "m/s",
    severity: "critical",
    hint: "喀什站 · 24h 预报",
  },
  {
    key: "forecast_max_rain",
    label: "24h 最大降雨（预报）",
    value: 66,
    unit: "mm/h",
    severity: "critical",
    hint: "喀什站 · 24h 预报",
  },
  {
    key: "affected_stations",
    label: "受影响站点（≥关注）",
    value: 1,
    unit: "个",
    severity: "watch",
    hint: "共 4 站，阈值见 config/modules/weather.yaml",
  },
];

const GUST_SPEC = {
  thresholds: [
    { value: 10, label: "关注", severity: "watch" },
    { value: 17, label: "警告", severity: "warning" },
    { value: 25, label: "严重", severity: "critical" },
  ],
} as ChartSpec;

const RAIN_SPEC = {
  thresholds: [
    { value: 2.5, label: "关注", severity: "watch" },
    { value: 10, label: "警告", severity: "warning" },
    { value: 25, label: "严重", severity: "critical" },
  ],
} as ChartSpec;

describe("天气 KPI 随选中站点切换", () => {
  it("四张最大值卡片改用选中站点数据并替换站点名", () => {
    const kpis = buildStationKpis(BASE_KPIS, STATION, RAIN_SPEC, GUST_SPEC);
    const byKey = new Map(kpis.map((item) => [item.key, item]));

    expect(byKey.get("max_wind_gust")).toMatchObject({
      value: 11.7,
      severity: "watch",
      hint: "海南站 · 关注≥10 / 警告≥17 m/s",
    });
    expect(byKey.get("max_precip_rate")).toMatchObject({ value: 0.12, severity: "info" });
    expect(byKey.get("forecast_max_gust")).toMatchObject({
      value: 12.5,
      severity: "watch",
      hint: "海南站 · 24h 预报",
    });
    expect(byKey.get("forecast_max_rain")).toMatchObject({ value: 1.2, severity: "info" });
    expect(byKey.get("affected_stations")?.value).toBe(1);
  });

  it("按阈值计算级别", () => {
    expect(severityFromThresholds(9, GUST_SPEC)).toBe("info");
    expect(severityFromThresholds(10, GUST_SPEC)).toBe("watch");
    expect(severityFromThresholds(18, GUST_SPEC)).toBe("warning");
    expect(severityFromThresholds(30, GUST_SPEC)).toBe("critical");
    expect(severityFromThresholds(null, GUST_SPEC)).toBe("info");
  });
});
