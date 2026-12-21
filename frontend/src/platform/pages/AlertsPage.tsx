import { useSearchParams } from "react-router-dom";
import { Button, Select, Tag } from "antd";
import type { KpiItem, Severity } from "../api/types";
import { useAlerts, useOverview } from "../api/hooks";
import { AlertList } from "../ui/AlertList";
import { KpiRow } from "../ui/KpiRow";
import { QueryState } from "../ui/QueryState";
import { SectionCard } from "../ui/SectionCard";
import { SEVERITY_LABELS, SEVERITY_LEVELS, isSeverity, severityLabel } from "../utils/format";
import { PageHeader } from "../shell/PageHeader";

export function AlertsPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const overview = useOverview();
  const moduleFilter = searchParams.get("module_id") ?? undefined;
  const severityParam = searchParams.get("severity");
  const severityFilter: Severity | undefined = isSeverity(severityParam) ? severityParam : undefined;
  const alertsQuery = useAlerts({ module_id: moduleFilter, severity: severityFilter });

  const updateFilter = (key: "module_id" | "severity", value: string | undefined) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true },
    );
  };
  const clearFilters = () => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        next.delete("module_id");
        next.delete("severity");
        return next;
      },
      { replace: true },
    );
  };

  const hasFilter = Boolean(moduleFilter || severityFilter);
  const moduleOptions = (overview.data?.modules ?? []).map((m) => ({
    value: m.module_id,
    label: m.module_title,
  }));
  const counts = alertsQuery.data?.counts;
  const countItems: KpiItem[] = counts
    ? [
        { key: "critical", label: "严重", value: counts.critical ?? 0, unit: "条", severity: "critical" },
        { key: "warning", label: "警告", value: counts.warning ?? 0, unit: "条", severity: "warning" },
        { key: "watch", label: "关注", value: counts.watch ?? 0, unit: "条", severity: "watch" },
        { key: "info", label: "提示", value: counts.info ?? 0, unit: "条", severity: "info" },
      ]
    : [];

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="告警中心"
        subtitle="统一四级告警 · 按严重级别与产生时间排序；筛选条件写入 URL"
        asOfUtc={alertsQuery.data?.as_of_utc}
      />
      {countItems.length ? <KpiRow items={countItems} /> : null}
      <SectionCard>
        <div style={{ display: "grid", gap: 12 }}>
          <div style={{ display: "flex", gap: 12, flexWrap: "wrap", alignItems: "center" }}>
            <Select
              allowClear
              placeholder="全部模块"
              style={{ minWidth: 160 }}
              options={moduleOptions}
              value={moduleFilter}
              onChange={(value) => updateFilter("module_id", value)}
              aria-label="按模块筛选"
            />
            <Select
              allowClear
              placeholder="全部级别"
              style={{ minWidth: 140 }}
              options={SEVERITY_LEVELS.map((s) => ({ value: s, label: SEVERITY_LABELS[s] }))}
              value={severityFilter}
              onChange={(value) => updateFilter("severity", value)}
              aria-label="按严重级筛选"
            />
            {moduleFilter ? (
              <Tag closable onClose={() => updateFilter("module_id", undefined)}>
                模块：
                {moduleOptions.find((o) => o.value === moduleFilter)?.label ?? moduleFilter}
              </Tag>
            ) : null}
            {severityFilter ? (
              <Tag closable onClose={() => updateFilter("severity", undefined)}>
                级别：{severityLabel(severityFilter)}
              </Tag>
            ) : null}
            {hasFilter ? (
              <Button size="small" onClick={clearFilters}>
                清除筛选
              </Button>
            ) : null}
          </div>
          <QueryState
            query={alertsQuery}
            isEmpty={(d) => d.items.length === 0}
            emptyText="当前没有符合条件的告警"
            emptyAction={
              hasFilter ? (
                <Button size="small" onClick={clearFilters}>
                  清除筛选
                </Button>
              ) : undefined
            }
          >
            {(data) => (
              <div style={{ display: "grid", gap: 12 }}>
                <div className="soads-alert-meta">共 {data.total} 条有效告警</div>
                <AlertList alerts={data.items} />
              </div>
            )}
          </QueryState>
        </div>
      </SectionCard>
    </div>
  );
}
