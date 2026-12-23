import { toApiError } from "../api/client";
import type { BriefResponse, ChatResponse } from "../api/types";

export type AssistantStreamEvent =
  | { event: "status"; data: { stage: string; message: string } }
  | { event: "delta"; data: { text: string } }
  | { event: "done"; data: BriefResponse | ChatResponse };

/** POST 一个 SSE 端点（fetch + ReadableStream），逐个回调事件；error 事件或无响应体转为 ApiError。 */
export async function postSse(
  url: string,
  body: unknown | undefined,
  onEvent: (event: AssistantStreamEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  let response: Response;
  try {
    response = await fetch(url, {
      method: "POST",
      headers: body === undefined ? undefined : { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw toApiError(error);
  }
  if (!response.ok || !response.body) {
    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      payload = undefined;
    }
    throw toApiError(payload, response);
  }

  const dispatch = (block: string) => {
    let event = "message";
    const dataLines: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
    }
    if (!dataLines.length) return;
    let data: unknown;
    try {
      data = JSON.parse(dataLines.join("\n"));
    } catch {
      return;
    }
    if (event === "error") throw toApiError(data, response);
    if (event === "status" || event === "delta" || event === "done") {
      onEvent({ event, data } as AssistantStreamEvent);
    }
  };

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const sep = /\r?\n\r?\n/g;
      let match = sep.exec(buffer);
      while (match) {
        const block = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        sep.lastIndex = 0;
        if (block.trim()) dispatch(block);
        match = sep.exec(buffer);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) dispatch(buffer);
  } finally {
    reader.releaseLock();
  }
}
