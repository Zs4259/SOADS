import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/client";
import { postSse } from "./stream";

function sseResponse(chunks: string[], status = 200): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(stream, { status, headers: { "Content-Type": "text/event-stream" } });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("postSse", () => {
  it("跨数据块解析事件并逐个回调", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      sseResponse([
        'event: status\ndata: {"stage":"routing","message":"正在识别"}\n\n',
        'event: delta\ndata: {"text":"海',
        '事站"}\n\nevent: done\ndata: {"markdown":"x"}\n\n',
      ]),
    );
    vi.stubGlobal("fetch", fetchMock);
    const events: unknown[] = [];
    await postSse("/api/x", { q: 1 }, (event) => events.push(event));
    expect(events).toEqual([
      { event: "status", data: { stage: "routing", message: "正在识别" } },
      { event: "delta", data: { text: "海事站" } },
      { event: "done", data: { markdown: "x" } },
    ]);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/x",
      expect.objectContaining({ method: "POST", body: '{"q":1}' }),
    );
  });

  it("error 事件转为 ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        sseResponse([
          'event: error\ndata: {"code":"LLM_UPSTREAM_ERROR","title":"大模型服务不可用","detail":"无法连接","trace_id":"t1","retryable":true,"status":502}\n\n',
        ]),
      ),
    );
    const error = await postSse("/api/x", undefined, () => undefined).catch((e) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("LLM_UPSTREAM_ERROR");
    expect(error.retryable).toBe(true);
  });

  it("非 2xx 响应转为 ApiError", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            code: "LLM_NOT_CONFIGURED",
            title: "未配置大模型",
            detail: "未配置",
            trace_id: "t2",
            retryable: false,
          }),
          { status: 503, headers: { "Content-Type": "application/problem+json" } },
        ),
      ),
    );
    await expect(postSse("/api/x", { question: "q" }, () => undefined)).rejects.toMatchObject({
      code: "LLM_NOT_CONFIGURED",
      retryable: false,
    });
  });
});
