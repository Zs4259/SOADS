import { describe, expect, it } from "vitest";
import type { ChartSpec } from "../api";
import { resolveTrendWindow, windowChartSpec } from "../trend";

const NOW = Date.UTC(2026, 11, 23, 10, 0, 0);

function iso(hoursFromNow: number): string {
  return new Date(NOW + hoursFromNow * 3_600_000).toISOString();
}

const SPEC = {
  chart_id: "weather.rain_rate",
  title: "未来72小时降雨率预报",
  subtitle: "海南（st-hn） · 72h 预报（open_meteo）",
  y_axis: { label: "降雨率", unit: "mm/h" },
  series: [
    {
      id: "rain_rate",
      label: "降雨率",
      type: "line",
      points: Array.from({ length: 72 }, (_, index) => ({
        time_utc: iso(index + 1),
        value: index === 30 ? 12 : index === 5 ? 3 : 0,
      })),
    },
  ],
  thresholds: [
    { value: 2.5, label: "关注", severity: "watch" },
    { value: 10, label: "警告", severity: "warning" },
  ],
  annotations: [],
} as unknown as ChartSpec;

describe("趋势时间窗 24/48/72h", () => {
  it("从 URL 读取合法时间窗，否则默认未来 24h", () => {
    expect(resolveTrendWindow(undefined, undefined, NOW)).toMatchObject({
      hours: 24,
      startMs: NOW,
      fromContext: false,
    });
    const start = new Date(NOW).toISOString();
    const end = new Date(NOW + 72 * 3_600_000).toISOString();
    expect(resolveTrendWindow(start, end, NOW)).toMatchObject({
      hours: 72,
      startMs: NOW,
      endMs: NOW + 72 * 3_600_000,
      fromContext: true,
    });
    expect(resolveTrendWindow(start, new Date(NOW + 5 * 3_600_000).toISOString(), NOW).hours).toBe(24);
  });

  it("已过期的时间窗自动回退到当前时刻起的同长度未来窗口", () => {
    const staleStart = new Date(NOW - 48 * 3_600_000).toISOString();
    const staleEnd = new Date(NOW - 24 * 3_600_000).toISOString();
    expect(resolveTrendWindow(staleStart, staleEnd, NOW)).toMatchObject({
      hours: 24,
      startMs: NOW,
      endMs: NOW + 24 * 3_600_000,
      fromContext: false,
    });
    const stale72 = new Date(NOW - 72 * 3_600_000).toISOString();
    expect(resolveTrendWindow(stale72, new Date(NOW).toISOString(), NOW)).toMatchObject({
      hours: 72,
      startMs: NOW,
      endMs: NOW + 72 * 3_600_000,
      fromContext: false,
    });
  });

  it("按窗口裁剪序列并重算标题、副标题与峰值标注", () => {
    const start = NOW;
    const spec24 = windowChartSpec(SPEC, start, start + 24 * 3_600_000, 24);
    expect(spec24.series?.[0]?.points).toHaveLength(24);
    expect(spec24.title).toBe("未来24小时降雨率预报");
    expect(spec24.subtitle).toContain("24h 预报");
    expect(spec24.annotations?.[0]).toMatchObject({ label: "峰值 3.0", severity: "watch" });

    const spec72 = windowChartSpec(SPEC, start, start + 72 * 3_600_000, 72);
    expect(spec72.series?.[0]?.points).toHaveLength(72);
    expect(spec72.title).toBe("未来72小时降雨率预报");
    expect(spec72.annotations?.[0]).toMatchObject({ label: "峰值 12.0", severity: "warning" });
  });
});
