import { useEffect } from "react";
import { Route, Routes, useLocation } from "react-router-dom";
import type { ModuleDef } from "../module";
import { usePlatformConfig } from "../context";
import { InfoBanner } from "../ui/InfoBanner";
import { OverviewPage } from "../pages/OverviewPage";
import { AlertsPage } from "../pages/AlertsPage";
import { PlatformStatusPage } from "../pages/PlatformStatusPage";
import { SystemPage } from "../pages/SystemPage";
import { NotFound } from "../pages/NotFound";
import { AssistantDrawer } from "../assistant/AssistantDrawer";
import { Sidebar } from "./Sidebar";
import { TopBar } from "./TopBar";
import { ModuleBoundary } from "./ModuleBoundary";
import { pageTitle } from "./title";

export function AppShell({
  modules,
  loadErrors = [],
}: {
  modules: ModuleDef[];
  loadErrors?: string[];
}) {
  const location = useLocation();
  const config = usePlatformConfig();

  useEffect(() => {
    const title = pageTitle(location.pathname, modules);
    document.title = title === "首页" ? config.app.name : `${title} · ${config.app.name}`;
  }, [location.pathname, modules, config.app.name]);

  return (
    <div className="soads-shell">
      <Sidebar modules={modules} />
      <div className="soads-main">
        <TopBar modules={modules} />
        <main className="soads-content">
          {loadErrors.length ? (
            <div style={{ marginBottom: 16 }}>
              <InfoBanner type="warning">
                部分模块清单校验失败并已忽略：{loadErrors.join("；")}
              </InfoBanner>
            </div>
          ) : null}
          <Routes>
            <Route path="/" element={<OverviewPage />} />
            {modules.flatMap((mod) =>
              mod.routes.map((route) => {
                const path = route.path === "" ? `/m/${mod.id}` : `/m/${mod.id}/${route.path}`;
                const Element = route.element;
                return (
                  <Route
                    key={path}
                    path={path}
                    element={
                      <ModuleBoundary module={mod}>
                        <Element />
                      </ModuleBoundary>
                    }
                  />
                );
              }),
            )}
            <Route path="/alerts" element={<AlertsPage />} />
            <Route path="/platform/status" element={<PlatformStatusPage />} />
            <Route path="/system" element={<SystemPage />} />
            <Route path="*" element={<NotFound />} />
          </Routes>
        </main>
      </div>
      <AssistantDrawer />
    </div>
  );
}
