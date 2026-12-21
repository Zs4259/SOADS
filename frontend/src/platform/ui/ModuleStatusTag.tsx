import type { ReactNode } from "react";
import { CheckCircleOutlined, CloseCircleOutlined, WarningOutlined } from "@ant-design/icons";

const STATUS_MAP: Record<string, { label: string; color: string; icon: ReactNode }> = {
  ok: { label: "正常", color: "var(--ok)", icon: <CheckCircleOutlined aria-hidden /> },
  degraded: {
    label: "降级",
    color: "var(--level-watch)",
    icon: <WarningOutlined aria-hidden />,
  },
  unavailable: {
    label: "不可用",
    color: "var(--level-critical)",
    icon: <CloseCircleOutlined aria-hidden />,
  },
};

export function ModuleStatusTag({ status }: { status: string }) {
  const item = STATUS_MAP[status] ?? {
    label: "未知",
    color: "var(--neutral)",
    icon: <WarningOutlined aria-hidden />,
  };
  return (
    <span
      className="soads-badge"
      style={{
        color: item.color,
        borderColor: `color-mix(in srgb, ${item.color} 40%, transparent)`,
        background: `color-mix(in srgb, ${item.color} 14%, transparent)`,
      }}
    >
      {item.icon}
      {item.label}
    </span>
  );
}
