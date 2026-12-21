import { useEffect, useState } from "react";
import { usePlatformConfig } from "../context";
import { FULL_UTC_FORMAT, formatUtc, nowUtc, toIsoZ } from "../utils/time";

/** 顶栏 UTC 时钟：真实模式每秒走时；演示模式固定显示 demo_as_of_utc 并标注"演示时钟"。 */
export function UtcClock() {
  const config = usePlatformConfig();
  const [now, setNow] = useState(() => toIsoZ(nowUtc()));

  useEffect(() => {
    setNow(toIsoZ(nowUtc()));
    if (config.demo_mode) return;
    const timer = window.setInterval(() => setNow(toIsoZ(nowUtc())), 1000);
    return () => window.clearInterval(timer);
  }, [config.demo_mode, config.demo_as_of_utc]);

  const style = { color: "var(--text-secondary)", fontSize: 12 };
  if (config.demo_mode) {
    return (
      <span className="soads-utc-time" style={style} title="演示模式固定时钟">
        演示时钟 {formatUtc(config.demo_as_of_utc, "YYYY-MM-DD HH:mm")} UTC
      </span>
    );
  }
  return (
    <span className="soads-utc-time" style={style}>
      {formatUtc(now, FULL_UTC_FORMAT)} UTC
    </span>
  );
}
