import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  type ReactNode,
} from "react";
import { Link, useSearchParams } from "react-router-dom";
import type { PublicConfig } from "../api/types";
import { setDemoClock } from "../utils/time";

const PlatformConfigContext = createContext<PublicConfig | null>(null);

export function PlatformConfigProvider({
  config,
  children,
}: {
  config: PublicConfig;
  children: ReactNode;
}) {
  const value = useMemo(() => {
    setDemoClock(config.demo_mode, config.demo_as_of_utc);
    return config;
  }, [config]);
  return <PlatformConfigContext.Provider value={value}>{children}</PlatformConfigContext.Provider>;
}

export function usePlatformConfig(): PublicConfig {
  const config = useContext(PlatformConfigContext);
  if (!config) throw new Error("usePlatformConfig 必须在 PlatformConfigProvider 内使用");
  return config;
}

export const CONTEXT_PARAM_KEYS = ["start_utc", "end_utc", "station_id", "satellite_id"] as const;
export type ContextParamKey = (typeof CONTEXT_PARAM_KEYS)[number];

export interface PlatformContextValue {
  startUtc?: string;
  endUtc?: string;
  stationId?: string;
  satelliteId?: string;
}

export type ContextPatch = Partial<Record<ContextParamKey, string | null | undefined>>;

/** 读取 URL 平台的四个上下文参数。 */
export function usePlatformContext(): PlatformContextValue {
  const [searchParams] = useSearchParams();
  return {
    startUtc: searchParams.get("start_utc") ?? undefined,
    endUtc: searchParams.get("end_utc") ?? undefined,
    stationId: searchParams.get("station_id") ?? undefined,
    satelliteId: searchParams.get("satellite_id") ?? undefined,
  };
}

/**
 * 写回 URL 上下文（保留其他参数，replace 模式）。
 * 既可作为动作函数：const patch = usePatchContext(); patch({ station_id })；
 * 也可声明式使用：usePatchContext({ station_id })（值变化时自动写回）。
 */
export function usePatchContext(patch?: ContextPatch): (next: ContextPatch) => void {
  const [, setSearchParams] = useSearchParams();
  const apply = useCallback(
    (next: ContextPatch) => {
      setSearchParams(
        (prev) => {
          const params = new URLSearchParams(prev);
          for (const key of CONTEXT_PARAM_KEYS) {
            if (!(key in next)) continue;
            const value = next[key];
            if (value === null || value === undefined || value === "") params.delete(key);
            else params.set(key, value);
          }
          return params;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );
  const patchKey = patch ? JSON.stringify(patch) : null;
  useEffect(() => {
    if (patchKey) apply(JSON.parse(patchKey) as ContextPatch);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [patchKey]);
  return apply;
}

/** 生成跨模块链接（只带平台约定的四个参数）。 */
export function moduleLink(
  moduleId: string,
  params?: Record<string, string | null | undefined>,
): string {
  const qs = new URLSearchParams();
  if (params) {
    for (const key of CONTEXT_PARAM_KEYS) {
      const value = params[key];
      if (value !== null && value !== undefined && value !== "") qs.set(key, value);
    }
  }
  const query = qs.toString();
  return `/m/${moduleId}${query ? `?${query}` : ""}`;
}

export function ModuleLink({
  module,
  params,
  children,
  className,
}: {
  module: string;
  params?: Record<string, string | null | undefined>;
  children: ReactNode;
  className?: string;
}) {
  return (
    <Link to={moduleLink(module, params)} className={className}>
      {children}
    </Link>
  );
}
