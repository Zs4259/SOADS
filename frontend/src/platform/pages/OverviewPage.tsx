import { Link } from "react-router-dom";
import { Button, Empty } from "antd";
import { FileTextOutlined } from "@ant-design/icons";
import type { Alert, OverviewModule } from "../api/types";
import { useOverview } from "../api/hooks";
import { usePlatformConfig } from "../context";
import { useAssistant } from "../assistant/AssistantContext";
import { AlertCard } from "../ui/AlertCard";
import { sortAlerts } from "../ui/AlertList";
import { FreshnessBadge } from "../ui/FreshnessBadge";
import { InfoBanner } from "../ui/InfoBanner";
import { KpiStat } from "../ui/KpiRow";
import { ModuleStatusTag } from "../ui/ModuleStatusTag";
import { QueryState } from "../ui/QueryState";
import { SectionCard } from "../ui/SectionCard";
import { SeverityBadge } from "../ui/SeverityBadge";
import { PageHeader } from "../shell/PageHeader";

function SummaryCard({ mod, alerts }: { mod: OverviewModule; alerts: Alert[] }) {
  const summary = mod.summary;
  const modAlerts = alerts.filter((a) => a.module_id === mod.module_id);
  const highest = modAlerts.length ? sortAlerts(modAlerts)[0] : undefined;
  const shownKpis = (summary.kpis ?? []).slice(0, 3);
  return (
    <SectionCard
      title={
        <span style={{ display: "inline-flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          {mod.module_title}
          <ModuleStatusTag status={mod.status} />
        </span>
      }
      extra={<Link to={`/m/${mod.module_id}`}>进入模块 →</Link>}
    >
      <div style={{ display: "grid", gap: 12 }}>
        <div style={{ display: "flex", gap: 8, alignItems: "flex-start", flexWrap: "wrap" }}>
          <SeverityBadge severity={summary.headline_severity ?? "info"} />
          <span style={{ fontWeight: 500 }}>{summary.headline}</span>
        </div>
        {mod.status === "unavailable" ? (
          <InfoBanner type="warning" message={mod.error ?? summary.notes ?? "模块暂不可用"} />
        ) : null}
        {mod.status === "degraded" ? (
          <InfoBanner type="warning" message="部分数据缺失，相关结论仅供参考" />
        ) : null}
        {shownKpis.length ? (
          <div
            className="soads-kpi-row"
            style={{ gridTemplateColumns: "repeat(auto-fit, minmax(120px, 1fr))" }}
          >
            {shownKpis.map((kpi) => (
              <KpiStat key={kpi.key} item={kpi} />
            ))}
          </div>
        ) : null}
        <div className="soads-alert-meta">
          <FreshnessBadge
            asOfUtc={summary.as_of_utc}
            stale={(summary.sources ?? []).some((s) => s.stale)}
          />
          {highest ? (
            <span style={{ display: "inline-flex", gap: 6, alignItems: "center" }}>
              最高告警级别：<SeverityBadge severity={highest.severity} />
            </span>
          ) : (
            <span>当前无告警</span>
          )}
        </div>
        {summary.notes ? (
          <div style={{ color: "var(--text-muted)", fontSize: 12 }}>{summary.notes}</div>
        ) : null}
      </div>
    </SectionCard>
  );
}

export function OverviewPage() {
  const config = usePlatformConfig();
  const overview = useOverview();
  const { openWithBrief } = useAssistant();
  const data = overview.data;

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="运行态势总览"
        subtitle="各业务模块摘要与当前有效告警自动聚合（新增模块无需修改首页）"
        asOfUtc={data?.as_of_utc}
        actions={
          <Button type="primary" icon={<FileTextOutlined />} onClick={openWithBrief}>
            生成简报
          </Button>
        }
      />
      {config.demo_mode ? (
        <InfoBanner type="info">当前为演示模式：各模块展示示例数据，非真实观测或预报。</InfoBanner>
      ) : null}
      <QueryState
        query={overview}
        isEmpty={(d) => d.modules.length === 0 && d.alerts.length === 0}
        emptyText="暂无可用模块"
        emptyAction={<Button onClick={() => overview.refetch()}>刷新</Button>}
      >
        {(snap) => (
          <div style={{ display: "grid", gap: 16 }}>
            {snap.modules.length === 0 ? (
              <InfoBanner type="info">暂无可用模块，请检查 modules.enabled 与模块加载状态。</InfoBanner>
            ) : (
              <div
                style={{
                  display: "grid",
                  gap: 16,
                  gridTemplateColumns: "repeat(auto-fit, minmax(320px, 1fr))",
                }}
              >
                {snap.modules.map((mod) => (
                  <SummaryCard key={mod.module_id} mod={mod} alerts={snap.alerts} />
                ))}
              </div>
            )}
            <SectionCard
              title="当前有效告警"
              extra={<Link to="/alerts">查看全部（{snap.alerts.length}） →</Link>}
            >
              {snap.alerts.length === 0 ? (
                <Empty description="当前没有有效告警" image={Empty.PRESENTED_IMAGE_SIMPLE} />
              ) : (
                <div style={{ display: "grid", gap: 12 }}>
                  {snap.alerts.slice(0, 5).map((alert) => (
                    <AlertCard key={alert.id} alert={alert} />
                  ))}
                </div>
              )}
            </SectionCard>
          </div>
        )}
      </QueryState>
    </div>
  );
}
