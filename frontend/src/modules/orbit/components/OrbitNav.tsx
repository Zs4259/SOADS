import { Segmented } from "antd";
import { useLocation, useNavigate } from "react-router-dom";

const ITEMS = [
  { label: "总览", value: "/m/orbit" },
  { label: "交会预警", value: "/m/orbit/conjunctions" },
  { label: "3D 态势", value: "/m/orbit/globe" },
  { label: "预警播报", value: "/m/orbit/advisories" },
];

/** 模块 C 多页子导航：切换子页时保留 URL 上下文（satellite_id / start_utc / end_utc）。 */
export function OrbitNav() {
  const location = useLocation();
  const navigate = useNavigate();
  const current = ITEMS.find((it) => location.pathname === it.value)?.value ?? "/m/orbit";
  return (
    <Segmented
      options={ITEMS}
      value={current}
      onChange={(value) => navigate(`${String(value)}${location.search}`)}
      aria-label="轨道预警子页面"
    />
  );
}
