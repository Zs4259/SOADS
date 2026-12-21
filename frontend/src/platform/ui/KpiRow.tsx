import type { KpiItem } from "../api/types";
import { formatValue } from "../utils/format";

export function KpiStat({ item }: { item: KpiItem }) {
  const hasValue = item.value !== null && item.value !== undefined;
  const color = item.severity ? `var(--level-${item.severity})` : "var(--text-primary)";
  return (
    <div className="soads-kpi">
      <div className="soads-kpi-label">{item.label}</div>
      <div className="soads-kpi-value" style={{ color }}>
        <span title={hasValue ? undefined : "暂无数据"}>{formatValue(item.value)}</span>
        {item.unit && hasValue ? <span className="soads-kpi-unit">{item.unit}</span> : null}
      </div>
      {item.hint ? <div className="soads-kpi-hint">{item.hint}</div> : null}
    </div>
  );
}

export function KpiRow({ items }: { items: KpiItem[] }) {
  if (!items.length) return null;
  return (
    <div className="soads-kpi-row">
      {items.map((item) => (
        <KpiStat key={item.key} item={item} />
      ))}
    </div>
  );
}
