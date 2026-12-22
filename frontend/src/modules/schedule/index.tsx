import { lazy } from "react";
import { ScheduleOutlined } from "@ant-design/icons";
import { defineModule } from "@/platform/module";

export default defineModule({
  id: "schedule",
  title: "多星调度",
  subtitle: "气象感知多星多站调度",
  owner: "B",
  icon: ScheduleOutlined,
  order: 20,
  routes: [
    { path: "", title: "调度中心", element: lazy(() => import("./pages/SchedulePage")) },
  ],
});
