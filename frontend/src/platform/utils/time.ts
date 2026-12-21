import dayjs, { type Dayjs } from "dayjs";
import utc from "dayjs/plugin/utc";

dayjs.extend(utc);

export const DEFAULT_UTC_FORMAT = "YYYY-MM-DD HH:mm";
export const CHART_UTC_FORMAT = "MM-DD HH:mm";
export const FULL_UTC_FORMAT = "YYYY-MM-DD HH:mm:ss";
export const ISO_Z_FORMAT = "YYYY-MM-DDTHH:mm:ss[Z]";

let demoAsOf: string | null = null;

/** 配置演示时钟（由 PlatformConfigProvider 在启动时调用）。 */
export function setDemoClock(demoMode: boolean, demoAsOfUtc?: string | null): void {
  demoAsOf = demoMode && demoAsOfUtc ? demoAsOfUtc : null;
}

/** 平台时钟：演示模式返回 demo_as_of_utc，否则真实 UTC。 */
export function nowUtc(): Dayjs {
  return demoAsOf ? dayjs.utc(demoAsOf) : dayjs.utc();
}

/** 按 UTC 格式化 ISO 时间；空值/非法值返回 "—"。 */
export function formatUtc(iso: string | null | undefined, fmt: string = DEFAULT_UTC_FORMAT): string {
  if (!iso) return "—";
  const d = dayjs.utc(iso);
  return d.isValid() ? d.format(fmt) : "—";
}

/** 把 ISO/Date/Dayjs 统一格式化为 YYYY-MM-DDTHH:mm:ssZ。 */
export function toIsoZ(input: Dayjs | Date | string): string {
  return dayjs.utc(input).format(ISO_Z_FORMAT);
}

/** 解析 ISO 为 UTC 毫秒时间戳；非法返回 null。 */
export function utcEpochMs(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const d = dayjs.utc(iso);
  return d.isValid() ? d.valueOf() : null;
}

/** 按 UTC 格式化毫秒时间戳。 */
export function formatEpochMsUtc(ms: number, fmt: string = DEFAULT_UTC_FORMAT): string {
  if (!Number.isFinite(ms)) return "—";
  return dayjs.utc(ms).format(fmt);
}
