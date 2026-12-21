import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { ApiError } from "../api/client";
import { QueryState, type QueryLike } from "./QueryState";

function makeQuery<T>(overrides: Partial<QueryLike<T>> = {}): QueryLike<T> {
  return {
    isPending: false,
    isError: false,
    isFetching: false,
    error: null,
    data: undefined,
    refetch: vi.fn(),
    ...overrides,
  };
}

describe("QueryState", () => {
  it("加载态显示骨架屏，不渲染内容", () => {
    const { container } = render(
      <QueryState query={makeQuery<string>({ isPending: true })}>{() => <div>内容</div>}</QueryState>,
    );
    expect(container.querySelector(".ant-skeleton")).toBeTruthy();
    expect(screen.queryByText("内容")).toBeNull();
  });

  it("有数据时渲染 children", () => {
    render(
      <QueryState query={makeQuery<string>({ data: "ok" })}>
        {(data) => <div>数据：{data}</div>}
      </QueryState>,
    );
    expect(screen.getByText("数据：ok")).toBeInTheDocument();
  });

  it("空态显示 emptyText 与可选操作", () => {
    render(
      <QueryState
        query={makeQuery<string[]>({ data: [] })}
        isEmpty={(d) => d.length === 0}
        emptyText="暂无数据"
        emptyAction={<button type="button">去刷新</button>}
      >
        {() => <div>列表</div>}
      </QueryState>,
    );
    expect(screen.getByText("暂无数据")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "去刷新" })).toBeInTheDocument();
    expect(screen.queryByText("列表")).toBeNull();
  });

  it("错误态显示标题、说明、trace_id，可重试错误提供重试按钮", () => {
    const refetch = vi.fn();
    const err = new ApiError(
      "UPSTREAM_TIMEOUT",
      "上游数据源暂不可用",
      "气象数据服务请求超时（3.0 秒）",
      "trace-123",
      true,
      504,
    );
    render(
      <QueryState query={makeQuery<string>({ isError: true, error: err, refetch })}>
        {(data) => <div>{data}</div>}
      </QueryState>,
    );
    expect(screen.getByText("上游数据源暂不可用")).toBeInTheDocument();
    expect(screen.getByText("气象数据服务请求超时（3.0 秒）")).toBeInTheDocument();
    expect(screen.getByText("trace_id: trace-123")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /重试/ }));
    expect(refetch).toHaveBeenCalledTimes(1);
  });

  it("不可重试错误不显示重试按钮；保留上次数据时标注", () => {
    const err = new ApiError("BAD_REQUEST", "请求参数不合法", "start_utc 非法", "trace-9", false, 400);
    render(
      <QueryState
        query={makeQuery<string>({ isError: true, error: err, data: "旧数据" })}
      >
        {(data) => <div>数据：{data}</div>}
      </QueryState>,
    );
    expect(screen.getByText("请求参数不合法")).toBeInTheDocument();
    expect(screen.getByText("数据：旧数据")).toBeInTheDocument();
    expect(screen.getByText("显示的是上次结果。")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /重试/ })).toBeNull();
  });

  it("后台刷新时保留旧数据并显示刷新中", () => {
    render(
      <QueryState query={makeQuery<string>({ data: "ok", isFetching: true })}>
        {(data) => <div>数据：{data}</div>}
      </QueryState>,
    );
    expect(screen.getByText("数据：ok")).toBeInTheDocument();
    expect(screen.getByText("刷新中…")).toBeInTheDocument();
  });

  it("普通 Error 也能转换为错误卡片并显示 trace_id 占位", () => {
    render(
      <QueryState query={makeQuery<string>({ isError: true, error: new Error("boom") })}>
        {() => <div>内容</div>}
      </QueryState>,
    );
    expect(screen.getByText("请求失败")).toBeInTheDocument();
    expect(screen.getByText("trace_id: -")).toBeInTheDocument();
  });
});
