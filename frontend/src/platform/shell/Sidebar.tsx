import { useMemo, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { Button, Menu, type MenuProps } from "antd";
import {
  BellOutlined,
  CodeOutlined,
  HomeOutlined,
  MenuFoldOutlined,
  MenuUnfoldOutlined,
  MonitorOutlined,
  RobotOutlined,
} from "@ant-design/icons";
import type { ModuleDef } from "../module";
import { usePlatformConfig } from "../context";
import { useAssistant } from "../assistant/AssistantContext";

type MenuItem = NonNullable<MenuProps["items"]>[number];

export function Sidebar({ modules }: { modules: ModuleDef[] }) {
  const config = usePlatformConfig();
  const location = useLocation();
  const { open } = useAssistant();
  const [collapsed, setCollapsed] = useState(false);

  const selectedKey = useMemo(() => {
    const p = location.pathname;
    if (p === "/") return "/";
    if (p.startsWith("/alerts")) return "/alerts";
    if (p.startsWith("/platform/status")) return "/platform/status";
    if (p.startsWith("/system")) return "/system";
    const mod = modules.find((m) => p === `/m/${m.id}` || p.startsWith(`/m/${m.id}/`));
    return mod ? `/m/${mod.id}` : p;
  }, [location.pathname, modules]);

  const moduleItems: MenuItem[] = modules.map((m) => {
    const Icon = m.icon;
    return {
      key: `/m/${m.id}`,
      icon: <Icon />,
      label: <Link to={`/m/${m.id}`}>{m.title}</Link>,
    };
  });
  const platformItems: MenuItem[] = [
    {
      key: "/alerts",
      icon: <BellOutlined />,
      label: <Link to="/alerts">告警中心</Link>,
    },
    {
      key: "/platform/status",
      icon: <MonitorOutlined />,
      label: <Link to="/platform/status">平台状态</Link>,
    },
    {
      key: "/system",
      icon: <CodeOutlined />,
      label: <Link to="/system">接口与日志</Link>,
    },
  ];
  const items: MenuProps["items"] = collapsed
    ? [
        { key: "/", icon: <HomeOutlined />, label: <Link to="/">首页</Link> },
        ...moduleItems,
        ...platformItems,
      ]
    : [
        { key: "/", icon: <HomeOutlined />, label: <Link to="/">首页</Link> },
        ...(moduleItems.length
          ? [{ type: "group" as const, label: "业务模块", children: moduleItems }]
          : []),
        { type: "group" as const, label: "平台", children: platformItems },
      ];

  return (
    <aside className={`soads-sidebar${collapsed ? " is-collapsed" : ""}`} aria-label="主导航">
      <div className="soads-sidebar-brand">
        <span className="brand-mark">SOADS</span>
        {!collapsed ? <span className="brand-sub">运控辅助决策</span> : null}
      </div>
      <nav className="soads-sidebar-nav">
        <Menu
          mode="inline"
          inlineCollapsed={collapsed}
          selectedKeys={[selectedKey]}
          items={items}
          style={{ background: "transparent", borderInlineEnd: 0 }}
        />
      </nav>
      <div className="soads-sidebar-footer" style={{ display: "grid", gap: 8 }}>
        {config.features.assistant ? (
          <Button
            type={collapsed ? "text" : "primary"}
            block
            icon={<RobotOutlined />}
            onClick={open}
            title="AI 运控助手"
          >
            {collapsed ? null : "AI 运控助手"}
          </Button>
        ) : null}
        <Button
          type="text"
          size="small"
          icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
          onClick={() => setCollapsed((v) => !v)}
          aria-label={collapsed ? "展开侧边栏" : "折叠侧边栏"}
          title={collapsed ? "展开侧边栏" : "折叠侧边栏"}
        >
          {collapsed ? null : "折叠"}
        </Button>
      </div>
    </aside>
  );
}
