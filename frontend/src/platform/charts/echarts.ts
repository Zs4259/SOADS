import * as echarts from "echarts/core";
import { BarChart, LineChart } from "echarts/charts";
import {
  GeoComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TooltipComponent,
} from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { CHART_TOKENS, SERIES_COLORS } from "./chartTheme";

echarts.use([
  LineChart,
  BarChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  MarkLineComponent,
  GeoComponent,
  CanvasRenderer,
]);

echarts.registerTheme("soads", {
  backgroundColor: "transparent",
  color: [...SERIES_COLORS],
  textStyle: {
    color: CHART_TOKENS.textSecondary,
    fontFamily:
      "system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', 'PingFang SC', sans-serif",
  },
  legend: {
    top: 0,
    right: 0,
    textStyle: { color: CHART_TOKENS.textSecondary },
  },
  categoryAxis: {
    axisLine: { lineStyle: { color: CHART_TOKENS.border } },
    axisTick: { show: false },
    axisLabel: { color: CHART_TOKENS.textSecondary },
    splitLine: { show: false },
  },
  valueAxis: {
    axisLine: { show: false },
    axisTick: { show: false },
    axisLabel: { color: CHART_TOKENS.textSecondary },
    splitLine: { lineStyle: { color: CHART_TOKENS.chartGrid } },
  },
  tooltip: {
    backgroundColor: CHART_TOKENS.bgElevated,
    borderColor: CHART_TOKENS.border,
    textStyle: { color: CHART_TOKENS.textPrimary },
  },
});

export { echarts };
export type EChartsType = ReturnType<typeof echarts.init>;
