import type { TimeRangePreset } from "@/platform/ui";

export const PRESETS: TimeRangePreset[] = [
  { label: "1d", hours: 24 },
  { label: "3d", hours: 72 },
  { label: "5d", hours: 120 },
  { label: "7d", hours: 168 },
  { label: "14d", hours: 336 },
];

export const MIN_WINDOW_DAYS = 1;
export const MAX_WINDOW_DAYS = 14;

/** 由 URL 时间窗时长换算预测窗口天数（1–14，非预设时长取最近整数天）。 */
export function windowDaysFromContext(startUtc?: string, endUtc?: string): number {
  if (!startUtc || !endUtc) return 7;
  const ms = Date.parse(endUtc) - Date.parse(startUtc);
  if (!Number.isFinite(ms) || ms <= 0) return 7;
  const hours = ms / 3_600_000;
  const days = Math.round(hours / 24);
  return Math.min(MAX_WINDOW_DAYS, Math.max(MIN_WINDOW_DAYS, days));
}

export const OBJECT_TYPE_LABELS: Record<string, string> = {
  PAYLOAD: "卫星",
  DEBRIS: "残骸",
  "ROCKET BODY": "火箭残骸",
  UNKNOWN: "未知目标",
  TBA: "待确认目标",
};

export function objectTypeLabel(value: string | null | undefined): string {
  if (!value) return "—";
  return OBJECT_TYPE_LABELS[value.toUpperCase()] ?? value;
}

export function isDebrisLike(value: string | null | undefined): boolean {
  const v = (value ?? "").toUpperCase();
  return v === "DEBRIS" || v === "ROCKET BODY";
}

export const GP_SOURCE_LABELS: Record<string, string> = {
  "space-track": "Space-Track GP",
  "space-track-stale": "Space-Track GP（旧缓存）",
  celestrak: "CelesTrak GP",
  tle_file: "本地 TLE 文件",
};

export function gpSourceLabel(value: string | null | undefined): string {
  if (!value) return "—";
  return GP_SOURCE_LABELS[value] ?? value;
}

export function numText(value: number | null | undefined, digits: number): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
}

export function pcText(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  if (value === 0) return "≈0";
  return value.toExponential(2);
}

export function levelLabel(level: string | null | undefined): string {
  switch (level) {
    case "red":
      return "严重";
    case "orange":
      return "警告";
    case "yellow":
      return "关注";
    case "blue":
      return "监测";
    default:
      return "—";
  }
}
