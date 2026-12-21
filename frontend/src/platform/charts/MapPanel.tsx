import { useMemo } from "react";
import { Empty } from "antd";
import type { EChartsCoreOption } from "echarts/core";
import worldGeoRaw from "../../assets/geo/world-110m.geojson?raw";
import type { MapMarker, MapSpec } from "../api/types";
import { ChartHeader } from "./ChartHeader";
import { CHART_TOKENS, severityColor } from "./chartTheme";
import { echarts } from "./echarts";
import { useEcharts } from "./useEcharts";

let mapRegistered = false;

function ensureMapRegistered(): void {
  if (mapRegistered) return;
  // Vite 将 ?raw 作为字符串内联，运行时解析一次（离线底图，不加载在线瓦片）
  const geo = JSON.parse(worldGeoRaw) as Parameters<typeof echarts.registerMap>[1];
  echarts.registerMap("world", geo);
  mapRegistered = true;
}

/** 世界地图标记面板：ECharts geo + 预置离线 world-110m.geojson，不加载在线瓦片。 */
export function MapPanel({
  spec,
  height = 420,
  onMarkerClick,
}: {
  spec: MapSpec;
  height?: number;
  onMarkerClick?: (marker: MapMarker) => void;
}) {
  const markers = spec.markers ?? [];
  const legend = spec.legend ?? [];

  const option = useMemo<EChartsCoreOption>(() => {
    ensureMapRegistered();
    return {
      animation: false,
      geo: {
        map: "world",
        roam: true,
        left: 0,
        right: 0,
        top: 0,
        bottom: 0,
        itemStyle: {
          areaColor: CHART_TOKENS.bgSurface,
          borderColor: CHART_TOKENS.border,
          borderWidth: 0.5,
        },
        emphasis: { disabled: true },
        silent: true,
      },
      tooltip: {
        trigger: "item",
        backgroundColor: CHART_TOKENS.bgElevated,
        borderColor: CHART_TOKENS.border,
        textStyle: { color: CHART_TOKENS.textPrimary },
        formatter: (params: { data?: { marker?: MapMarker } }) => {
          const marker = params.data?.marker;
          if (!marker) return "";
          return [
            `<strong>${marker.label}</strong>`,
            marker.status_label ?? "",
            marker.detail ?? "",
            `${marker.lat_deg.toFixed(3)}°, ${marker.lon_deg.toFixed(3)}°`,
          ]
            .filter(Boolean)
            .join("<br/>");
        },
      },
      series: [
        {
          type: "scatter",
          coordinateSystem: "geo",
          symbolSize: 12,
          data: markers.map((m) => ({
            name: m.label,
            value: [m.lon_deg, m.lat_deg],
            marker: m,
            itemStyle: {
              color: severityColor(m.severity),
              borderColor: CHART_TOKENS.bgBase,
              borderWidth: 1.5,
            },
            label: {
              show: true,
              formatter: m.label,
              position: "right",
              color: CHART_TOKENS.textSecondary,
              fontSize: 11,
            },
          })),
        },
      ],
    };
  }, [markers]);

  const ref = useEcharts(option, (params) => {
    const marker = (params.data as { marker?: MapMarker } | undefined)?.marker;
    if (marker) onMarkerClick?.(marker);
  });

  if (!markers.length) {
    return (
      <div style={{ display: "grid", gap: 8 }}>
        <ChartHeader title={spec.title} subtitle={spec.subtitle} />
        <Empty description="暂无地图标记" />
      </div>
    );
  }

  return (
    <div style={{ display: "grid", gap: 8 }}>
      <ChartHeader title={spec.title} subtitle={spec.subtitle} />
      <div
        ref={ref}
        style={{ width: "100%", height }}
        role="img"
        aria-label={`${spec.title}，共 ${markers.length} 个标记`}
      />
      {legend.length ? (
        <div className="soads-chart-legend">
          {legend.map((item) => (
            <span key={`${item.severity}-${item.label}`} className="soads-legend-item">
              <span
                style={{
                  width: 10,
                  height: 10,
                  borderRadius: "50%",
                  background: severityColor(item.severity),
                  display: "inline-block",
                }}
                aria-hidden
              />
              <span>{item.label}</span>
            </span>
          ))}
        </div>
      ) : null}
    </div>
  );
}
