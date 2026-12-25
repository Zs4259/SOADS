import type { ColumnsType } from "antd/es/table";
import { DataTable, SeverityBadge, UtcTime } from "@/platform/ui";
import type { ConjunctionEvent } from "../api";
import { isDebrisLike, numText, objectTypeLabel, pcText } from "../utils";

function targetText(name: string, noradId: number, extra?: string | null): string {
  const suffix = extra ? ` · ${extra}` : "";
  return `${name}（NORAD ${noradId}${suffix}）`;
}

function buildColumns(compact: boolean): ColumnsType<ConjunctionEvent> {
  const cols: ColumnsType<ConjunctionEvent> = [
    {
      title: "风险级别",
      key: "severity",
      width: 104,
      render: (_, record) => (
        <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
          <SeverityBadge severity={record.severity} />
          {record.fast_approach ? <span style={{ fontSize: 11, color: "var(--text-muted)" }}>高速</span> : null}
        </span>
      ),
    },
    {
      title: "主星",
      key: "primary",
      render: (_, record) => targetText(record.primary.name, record.primary.norad_id, record.primary.satellite_id),
    },
    {
      title: "接近目标（次星）/ 类型",
      key: "secondary",
      render: (_, record) => (
        <span>
          <span>{targetText(record.secondary.name, record.secondary.norad_id)}</span>
          <span
            style={{
              marginLeft: 8,
              fontSize: 11,
              padding: "1px 6px",
              borderRadius: 4,
              border: "1px solid var(--border)",
              color: isDebrisLike(record.secondary.object_type)
                ? "var(--level-warning)"
                : "var(--text-secondary)",
            }}
          >
            {objectTypeLabel(record.secondary.object_type)}
          </span>
        </span>
      ),
    },
    {
      title: "TCA（UTC）",
      key: "tca_utc",
      width: 188,
      sorter: (a, b) => Date.parse(a.tca_utc) - Date.parse(b.tca_utc),
      render: (_, record) => <UtcTime value={record.tca_utc} />,
    },
    {
      title: "最小距离 km",
      key: "miss_distance_km",
      align: "right",
      width: 118,
      sorter: (a, b) => a.miss_distance_km - b.miss_distance_km,
      render: (_, record) => numText(record.miss_distance_km, 3),
    },
    {
      title: "相对速度 km/s",
      key: "relative_speed_km_s",
      align: "right",
      width: 128,
      sorter: (a, b) => a.relative_speed_km_s - b.relative_speed_km_s,
      render: (_, record) => numText(record.relative_speed_km_s, 3),
    },
  ];
  if (!compact) {
    cols.push(
      {
        title: "历元年龄 主/次（天）",
        key: "epoch_age",
        align: "right",
        width: 160,
        render: (_, record) => (
          <span style={{ color: record.primary_epoch_stale || record.secondary_epoch_stale ? "var(--level-warning)" : undefined }}>
            {numText(record.primary_epoch_age_days, 1)} / {numText(record.secondary_epoch_age_days, 1)}
            {record.primary_epoch_stale || record.secondary_epoch_stale ? "（陈旧）" : ""}
          </span>
        ),
      },
      {
        title: "Pc 演示值",
        key: "pc_demo",
        align: "right",
        width: 110,
        render: (_, record) => pcText(record.pc_demo),
      },
    );
  }
  return cols;
}

/** 接近事件表：点击行打开事件抽屉；compact 用于总览预览（不显示历元/Pc 列）。 */
export function ConjunctionTable({
  events,
  onSelect,
  compact = false,
}: {
  events: ConjunctionEvent[];
  onSelect: (eventId: string) => void;
  compact?: boolean;
}) {
  return (
    <DataTable<ConjunctionEvent>
      columns={buildColumns(compact)}
      dataSource={events}
      rowKey="event_id"
      emptyText="当前时间窗内无接近事件"
      pagination={!compact && events.length > 10 ? { pageSize: 10, showSizeChanger: false } : false}
      onRow={(record) => ({
        onClick: () => onSelect(record.event_id),
        style: { cursor: "pointer" },
      })}
    />
  );
}
