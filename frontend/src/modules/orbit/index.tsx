import { lazy } from "react";
import { RadarChartOutlined } from "@ant-design/icons";
import { defineModule } from "@/platform/module";

export default defineModule({
  id: "orbit",
  title: "轨道预警",
  subtitle: "空间天气 · 轨道衰减 · 交会接近预警",
  owner: "C",
  icon: RadarChartOutlined,
  order: 30,
  routes: [
    { path: "", title: "轨道预警", element: lazy(() => import("./pages/OrbitPage")) },
  ],
  prompts: [
    "未来7天智慧天网一号 01A/01B 有哪些接近事件？",
    "当前空间天气 Kp、F10.7 和地磁暴情况如何？",
    "最近哪颗卫星的高度衰减最快？",
  ],
});
