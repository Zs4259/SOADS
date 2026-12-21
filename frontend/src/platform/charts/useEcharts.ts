import { useEffect, useRef, type RefObject } from "react";
import type { EChartsCoreOption } from "echarts/core";
import { echarts, type EChartsType } from "./echarts";

type ClickHandler = (params: { data?: unknown; name?: string }) => void;

/** 初始化 ECharts 实例、响应式 resize、自动 dispose；option 变化时整体替换。 */
export function useEcharts(
  option: EChartsCoreOption,
  onClick?: ClickHandler,
): RefObject<HTMLDivElement> {
  const containerRef = useRef<HTMLDivElement>(null);
  const chartRef = useRef<EChartsType | null>(null);
  const clickRef = useRef<ClickHandler | undefined>(onClick);
  clickRef.current = onClick;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const chart = echarts.init(el, "soads");
    chartRef.current = chart;
    const handleClick = (params: unknown) => {
      clickRef.current?.(params as { data?: unknown; name?: string });
    };
    chart.on("click", handleClick);
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(() => chart.resize());
      observer.observe(el);
    }
    return () => {
      observer?.disconnect();
      chart.off("click", handleClick);
      chart.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    chartRef.current?.setOption(option, { notMerge: true });
  }, [option]);

  return containerRef;
}
