import { useMutation, useQuery } from "@tanstack/react-query";
import { usePlatformConfig } from "../context";
import { api, unwrap } from "./client";
import type {
  AlertsResponse,
  AssistantCapabilities,
  BriefResponse,
  Catalog,
  ChatResponse,
  OverviewResponse,
  PlatformStatus,
  PublicConfig,
  Severity,
} from "./types";

export async function fetchPlatformConfig(): Promise<PublicConfig> {
  return unwrap(api.GET("/api/v1/platform/config"));
}

export const platformConfigQuery = {
  queryKey: ["platform", "config"] as const,
  queryFn: fetchPlatformConfig,
};

export function usePlatformStatus(refreshMs = 30_000) {
  return useQuery({
    queryKey: ["platform", "status"],
    queryFn: () => unwrap(api.GET("/api/v1/platform/status")),
    refetchInterval: refreshMs,
  });
}

export function useCatalog() {
  return useQuery({
    queryKey: ["platform", "catalog"],
    queryFn: () => unwrap(api.GET("/api/v1/platform/catalog")),
    staleTime: 5 * 60_000,
  });
}

export function useOverview(refreshMs?: number) {
  const config = usePlatformConfig();
  return useQuery({
    queryKey: ["platform", "overview"],
    queryFn: () => unwrap(api.GET("/api/v1/platform/overview")),
    refetchInterval: refreshMs ?? config.refresh_seconds * 1000,
    placeholderData: (prev) => prev,
  });
}

export interface AlertFilters {
  module_id?: string;
  severity?: Severity;
  limit?: number;
  offset?: number;
}

export function useAlerts(filters: AlertFilters = {}) {
  const config = usePlatformConfig();
  const { module_id, severity, limit, offset } = filters;
  return useQuery({
    queryKey: ["platform", "alerts", { module_id, severity, limit, offset }],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/platform/alerts", {
          params: { query: { module_id, severity, limit, offset } },
        }),
      ),
    refetchInterval: config.refresh_seconds * 1000,
    placeholderData: (prev) => prev,
  });
}

export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL";

export function usePlatformLogs(level?: LogLevel, limit = 200, refreshMs = 5000) {
  return useQuery({
    queryKey: ["platform", "logs", level ?? "ALL", limit],
    queryFn: () =>
      unwrap(api.GET("/api/v1/platform/logs", { params: { query: { level, limit } } })),
    refetchInterval: refreshMs,
    placeholderData: (prev) => prev,
  });
}

export function usePlatformEndpoints() {
  return useQuery({
    queryKey: ["platform", "endpoints"],
    queryFn: () => unwrap(api.GET("/api/v1/platform/endpoints")),
    staleTime: 5 * 60_000,
  });
}

export function useAssistantCapabilities() {
  return useQuery({
    queryKey: ["platform", "assistant", "capabilities"],
    queryFn: () => unwrap(api.GET("/api/v1/platform/assistant/capabilities")),
    staleTime: 60_000,
  });
}

export function useGenerateBrief() {
  return useMutation<BriefResponse>({
    mutationFn: () => unwrap(api.POST("/api/v1/platform/assistant/brief")),
  });
}

export function useChat() {
  return useMutation<ChatResponse, Error, string>({
    mutationFn: (question: string) =>
      unwrap(api.POST("/api/v1/platform/assistant/chat", { body: { question } })),
  });
}

// 类型再导出，便于模块从 api/hooks 一处导入常用类型
export type { AlertsResponse, AssistantCapabilities, Catalog, OverviewResponse, PlatformStatus };
