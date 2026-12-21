import ReactMarkdown from "react-markdown";

/** 安全渲染 Markdown（不启用 raw HTML，不使用 dangerouslySetInnerHTML）。 */
export function MarkdownView({ content }: { content: string }) {
  return (
    <div className="soads-markdown">
      <ReactMarkdown>{content}</ReactMarkdown>
    </div>
  );
}
