import { afterEach, describe, expect, it, vi } from "vitest";
import {
  formatEpochMsUtc,
  formatUtc,
  nowUtc,
  setDemoClock,
  toIsoZ,
  utcEpochMs,
} from "./time";

const ISO_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;

describe("time utils", () => {
  afterEach(() => {
    setDemoClock(false);
    vi.useRealTimers();
  });

  it("formatUtc 按 UTC 格式化并处理空值/非法值", () => {
    expect(formatUtc("2026-12-21T01:00:00Z")).toBe("2026-12-21 01:00");
    expect(formatUtc("2026-12-21T09:30:00+08:00")).toBe("2026-12-21 01:30");
    expect(formatUtc("2026-12-21T01:00:00Z", "MM-DD HH:mm")).toBe("12-21 01:00");
    expect(formatUtc(null)).toBe("—");
    expect(formatUtc(undefined)).toBe("—");
    expect(formatUtc("not-a-date")).toBe("—");
  });

  it("演示模式下 nowUtc() 返回 demo_as_of_utc，退出后恢复真实 UTC", () => {
    setDemoClock(true, "2026-12-21T01:00:00Z");
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2030-01-01T00:00:00Z"));
    expect(toIsoZ(nowUtc())).toBe("2026-12-21T01:00:00Z");

    setDemoClock(false);
    expect(toIsoZ(nowUtc())).toBe("2030-01-01T00:00:00Z");
  });

  it("演示模式缺 demo_as_of_utc 时回退真实 UTC", () => {
    setDemoClock(true, null);
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-21T02:03:04Z"));
    expect(toIsoZ(nowUtc())).toBe("2026-12-21T02:03:04Z");
  });

  it("toIsoZ 截断到秒且以 Z 结尾", () => {
    const iso = toIsoZ(new Date("2026-12-21T01:02:03.456Z"));
    expect(iso).toBe("2026-12-21T01:02:03Z");
    expect(iso).toMatch(ISO_RE);
  });

  it("epoch 辅助函数", () => {
    expect(utcEpochMs("2026-12-21T01:00:00Z")).toBe(Date.UTC(2026, 11, 21, 1));
    expect(utcEpochMs("bad")).toBeNull();
    expect(formatEpochMsUtc(Date.UTC(2026, 11, 21, 1), "MM-DD HH:mm")).toBe("12-21 01:00");
    expect(formatEpochMsUtc(Number.NaN)).toBe("—");
  });
});
