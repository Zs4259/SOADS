import { useQuery } from "@tanstack/react-query";
import { api, toApiError, unwrap } from "@/platform/api/client";

/** 示例雨衰趋势（ChartSpec）；错误统一 throw toApiError(error)。 */
export function useDemoSeries(stationId?: string, hours = 72) {
  return useQuery({
    queryKey: ["weather", "demo-series", stationId ?? "", hours],
    queryFn: async () => {
      try {
        return await unwrap(
          api.GET("/api/v1/weather/demo-series", {
            params: { query: { station_id: stationId, hours } },
          }),
        );
      } catch (error) {
        throw toApiError(error);
      }
    },
    placeholderData: (prev) => prev,
  });
}

/** 示例站点状态地图（MapSpec）。 */
export function useStationStatus() {
  return useQuery({
    queryKey: ["weather", "station-status"],
    queryFn: async () => {
      try {
        return await unwrap(api.GET("/api/v1/weather/station-status"));
      } catch (error) {
        throw toApiError(error);
      }
    },
  });
}
