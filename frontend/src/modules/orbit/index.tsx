import { lazy } from "react";
import { RadarChartOutlined } from "@ant-design/icons";
import { defineModule } from "@/platform/module";

export default defineModule({
  id: "orbit",
  title: "轨道预警",
  subtitle: "空间天气 · 交会接近预警 · 3D 态势 · 预警播报",
  owner: "C",
  icon: RadarChartOutlined,
  order: 30,
  routes: [
    { path: "", title: "总览", element: lazy(() => import("./pages/OrbitPage")) },
    { path: "conjunctions", title: "交会预警", element: lazy(() => import("./pages/ConjunctionsPage")) },
    { path: "globe", title: "3D 态势", element: lazy(() => import("./pages/GlobePage")) },
    { path: "advisories", title: "预警播报", element: lazy(() => import("./pages/AdvisoriesPage")) },
  ],
  prompts: [
    "未来7天智慧天网一号 01A/01B 有哪些接近事件？有没有残骸接近？",
    "当前空间天气 Kp、F10.7 和地磁暴情况如何？",
    "当前空间天气 G 级和极光/极区吸收情况如何？有哪些生效中的预警播报？",
  ],
});
