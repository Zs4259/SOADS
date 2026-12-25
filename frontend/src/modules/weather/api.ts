import { useMutation, useQuery } from "@tanstack/react-query";
import { api, toApiError, unwrap } from "@/platform/api/client";
import type { components } from "@/platform/api/schema";

type Schemas = components["schemas"];

export type WeatherOverview = Schemas["WeatherOverview"];
export type StationWeather = Schemas["StationWeather"];
export type RadarFrames = Schemas["RadarFrames"];
export type ExtremeWarningsResponse = Schemas["ExtremeWarningsResponse"];
export type ExtremeWeatherWarning = Schemas["ExtremeWeatherWarning"];
export type ChartSpec = Schemas["ChartSpec"];
export type WeatherMetric = "rain_rate" | "wind_gust" | "rain_fade";

/** 气象态势总览（站点实况 + 24h 预报峰值 + 地图标记）。 */
export function useWeatherOverview(refreshMs = 60_000) {
  return useQuery({
    queryKey: ["weather", "overview"],
    queryFn: async () => {
      try {
        return await unwrap(api.GET("/api/v1/weather/overview"));
      } catch (error) {
        throw toApiError(error);
      }
    },
    refetchInterval: refreshMs,
    placeholderData: (prev) => prev,
  });
}

export interface WeatherSeriesOptions {
  antennaId?: string;
  elevationDeg?: number;
}

/** 站点趋势（ChartSpec 单 Y 轴）：降雨率 mm/h、阵风 m/s 或 Ka 雨衰 dB。 */
export function useWeatherSeries(
  stationId: string | undefined,
  metric: WeatherMetric,
  enabled = true,
  options?: WeatherSeriesOptions,
) {
  const antennaId = options?.antennaId;
  const elevationDeg = options?.elevationDeg;
  return useQuery({
    queryKey: [
      "weather",
      "series",
      stationId ?? "",
      metric,
      antennaId ?? "",
      elevationDeg ?? "",
    ],
    enabled: Boolean(stationId) && enabled,
    queryFn: async () => {
      try {
        return await unwrap(
          api.GET("/api/v1/weather/series", {
            params: {
              query: {
                station_id: stationId,
                metric,
                antenna_id: metric === "rain_fade" ? antennaId : undefined,
                elevation_deg: metric === "rain_fade" ? elevationDeg : undefined,
              },
            },
          }),
        );
      } catch (error) {
        throw toApiError(error);
      }
    },
    placeholderData: (prev) => prev,
  });
}

/** 雷达帧列表（RainViewer，经后端代理；演示模式不可用）。 */
export function useRadarFrames() {
  return useQuery({
    queryKey: ["weather", "radar", "frames"],
    queryFn: async () => {
      try {
        return await unwrap(api.GET("/api/v1/weather/radar/frames"));
      } catch (error) {
        throw toApiError(error);
      }
    },
    staleTime: 2 * 60_000,
    refetchInterval: 5 * 60_000,
  });
}

/** 手动补数据：忽略后端缓存，强制重新抓取 Open-Meteo 实况与 72h 预报。 */
export function useRefreshWeather() {
  return useMutation({
    mutationFn: async () => {
      try {
        return await unwrap(api.POST("/api/v1/weather/refresh"));
      } catch (error) {
        throw toApiError(error);
      }
    },
  });
}


/** 极端天气预警（中央气象台 NMC 预警信号，仅关注地区 + 极端类型白名单）。 */
export function useExtremeWarnings() {
  return useQuery({
    queryKey: ["weather", "extreme-warnings"],
    queryFn: async () => {
      try {
        return await unwrap(api.GET("/api/v1/weather/extreme-warnings"));
      } catch (error) {
        throw toApiError(error);
      }
    },
    refetchInterval: 120_000,
    placeholderData: (prev) => prev,
  });
}

/** 手动刷新极端天气预警：忽略后端缓存重新抓取 NMC 预警列表。 */
export async function refreshExtremeWarnings() {
  try {
    return await unwrap(api.POST("/api/v1/weather/extreme-warnings/refresh"));
  } catch (error) {
    throw toApiError(error);
  }
}
