import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Alert, Button, Drawer, Input, Tooltip } from "antd";
import {
  CopyOutlined,
  DownloadOutlined,
  FileTextOutlined,
  RobotOutlined,
  SendOutlined,
} from "@ant-design/icons";
import { useAssistant } from "./AssistantContext";
import { postSse } from "./stream";
import { useAssistantCapabilities, useOverview } from "../api/hooks";
import { ApiError, api, toApiError, unwrap } from "../api/client";
import type { BriefResponse, ChatResponse } from "../api/types";
import { DemoBadge } from "../ui/DemoBadge";
import { MarkdownView } from "../ui/MarkdownView";
import { UtcTime } from "../ui/UtcTime";

type Answer =
  | { kind: "brief"; data: BriefResponse; notice?: string }
  | { kind: "chat"; data: ChatResponse; question: string };

function streamFailure(message: string): ApiError {
  return new ApiError("INTERNAL_ERROR", "生成中断", message, "-", true);
}

export function AssistantDrawer() {
  const { isOpen, close, briefTrigger, modules } = useAssistant();
  const capabilities = useAssistantCapabilities();
  const overview = useOverview();
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [question, setQuestion] = useState("");
  const [copied, setCopied] = useState(false);
  const [streaming, setStreaming] = useState<"brief" | "chat" | null>(null);
  const [streamText, setStreamText] = useState("");
  const [statusText, setStatusText] = useState("");
  const [streamError, setStreamError] = useState<ApiError | null>(null);
  const lastActionRef = useRef<"brief" | { question: string } | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  const llmConfigured = capabilities.data?.llm_configured ?? false;

  useEffect(() => () => abortRef.current?.abort(), []);

  const prompts = useMemo(() => {
    const merged: string[] = [];
    const seen = new Set<string>();
    const all = [
      ...(capabilities.data?.suggested_prompts ?? []),
      ...modules.flatMap((m) => m.prompts ?? []),
    ];
    for (const raw of all) {
      const text = raw.trim();
      if (text && !seen.has(text)) {
        seen.add(text);
        merged.push(text);
      }
    }
    return merged.slice(0, 6);
  }, [capabilities.data, modules]);

  const begin = (kind: "brief" | "chat") => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setAnswer(null);
    setStreamError(null);
    setStreamText("");
    setStatusText("");
    setStreaming(kind);
    return controller;
  };

  const finish = (controller: AbortController) => {
    if (abortRef.current === controller) {
      setStreaming(null);
      setStatusText("");
    }
  };

  const runBrief = async () => {
    lastActionRef.current = "brief";
    const controller = begin("brief");
    try {
      const holder: { done: BriefResponse | null } = { done: null };
      await postSse(
        "/api/v1/platform/assistant/brief/stream",
        undefined,
        (event) => {
          if (event.event === "status") setStatusText(event.data.message);
          else if (event.event === "delta") setStreamText((prev) => prev + event.data.text);
          else if (event.event === "done") holder.done = event.data as BriefResponse;
        },
        controller.signal,
      );
      if (!holder.done) throw streamFailure("简报生成中断，请重试");
      setAnswer({ kind: "brief", data: holder.done });
      setStreamText("");
    } catch (error) {
      if (controller.signal.aborted) return;
      // 本地模型不可用 → 回退规则版简报（模板部分）
      try {
        const rules = await unwrap(api.POST("/api/v1/platform/assistant/brief"));
        setAnswer({ kind: "brief", data: rules, notice: "本地模型暂不可用，已回退规则版简报" });
        setStreamText("");
      } catch (fallbackError) {
        setStreamError(toApiError(fallbackError));
        setStreamText("");
      }
    } finally {
      finish(controller);
    }
  };

  const runChat = async (text: string) => {
    const q = text.trim();
    if (!q || !llmConfigured) return;
    lastActionRef.current = { question: q };
    const controller = begin("chat");
    try {
      const holder: { done: ChatResponse | null } = { done: null };
      await postSse(
        "/api/v1/platform/assistant/chat/stream",
        { question: q },
        (event) => {
          if (event.event === "status") setStatusText(event.data.message);
          else if (event.event === "delta") setStreamText((prev) => prev + event.data.text);
          else if (event.event === "done") holder.done = event.data as ChatResponse;
        },
        controller.signal,
      );
      if (!holder.done) throw streamFailure("回答生成中断，请重试");
      setAnswer({ kind: "chat", data: holder.done, question: q });
      setStreamText("");
    } catch (error) {
      if (controller.signal.aborted) return;
      setStreamError(toApiError(error));
      setStreamText("");
    } finally {
      finish(controller);
    }
  };

  useEffect(() => {
    if (briefTrigger > 0) void runBrief();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [briefTrigger]);

  const retry = () => {
    const last = lastActionRef.current;
    if (last === "brief") void runBrief();
    else if (last) void runChat(last.question);
  };

  const copyMarkdown = async () => {
    if (!answer || answer.kind !== "brief" || !navigator.clipboard) return;
    try {
      await navigator.clipboard.writeText(answer.data.markdown);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  };

  const downloadMarkdown = () => {
    if (!answer || answer.kind !== "brief") return;
    const blob = new Blob([answer.data.markdown], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const stamp = answer.data.generated_at_utc.slice(0, 16).replace(/[-:T]/g, "");
    const link = document.createElement("a");
    link.href = url;
    link.download = `SOADS_运控态势简报_${stamp}Z.md`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const loading = streaming !== null;
  const apiError = streamError;

  return (
    <Drawer
      title={
        <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
          <RobotOutlined /> AI 运控助手 <DemoBadge />
        </span>
      }
      width={420}
      open={isOpen}
      onClose={close}
      styles={{ body: { display: "flex", flexDirection: "column", gap: 12 } }}
    >
      <div className="soads-alert-meta">
        <span>
          数据截至 <UtcTime value={overview.data?.as_of_utc} />
        </span>
        <span>{llmConfigured ? "已配置大模型 · 只读问答" : "未配置大模型 · 规则版简报可用"}</span>
      </div>

      <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
        {prompts.map((prompt) => (
          <Button
            key={prompt}
            size="small"
            onClick={() => {
              setQuestion(prompt);
              if (llmConfigured) void runChat(prompt);
            }}
            title={llmConfigured ? "发送该问题" : "未配置大模型，可使用规则版简报"}
          >
            {prompt}
          </Button>
        ))}
      </div>

      <Button
        type="primary"
        icon={<FileTextOutlined />}
        loading={streaming === "brief"}
        onClick={() => void runBrief()}
      >
        生成态势简报
      </Button>

      <div style={{ flex: 1, overflowY: "auto", minHeight: 160 }} aria-live="polite">
        {loading ? (
          <div style={{ display: "grid", gap: 8 }}>
            <div role="status" style={{ color: "var(--text-secondary)" }}>
              {statusText || "生成中…"}
            </div>
            {streamText ? <MarkdownView content={streamText} /> : null}
          </div>
        ) : null}
        {!loading && apiError ? (
          <Alert
            type="error"
            showIcon
            message={apiError.title}
            description={
              <div style={{ display: "grid", gap: 6 }}>
                <span>{apiError.detail}</span>
                <span className="soads-error-trace">trace_id: {apiError.traceId}</span>
                {apiError.retryable ? (
                  <div>
                    <Button size="small" onClick={retry}>
                      重试
                    </Button>
                  </div>
                ) : null}
              </div>
            }
          />
        ) : null}
        {!loading && !apiError && answer?.kind === "brief" ? (
          <div style={{ display: "grid", gap: 8 }}>
            {answer.notice ? <Alert type="warning" showIcon message={answer.notice} /> : null}
            <div className="soads-alert-meta">
              <span className="soads-chip">
                {answer.data.mode === "hybrid" ? "模板 + AI 简报" : "规则版简报"}
              </span>
              <span>
                生成于 <UtcTime value={answer.data.generated_at_utc} />
              </span>
              <Button size="small" icon={<CopyOutlined />} onClick={copyMarkdown}>
                {copied ? "已复制" : "复制 Markdown"}
              </Button>
              <Button size="small" icon={<DownloadOutlined />} onClick={downloadMarkdown}>
                导出 .md
              </Button>
            </div>
            <MarkdownView content={answer.data.markdown} />
          </div>
        ) : null}
        {!loading && !apiError && answer?.kind === "chat" ? (
          <div style={{ display: "grid", gap: 8 }}>
            <div className="soads-alert-meta">
              <span className="soads-chip">AI 生成</span>
              <span>
                数据截至 <UtcTime value={answer.data.as_of_utc} />
              </span>
              <span>
                生成于 <UtcTime value={answer.data.generated_at_utc} />
              </span>
            </div>
            <div style={{ color: "var(--text-muted)", fontSize: 12 }}>问：{answer.question}</div>
            <MarkdownView content={answer.data.answer_markdown} />
            <div className="soads-alert-meta" style={{ flexWrap: "wrap" }}>
              <span>依据：</span>
              {(answer.data.context_modules ?? []).map((id) => {
                const mod = modules.find((m) => m.id === id);
                return (
                  <Link key={id} to={`/m/${id}`} className="soads-chip">
                    {mod?.title ?? id}
                  </Link>
                );
              })}
            </div>
            <div style={{ color: "var(--text-muted)", fontSize: 12 }}>
              数据来源：模块摘要与告警（backend/var/artifacts/&lt;模块&gt;/summary.json）与结构化产物数据
              {answer.data.sources?.length
                ? ` · ${answer.data.sources.map((s) => s.name).join("、")}`
                : ""}
            </div>
          </div>
        ) : null}
        {!loading && !apiError && !answer ? (
          <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
            点击“生成态势简报”生成中文简报（模板 + 本地模型短文），或选择上方推荐问题。
          </div>
        ) : null}
      </div>

      <div style={{ display: "grid", gap: 6 }}>
        <Input.TextArea
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          maxLength={500}
          autoSize={{ minRows: 2, maxRows: 4 }}
          disabled={!llmConfigured}
          placeholder={llmConfigured ? "输入问题（只读查询，最多 500 字）" : "未配置大模型，可使用规则版简报"}
          onPressEnter={(e) => {
            if (!e.shiftKey) {
              e.preventDefault();
              void runChat(question);
            }
          }}
          aria-label="问题输入"
        />
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
          <span style={{ color: "var(--text-muted)", fontSize: 12 }}>
            {llmConfigured ? "只读问答，依据平台摘要与告警" : "未配置大模型，可使用规则版简报"}
          </span>
          <Tooltip title={llmConfigured ? "" : "未配置大模型"}>
            <Button
              type="primary"
              size="small"
              icon={<SendOutlined />}
              disabled={!llmConfigured || !question.trim()}
              loading={streaming === "chat"}
              onClick={() => void runChat(question)}
            >
              发送
            </Button>
          </Tooltip>
        </div>
        <div style={{ color: "var(--text-muted)", fontSize: 12 }}>
          {(
            capabilities.data?.limitations ?? ["只读，不会修改计划或配置", "结果用于辅助决策，不替代人工复核"]
          ).join(" · ")}
        </div>
      </div>
    </Drawer>
  );
}
