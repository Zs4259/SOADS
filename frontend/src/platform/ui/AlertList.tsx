import type { Alert } from "../api/types";
import { SEVERITY_RANK, isSeverity } from "../utils/format";
import { utcEpochMs } from "../utils/time";
import { AlertCard } from "./AlertCard";

/** 按 critical > warning > watch > info，同级按 raised_at_utc 倒序（后端已排序，前端兜底保证一致）。 */
export function sortAlerts(alerts: Alert[]): Alert[] {
  return [...alerts].sort((a, b) => {
    const rankA = isSeverity(a.severity) ? SEVERITY_RANK[a.severity] : 99;
    const rankB = isSeverity(b.severity) ? SEVERITY_RANK[b.severity] : 99;
    if (rankA !== rankB) return rankA - rankB;
    return (utcEpochMs(b.raised_at_utc) ?? 0) - (utcEpochMs(a.raised_at_utc) ?? 0);
  });
}

export function AlertList({ alerts }: { alerts: Alert[] }) {
  const sorted = sortAlerts(alerts);
  return (
    <div style={{ display: "grid", gap: 12 }}>
      {sorted.map((alert) => (
        <AlertCard key={alert.id} alert={alert} />
      ))}
    </div>
  );
}
