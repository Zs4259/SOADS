import createClient from "openapi-fetch";
import type { paths } from "./schema";

/** 同源 API 客户端；路径已含 /api/v1，类型来自生成的 schema.d.ts。 */
export const api = createClient<paths>({ baseUrl: "" });

export class ApiError extends Error {
  constructor(
    readonly code: string,
    readonly title: string,
    readonly detail: string,
    readonly traceId: string,
    readonly retryable: boolean,
    readonly status?: number,
  ) {
    super(title);
    this.name = "ApiError";
  }
}

interface ProblemLike {
  code?: unknown;
  title?: unknown;
  detail?: unknown;
  trace_id?: unknown;
  retryable?: unknown;
  status?: unknown;
}

function traceHeader(response?: Response): string {
  return response?.headers?.get?.("X-Request-ID") ?? "-";
}

/** 把 ProblemDetails / 网络异常 / 未知异常统一解析为 ApiError（模块页面不得自行解析错误体）。 */
export function toApiError(error: unknown, response?: Response): ApiError {
  if (error instanceof ApiError) return error;
  if (error && typeof error === "object") {
    const body = error as ProblemLike;
    if (typeof body.code === "string" && typeof body.title === "string") {
      return new ApiError(
        body.code,
        body.title,
        typeof body.detail === "string" ? body.detail : "请求未能完成",
        typeof body.trace_id === "string" && body.trace_id ? body.trace_id : traceHeader(response),
        body.retryable === true,
        typeof body.status === "number" ? body.status : response?.status,
      );
    }
  }
  return new ApiError(
    "INTERNAL_ERROR",
    "请求失败",
    "无法连接到服务或响应格式异常，请检查网络后重试",
    traceHeader(response),
    true,
    response?.status,
  );
}

export interface ApiResult<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

/** 统一解包 openapi-fetch 结果：error → 抛 ApiError；无数据 → 抛 ApiError；成功返回 data。 */
export async function unwrap<T>(promise: Promise<ApiResult<T>>): Promise<T> {
  let result: ApiResult<T>;
  try {
    result = await promise;
  } catch (err) {
    throw toApiError(err);
  }
  if (result.error !== undefined && result.error !== null) {
    throw toApiError(result.error, result.response);
  }
  if (result.data === undefined) {
    throw new ApiError(
      "INTERNAL_ERROR",
      "响应为空",
      "服务端未返回数据",
      traceHeader(result.response),
      true,
      result.response?.status,
    );
  }
  return result.data;
}
