import type { ChartSpec } from "./api";
import { severityFromThresholds } from "./kpis";
import { utcEpochMs } from "@/platform/utils/time";

export const TREND_WINDOWS = [24, 48, 72] as const;
export type TrendHours = (typeof TREND_WINDOWS)[number];

export interface TrendWindow {
  startMs: number;
  endMs: number;
  hours: TrendHours;
  fromContext: boolean;
}

function isTrendHours(value: number): value is TrendHours {
  return (TREND_WINDOWS as readonly number[]).includes(value);
}

/** 趋势时间窗：优先读取 URL 的 start_utc/end_utc；已过期的窗口回退为当前时刻起的同长度窗口。 */
export function resolveTrendWindow(
  startUtc: string | undefined,
  endUtc: string | undefined,
  nowMs: number,
): TrendWindow {
  const start = utcEpochMs(startUtc);
  const end = utcEpochMs(endUtc);
  if (start !== null && end !== null && end > start) {
    const hours = Math.round((end - start) / 3_600_000);
    if (isTrendHours(hours)) {
      if (end > nowMs) return { startMs: start, endMs: end, hours, fromContext: true };
      return {
        startMs: nowMs,
        endMs: nowMs + hours * 3_600_000,
        hours,
        fromContext: false,
      };
    }
  }
  return { startMs: nowMs, endMs: nowMs + 24 * 3_600_000, hours: 24, fromContext: false };
}

/** 把后端返回的 72h 序列裁剪到所选未来时间窗，并重算峰值标注与标题。 */
export function windowChartSpec(
  spec: ChartSpec,
  startMs: number,
  endMs: number,
  hours: number,
): ChartSpec {
  const series = (spec.series ?? []).map((item) => ({
    ...item,
    points: (item.points ?? []).filter((point) => {
      const time = utcEpochMs(point.time_utc);
      return time !== null && time >= startMs && time <= endMs;
    }),
  }));
  let peakValue: number | null = null;
  let peakTime: string | null = null;
  for (const item of series) {
    for (const point of item.points) {
      if (typeof point.value !== "number") continue;
      if (peakValue === null || point.value > peakValue) {
        peakValue = point.value;
        peakTime = point.time_utc;
      }
    }
  }
  const annotations =
    peakValue !== null && peakTime !== null
      ? [
          {
            time_utc: peakTime,
            label: `峰值 ${peakValue.toFixed(1)}`,
            severity: severityFromThresholds(peakValue, spec),
          },
        ]
      : [];
  return {
    ...spec,
    title: spec.title.replace(/^未来\d+小时/, `未来${hours}小时`),
    subtitle: spec.subtitle ? spec.subtitle.replace(/\d+h 预报/, `${hours}h 预报`) : spec.subtitle,
    series,
    annotations,
  };
}
