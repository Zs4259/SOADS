import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { SystemPage } from "./SystemPage";
import { usePlatformEndpoints, usePlatformLogs } from "../api/hooks";

vi.mock("../api/hooks", () => ({
  usePlatformEndpoints: vi.fn(),
  usePlatformLogs: vi.fn(),
}));

const ENDPOINTS_DATA = {
  items: [
    { method: "GET", path: "/api/v1/platform/logs", summary: "后端运行日志", tags: ["平台"] },
    { method: "GET", path: "/api/v1/weather/overview", summary: "气象态势总览", tags: ["气象态势"] },
    { method: "POST", path: "/api/v1/weather/batch", summary: "批量查询", tags: [] },
  ],
  total: 3,
  generated_at_utc: "2026-12-21T01:00:00Z",
  as_of_utc: "2026-12-21T01:00:00Z",
};

const LOGS_DATA = {
  items: [
    {
      time_utc: "2026-12-21T01:00:01Z",
      level: "INFO",
      logger: "soads.access",
      message: "request_id=abc method=GET path=/api/v1/weather/overview status=200 duration_ms=12.5",
    },
    {
      time_utc: "2026-12-21T01:00:02Z",
      level: "WARNING",
      logger: "soads.weather",
      message: "ENV Gateway 请求失败：v1/weather/batch error=ConnectError",
    },
  ],
  total: 2,
  generated_at_utc: "2026-12-21T01:00:03Z",
  as_of_utc: "2026-12-21T01:00:03Z",
};

function queryLike<T>(data: T) {
  return {
    isPending: false,
    isError: false,
    isFetching: false,
    error: null,
    data,
    refetch: vi.fn(),
  };
}

describe("SystemPage（接口与日志）", () => {
  beforeEach(() => {
    vi.mocked(usePlatformEndpoints).mockReturnValue(queryLike(ENDPOINTS_DATA) as never);
    vi.mocked(usePlatformLogs).mockReturnValue(queryLike(LOGS_DATA) as never);
  });

  it("展示后端接口清单并支持关键字过滤", () => {
    render(<SystemPage />);
    expect(screen.getByText("后端接口（3）")).toBeInTheDocument();
    expect(screen.getByText("/api/v1/platform/logs")).toBeInTheDocument();
    expect(screen.getByText("/api/v1/weather/overview")).toBeInTheDocument();
    expect(screen.getByText("气象态势总览")).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("搜索后端接口"), { target: { value: "weather" } });
    expect(screen.getByText("/api/v1/weather/overview")).toBeInTheDocument();
    expect(screen.queryByText("/api/v1/platform/logs")).toBeNull();
  });

  it("运行日志页展示日志、时间均为 UTC 且最新在上", () => {
    render(<SystemPage />);
    fireEvent.click(screen.getByRole("tab", { name: /运行日志/ }));
    expect(screen.getByText("运行日志（2）")).toBeInTheDocument();
    const logBox = screen.getByRole("log", { name: "后端运行日志" });
    expect(logBox).toBeInTheDocument();
    expect(screen.getByText(/ENV Gateway 请求失败/)).toBeInTheDocument();
    expect(screen.getByText("soads.access")).toBeInTheDocument();
    const rows = Array.from(logBox.children).map((el) => el.textContent ?? "");
    expect(rows.length).toBe(2);
    expect(rows[0]).toContain("ENV Gateway 请求失败");
    expect(rows[1]).toContain("soads.access");
  });
});
