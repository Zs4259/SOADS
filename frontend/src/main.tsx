import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import { toApiError } from "./platform/api/client";
import { fetchPlatformConfig, platformConfigQuery } from "./platform/api/hooks";
import { createQueryClient } from "./platform/api/queryClient";
import "./platform/styles/tokens.css";
import "./platform/styles/global.css";

async function bootstrap(): Promise<void> {
  const rootEl = document.getElementById("root");
  if (!rootEl) throw new Error("缺少 #root 节点");
  const root = createRoot(rootEl);
  const queryClient = createQueryClient();

  root.render(
    <div style={{ padding: 48, color: "var(--text-secondary)", textAlign: "center" }}>
      正在加载平台配置…
    </div>,
  );

  try {
    const config = await queryClient.fetchQuery({
      queryKey: platformConfigQuery.queryKey,
      queryFn: fetchPlatformConfig,
    });
    root.render(
      <StrictMode>
        <QueryClientProvider client={queryClient}>
          <App config={config} />
        </QueryClientProvider>
      </StrictMode>,
    );
  } catch (error) {
    const err = toApiError(error);
    root.render(
      <div
        style={{
          padding: 48,
          maxWidth: 560,
          margin: "0 auto",
          display: "grid",
          gap: 12,
          color: "var(--text-primary)",
        }}
      >
        <h1 style={{ fontSize: 20 }}>平台启动失败</h1>
        <div>
          {err.title}：{err.detail}
        </div>
        <div style={{ color: "var(--text-muted)", fontSize: 12 }}>trace_id: {err.traceId}</div>
        <div>
          <button type="button" onClick={() => window.location.reload()}>
            重试
          </button>
        </div>
      </div>,
    );
  }
}

void bootstrap();
