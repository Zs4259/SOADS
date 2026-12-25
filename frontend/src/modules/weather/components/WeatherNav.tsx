import { Segmented } from "antd";
import { useLocation, useNavigate } from "react-router-dom";

const ITEMS = [
  { label: "态势总览", value: "/m/weather" },
  { label: "极端天气预警", value: "/m/weather/warnings" },
];

/** 气象态势子导航：切换页面时保留 URL 上下文（station_id / start_utc / end_utc）。 */
export function WeatherNav() {
  const location = useLocation();
  const navigate = useNavigate();
  const current = ITEMS.find((it) => location.pathname === it.value)?.value ?? "/m/weather";
  return (
    <Segmented
      options={ITEMS}
      value={current}
      onChange={(value) => navigate(`${String(value)}${location.search}`)}
      aria-label="气象态势子页面"
    />
  );
}
