import { QueryClient } from "@tanstack/react-query";
import { ApiError } from "./client";

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        // 仅对 retryable 错误重试，最多 1 次
        retry: (failureCount, error) =>
          error instanceof ApiError && error.retryable && failureCount < 1,
        refetchOnWindowFocus: false,
        staleTime: 30_000,
        refetchIntervalInBackground: false,
      },
      mutations: { retry: false },
    },
  });
}
