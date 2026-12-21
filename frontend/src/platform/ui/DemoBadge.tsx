import { ExperimentOutlined } from "@ant-design/icons";
import { usePlatformConfig } from "../context";

/** 演示数据标签：demo_mode=true 时常显。 */
export function DemoBadge({ show }: { show?: boolean }) {
  const config = usePlatformConfig();
  const visible = show ?? config.demo_mode;
  if (!visible) return null;
  return (
    <span
      className="soads-badge"
      style={{
        color: "var(--level-watch)",
        borderColor: "color-mix(in srgb, var(--level-watch) 40%, transparent)",
        background: "color-mix(in srgb, var(--level-watch) 14%, transparent)",
      }}
    >
      <ExperimentOutlined aria-hidden /> 演示数据
    </span>
  );
}
