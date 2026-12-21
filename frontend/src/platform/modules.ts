import type { ModuleDef } from "./module";
import { validateModuleDef } from "./module";

export interface ModuleCandidate {
  dir: string;
  def: ModuleDef;
}

export interface DiscoveredModules {
  modules: ModuleDef[];
  errors: string[];
}

/** 纯函数：校验、去重、按 order 排序并按 modules_enabled 过滤。 */
export function selectModules(candidates: ModuleCandidate[], enabled?: string[]): DiscoveredModules {
  const errors: string[] = [];
  const modules: ModuleDef[] = [];
  const seen = new Set<string>();
  const enabledSet = enabled ? new Set(enabled) : null;

  for (const { dir, def } of candidates) {
    const error = validateModuleDef(def);
    if (error) {
      errors.push(`模块目录 ${dir}：${error}`);
      continue;
    }
    if (def.id !== dir) {
      errors.push(`模块目录 ${dir}：清单 id ${def.id} 必须与目录名一致`);
      continue;
    }
    if (seen.has(def.id)) {
      errors.push(`模块 ${def.id}：id 重复，已忽略`);
      continue;
    }
    seen.add(def.id);
    if (enabledSet && !enabledSet.has(def.id)) continue;
    modules.push(def);
  }
  modules.sort((a, b) => a.order - b.order || a.id.localeCompare(b.id));
  return { modules, errors };
}

/** 自动发现：用 import.meta.glob 扫描 src/modules/<id>/index.tsx，不维护手工清单。 */
export function discoverModules(enabled?: string[]): DiscoveredModules {
  const entries = import.meta.glob<{ default: ModuleDef }>("../modules/*/index.tsx", {
    eager: true,
  });
  const candidates: ModuleCandidate[] = [];
  const errors: string[] = [];
  for (const [path, mod] of Object.entries(entries)) {
    const dir = path.split("/").at(-2) ?? "";
    if (!mod || !mod.default) {
      errors.push(`模块目录 ${dir}：缺少默认导出 defineModule(...)`);
      continue;
    }
    candidates.push({ dir, def: mod.default });
  }
  const result = selectModules(candidates, enabled);
  return { modules: result.modules, errors: [...errors, ...result.errors] };
}
