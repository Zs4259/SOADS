import { useQuery } from "@tanstack/react-query";
import { api, toApiError, unwrap } from "@/platform/api/client";
import type { components } from "@/platform/api/schema";

type Schemas = components["schemas"];

export type OrbitOverview = Schemas["OrbitOverview"];
export type ConjunctionEvent = Schemas["ConjunctionEvent"];
export type ConjunctionDetail = Schemas["ConjunctionDetail"];
export type ConjunctionList = Schemas["ConjunctionList"];
export type SpaceWeatherPanel = Schemas["SpaceWeatherPanel"];
export type SpaceWeatherIndex = Schemas["SpaceWeatherIndex"];
export type SpaceWeatherEvent = Schemas["SpaceWeatherEvent"];
export type SatelliteOption = Schemas["SatelliteOption"];
export type ChartSpec = Schemas["ChartSpec"];
export type ScreeningStats = Schemas["ScreeningStats"];
export type GlobeResponse = Schemas["GlobeResponse"];
export type GlobeTarget = Schemas["GlobeTarget"];
export type GlobeEvent = Schemas["GlobeEvent"];
export type AdvisoriesResponse = Schemas["AdvisoriesResponse"];
export type AdvisoryItem = Schemas["AdvisoryItem"];
export type ScaleDay = Schemas["ScaleDay"];
export type PolarActivity = Schemas["PolarActivity"];
export type KpForecastPoint = Schemas["KpForecastPoint"];
export type AdvisorySourceStatus = Schemas["AdvisorySourceStatus"];

/** 轨道预警总览（KPI + 空间天气 + 选中卫星高度曲线 + 筛选统计）。 */
export function useOrbitOverview(windowDays: number, satelliteId?: string) {
  return useQuery({
    queryKey: ["orbit", "overview", windowDays, satelliteId ?? ""],
    queryFn: async () => {
      try {
        return await unwrap(
          api.GET("/api/v1/orbit/overview", {
            params: {
              query: { window_days: windowDays, satellite_id: satelliteId || undefined },
            },
          }),
        );
      } catch (error) {
        throw toApiError(error);
      }
    },
    refetchInterval: 60_000,
    placeholderData: (prev) => prev,
  });
}

/** 接近事件列表（TCA 距离初筛，含残骸/火箭体）。 */
export function useOrbitConjunctions(windowDays: number, satelliteId?: string) {
  return useQuery({
    queryKey: ["orbit", "conjunctions", windowDays, satelliteId ?? ""],
    queryFn: async () => {
      try {
        return await unwrap(
          api.GET("/api/v1/orbit/conjunctions", {
            params: { query: { window_days: windowDays, satellite_id: satelliteId || undefined } },
          }),
        );
      } catch (error) {
        throw toApiError(error);
      }
    },
    refetchInterval: 60_000,
    placeholderData: (prev) => prev,
  });
}

/** 事件详情（抽屉：TCA/双目标/RTN 分量/距离/速度/来源/Pc 演示免责声明/简报）。 */
export function useOrbitEventDetail(eventId: string | null) {
  return useQuery({
    queryKey: ["orbit", "event", eventId ?? ""],
    enabled: Boolean(eventId),
    queryFn: async () => {
      try {
        return await unwrap(
          api.GET("/api/v1/orbit/conjunctions/{event_id}", {
            params: { path: { event_id: eventId as string } },
          }),
        );
      } catch (error) {
        throw toApiError(error);
      }
    },
    placeholderData: (prev) => prev,
  });
}

/** 手动刷新：后端跳过快照 TTL，节流拉取最新 GP/空间天气并重算。 */
export async function refreshOrbit(windowDays: number, satelliteId?: string) {
  try {
    return await unwrap(
      api.POST("/api/v1/orbit/refresh", {
        params: { query: { window_days: windowDays, satellite_id: satelliteId || undefined } },
      }),
    );
  } catch (error) {
    throw toApiError(error);
  }
}

/** 手动刷新空间天气预警播报（跳过各源缓存重新抓取 SWPC/DONKI）。 */
export async function refreshOrbitAdvisories() {
  try {
    return await unwrap(api.POST("/api/v1/orbit/advisories/refresh"));
  } catch (error) {
    throw toApiError(error);
  }
}

/** 空间天气预警播报（NOAA SWPC / NASA DONKI / D-RAP 极区吸收 / OVATION 极光）。 */
export function useOrbitAdvisories() {
  return useQuery({
    queryKey: ["orbit", "advisories"],
    queryFn: async () => {
      try {
        return await unwrap(api.GET("/api/v1/orbit/advisories"));
      } catch (error) {
        throw toApiError(error);
      }
    },
    refetchInterval: 60_000,
    placeholderData: (prev) => prev,
  });
}

/** 3D 空间态势（主星闭合轨道 + 接近目标/残骸 TEME 位置与轨迹）。 */
export function useOrbitGlobe(windowDays: number, satelliteId?: string) {
  return useQuery({
    queryKey: ["orbit", "globe", windowDays, satelliteId ?? ""],
    queryFn: async () => {
      try {
        return await unwrap(
          api.GET("/api/v1/orbit/globe", {
            params: { query: { window_days: windowDays, satellite_id: satelliteId || undefined } },
          }),
        );
      } catch (error) {
        throw toApiError(error);
      }
    },
    refetchInterval: 60_000,
    placeholderData: (prev) => prev,
  });
}
