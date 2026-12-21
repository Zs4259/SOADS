import { useMemo } from "react";
import { Empty } from "antd";
import type { EChartsCoreOption } from "echarts/core";
import type { ChartSpec } from "../api/types";
import { formatValue } from "../utils/format";
import { formatEpochMsUtc, formatUtc, utcEpochMs } from "../utils/time";
import { ChartHeader } from "./ChartHeader";
import { CHART_TOKENS, SERIES_COLORS, severityColor } from "./chartTheme";
import { useEcharts } from "./useEcharts";

interface TooltipParam {
  seriesName?: string;
  color?: string;
  value?: [number | string, number | null];
  axisValue?: number | string;
}

function buildOption(spec: ChartSpec): EChartsCoreOption {
  const unit = spec.y_axis.unit;
  const seriesList = spec.series ?? [];
  const series = seriesList.map((s, idx) => {
    const color = SERIES_COLORS[idx];
    const isBar = s.type === "bar";
    const item: Record<string, unknown> = {
      id: s.id,
      name: s.label,
      type: isBar ? "bar" : "line",
      data: (s.points ?? []).map((p) => [p.time_utc, p.value ?? null]),
      itemStyle: { color },
      lineStyle: isBar ? undefined : { width: 2, color },
      areaStyle: s.type === "area" ? { color, opacity: 0.15 } : undefined,
      connectNulls: false,
      symbol: isBar ? "none" : "circle",
      symbolSize: 4,
      barMaxWidth: 16,
      emphasis: { focus: "series" },
    };
    if (idx === 0) {
      const markLines: Record<string, unknown>[] = [];
      for (const t of spec.thresholds ?? []) {
        markLines.push({
          yAxis: t.value,
          name: t.label,
          lineStyle: { color: severityColor(t.severity), type: "dashed", width: 1.5 },
          label: {
            formatter: `${t.label} ${formatValue(t.value)} ${unit}`.trim(),
            color: severityColor(t.severity),
            position: "insideEndTop",
          },
        });
      }
      for (const a of spec.annotations ?? []) {
        markLines.push({
          xAxis: utcEpochMs(a.time_utc) ?? 0,
          name: a.label,
          lineStyle: { color: severityColor(a.severity), type: "dotted", width: 1.5 },
          label: {
            formatter: a.label,
            color: severityColor(a.severity),
            position: "insideEndTop",
          },
        });
      }
      if (markLines.length) {
        item.markLine = { symbol: "none", silent: true, data: markLines };
      }
    }
    return item;
  });

  return {
    animation: false,
    grid: { left: 16, right: 24, top: 36, bottom: 8, containLabel: true },
    legend: {
      show: seriesList.length >= 2,
      top: 0,
      right: 0,
      textStyle: { color: CHART_TOKENS.textSecondary },
    },
    tooltip: {
      trigger: "axis",
      backgroundColor: CHART_TOKENS.bgElevated,
      borderColor: CHART_TOKENS.border,
      textStyle: { color: CHART_TOKENS.textPrimary },
      axisPointer: { type: "line", lineStyle: { color: CHART_TOKENS.border } },
      formatter: (params: unknown) => {
        const arr = (Array.isArray(params) ? params : [params]) as TooltipParam[];
        if (!arr.length) return "";
        const first = arr[0];
        const rawTime = Array.isArray(first.value) ? first.value[0] : first.axisValue;
        const ms =
          typeof rawTime === "number"
            ? rawTime
            : (utcEpochMs(typeof rawTime === "string" ? rawTime : null) ?? NaN);
        const timeText = Number.isFinite(ms) ? `${formatEpochMsUtc(ms, "YYYY-MM-DD HH:mm")} UTC` : "—";
        const lines = arr.map((p) => {
          const val = Array.isArray(p.value) ? p.value[1] : null;
          const text = val === null || val === undefined ? "—" : formatValue(val);
          const swatch = p.color
            ? `<span style="display:inline-block;margin-right:6px;border-radius:50%;width:8px;height:8px;background:${p.color}"></span>`
            : "";
          return `${swatch}${p.seriesName ?? ""}: ${text}${unit ? ` ${unit}` : ""}`;
        });
        return [
          `<div style="margin-bottom:4px;color:${CHART_TOKENS.textSecondary}">${timeText}</div>`,
          ...lines,
        ].join("<br/>");
      },
    },
    xAxis: {
      type: "time",
      name: "UTC",
      nameTextStyle: { color: CHART_TOKENS.textSecondary },
      axisLine: { lineStyle: { color: CHART_TOKENS.border } },
      axisLabel: {
        color: CHART_TOKENS.textSecondary,
        hideOverlap: true,
        formatter: (value: number) => formatEpochMsUtc(value, "MM-DD HH:mm"),
      },
      splitLine: { show: false },
    },
    yAxis: {
      type: "value",
      name: unit ? `${spec.y_axis.label} (${unit})` : spec.y_axis.label,
      nameTextStyle: { color: CHART_TOKENS.textSecondary, align: "left" },
      axisLabel: { color: CHART_TOKENS.textSecondary },
      splitLine: { lineStyle: { color: CHART_TOKENS.chartGrid } },
      scale: true,
    },
    series,
  };
}

/** 时间序列/柱状/面积图（单 Y 轴、UTC 时间轴、null 断线、阈值线/标记线带图例）。 */
export function TimeSeriesChart({ spec }: { spec: ChartSpec }) {
  const seriesList = spec.series ?? [];
  const hasData = seriesList.some((s) => (s.points ?? []).length > 0);
  const option = useMemo(() => buildOption(spec), [spec]);
  const ref = useEcharts(option);

  if (!hasData) {
    return (
      <div style={{ display: "grid", gap: 8 }}>
        <ChartHeader title={spec.title} subtitle={spec.subtitle} />
        <Empty description="暂无数据" />
      </div>
    );
  }

  const thresholds = spec.thresholds ?? [];
  const annotations = spec.annotations ?? [];
  return (
    <div style={{ display: "grid", gap: 8 }}>
      <ChartHeader title={spec.title} subtitle={spec.subtitle} />
      <div
        ref={ref}
        style={{ width: "100%", height: 320 }}
        role="img"
        aria-label={`${spec.title}，${spec.y_axis.label}，单位 ${spec.y_axis.unit || "无"}，${seriesList.length} 条系列，时间轴 UTC`}
      />
      {thresholds.length || annotations.length ? (
        <div className="soads-chart-legend">
          {thresholds.map((t, idx) => (
            <span
              key={`th-${idx}`}
              className="soads-legend-item"
              style={{ color: severityColor(t.severity) }}
            >
              <span
                className="soads-legend-swatch"
                style={{ borderTopStyle: "dashed" }}
                aria-hidden
              />
              <span style={{ color: "var(--text-secondary)" }}>
                {t.label} {formatValue(t.value)} {spec.y_axis.unit}
              </span>
            </span>
          ))}
          {annotations.map((a, idx) => (
            <span
              key={`an-${idx}`}
              className="soads-legend-item"
              style={{ color: severityColor(a.severity) }}
            >
              <span
                className="soads-legend-swatch"
                style={{ borderTopStyle: "dotted" }}
                aria-hidden
              />
              <span style={{ color: "var(--text-secondary)" }}>
                {a.label}（{formatUtc(a.time_utc, "MM-DD HH:mm")} UTC）
              </span>
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}
