import type { Severity } from "../api/types";

/** 系列色板：固定顺序，按需取前 N 个，不循环复用（单图 ≤ 8 系列）；告警色不用于普通系列。 */
export const SERIES_COLORS = [
  "#338CED",
  "#E76624",
  "#00A888",
  "#D28E05",
  "#E24D8B",
  "#0AAC23",
  "#9887EF",
  "#EB6263",
] as const;

export const LEVEL_COLORS: Record<Severity, string> = {
  info: "#38BDF8",
  watch: "#FDE047",
  warning: "#FB923C",
  critical: "#F43F5E",
};

/** 图表内部使用的主题令牌（与 tokens.css 保持一致）。 */
export const CHART_TOKENS = {
  bgBase: "#0B1220",
  bgSurface: "#111A2B",
  bgElevated: "#17233A",
  bgInset: "#0D1728",
  border: "#24324A",
  borderStrong: "#334966",
  chartGrid: "#1B2942",
  textPrimary: "#E6EDF7",
  textSecondary: "#9FB0C8",
  textMuted: "#7C8DA6",
  accent: "#38BDF8",
  neutral: "#7C8DA6",
} as const;

const SEVERITIES: Severity[] = ["info", "watch", "warning", "critical"];

export function severityColor(severity: string | null | undefined): string {
  return SEVERITIES.includes(severity as Severity)
    ? LEVEL_COLORS[severity as Severity]
    : LEVEL_COLORS.info;
}
