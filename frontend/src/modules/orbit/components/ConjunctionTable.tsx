import type { ColumnsType } from "antd/es/table";
import { DataTable, SeverityBadge, UtcTime } from "@/platform/ui";
import type { ConjunctionEvent } from "../api";

function numText(value: number | null | undefined, digits: number): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toFixed(digits);
}

function targetText(name: string, noradId: number, extra?: string | null): string {
  const suffix = extra ? ` · ${extra}` : "";
  return `${name}（NORAD ${noradId}${suffix}）`;
}

function pcText(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return value.toExponential(2);
}

const COLUMNS: ColumnsType<ConjunctionEvent> = [
  {
    title: "风险级别",
    key: "severity",
    width: 110,
    render: (_, record) => <SeverityBadge severity={record.severity} />,
  },
  {
    title: "主星",
    key: "primary",
    render: (_, record) => targetText(record.primary.name, record.primary.norad_id, record.primary.satellite_id),
  },
  {
    title: "次星",
    key: "secondary",
    render: (_, record) => targetText(record.secondary.name, record.secondary.norad_id, record.secondary.object_group),
  },
  {
    title: "TCA（UTC）",
    key: "tca_utc",
    width: 190,
    render: (_, record) => <UtcTime value={record.tca_utc} />,
  },
  {
    title: "最小距离 km",
    key: "miss_distance_km",
    align: "right",
    width: 130,
    render: (_, record) => numText(record.miss_distance_km, 3),
  },
  {
    title: "相对速度 km/s",
    key: "relative_speed_km_s",
    align: "right",
    width: 140,
    render: (_, record) => numText(record.relative_speed_km_s, 3),
  },
  {
    title: "Pc 演示值",
    key: "pc_demo",
    align: "right",
    width: 130,
    render: (_, record) => pcText(record.pc_demo),
  },
];

/** 接近事件表：点击行打开事件抽屉。 */
export function ConjunctionTable({
  events,
  onSelect,
}: {
  events: ConjunctionEvent[];
  onSelect: (eventId: string) => void;
}) {
  return (
    <DataTable<ConjunctionEvent>
      columns={COLUMNS}
      dataSource={events}
      rowKey="event_id"
      emptyText="当前时间窗内无接近事件"
      pagination={events.length > 10 ? { pageSize: 10, showSizeChanger: false } : false}
      onRow={(record) => ({
        onClick: () => onSelect(record.event_id),
        style: { cursor: "pointer" },
      })}
    />
  );
}
