import { Fragment, useMemo } from "react";
import { AlertOutlined, WarningOutlined } from "@ant-design/icons";
import { Empty, Tooltip } from "antd";
import type { GanttLane, GanttMarker, GanttSpec, GanttTask } from "../api/types";
import { useCatalog } from "../api/hooks";
import { formatEpochMsUtc, utcEpochMs } from "../utils/time";
import { ChartHeader } from "./ChartHeader";
import { CHART_TOKENS, SERIES_COLORS } from "./chartTheme";

function pct(timeUtc: string, startMs: number, spanMs: number): number {
  const ms = utcEpochMs(timeUtc) ?? startMs;
  return Math.max(0, Math.min(100, ((ms - startMs) / spanMs) * 100));
}

function fmtTime(iso: string | null | undefined): string {
  const ms = utcEpochMs(iso);
  return ms === null ? "—" : formatEpochMsUtc(ms, "YYYY-MM-DD HH:mm");
}

/** 多资源时间计划甘特图：CSS 时间轴，按 window 百分比定位；按 station_id 分组；冲突/未分配用描边+图标。 */
export function GanttChart({
  spec,
  onTaskClick,
}: {
  spec: GanttSpec;
  onTaskClick?: (task: GanttTask) => void;
}) {
  const catalog = useCatalog();
  const lanes = spec.lanes ?? [];
  const tasks = spec.tasks ?? [];
  const markers = spec.markers ?? [];
  const startMs = utcEpochMs(spec.window.start_utc) ?? 0;
  const endMs = utcEpochMs(spec.window.end_utc) ?? startMs + 1;
  const spanMs = Math.max(1, endMs - startMs);

  const stationName = (id: string | null | undefined) =>
    catalog.data?.stations.find((s) => s.id === id)?.name ?? id ?? "";

  const groups = useMemo(() => {
    const byStation = new Map<string, GanttLane[]>();
    for (const lane of lanes) {
      const key = lane.station_id ?? "";
      if (!byStation.has(key)) byStation.set(key, []);
      byStation.get(key)!.push(lane);
    }
    return Array.from(byStation.entries());
  }, [lanes]);

  const tasksByLane = useMemo(() => {
    const map = new Map<string, GanttTask[]>();
    for (const task of tasks) {
      if (!map.has(task.lane_id)) map.set(task.lane_id, []);
      map.get(task.lane_id)!.push(task);
    }
    return map;
  }, [tasks]);

  const markersByLane = useMemo(() => {
    const map = new Map<string, GanttMarker[]>();
    for (const marker of markers) {
      if (!map.has(marker.lane_id)) map.set(marker.lane_id, []);
      map.get(marker.lane_id)!.push(marker);
    }
    return map;
  }, [markers]);

  if (!lanes.length) {
    return (
      <div style={{ display: "grid", gap: 8 }}>
        <ChartHeader title={spec.title} subtitle={spec.subtitle} />
        <Empty description="暂无计划数据" />
      </div>
    );
  }

  const ticks = [0, 25, 50, 75, 100].map((p) => startMs + (spanMs * p) / 100);

  return (
    <div style={{ display: "grid", gap: 8 }}>
      <ChartHeader title={spec.title} subtitle={spec.subtitle} />
      <div className="soads-gantt-scroll">
        <div className="soads-gantt">
          <div className="soads-gantt-row soads-gantt-axis">
            <div className="soads-gantt-label-col">UTC 时间</div>
            <div className="soads-gantt-track-col">
              {ticks.map((ms, idx) => (
                <span key={idx} className="soads-gantt-tick" style={{ left: `${idx * 25}%` }}>
                  {formatEpochMsUtc(ms, "MM-DD HH:mm")}
                </span>
              ))}
            </div>
          </div>
          {groups.map(([stationId, groupLanes]) => (
            <Fragment key={stationId || "ungrouped"}>
              {stationId ? (
                <div className="soads-gantt-row is-group">
                  <div className="soads-gantt-group-label">
                    {stationName(stationId)}（{stationId}）
                  </div>
                </div>
              ) : null}
              {groupLanes.map((lane) => {
                const laneStatus = lane.status ?? "available";
                return (
                  <div className="soads-gantt-row" key={lane.id}>
                    <div className="soads-gantt-label-col">
                      <span
                        style={{
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap",
                        }}
                        title={`${lane.label} · ${lane.band ?? "other"} · ${laneStatus}`}
                      >
                        {lane.label}
                      </span>
                      {laneStatus !== "available" ? (
                        <span
                          className="soads-chip"
                          style={{
                            color:
                              laneStatus === "degraded"
                                ? "var(--level-watch)"
                                : "var(--level-critical)",
                          }}
                        >
                          {laneStatus === "degraded" ? "降级" : "不可用"}
                        </span>
                      ) : null}
                    </div>
                    <div className="soads-gantt-track-col has-grid">
                      {(tasksByLane.get(lane.id) ?? []).map((task) => {
                        const left = pct(task.start_utc, startMs, spanMs);
                        const right = pct(task.end_utc, startMs, spanMs);
                        const width = Math.max(0.8, right - left);
                        const isConflict = task.status === "conflict";
                        const isUnassigned = task.status === "unassigned";
                        const isPlanned = !isConflict && !isUnassigned;
                        const title = (
                          <div style={{ display: "grid", gap: 2 }}>
                            <strong>
                              {task.label}
                              {task.satellite_id ? `（${task.satellite_id}）` : ""}
                            </strong>
                            <span>
                              {fmtTime(task.start_utc)} ~ {fmtTime(task.end_utc)} UTC
                            </span>
                            {task.detail ? <span>{task.detail}</span> : null}
                          </div>
                        );
                        return (
                          <Tooltip key={task.id} title={title}>
                            <button
                              type="button"
                              className={`soads-gantt-task${isConflict ? " is-conflict" : ""}${
                                isUnassigned ? " is-unassigned" : ""
                              }`}
                              style={{
                                left: `${left}%`,
                                width: `${width}%`,
                                backgroundColor: isPlanned
                                  ? SERIES_COLORS[0]
                                  : "var(--bg-elevated)",
                                color: isPlanned ? CHART_TOKENS.bgBase : "var(--text-primary)",
                              }}
                              onClick={() => onTaskClick?.(task)}
                              aria-label={`${task.label}，${fmtTime(task.start_utc)} 至 ${fmtTime(
                                task.end_utc,
                              )} UTC${isConflict ? "，冲突" : isUnassigned ? "，未分配" : ""}`}
                            >
                              {isConflict ? <AlertOutlined aria-hidden /> : null}
                              {isUnassigned ? <WarningOutlined aria-hidden /> : null}
                              <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>
                                {task.label}
                              </span>
                            </button>
                          </Tooltip>
                        );
                      })}
                      {(markersByLane.get(lane.id) ?? []).map((marker) => (
                        <div
                          key={marker.id}
                          className={`soads-gantt-marker is-${marker.kind ?? "event"}`}
                          style={{ left: `${pct(marker.time_utc, startMs, spanMs)}%` }}
                          title={`${marker.label} · ${fmtTime(marker.time_utc)} UTC`}
                        >
                          <span className="soads-gantt-marker-label">{marker.label}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                );
              })}
            </Fragment>
          ))}
        </div>
      </div>
      {markers.length ? (
        <div className="soads-chart-legend">
          <span className="soads-legend-item" style={{ color: "var(--accent)" }}>
            <span className="soads-legend-swatch" style={{ borderTopStyle: "dashed" }} aria-hidden />
            <span style={{ color: "var(--text-secondary)" }}>换星准备 / 维护 / 事件标记</span>
          </span>
          <span className="soads-legend-item" style={{ color: "var(--level-critical)" }}>
            <AlertOutlined aria-hidden />
            <span style={{ color: "var(--text-secondary)" }}>冲突任务</span>
          </span>
          <span className="soads-legend-item" style={{ color: "var(--level-warning)" }}>
            <WarningOutlined aria-hidden />
            <span style={{ color: "var(--text-secondary)" }}>未分配任务</span>
          </span>
        </div>
      ) : null}
    </div>
  );
}
