import { describe, expect, it } from "vitest";
import { moduleLink } from "./index";

describe("moduleLink", () => {
  it("只带平台约定的四个参数，忽略空值", () => {
    const link = moduleLink("schedule", {
      station_id: "ST-GZ",
      start_utc: "2026-12-21T01:00:00Z",
      end_utc: "2026-12-22T01:00:00Z",
      satellite_id: null,
      other: "ignored",
    });
    const url = new URL(link, "http://localhost");
    expect(url.pathname).toBe("/m/schedule");
    expect(url.searchParams.get("station_id")).toBe("ST-GZ");
    expect(url.searchParams.get("start_utc")).toBe("2026-12-21T01:00:00Z");
    expect(url.searchParams.get("end_utc")).toBe("2026-12-22T01:00:00Z");
    expect(url.searchParams.has("satellite_id")).toBe(false);
    expect(url.searchParams.has("other")).toBe(false);
  });

  it("无参数时返回干净路径", () => {
    expect(moduleLink("weather")).toBe("/m/weather");
    expect(moduleLink("weather", { station_id: "" })).toBe("/m/weather");
  });
});
