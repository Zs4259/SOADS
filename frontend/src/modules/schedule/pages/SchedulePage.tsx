import { useState } from "react";
import { Spin } from "antd";
import "../schedule.css";

/**
 * 多星调度模块（B）入口。
 * 模块 B 的完整前端由后端挂载在 /api/v1/schedule/，这里用 iframe 原样承载其全部页面。
 */
export default function SchedulePage() {
  const [loaded, setLoaded] = useState(false);

  return (
    <div className="schedule-embed">
      {!loaded ? (
        <div className="schedule-embed-loading">
          <Spin />
          <span>正在加载调度中心…</span>
        </div>
      ) : null}
      <iframe
        className="schedule-embed-frame"
        title="多星调度 · 调度中心"
        src="/api/v1/schedule/?v=20261223-dark"
        onLoad={() => setLoaded(true)}
      />
    </div>
  );
}
