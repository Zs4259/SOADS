import { Table, type TableProps } from "antd";

export type DataTableProps<T extends object> = TableProps<T> & { emptyText?: string };

/** AntD Table 封装：统一空态文案与紧凑密度；数字列可用 className="soads-utc-time"。 */
export function DataTable<T extends object>({
  emptyText = "暂无数据",
  pagination = false,
  size = "small",
  ...rest
}: DataTableProps<T>) {
  return (
    <Table<T>
      size={size}
      pagination={pagination}
      locale={{ emptyText: <span className="soads-null" title="暂无数据">{emptyText}</span> }}
      {...rest}
    />
  );
}
