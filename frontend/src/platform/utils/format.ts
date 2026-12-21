export const EMPTY_TEXT = "—";

export type SeverityLevel = "info" | "watch" | "warning" | "critical";

export const SEVERITY_LEVELS: SeverityLevel[] = ["critical", "warning", "watch", "info"];

export const SEVERITY_LABELS: Record<SeverityLevel, string> = {
  info: "提示",
  watch: "关注",
  warning: "警告",
  critical: "严重",
};

export const SEVERITY_RANK: Record<SeverityLevel, number> = {
  critical: 0,
  warning: 1,
  watch: 2,
  info: 3,
};

export const ENTITY_TYPE_LABELS: Record<string, string> = {
  station: "站点",
  antenna: "天线",
  satellite: "卫星",
  other: "其他",
};

export function isSeverity(value: unknown): value is SeverityLevel {
  return typeof value === "string" && value in SEVERITY_LABELS;
}

export function severityLabel(value: string | null | undefined): string {
  return isSeverity(value) ? SEVERITY_LABELS[value] : "未知";
}

/** 空值显示 "—"，不把 null 当 0；禁止 NaN/Infinity 展示。 */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return EMPTY_TEXT;
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : EMPTY_TEXT;
  if (typeof value === "string") return value === "" ? EMPTY_TEXT : value;
  if (typeof value === "boolean") return value ? "是" : "否";
  return String(value);
}
