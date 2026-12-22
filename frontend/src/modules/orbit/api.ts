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

/** 轨道预警总览（KPI + 空间天气 + 选中卫星衰减曲线 + 计数）。 */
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
    placeholderData: (prev) => prev,
  });
}

/** 接近事件列表（TCA 距离初筛）。 */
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
    placeholderData: (prev) => prev,
  });
}

/** 事件详情（抽屉：TCA/双目标/距离/速度/筛选阶段/来源/Pc 演示免责声明/简报）。 */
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
