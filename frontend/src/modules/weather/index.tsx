import { lazy } from "react";
import { CloudOutlined } from "@ant-design/icons";
import { defineModule } from "@/platform/module";

export default defineModule({
  id: "weather",
  title: "气象态势",
  subtitle: "多站雨衰/阵风监测 · 极端天气预警",
  owner: "A",
  icon: CloudOutlined,
  order: 10,
  routes: [
    { path: "", title: "态势总览", element: lazy(() => import("./pages/WeatherOverview")) },
    { path: "warnings", title: "极端天气预警", element: lazy(() => import("./pages/ExtremeWarningsPage")) },
  ],
  prompts: [
    "未来24小时哪个地面站受雨衰影响最大？",
    "当前有哪些站点触发了阵风告警？",
    "我关注的地面站所在地区现在有哪些极端天气预警？",
  ],
});
