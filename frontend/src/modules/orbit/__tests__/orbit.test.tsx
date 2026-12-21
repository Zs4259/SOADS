import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import type { QueryLike } from "@/platform/ui";
import type { ConjunctionDetail, ConjunctionEvent, SpaceWeatherPanel as Panel } from "../api";
import { SpaceWeatherPanel } from "../components/SpaceWeatherPanel";
import { ConjunctionTable } from "../components/ConjunctionTable";
import { EventDrawer } from "../components/EventDrawer";
import moduleDef from "../index";

const EVENT: ConjunctionEvent = {
  event_id: "CJ-TEST-001",
  satellite_id: "59705",
  primary: {
    name: "ZHIHUI TIANWANG-1 01A",
    norad_id: 59705,
    cospar_id: "24087A",
    object_group: null,
    role: "primary",
    satellite_id: "59705",
  },
  secondary: {
    name: "GPS BIII-7 (PRN 01)",
    norad_id: 62339,
    cospar_id: "2024-242A",
    object_group: "gnss",
    role: "secondary",
    satellite_id: null,
  },
  tca_utc: "2026-12-23T03:03:05Z",
  miss_distance_km: 24.8208,
  relative_speed_km_s: 6.215,
  level: "blue",
  severity: "info",
  filter_stage: "高度壳层过滤+60s网格粗筛+TCA bounded精筛",
  data_source: "示例数据",
  data_as_of_utc: "2026-12-21T01:00:00Z",
  pc_demo: null,
  pc_basis: "not_computed_for_monitor_events",
  threshold_km: 5.0,
} as unknown as ConjunctionEvent;

const PANEL: Panel = {
  indices: [
    {
      key: "kp",
      label: "Kp 指数",
      value: 5.67,
      unit: null,
      severity: "watch",
      observed_at_utc: "2026-12-21T00:00:00Z",
      hint: "关注≥5",
    },
    {
      key: "f107",
      label: "F10.7 射电通量",
      value: null,
      unit: "sfu",
      severity: "info",
      observed_at_utc: "2026-12-21T00:00:00Z",
      hint: "参考量",
    },
  ],
  events: [
    {
      event_id: "flare-0",
      kind: "flare",
      title: "M2.1 耀斑",
      severity: "warning",
      start_utc: "2026-12-20T19:19:00Z",
      end_utc: null,
      detail: "NOAA SWPC GOES",
      source_name: "示例数据",
    },
  ],
  sources: [{ name: "示例数据", updated_at_utc: "2026-12-21T01:00:00Z", stale: false }],
  stale: false,
  degraded: false,
  demo_mode: true,
} as unknown as Panel;

const DETAIL = {
  ...EVENT,
  event_id: "CJ-TEST-001",
  severity: "watch",
  level: "yellow",
  miss_distance_km: 4.2,
  pc_demo: 3.38e-8,
  pc_basis: "assumed_covariance_demo",
  primary_altitude_km: 20100.1,
  secondary_altitude_km: 20150.2,
  primary_epoch_age_days: 1.6,
  secondary_epoch_age_days: 2.1,
  relative_position_teme_km: [1.0, -2.0, 3.0],
  pc_disclaimer: "Pc 演示值采用 NASA CARA Foster 2D 算法 + 假设协方差，不可作为避碰决策依据。",
  briefing_markdown: "# 接近事件简报（示例数据）\n\n- 最小距离 4.200 km",
  disclaimer: "基于公开 TLE/SGP4 的接近事件初筛。",
} as unknown as ConjunctionDetail;

function pendingQuery<T>(data: T): QueryLike<T> {
  return {
    isPending: false,
    isError: false,
    isFetching: false,
    error: null,
    data,
    refetch: vi.fn(),
  };
}

describe("orbit module", () => {
  it("模块清单 id/order/route 符合底座约定", () => {
    expect(moduleDef.id).toBe("orbit");
    expect(moduleDef.title).toBe("轨道预警");
    expect(moduleDef.owner).toBe("C");
    expect(moduleDef.order).toBe(30);
    expect(moduleDef.routes[0].path).toBe("");
  });

  it("SpaceWeatherPanel 渲染指数、单位、四级徽标与空值 —", () => {
    render(<SpaceWeatherPanel panel={PANEL} />);
    expect(screen.getByText("Kp 指数")).toBeInTheDocument();
    expect(screen.getByText("5.67")).toBeInTheDocument();
    expect(screen.getAllByText(/关注/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("F10.7 射电通量")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("M2.1 耀斑")).toBeInTheDocument();
    expect(screen.getByText("耀斑")).toBeInTheDocument();
  });

  it("ConjunctionTable 渲染行并在点击时回传 event_id", () => {
    const onSelect = vi.fn();
    render(<ConjunctionTable events={[EVENT]} onSelect={onSelect} />);
    expect(screen.getByText(/ZHIHUI TIANWANG-1 01A/)).toBeInTheDocument();
    expect(screen.getByText(/GPS BIII-7/)).toBeInTheDocument();
    expect(screen.getByText("24.821")).toBeInTheDocument();
    expect(screen.getByText("6.215")).toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument();
    fireEvent.click(screen.getByText(/ZHIHUI TIANWANG-1 01A/));
    expect(onSelect).toHaveBeenCalledWith("CJ-TEST-001");
  });

  it("EventDrawer 展示 TCA、双目标、距离、速度、筛选阶段、来源、Pc 免责声明与简报", () => {
    render(<EventDrawer eventId="CJ-TEST-001" query={pendingQuery(DETAIL)} onClose={vi.fn()} />);
    expect(screen.getByText("事件详情 · CJ-TEST-001")).toBeInTheDocument();
    expect(screen.getByText(/高度壳层过滤/)).toBeInTheDocument();
    expect(screen.getByText(/示例数据（数据截至/)).toBeInTheDocument();
    expect(screen.getByText(/Pc 免责声明：/)).toBeInTheDocument();
    expect(screen.getByText(/NASA CARA Foster 2D/)).toBeInTheDocument();
    expect(screen.getByText("接近事件简报（示例数据）")).toBeInTheDocument();
    expect(screen.getByText(/3.38e-8/)).toBeInTheDocument();
  });
});
