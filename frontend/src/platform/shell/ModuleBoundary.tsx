import { Component, Suspense, type ErrorInfo, type ReactNode } from "react";
import { Button, Result, Spin } from "antd";
import { Link } from "react-router-dom";
import type { ModuleDef } from "../module";

export function ModuleLoading({ moduleTitle }: { moduleTitle?: string }) {
  return (
    <div
      role="status"
      style={{
        display: "flex",
        alignItems: "center",
        gap: 12,
        padding: 48,
        justifyContent: "center",
        color: "var(--text-secondary)",
      }}
    >
      <Spin size="small" />
      <span>{moduleTitle ? `${moduleTitle} 加载中…` : "模块加载中…"}</span>
    </div>
  );
}

export function ModuleError({ title, detail }: { title?: string; detail?: string }) {
  return (
    <Result
      status="error"
      title={title ?? "模块加载失败"}
      subTitle={detail ?? "该模块暂时无法显示，不影响其他模块与首页。"}
      extra={[
        <Link key="home" to="/">
          <Button type="primary">返回首页</Button>
        </Link>,
        <Button key="reload" onClick={() => window.location.reload()}>
          重试
        </Button>,
      ]}
    />
  );
}

interface BoundaryState {
  hasError: boolean;
  message?: string;
}

class ModuleErrorBoundary extends Component<{ children: ReactNode }, BoundaryState> {
  state: BoundaryState = { hasError: false };

  static getDerivedStateFromError(error: unknown): BoundaryState {
    return { hasError: true, message: error instanceof Error ? error.message : String(error) };
  }

  componentDidCatch(error: unknown, info: ErrorInfo) {
    console.error("模块渲染失败", error, info);
  }

  render() {
    if (this.state.hasError) {
      return <ModuleError title="模块加载失败" detail={this.state.message} />;
    }
    return this.props.children;
  }
}

/** 模块级隔离：独立 Suspense（ModuleLoading）+ ErrorBoundary（ModuleError），失败只影响该模块。 */
export function ModuleBoundary({
  module,
  children,
}: {
  module: ModuleDef;
  children: ReactNode;
}) {
  return (
    <ModuleErrorBoundary key={module.id}>
      <Suspense fallback={<ModuleLoading moduleTitle={module.title} />}>{children}</Suspense>
    </ModuleErrorBoundary>
  );
}
