import { useMemo } from "react";
import { BrowserRouter } from "react-router-dom";
import { ConfigProvider, theme } from "antd";
import zhCN from "antd/locale/zh_CN";
import type { PublicConfig } from "./platform/api/types";
import { discoverModules } from "./platform/modules";
import { PlatformConfigProvider } from "./platform/context";
import { AssistantProvider } from "./platform/assistant/AssistantContext";
import { AppShell } from "./platform/shell/AppShell";

export default function App({ config }: { config: PublicConfig }) {
  const discovered = useMemo(
    () => discoverModules(config.modules_enabled),
    [config.modules_enabled],
  );

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: theme.darkAlgorithm,
        token: {
          colorPrimary: "#38BDF8",
          colorInfo: "#38BDF8",
          colorSuccess: "#22C55E",
          colorWarning: "#FB923C",
          colorError: "#F43F5E",
          colorBgBase: "#0B1220",
          colorBgContainer: "#111A2B",
          colorBgElevated: "#17233A",
          colorBorder: "#24324A",
          colorBorderSecondary: "#1B2942",
          colorText: "#E6EDF7",
          colorTextSecondary: "#9FB0C8",
          colorTextTertiary: "#7C8DA6",
          borderRadius: 6,
          fontFamily:
            "system-ui, -apple-system, 'Segoe UI', 'Microsoft YaHei', 'PingFang SC', sans-serif",
        },
      }}
    >
      <PlatformConfigProvider config={config}>
        <AssistantProvider modules={discovered.modules}>
          <BrowserRouter>
            <AppShell modules={discovered.modules} loadErrors={discovered.errors} />
          </BrowserRouter>
        </AssistantProvider>
      </PlatformConfigProvider>
    </ConfigProvider>
  );
}
