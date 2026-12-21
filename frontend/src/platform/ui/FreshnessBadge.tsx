import { formatUtc, nowUtc, utcEpochMs } from "../utils/time";

export interface FreshnessBadgeProps {
  asOfUtc?: string | null;
  stale?: boolean;
  staleAfterSeconds?: number;
}

/** 数据截至与陈旧提示；超时或后端标记 stale 时显示"陈旧"。 */
export function FreshnessBadge({ asOfUtc, stale, staleAfterSeconds }: FreshnessBadgeProps) {
  if (!asOfUtc) {
    return (
      <span className="soads-null" title="暂无数据">
        —
      </span>
    );
  }
  let isStale = Boolean(stale);
  if (!isStale && staleAfterSeconds !== undefined) {
    const asOf = utcEpochMs(asOfUtc);
    if (asOf !== null) {
      isStale = nowUtc().valueOf() - asOf > staleAfterSeconds * 1000;
    }
  }
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 6,
        fontSize: 12,
        color: "var(--text-muted)",
      }}
    >
      <span>数据截至 {formatUtc(asOfUtc)} UTC</span>
      {isStale ? (
        <span
          className="soads-badge"
          style={{
            color: "var(--level-watch)",
            borderColor: "color-mix(in srgb, var(--level-watch) 40%, transparent)",
            background: "color-mix(in srgb, var(--level-watch) 14%, transparent)",
          }}
        >
          陈旧
        </span>
      ) : null}
    </span>
  );
}
