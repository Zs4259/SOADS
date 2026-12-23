import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Button, Empty, Slider, Tooltip } from "antd";
import {
  AimOutlined,
  MinusOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  PlusOutlined,
} from "@ant-design/icons";
import type { MapMarker } from "@/platform/api/types";
import { severityColor } from "@/platform/charts";
import { UtcTime } from "@/platform/ui";
import type { RadarFrames } from "../api";

const TILE_SIZE = 256;

export interface ViewState {
  lat: number;
  lon: number;
  zoom: number;
}

function worldSize(z: number): number {
  return TILE_SIZE * 2 ** z;
}

function lonToX(lon: number, z: number): number {
  return ((lon + 180) / 360) * worldSize(z);
}

function latToY(lat: number, z: number): number {
  const clamped = Math.max(-85.05112878, Math.min(85.05112878, lat));
  const rad = (clamped * Math.PI) / 180;
  const y = Math.log(Math.tan(Math.PI / 4 + rad / 2));
  return ((1 - y / Math.PI) / 2) * worldSize(z);
}

function xToLon(x: number, z: number): number {
  return (x / worldSize(z)) * 360 - 180;
}

function yToLat(y: number, z: number): number {
  const n = Math.PI - (2 * Math.PI * y) / worldSize(z);
  return (180 / Math.PI) * Math.atan(0.5 * (Math.exp(n) - Math.exp(-n)));
}

/** 根据站点范围计算初始视图（Web Mercator，适配容器大小）。 */
export function fitView(
  markers: Pick<MapMarker, "lat_deg" | "lon_deg">[],
  width: number,
  height: number,
  minZoom: number,
  maxZoom: number,
): ViewState {
  if (!markers.length) {
    return { lat: 35, lon: 105, zoom: Math.min(maxZoom, Math.max(minZoom, 4)) };
  }
  const lats = markers.map((m) => m.lat_deg);
  const lons = markers.map((m) => m.lon_deg);
  const minLat = Math.min(...lats);
  const maxLat = Math.max(...lats);
  const minLon = Math.min(...lons);
  const maxLon = Math.max(...lons);
  const spanX = Math.max(lonToX(maxLon, 0) - lonToX(minLon, 0), 1e-6);
  const spanY = Math.max(latToY(minLat, 0) - latToY(maxLat, 0), 1e-6);
  const fit = Math.min((width * 0.8) / spanX, (height * 0.72) / spanY);
  const zoom = Math.max(minZoom, Math.min(maxZoom, Math.floor(Math.log2(Math.max(fit, 1)))));
  return { lat: (minLat + maxLat) / 2, lon: (minLon + maxLon) / 2, zoom };
}

/**
 * 站点 + 雷达瓦片地图：Esri 底图与 RainViewer 雷达瓦片均经 SOADS 后端代理（前端不直连外网）。
 * 支持拖动平移、按钮缩放、雷达帧播放/拖动、点击站点选中。
 */
export function RadarMap({
  markers,
  frames,
  selectedId,
  onSelect,
  onTileError,
  height = 420,
}: {
  markers: MapMarker[];
  frames?: RadarFrames;
  selectedId?: string;
  onSelect?: (stationId: string) => void;
  onTileError?: () => void;
  height?: number;
}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{ x: number; y: number; lat: number; lon: number } | null>(null);
  const [size, setSize] = useState({ width: 640, height });
  const [view, setView] = useState<ViewState | null>(null);
  const [frameIndex, setFrameIndex] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);

  const minZoom = frames?.min_zoom ?? 3;
  const maxZoom = frames?.max_zoom ?? 8;

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const update = () => setSize({ width: Math.max(el.clientWidth, 240), height });
    update();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [height]);

  const frameList = frames?.available ? frames.frames ?? [] : [];
  const lastIndex = frameList.length - 1;
  const activeIndex = frameIndex !== null && frameIndex <= lastIndex ? frameIndex : lastIndex;
  const activeFrame = activeIndex >= 0 ? frameList[activeIndex] : undefined;
  const radarOn = Boolean(frames?.available && activeFrame);

  useEffect(() => {
    setFrameIndex(null);
    setPlaying(false);
  }, [frames?.generated_at_utc]);

  useEffect(() => {
    if (!playing || frameList.length < 2) return;
    const timer = window.setInterval(() => {
      setFrameIndex((prev) => {
        const current = prev === null ? lastIndex : prev;
        return (current + 1) % frameList.length;
      });
    }, 700);
    return () => window.clearInterval(timer);
  }, [playing, frameList.length, lastIndex]);

  const currentView = view ?? fitView(markers, size.width, size.height, minZoom, maxZoom);

  const tiles = useMemo(() => {
    if (!radarOn || !frames?.basemap_url_template || !activeFrame) return [];
    const z = currentView.zoom;
    const cx = lonToX(currentView.lon, z);
    const cy = latToY(currentView.lat, z);
    const x0 = Math.floor((cx - size.width / 2) / TILE_SIZE);
    const x1 = Math.floor((cx + size.width / 2) / TILE_SIZE);
    const y0 = Math.floor((cy - size.height / 2) / TILE_SIZE);
    const y1 = Math.floor((cy + size.height / 2) / TILE_SIZE);
    const count = 2 ** z;
    const out: { key: string; left: number; top: number; base: string; radar: string }[] = [];
    for (let tx = x0; tx <= x1; tx += 1) {
      for (let ty = y0; ty <= y1; ty += 1) {
        if (tx < 0 || ty < 0 || tx >= count || ty >= count) continue;
        out.push({
          key: `${z}/${tx}/${ty}`,
          left: tx * TILE_SIZE - cx + size.width / 2,
          top: ty * TILE_SIZE - cy + size.height / 2,
          base: frames.basemap_url_template
            .replace("{z}", String(z))
            .replace("{x}", String(tx))
            .replace("{y}", String(ty)),
          radar: activeFrame.tile_url_template
            .replace("{z}", String(z))
            .replace("{x}", String(tx))
            .replace("{y}", String(ty)),
        });
      }
    }
    return out;
  }, [radarOn, frames, activeFrame, currentView, size]);

  const zoomBy = (delta: number) => {
    const z = Math.max(minZoom, Math.min(maxZoom, currentView.zoom + delta));
    setView({ ...currentView, zoom: z });
  };

  const onPointerDown = (event: ReactPointerEvent<HTMLDivElement>) => {
    event.currentTarget.setPointerCapture?.(event.pointerId);
    dragRef.current = { x: event.clientX, y: event.clientY, lat: currentView.lat, lon: currentView.lon };
  };
  const onPointerMove = (event: ReactPointerEvent<HTMLDivElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const z = currentView.zoom;
    const wx = lonToX(drag.lon, z) - (event.clientX - drag.x);
    const wy = latToY(drag.lat, z) - (event.clientY - drag.y);
    setView({
      lat: Math.max(-80, Math.min(80, yToLat(wy, z))),
      lon: Math.max(-180, Math.min(180, xToLon(wx, z))),
      zoom: z,
    });
  };
  const onPointerUp = (event: ReactPointerEvent<HTMLDivElement>) => {
    dragRef.current = null;
    event.currentTarget.releasePointerCapture?.(event.pointerId);
  };

  if (!markers.length) {
    return <Empty description="暂无站点标记" />;
  }

  return (
    <div style={{ display: "grid", gap: 8 }}>
      <div
        ref={containerRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        role="application"
        aria-label={`站点与雷达地图，共 ${markers.length} 个站点`}
        style={{
          position: "relative",
          width: "100%",
          height,
          overflow: "hidden",
          borderRadius: "var(--radius)",
          border: "1px solid var(--border)",
          background: "var(--bg-base)",
          touchAction: "none",
          cursor: "grab",
          userSelect: "none",
        }}
      >
        {tiles.map((tile) => (
          <img
            key={`b-${tile.key}`}
            src={tile.base}
            alt=""
            draggable={false}
            style={{ position: "absolute", left: tile.left, top: tile.top, width: TILE_SIZE, height: TILE_SIZE }}
          />
        ))}
        {tiles.map((tile) => (
          <img
            key={`r-${tile.key}`}
            src={tile.radar}
            alt=""
            draggable={false}
            onError={onTileError}
            style={{
              position: "absolute",
              left: tile.left,
              top: tile.top,
              width: TILE_SIZE,
              height: TILE_SIZE,
              opacity: 0.72,
              pointerEvents: "none",
            }}
          />
        ))}
        {markers.map((marker) => {
          const z = currentView.zoom;
          const left =
            lonToX(marker.lon_deg, z) - lonToX(currentView.lon, z) + size.width / 2;
          const top = latToY(marker.lat_deg, z) - latToY(currentView.lat, z) + size.height / 2;
          const active = marker.id === selectedId;
          return (
            <button
              key={marker.id}
              type="button"
              title={marker.detail ?? marker.label}
              aria-label={`${marker.label}：${marker.status_label ?? ""}`}
              onPointerDown={(event) => event.stopPropagation()}
              onClick={(event) => {
                event.stopPropagation();
                onSelect?.(marker.id);
              }}
              style={{
                position: "absolute",
                left,
                top,
                transform: "translate(-50%, -50%)",
                display: "flex",
                alignItems: "center",
                gap: 4,
                padding: 0,
                border: "none",
                background: "transparent",
                cursor: "pointer",
                zIndex: 2,
              }}
            >
              <span
                style={{
                  width: active ? 14 : 10,
                  height: active ? 14 : 10,
                  borderRadius: "50%",
                  background: severityColor(marker.severity),
                  border: `2px solid ${active ? "var(--accent)" : "var(--bg-base)"}`,
                  boxShadow: active ? "0 0 0 2px var(--accent)" : undefined,
                }}
              />
              <span
                style={{
                  fontSize: 12,
                  color: "var(--text-primary)",
                  whiteSpace: "nowrap",
                  background: "var(--bg-elevated)",
                  padding: "0 4px",
                  borderRadius: 3,
                  border: "1px solid var(--border)",
                }}
              >
                {marker.label}
              </span>
            </button>
          );
        })}
        <div
          onPointerDown={(event) => event.stopPropagation()}
          style={{
            position: "absolute",
            right: 8,
            top: 8,
            display: "flex",
            flexDirection: "column",
            gap: 6,
            zIndex: 3,
          }}
        >
          <Button
            size="small"
            icon={<PlusOutlined />}
            onClick={() => zoomBy(1)}
            disabled={currentView.zoom >= maxZoom}
            aria-label="放大"
          />
          <Button
            size="small"
            icon={<MinusOutlined />}
            onClick={() => zoomBy(-1)}
            disabled={currentView.zoom <= minZoom}
            aria-label="缩小"
          />
          <Tooltip title="定位全部站点">
            <Button size="small" icon={<AimOutlined />} onClick={() => setView(null)} aria-label="定位全部站点" />
          </Tooltip>
        </div>
        <div
          style={{
            position: "absolute",
            left: 8,
            bottom: 6,
            fontSize: 11,
            color: "var(--text-muted)",
            zIndex: 3,
            background: "var(--bg-surface)",
            padding: "0 4px",
            borderRadius: 3,
          }}
        >
          {radarOn ? frames?.attribution ?? "雷达 © RainViewer · 底图 © Esri" : "离线示意底图（不加载在线瓦片）"}
        </div>
        {!radarOn ? (
          <div
            style={{
              position: "absolute",
              left: "50%",
              top: 12,
              transform: "translateX(-50%)",
              fontSize: 12,
              color: "var(--text-secondary)",
              background: "var(--bg-elevated)",
              border: "1px solid var(--border)",
              borderRadius: 999,
              padding: "2px 10px",
              zIndex: 3,
              whiteSpace: "nowrap",
            }}
          >
            {frames?.note ?? "雷达暂不可用"}
          </div>
        ) : null}
      </div>
      {radarOn && activeFrame ? (
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <Button
            size="small"
            icon={playing ? <PauseCircleOutlined /> : <PlayCircleOutlined />}
            onClick={() => setPlaying((prev) => !prev)}
            disabled={frameList.length < 2}
          >
            {playing ? "暂停" : "播放"}
          </Button>
          <div style={{ flex: 1, minWidth: 140 }}>
            <Slider
              min={0}
              max={Math.max(0, lastIndex)}
              value={Math.max(0, activeIndex)}
              onChange={(value) => {
                setPlaying(false);
                setFrameIndex(value);
              }}
              tooltip={{ formatter: null }}
            />
          </div>
          <span style={{ fontSize: 12, color: "var(--text-secondary)" }}>
            雷达帧 {activeIndex + 1}/{frameList.length} · <UtcTime value={activeFrame.time_utc} />
          </span>
        </div>
      ) : null}
    </div>
  );
}
