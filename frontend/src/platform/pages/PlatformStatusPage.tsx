import type { ModuleStatusItem } from "../api/types";
import { usePlatformStatus } from "../api/hooks";
import { DataTable } from "../ui/DataTable";
import { InfoBanner } from "../ui/InfoBanner";
import { ModuleStatusTag } from "../ui/ModuleStatusTag";
import { QueryState } from "../ui/QueryState";
import { SectionCard } from "../ui/SectionCard";
import { PageHeader } from "../shell/PageHeader";

const COLUMNS = [
  { title: "模块 ID", dataIndex: "module_id", key: "module_id" },
  { title: "名称", dataIndex: "title", key: "title" },
  { title: "负责人", dataIndex: "owner", key: "owner" },
  { title: "版本", dataIndex: "version", key: "version" },
  {
    title: "状态",
    dataIndex: "status",
    key: "status",
    render: (value: string) => <ModuleStatusTag status={value} />,
  },
  {
    title: "能力",
    dataIndex: "capabilities",
    key: "capabilities",
    render: (value: string[]) => value.join(", "),
  },
  {
    title: "健康",
    dataIndex: "health",
    key: "health",
    render: (value: unknown) =>
      value ? <span className="soads-utc-time">{JSON.stringify(value)}</span> : "—",
  },
];

export function PlatformStatusPage() {
  const query = usePlatformStatus();
  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="平台状态"
        subtitle="模块加载、能力与健康诊断（GET /api/v1/platform/status）"
        asOfUtc={query.data?.generated_at_utc}
      />
      <QueryState query={query}>
        {(status) => (
          <div style={{ display: "grid", gap: 16 }}>
            {status.failures.length ? (
              <InfoBanner type="error">
                模块加载失败：
                {status.failures.map((f) => `${f.name}（${f.reason}）`).join("；")}
              </InfoBanner>
            ) : null}
            <SectionCard title="概要">
              <div className="soads-alert-meta">
                <span>状态：{status.status === "ok" ? "正常" : "降级"}</span>
                <span>版本：{status.version}</span>
                <span>API：{status.api_version ?? "v1"}</span>
                <span>演示模式：{status.demo_mode ? "是" : "否"}</span>
              </div>
            </SectionCard>
            <SectionCard title="模块清单">
              <DataTable<ModuleStatusItem>
                rowKey="module_id"
                dataSource={status.modules}
                columns={COLUMNS}
                emptyText="暂无已加载模块"
              />
            </SectionCard>
          </div>
        )}
      </QueryState>
    </div>
  );
}
