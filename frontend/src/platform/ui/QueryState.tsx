import type { ReactNode } from "react";
import { Button, Empty, Skeleton } from "antd";
import { ReloadOutlined, WarningOutlined } from "@ant-design/icons";
import { toApiError } from "../api/client";

export interface QueryLike<T> {
  isPending: boolean;
  isError: boolean;
  isFetching: boolean;
  error: unknown;
  data: T | undefined;
  refetch: () => unknown;
}

export interface QueryStateProps<T> {
  query: QueryLike<T>;
  isEmpty?: (data: T) => boolean;
  emptyText?: string;
  emptyAction?: ReactNode;
  children: (data: T) => ReactNode;
}

/**
 * 统一处理 加载 / 错误 / 空 / 刷新中：骨架屏保留页面标题；错误卡片展示 title、detail、trace_id 与重试；
 * 后台刷新不清空旧数据，只在角落显示"刷新中"。
 */
export function QueryState<T>({
  query,
  isEmpty,
  emptyText = "暂无数据",
  emptyAction,
  children,
}: QueryStateProps<T>) {
  const { isPending, isError, isFetching, data } = query;

  if (isPending && data === undefined) {
    return <Skeleton active paragraph={{ rows: 5 }} title={{ width: "30%" }} />;
  }

  if (isError) {
    const err = toApiError(query.error);
    const errorCard = (
      <div className="soads-error-card" role="alert">
        <div className="soads-error-title">
          <WarningOutlined aria-hidden /> {err.title}
        </div>
        {err.detail ? <div className="soads-error-detail">{err.detail}</div> : null}
        <div className="soads-error-trace">trace_id: {err.traceId}</div>
        {err.retryable ? (
          <div>
            <Button size="small" icon={<ReloadOutlined />} onClick={() => query.refetch()}>
              重试
            </Button>
          </div>
        ) : null}
      </div>
    );
    if (data === undefined) return errorCard;
    return (
      <div style={{ display: "grid", gap: 12 }}>
        {errorCard}
        <div className="soads-error-detail">显示的是上次结果。</div>
        {isEmpty?.(data) ? <Empty description={emptyText}>{emptyAction}</Empty> : children(data)}
      </div>
    );
  }

  if (data === undefined) {
    return <Skeleton active paragraph={{ rows: 5 }} title={{ width: "30%" }} />;
  }
  if (isEmpty?.(data)) {
    return <Empty description={emptyText}>{emptyAction}</Empty>;
  }
  return (
    <div className="soads-query-wrap">
      {isFetching ? (
        <span className="soads-refreshing" role="status">
          刷新中…
        </span>
      ) : null}
      {children(data)}
    </div>
  );
}
