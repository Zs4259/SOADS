import { DEFAULT_UTC_FORMAT, formatUtc } from "../utils/time";

export interface UtcTimeProps {
  value?: string | null;
  format?: string;
  withUtcSuffix?: boolean;
  className?: string;
}

/** 统一 UTC 时间展示；空值显示 "—"（悬浮"暂无数据"），不显示本地时间。 */
export function UtcTime({
  value,
  format = DEFAULT_UTC_FORMAT,
  withUtcSuffix = true,
  className,
}: UtcTimeProps) {
  const text = formatUtc(value, format);
  if (text === "—") {
    return (
      <span className="soads-null" title="暂无数据">
        —
      </span>
    );
  }
  return (
    <span className={`soads-utc-time${className ? ` ${className}` : ""}`}>
      {text}
      {withUtcSuffix ? " UTC" : ""}
    </span>
  );
}
