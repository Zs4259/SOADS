import { describe, expect, it } from "vitest";
import { ApiError, toApiError, unwrap } from "./client";

describe("toApiError / unwrap", () => {
  it("解析 ProblemDetails 对象", () => {
    const err = toApiError({
      code: "NOT_FOUND",
      title: "资源不存在",
      detail: "未找到产物",
      trace_id: "abc123",
      retryable: false,
      status: 404,
      field_errors: [],
    });
    expect(err).toBeInstanceOf(ApiError);
    expect(err.code).toBe("NOT_FOUND");
    expect(err.title).toBe("资源不存在");
    expect(err.detail).toBe("未找到产物");
    expect(err.traceId).toBe("abc123");
    expect(err.retryable).toBe(false);
    expect(err.status).toBe(404);
  });

  it("缺 trace_id 时回退读取响应头 X-Request-ID", () => {
    const response = new Response(null, {
      status: 500,
      headers: { "X-Request-ID": "hdr-1" },
    });
    const err = toApiError({ code: "INTERNAL_ERROR", title: "服务器内部错误", status: 500 }, response);
    expect(err.traceId).toBe("hdr-1");
  });

  it("未知异常转为可重试的通用错误", () => {
    const err = toApiError(new TypeError("Failed to fetch"));
    expect(err.code).toBe("INTERNAL_ERROR");
    expect(err.retryable).toBe(true);
  });

  it("unwrap 返回 data，error 时抛 ApiError", async () => {
    const okResponse = new Response(null, { status: 200 });
    await expect(unwrap(Promise.resolve({ data: { a: 1 }, response: okResponse }))).resolves.toEqual({
      a: 1,
    });

    const errResponse = new Response(null, { status: 404 });
    await expect(
      unwrap(
        Promise.resolve({
          error: { code: "NOT_FOUND", title: "资源不存在", detail: "x", trace_id: "t1" },
          response: errResponse,
        }),
      ),
    ).rejects.toBeInstanceOf(ApiError);

    await expect(
      unwrap(Promise.reject(new TypeError("network down"))),
    ).rejects.toBeInstanceOf(ApiError);
  });
});
