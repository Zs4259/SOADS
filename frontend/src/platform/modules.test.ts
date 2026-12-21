import { describe, expect, it } from "vitest";
import { defineModule, type ModuleDef } from "./module";
import { selectModules } from "./modules";

function makeDef(overrides: Partial<ModuleDef> & { id: string }): ModuleDef {
  return {
    title: `模块 ${overrides.id}`,
    owner: "A",
    icon: () => null,
    order: 10,
    routes: [
      {
        path: "",
        title: "首页",
        element: {} as ModuleDef["routes"][number]["element"],
      },
    ],
    ...overrides,
  } as ModuleDef;
}

describe("selectModules", () => {
  it("按 order 排序并按 modules_enabled 过滤", () => {
    const weather = makeDef({ id: "weather", order: 20 });
    const schedule = makeDef({ id: "schedule", order: 10 });
    const orbit = makeDef({ id: "orbit", order: 30 });
    const result = selectModules(
      [
        { dir: "weather", def: weather },
        { dir: "schedule", def: schedule },
        { dir: "orbit", def: orbit },
      ],
      ["orbit", "weather"],
    );
    expect(result.errors).toEqual([]);
    expect(result.modules.map((m) => m.id)).toEqual(["weather", "orbit"]);
  });

  it("校验目录一致、非法 id、重复 id、缺少路由并跳过非法模块", () => {
    const mismatch = makeDef({ id: "weather" });
    const invalid = makeDef({ id: "Bad-Id" });
    const dupA = makeDef({ id: "dup", order: 1 });
    const dupB = makeDef({ id: "dup", order: 2 });
    const noRoutes = makeDef({ id: "noroute", routes: [] });
    const result = selectModules([
      { dir: "other", def: mismatch },
      { dir: "Bad-Id", def: invalid },
      { dir: "dup", def: dupA },
      { dir: "dup", def: dupB },
      { dir: "noroute", def: noRoutes },
    ]);
    expect(result.modules.map((m) => m.id)).toEqual(["dup"]);
    expect(result.errors).toHaveLength(4);
    const joined = result.errors.join("|");
    expect(joined).toContain("必须与目录名一致");
    expect(joined).toContain("模块 id 非法");
    expect(joined).toContain("id 重复");
    expect(joined).toContain("至少需要一条路由");
  });

  it("子路由不得以 / 开头且不得重复", () => {
    const badPath = makeDef({
      id: "badpath",
      routes: [
        { path: "/abs", title: "绝对", element: {} as ModuleDef["routes"][number]["element"] },
      ],
    });
    const dupPath = makeDef({
      id: "duppath",
      routes: [
        { path: "", title: "一", element: {} as ModuleDef["routes"][number]["element"] },
        { path: "", title: "二", element: {} as ModuleDef["routes"][number]["element"] },
      ],
    });
    const result = selectModules([
      { dir: "badpath", def: badPath },
      { dir: "duppath", def: dupPath },
    ]);
    expect(result.modules).toEqual([]);
    expect(result.errors).toHaveLength(2);
  });

  it("defineModule 在开发模式下校验，非法定义抛错", () => {
    expect(() => defineModule(makeDef({ id: "Bad Id" }))).toThrow();
    expect(() => defineModule(makeDef({ id: "ok", routes: [] }))).toThrow();
    expect(defineModule(makeDef({ id: "weather" })).id).toBe("weather");
  });
});
