import { ArrowRightOutlined } from "@ant-design/icons";
import { Link } from "react-router-dom";
import type { Alert } from "../api/types";
import { ENTITY_TYPE_LABELS, formatValue } from "../utils/format";
import { formatUtc } from "../utils/time";
import { SeverityBadge } from "./SeverityBadge";
import { UtcTime } from "./UtcTime";

export function AlertCard({ alert }: { alert: Alert }) {
  const accent = `var(--level-${alert.severity})`;
  const metrics = Object.entries(alert.metrics ?? {});
  const entities = alert.entities ?? [];
  const sources = alert.sources ?? [];
  return (
    <article
      className="soads-alert-card"
      style={{
        borderLeftColor: accent,
        background: `color-mix(in srgb, ${accent} 6%, var(--bg-surface))`,
      }}
    >
      <div className="soads-alert-card-head">
        <SeverityBadge severity={alert.severity} />
        <span className="soads-alert-title">{alert.title}</span>
      </div>
      <div className="soads-alert-desc">{alert.description}</div>
      {entities.length ? (
        <div className="soads-alert-meta">
          {entities.map((e) => (
            <span key={`${e.type}:${e.id}`} className="soads-chip">
              {ENTITY_TYPE_LABELS[e.type] ?? e.type}：{e.id}
            </span>
          ))}
        </div>
      ) : null}
      {metrics.length ? (
        <div className="soads-alert-meta">
          {metrics.map(([key, value]) => (
            <span key={key} className="soads-utc-time">
              {key}: {formatValue(value)}
            </span>
          ))}
        </div>
      ) : null}
      <div className="soads-alert-meta">
        <span>
          有效期：<UtcTime value={alert.valid_from_utc} withUtcSuffix={false} /> ~{" "}
          <UtcTime value={alert.valid_to_utc} />
        </span>
        {sources.length ? (
          <span>
            来源：
            {sources
              .map(
                (s) =>
                  `${s.name}（${formatUtc(s.updated_at_utc)} UTC${s.stale ? "，陈旧" : ""}）`,
              )
              .join("、")}
          </span>
        ) : null}
      </div>
      <div className="soads-alert-meta">
        <Link to={alert.deep_link}>
          前往模块 <ArrowRightOutlined aria-hidden />
        </Link>
      </div>
    </article>
  );
}
