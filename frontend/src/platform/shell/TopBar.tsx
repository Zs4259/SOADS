import { useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Badge, Button } from "antd";
import { BellOutlined, ReloadOutlined, RobotOutlined } from "@ant-design/icons";
import type { ModuleDef } from "../module";
import { usePlatformConfig } from "../context";
import { useOverview } from "../api/hooks";
import { useAssistant } from "../assistant/AssistantContext";
import { DemoBadge } from "../ui/DemoBadge";
import { UtcClock } from "../ui/UtcClock";
import { pageTitle } from "./title";

export function TopBar({ modules }: { modules: ModuleDef[] }) {
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const config = usePlatformConfig();
  const overview = useOverview();
  const { open } = useAssistant();
  const [refreshing, setRefreshing] = useState(false);

  const counts = overview.data?.alert_counts;
  const alertTotal = counts
    ? (counts.info ?? 0) + (counts.watch ?? 0) + (counts.warning ?? 0) + (counts.critical ?? 0)
    : 0;

  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      await queryClient.invalidateQueries({ type: "active" });
    } finally {
      setRefreshing(false);
    }
  };

  return (
    <header className="soads-topbar">
      <div className="soads-topbar-title">{pageTitle(location.pathname, modules)}</div>
      <div className="soads-topbar-right">
        <DemoBadge />
        <UtcClock />
        <Button
          size="small"
          icon={<ReloadOutlined />}
          loading={refreshing}
          onClick={handleRefresh}
        >
          {refreshing ? "刷新中…" : "刷新"}
        </Button>
        <Badge count={alertTotal} size="small" overflowCount={99} title={`共 ${alertTotal} 条有效告警`}>
          <Button size="small" icon={<BellOutlined />} onClick={() => navigate("/alerts")}>
            告警
          </Button>
        </Badge>
        {config.features.assistant ? (
          <Button size="small" type="primary" icon={<RobotOutlined />} onClick={open}>
            AI 助手
          </Button>
        ) : null}
      </div>
    </header>
  );
}
