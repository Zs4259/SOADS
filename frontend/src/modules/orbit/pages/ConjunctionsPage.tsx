import { useMemo } from "react";
import { Segmented, Select } from "antd";
import { useSearchParams } from "react-router-dom";
import {
  DemoBadge,
  InfoBanner,
  KpiRow,
  PageHeader,
  QueryState,
  SectionCard,
  TimeRangePicker,
  type TimeRangePreset,
} from "@/platform/ui";
import { usePlatformContext } from "@/platform/context";
import { useOrbitConjunctions, useOrbitEventDetail, useOrbitOverview } from "../api";
import { ConjunctionTable } from "../components/ConjunctionTable";
import { EventDrawer } from "../components/EventDrawer";
import { OrbitNav } from "../components/OrbitNav";
import { PRESETS, isDebrisLike, numText, windowDaysFromContext } from "../utils";

const RANGE_PRESETS: TimeRangePreset[] = PRESETS;

type KindFilter = "all" | "debris" | "payload";

export default function ConjunctionsPage() {
  const ctx = usePlatformContext();
  const [searchParams, setSearchParams] = useSearchParams();
  const eventId = searchParams.get("event_id");
  const kind = (searchParams.get("kind") as KindFilter | null) ?? "all";
  const alertOnly = searchParams.get("alert_only") === "1";
  const windowDays = windowDaysFromContext(ctx.startUtc, ctx.endUtc);

  const overviewQuery = useOrbitOverview(windowDays, ctx.satelliteId);
  const conjQuery = useOrbitConjunctions(windowDays, ctx.satelliteId);
  const detailQuery = useOrbitEventDetail(eventId);

  const patchParam = (key: string, value: string | null) => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value === null || value === "") next.delete(key);
        else next.set(key, value);
        return next;
      },
      { replace: true },
    );
  };
  const setEventId = (id: string | null) => patchParam("event_id", id);

  const satellites = overviewQuery.data?.satellites ?? [];
  const satelliteOptions = useMemo(
    () => [
      { value: "", label: "全部主星" },
      ...satellites
        .filter((s) => s.role === "primary")
        .map((s) => ({ value: s.satellite_id, label: `${s.label}（${s.satellite_id}）` })),
    ],
    [satellites],
  );

  const allItems = conjQuery.data?.items ?? [];
  const items = useMemo(() => {
    return allItems.filter((e) => {
      if (kind === "debris" && !isDebrisLike(e.secondary.object_type)) return false;
      if (kind === "payload" && isDebrisLike(e.secondary.object_type)) return false;
      if (alertOnly && e.level === "blue") return false;
      return true;
    });
  }, [allItems, kind, alertOnly]);

  const counts = useMemo(() => {
    const c = { red: 0, orange: 0, yellow: 0, blue: 0 };
    for (const e of allItems) c[e.level] = (c[e.level] ?? 0) + 1;
    return c;
  }, [allItems]);
  const minMiss = allItems.length
    ? Math.min(...allItems.map((e) => e.miss_distance_km))
    : null;
  const debrisCount = allItems.filter((e) => isDebrisLike(e.secondary.object_type)).length;
  const stats = conjQuery.data?.stats;

  const kpis = [
    {
      key: "alert",
      label: "碰撞告警事件（≤5 km）",
      value: counts.red + counts.orange + counts.yellow,
      unit: "起",
      severity: counts.red ? ("critical" as const) : counts.orange ? ("warning" as const) : counts.yellow ? ("watch" as const) : ("info" as const),
      hint: `严重 ${counts.red} / 警告 ${counts.orange} / 关注 ${counts.yellow}`,
    },
    {
      key: "debris",
      label: "残骸/火箭体接近",
      value: debrisCount,
      unit: "起",
      severity: "info" as const,
      hint: `壳层内参与筛查 ${stats?.shell_debris_like ?? 0} 个残骸类目标`,
    },
    {
      key: "min",
      label: "最小接近距离",
      value: minMiss === null ? null : Math.round(minMiss * 1000) / 1000,
      unit: "km",
      severity: "info" as const,
      hint: `未来 ${windowDays} 天窗口`,
    },
    {
      key: "monitor",
      label: "监测事件（5–25 km）",
      value: counts.blue,
      unit: "起",
      severity: "info" as const,
      hint: "点击行查看 RTN 分量与简报",
    },
  ];

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="交会接近预警"
        subtitle="主星对 Space-Track/CelesTrak 全编目（含残骸、火箭体）的 TCA 距离初筛事件清单"
        asOfUtc={conjQuery.data?.as_of_utc ?? overviewQuery.data?.as_of_utc}
        actions={
          <>
            <DemoBadge />
            <Select
              style={{ minWidth: 220 }}
              options={satelliteOptions}
              value={ctx.satelliteId ?? ""}
              onChange={(value) => patchParam("satellite_id", value || null)}
              aria-label="按主星过滤"
            />
            <TimeRangePicker presets={RANGE_PRESETS} />
          </>
        }
      />
      <OrbitNav />
      {conjQuery.data?.demo_mode ? (
        <InfoBanner type="info" message="示例数据：演示模式，源自历史运行示例并平移至演示基准时刻，非实时预报。" />
      ) : null}
      {conjQuery.data?.stale ? (
        <InfoBanner type="warning" message="当前显示的是上次计算结果（已陈旧）。" />
      ) : null}
      <QueryState query={conjQuery} isEmpty={() => false}>
        {() => (
          <>
            <KpiRow items={kpis} />
            <SectionCard
              title="接近事件清单"
              extra={
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  编目 {stats?.catalog_total ?? "—"} → 壳层内 {stats?.shell_kept ?? "—"}（残骸/火箭体{" "}
                  {stats?.shell_debris_like ?? "—"}）· 候选配对 {stats?.candidate_pairs ?? "—"} · TCA 精筛{" "}
                  {stats?.refine_calls ?? "—"} 次 · 当前显示 {items.length}/{allItems.length} 起
                </span>
              }
            >
              <div style={{ display: "flex", gap: 12, flexWrap: "wrap", marginBottom: 12, alignItems: "center" }}>
                <Segmented
                  options={[
                    { label: "全部目标", value: "all" },
                    { label: "仅残骸/火箭体", value: "debris" },
                    { label: "仅卫星", value: "payload" },
                  ]}
                  value={kind}
                  onChange={(v) => patchParam("kind", v === "all" ? null : String(v))}
                  aria-label="目标类型筛选"
                />
                <Segmented
                  options={[
                    { label: "全部级别", value: "all" },
                    { label: "仅告警（≤5 km / 高速升级）", value: "alert" },
                  ]}
                  value={alertOnly ? "alert" : "all"}
                  onChange={(v) => patchParam("alert_only", v === "alert" ? "1" : null)}
                  aria-label="级别筛选"
                />
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  最小距离 {numText(minMiss, 3)} km · 级别表头可排序
                </span>
              </div>
              <QueryState
                query={conjQuery}
                isEmpty={(d) => (d.items ?? []).length === 0}
                emptyText={
                  ctx.satelliteId ? "该主星在当前时间窗内无接近事件" : "当前时间窗内无接近事件"
                }
              >
                {() => (
                  <ConjunctionTable
                    events={items.length === allItems.length ? allItems : items}
                    onSelect={setEventId}
                  />
                )}
              </QueryState>
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 8 }}>
                点击行查看事件详情（RTN 三分量、历元年龄、中文简报可复制/下载）。同一接近目标在不同 TCA 时刻会重复出现：
                每行是一次独立的接近事件，最小距离为该 TCA 时刻两星最近距离，因此同一目标各行的距离/时刻不同。
                结果仅为 TLE/SGP4 距离初筛，不是碰撞概率预警；Pc 演示值为假设协方差下的 NASA CARA Foster 2D
                结果，不可作为避碰决策依据。
              </div>
            </SectionCard>
          </>
        )}
      </QueryState>
      <EventDrawer eventId={eventId} query={detailQuery} onClose={() => setEventId(null)} />
    </div>
  );
}
