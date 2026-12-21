import type { ReactNode } from "react";
import {
  AlertOutlined,
  EyeOutlined,
  InfoCircleOutlined,
  WarningOutlined,
} from "@ant-design/icons";
import { isSeverity, severityLabel } from "../utils/format";

const ICONS: Record<string, ReactNode> = {
  info: <InfoCircleOutlined aria-hidden />,
  watch: <EyeOutlined aria-hidden />,
  warning: <WarningOutlined aria-hidden />,
  critical: <AlertOutlined aria-hidden />,
};

/** 告警级别徽标：图标 + 中文级别 + 颜色 同时出现，颜色不单独承载语义。 */
export function SeverityBadge({
  severity,
  showLabel = true,
}: {
  severity: string | null | undefined;
  showLabel?: boolean;
}) {
  const level = isSeverity(severity) ? severity : "unknown";
  const color = level === "unknown" ? "var(--neutral)" : `var(--level-${level})`;
  const icon = ICONS[level] ?? <InfoCircleOutlined aria-hidden />;
  return (
    <span
      className="soads-badge"
      style={{
        color,
        borderColor: `color-mix(in srgb, ${color} 40%, transparent)`,
        background: `color-mix(in srgb, ${color} 14%, transparent)`,
      }}
      title={severityLabel(severity)}
    >
      {icon}
      {showLabel ? <span>{severityLabel(severity)}</span> : null}
    </span>
  );
}
