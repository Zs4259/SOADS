import { Button, message } from "antd";
import type { ColumnsType } from "antd/es/table";
import { ReloadOutlined } from "@ant-design/icons";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  DataTable,
  DemoBadge,
  InfoBanner,
  KpiRow,
  PageHeader,
  QueryState,
  SectionCard,
  SeverityBadge,
  UtcTime,
} from "@/platform/ui";
import { refreshExtremeWarnings, useExtremeWarnings } from "../api";
import type { ExtremeWeatherWarning } from "../api";
import { WeatherNav } from "../components/WeatherNav";

const COLUMNS: ColumnsType<ExtremeWeatherWarning> = [
  {
    title: "级别",
    key: "severity",
    width: 104,
    render: (_, record) => (
      <span style={{ display: "inline-flex", gap: 6, alignItems: "center", flexWrap: "wrap" }}>
        <SeverityBadge severity={record.severity} />
        <span style={{ fontSize: 11, color: "var(--text-muted)" }}>{record.color}</span>
      </span>
    ),
  },
  {
    title: "类型",
    key: "alert_type",
    width: 96,
    render: (_, record) => (
      <span
        style={{
          fontSize: 12,
          padding: "1px 7px",
          borderRadius: 4,
          border: "1px solid var(--border-strong)",
          color: "var(--text-primary)",
        }}
      >
        {record.alert_type}
      </span>
    ),
  },
  {
    title: "关注地区",
    key: "region",
    width: 118,
    render: (_, record) => (
      <span style={{ display: "grid", gap: 1 }}>
        <span>{record.matched_region_name}</span>
        {record.station_id ? (
          <span style={{ fontSize: 11, color: "var(--text-muted)" }}>{record.station_id}</span>
        ) : null}
      </span>
    ),
  },
  {
    title: "发布单位 / 地区",
    key: "issuer",
    width: 250,
    render: (_, record) => <span style={{ fontSize: 12 }}>{record.issuer ?? record.region ?? "—"}</span>,
  },
  {
    title: "预警标题（点击查看 NMC 原文）",
    key: "title",
    render: (_, record) =>
      record.source_url ? (
        <a href={record.source_url} target="_blank" rel="noreferrer">
          {record.title} ↗
        </a>
      ) : (
        <span>{record.title}</span>
      ),
  },
  {
    title: "发布时间（UTC）",
    key: "issued_at_utc",
    width: 168,
    sorter: (a, b) => Date.parse(a.issued_at_utc) - Date.parse(b.issued_at_utc),
    render: (_, record) => <UtcTime value={record.issued_at_utc} />,
  },
  {
    title: "来源",
    key: "source",
    width: 104,
    render: (_, record) => (
      <span style={{ fontSize: 11, color: "var(--text-muted)" }}>{record.source_name}</span>
    ),
  },
];

export default function ExtremeWarningsPage() {
  const query = useExtremeWarnings();
  const queryClient = useQueryClient();
  const [messageApi, messageContext] = message.useMessage();
  const refresh = useMutation({
    mutationFn: refreshExtremeWarnings,
    onSuccess: (data) => {
      queryClient.setQueryData(["weather", "extreme-warnings"], data);
      void queryClient.invalidateQueries({ queryKey: ["weather"] });
      messageApi.success(`已重新抓取：${data.as_of_utc ?? ""}`);
    },
    onError: () => messageApi.error("刷新失败，请稍后重试"),
  });

  const data = query.data;
  const demo = Boolean(data?.demo_mode);
  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="极端天气预警"
        subtitle="中央气象台 NMC 预警信号公开列表 · 仅显示关注地区（喀什 / 海事·上海 / 佳木斯 / 海南）的暴雨、暴雪、台风、寒潮、大风等极端天气预警，其余不相关预警不展示"
        asOfUtc={data?.as_of_utc}
        actions={
          <>
            {messageContext}
            <DemoBadge />
            <Button
              type="primary"
              icon={<ReloadOutlined />}
              loading={refresh.isPending || query.isFetching}
              disabled={demo}
              onClick={() => refresh.mutate()}
              title={demo ? "演示模式使用内置示例数据，不抓取上游" : "忽略缓存重新抓取 NMC 预警列表"}
            >
              {refresh.isPending ? "抓取中…" : "刷新预警"}
            </Button>
          </>
        }
      />
      <WeatherNav />
      {data?.demo_mode ? (
        <InfoBanner type="info" message="示例数据：演示模式使用确定性极端天气预警示例，非实时预报。" />
      ) : null}
      {data?.stale ? (
        <InfoBanner type="warning" message="当前显示的是上次抓取的缓存结果（上游暂不可达或数据已陈旧）。" />
      ) : null}
      <QueryState query={query} isEmpty={() => false}>
        {(d) => (
          <>
            <KpiRow items={d.kpis ?? []} />
            <SectionCard
              title="筛选范围（仅关注地区 + 极端天气类型）"
              extra={<span style={{ fontSize: 12, color: "var(--text-muted)" }}>配置位于 config/modules/weather.yaml · extreme_warnings</span>}
            >
              <div style={{ display: "grid", gap: 8 }}>
                <div style={{ display: "flex", flexWrap: "wrap", gap: 8, alignItems: "center" }}>
                  <span style={{ fontSize: 12, color: "var(--text-muted)" }}>关注地区：</span>
                  {(d.regions ?? []).map((r) => (
                    <span
                      key={r.key}
                      style={{
                        fontSize: 12,
                        padding: "2px 8px",
                        borderRadius: 4,
                        border: "1px solid var(--border)",
                        background: "var(--bg-elevated)",
                        color: "var(--text-primary)",
                      }}
                    >
                      {r.name}
                      {r.station_id ? `（${r.station_id}）` : ""} · {r.match_count} 条
                    </span>
                  ))}
                </div>
                <div style={{ fontSize: 12, color: "var(--text-secondary)", lineHeight: 1.7 }}>
                  <span style={{ color: "var(--text-muted)" }}>监测类型：</span>
                  {(d.types ?? []).join("、") || "—"}
                </div>
                <div style={{ fontSize: 12, color: "var(--text-muted)", lineHeight: 1.7 }}>
                  数据来源：{d.sources?.map((s) => s.name).join(" / ") || "中央气象台 NMC"}；本次来源共{" "}
                  {d.source_total} 条预警，命中关注地区/类型 {d.total} 条，已隐藏不相关预警{" "}
                  {d.excluded_count} 条。
                </div>
              </div>
            </SectionCard>
            <SectionCard
              title={`关注地区极端天气预警（${d.total}）`}
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  红色→严重 · 橙色→警告 · 黄色→关注 · 蓝色→提示 · 按级别/时间排序
                </span>
              }
            >
              <QueryState
                query={query}
                isEmpty={(x) => (x.items ?? []).length === 0}
                emptyText="关注地区当前没有生效的极端天气预警"
              >
                {() => (
                  <DataTable<ExtremeWeatherWarning>
                    columns={COLUMNS}
                    dataSource={d.items ?? []}
                    rowKey="id"
                    pagination={(d.items ?? []).length > 10 ? { pageSize: 10, showSizeChanger: false } : false}
                  />
                )}
              </QueryState>
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 10, lineHeight: 1.7 }}>
                数据为中央气象台 NMC 公开发布的当前生效预警信号（非本站自行生成）；系统只做地区与类型白名单过滤、
                颜色到四级告警的映射和展示，不改变官方预警内容。点击标题可打开 NMC 原文。
              </div>
            </SectionCard>
          </>
        )}
      </QueryState>
      {d_notes(data)}
    </div>
  );
}

function d_notes(data: { notes?: string | null } | undefined) {
  if (!data?.notes) return null;
  return (
    <div style={{ fontSize: 12, color: "var(--text-muted)", lineHeight: 1.7 }}>{data.notes}</div>
  );
}
