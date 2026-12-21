import { describe, expect, it } from "vitest";
import { EMPTY_TEXT, formatValue, isSeverity, severityLabel } from "./format";

describe("format utils", () => {
  it("空值显示 —，不把 null 当 0", () => {
    expect(formatValue(null)).toBe(EMPTY_TEXT);
    expect(formatValue(undefined)).toBe(EMPTY_TEXT);
    expect(formatValue(0)).toBe("0");
    expect(formatValue(9.9)).toBe("9.9");
    expect(formatValue(Number.NaN)).toBe(EMPTY_TEXT);
    expect(formatValue(Number.POSITIVE_INFINITY)).toBe(EMPTY_TEXT);
    expect(formatValue("")).toBe(EMPTY_TEXT);
  });

  it("告警级别中文标签与未知值处理", () => {
    expect(isSeverity("critical")).toBe(true);
    expect(isSeverity("bad")).toBe(false);
    expect(severityLabel("info")).toBe("提示");
    expect(severityLabel("watch")).toBe("关注");
    expect(severityLabel("warning")).toBe("警告");
    expect(severityLabel("critical")).toBe("严重");
    expect(severityLabel("weird")).toBe("未知");
    expect(severityLabel(null)).toBe("未知");
  });
});
