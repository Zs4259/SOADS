import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import type { MapMarker } from "@/platform/api/types";
import type { RadarFrames } from "../api";
import { RadarMap, fitView } from "../components/RadarMap";
import moduleDef from "../index";

const MARKERS: MapMarker[] = [
  { id: "ST-KSH", kind: "station", label: "喀什", lat_deg: 39.47, lon_deg: 75.99, severity: "info", status_label: "降雨 0.0 mm/h · 阵风 5.8 m/s", detail: "示例" },
  { id: "ST-HS", kind: "station", label: "海事", lat_deg: 30.8738, lon_deg: 121.8993, severity: "info", status_label: "降雨 1.6 mm/h", detail: "示例" },
  { id: "ST-JMS", kind: "station", label: "佳木斯", lat_deg: 46.8, lon_deg: 130.32, severity: "watch", status_label: "降雨 3.8 mm/h", detail: "示例" },
  { id: "ST-HN", kind: "station", label: "海南", lat_deg: 20.06, lon_deg: 110.32, severity: "critical", status_label: "降雨 26.0 mm/h", detail: "示例" },
] as unknown as MapMarker[];

const DEMO_FRAMES: RadarFrames = {
  generated_at_utc: "2026-12-21T01:00:00Z",
  as_of_utc: "2026-12-21T01:00:00Z",
  available: false,
  demo_mode: true,
  frames: [],
  basemap_url_template: null,
  min_zoom: 3,
  max_zoom: 8,
  attribution: "Weather data by RainViewer（rainviewer.com）· 底图 © Esri",
  note: "演示模式不加载在线雷达",
} as unknown as RadarFrames;

const LIVE_FRAMES: RadarFrames = {
  generated_at_utc: "2026-12-21T01:00:00Z",
  as_of_utc: "2026-12-21T01:00:00Z",
  available: true,
  demo_mode: false,
  frames: [
    {
      frame_id: "1797843000",
      time_utc: "2026-12-21T00:50:00Z",
      tile_url_template: "/api/v1/weather/radar/tiles/1797843000/{z}/{x}/{y}",
    },
  ],
  basemap_url_template: "/api/v1/weather/radar/basemap/{z}/{x}/{y}",
  min_zoom: 3,
  max_zoom: 8,
  attribution: "Weather data by RainViewer（rainviewer.com）· 底图 © Esri",
  note: null,
} as unknown as RadarFrames;

describe("weather 模块清单", () => {
  it("id/title/owner/order 正确且至少一条路由", () => {
    expect(moduleDef.id).toBe("weather");
    expect(moduleDef.title).toBe("气象态势");
    expect(moduleDef.owner).toBe("A");
    expect(moduleDef.order).toBe(10);
    expect(moduleDef.routes.map((r) => r.path)).toEqual(["", "warnings"]);
  });
});

describe("fitView", () => {
  it("站点范围居中并限制缩放级别", () => {
    const view = fitView(MARKERS, 640, 380, 3, 8);
    expect(view.lon).toBeGreaterThan(95);
    expect(view.lon).toBeLessThan(112);
    expect(view.lat).toBeGreaterThan(30);
    expect(view.lat).toBeLessThan(38);
    expect(view.zoom).toBeGreaterThanOrEqual(3);
    expect(view.zoom).toBeLessThanOrEqual(8);
  });

  it("无站点时返回默认中国视图", () => {
    const view = fitView([], 640, 380, 3, 8);
    expect(view).toEqual({ lat: 35, lon: 105, zoom: 4 });
  });
});

describe("RadarMap", () => {
  it("演示模式显示不可用提示并可点击站点", () => {
    const onSelect = vi.fn();
    render(
      <RadarMap markers={MARKERS} frames={DEMO_FRAMES} selectedId="ST-JMS" onSelect={onSelect} />,
    );
    expect(screen.getByText("演示模式不加载在线雷达")).toBeInTheDocument();
    expect(screen.getByText("离线示意底图（不加载在线瓦片）")).toBeInTheDocument();
    expect(screen.queryByText(/雷达帧/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /海南/ }));
    expect(onSelect).toHaveBeenCalledWith("ST-HN");
  });

  it("雷达可用时显示帧时间与播放控制，并引用后端代理瓦片", () => {
    render(<RadarMap markers={MARKERS} frames={LIVE_FRAMES} selectedId="ST-KSH" />);
    expect(screen.getByText(/雷达帧 1\/1/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /播放/ })).toBeDisabled();
    expect(screen.getByText(/Weather data by RainViewer/)).toBeInTheDocument();
    const imgs = screen.getAllByRole("img", { hidden: true });
    expect(imgs.length).toBeGreaterThan(0);
    const srcs = Array.from(document.querySelectorAll("img")).map((img) => img.getAttribute("src"));
    expect(srcs.some((src) => src?.startsWith("/api/v1/weather/radar/tiles/1797843000/"))).toBe(true);
    expect(srcs.some((src) => src?.startsWith("/api/v1/weather/radar/basemap/"))).toBe(true);
  });

  it("雷达瓦片加载失败（旧帧过期）时通知刷新帧列表", () => {
    const onTileError = vi.fn();
    render(<RadarMap markers={MARKERS} frames={LIVE_FRAMES} onTileError={onTileError} />);
    const radarImgs = Array.from(document.querySelectorAll("img")).filter((img) =>
      img.getAttribute("src")?.startsWith("/api/v1/weather/radar/tiles/"),
    );
    expect(radarImgs.length).toBeGreaterThan(0);
    fireEvent.error(radarImgs[0]);
    expect(onTileError).toHaveBeenCalled();
  });

  it("无标记时显示空态", () => {
    render(<RadarMap markers={[]} frames={DEMO_FRAMES} />);
    expect(screen.getByText("暂无站点标记")).toBeInTheDocument();
  });
});
