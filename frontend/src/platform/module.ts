import type { ComponentType, LazyExoticComponent } from "react";

export interface ModuleRoute {
  path: string; // "" 为模块首页；其余为相对子路径（如 "compare"）
  title: string; // 面包屑/子导航名称
  element: LazyExoticComponent<ComponentType>;
}

export interface ModuleDef {
  id: string; // 与后端目录一致：weather / schedule / orbit
  title: string; // 侧边栏名称
  subtitle?: string;
  owner: string; // "A" / "B" / "C"
  icon: ComponentType; // @ant-design/icons 图标组件
  order: number; // 侧边栏排序：10 / 20 / 30
  routes: ModuleRoute[]; // 至少一条
  prompts?: string[]; // 推荐问题，合并进 AI 助手首屏
}

const MODULE_ID_RE = /^[a-z0-9_]+$/;

export function validateModuleDef(def: ModuleDef | null | undefined): string | null {
  if (!def || typeof def !== "object") return "模块清单必须是对象";
  if (typeof def.id !== "string" || !MODULE_ID_RE.test(def.id)) {
    return `模块 id 非法：${String(def.id)}（仅小写字母/数字/下划线）`;
  }
  if (typeof def.title !== "string" || !def.title) return `模块 ${def.id} 缺少 title`;
  if (typeof def.order !== "number" || !Number.isFinite(def.order)) {
    return `模块 ${def.id} 的 order 必须是数字`;
  }
  if (!def.icon) return `模块 ${def.id} 缺少 icon`;
  if (!Array.isArray(def.routes) || def.routes.length === 0) {
    return `模块 ${def.id} 至少需要一条路由`;
  }
  const paths = new Set<string>();
  for (const route of def.routes) {
    if (
      !route ||
      typeof route.path !== "string" ||
      typeof route.title !== "string" ||
      !route.title ||
      !route.element
    ) {
      return `模块 ${def.id} 存在不合法的路由定义`;
    }
    if (route.path.startsWith("/")) return `模块 ${def.id} 的子路由必须使用相对路径：${route.path}`;
    if (paths.has(route.path)) return `模块 ${def.id} 存在重复路由：${route.path}`;
    paths.add(route.path);
  }
  return null;
}

/** 模块清单定义函数：开发模式下校验 id/order/routes，失败抛错。 */
export function defineModule(def: ModuleDef): ModuleDef {
  if (import.meta.env.DEV) {
    const error = validateModuleDef(def);
    if (error) throw new Error(`defineModule 校验失败：${error}`);
  }
  return def;
}
