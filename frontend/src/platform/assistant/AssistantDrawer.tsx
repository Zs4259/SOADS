import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { Alert, Button, Drawer, Input, Tooltip } from "antd";
import {
  CopyOutlined,
  FileTextOutlined,
  RobotOutlined,
  SendOutlined,
} from "@ant-design/icons";
import { useAssistant } from "./AssistantContext";
import { useAssistantCapabilities, useChat, useGenerateBrief, useOverview } from "../api/hooks";
import { toApiError } from "../api/client";
import type { BriefResponse, ChatResponse } from "../api/types";
import { DemoBadge } from "../ui/DemoBadge";
import { MarkdownView } from "../ui/MarkdownView";
import { UtcTime } from "../ui/UtcTime";

type Answer =
  | { kind: "brief"; data: BriefResponse }
  | { kind: "chat"; data: ChatResponse; question: string };

export function AssistantDrawer() {
  const { isOpen, close, briefTrigger, modules } = useAssistant();
  const capabilities = useAssistantCapabilities();
  const overview = useOverview();
  const brief = useGenerateBrief();
  const chat = useChat();
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [question, setQuestion] = useState("");
  const [copied, setCopied] = useState(false);
  const lastActionRef = useRef<"brief" | { question: string } | null>(null);

  const llmConfigured = capabilities.data?.llm_configured ?? false;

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

  const runBrief = () => {
    lastActionRef.current = "brief";
    setAnswer(null);
    brief.mutate(undefined, {
      onSuccess: (data) => setAnswer({ kind: "brief", data }),
    });
  };

  const runChat = (text: string) => {
    const q = text.trim();
    if (!q || !llmConfigured) return;
    lastActionRef.current = { question: q };
    setAnswer(null);
    chat.mutate(q, {
      onSuccess: (data) => setAnswer({ kind: "chat", data, question: q }),
    });
  };

  useEffect(() => {
    if (briefTrigger > 0) runBrief();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [briefTrigger]);

  const retry = () => {
    const last = lastActionRef.current;
    if (last === "brief") runBrief();
    else if (last) runChat(last.question);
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

  const loading = brief.isPending || chat.isPending;
  const activeError = brief.isError ? brief.error : chat.isError ? chat.error : null;
  const apiError = activeError ? toApiError(activeError) : null;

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
              if (llmConfigured) runChat(prompt);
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
        loading={brief.isPending}
        onClick={runBrief}
      >
        生成态势简报
      </Button>

      <div style={{ flex: 1, overflowY: "auto", minHeight: 160 }} aria-live="polite">
        {loading ? (
          <div role="status" style={{ color: "var(--text-secondary)" }}>
            生成中…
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
            <div className="soads-alert-meta">
              <span className="soads-chip">规则版简报</span>
              <span>
                生成于 <UtcTime value={answer.data.generated_at_utc} />
              </span>
              <Button size="small" icon={<CopyOutlined />} onClick={copyMarkdown}>
                {copied ? "已复制" : "复制 Markdown"}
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
            </div>
            <div style={{ color: "var(--text-muted)", fontSize: 12 }}>问：{answer.question}</div>
            <MarkdownView content={answer.data.answer_markdown} />
            <div className="soads-alert-meta">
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
          </div>
        ) : null}
        {!loading && !apiError && !answer ? (
          <div style={{ color: "var(--text-muted)", fontSize: 13 }}>
            点击“生成态势简报”生成规则版中文简报，或选择上方推荐问题。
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
              runChat(question);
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
              loading={chat.isPending}
              onClick={() => runChat(question)}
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
