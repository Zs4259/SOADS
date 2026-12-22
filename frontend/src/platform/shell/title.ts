import type { ModuleDef } from "../module";

export function pageTitle(pathname: string, modules: ModuleDef[]): string {
  if (pathname === "/") return "首页";
  if (pathname === "/alerts" || pathname.startsWith("/alerts/")) return "告警中心";
  if (pathname === "/platform/status") return "平台状态";
  if (pathname === "/system") return "接口与日志";
  const mod = modules.find(
    (m) => pathname === `/m/${m.id}` || pathname.startsWith(`/m/${m.id}/`),
  );
  if (mod) return mod.title;
  return "页面不存在";
}
