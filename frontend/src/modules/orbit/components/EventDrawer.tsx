import { useState } from "react";
import { Button, Drawer, Space } from "antd";
import { CopyOutlined, DownloadOutlined } from "@ant-design/icons";
import {
  InfoBanner,
  MarkdownView,
  QueryState,
  SeverityBadge,
  UtcTime,
  type QueryLike,
} from "@/platform/ui";
import type { ConjunctionDetail } from "../api";
import { isDebrisLike, numText, objectTypeLabel, pcText } from "../utils";

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <>
      <dt style={{ color: "var(--text-secondary)", fontSize: 12 }}>{label}</dt>
      <dd style={{ margin: 0, color: "var(--text-primary)", fontSize: 13, wordBreak: "break-word" }}>
        {children}
      </dd>
    </>
  );
}

function downloadMarkdown(filename: string, content: string) {
  const blob = new Blob([content], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function DetailBody({ detail }: { detail: ConjunctionDetail }) {
  const [copied, setCopied] = useState(false);
  const relativePos = (detail.relative_position_teme_km ?? [])
    .map((v) => numText(v, 1))
    .join(", ");
  const rtn = detail.components_rtn_km;
  const stale = detail.primary_epoch_stale || detail.secondary_epoch_stale;
  const copyBriefing = async () => {
    const text = detail.briefing_markdown ?? "";
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  };
  return (
    <div style={{ display: "grid", gap: 14 }}>
      <dl style={{ display: "grid", gridTemplateColumns: "96px 1fr", gap: "8px 10px", margin: 0 }}>
        <Field label="风险级别">
          <span style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
            <SeverityBadge severity={detail.severity} />
            {detail.fast_approach ? <span style={{ fontSize: 11, color: "var(--level-warning)" }}>高速接近</span> : null}
          </span>
        </Field>
        <Field label="事件 ID">{detail.event_id}</Field>
        <Field label="主星">
          {detail.primary.name}（NORAD {detail.primary.norad_id}
          {detail.primary.cospar_id ? `，${detail.primary.cospar_id}` : ""}）
        </Field>
        <Field label="次星">
          {detail.secondary.name}（NORAD {detail.secondary.norad_id}
          {detail.secondary.cospar_id ? `，${detail.secondary.cospar_id}` : ""}，
          <span style={{ color: isDebrisLike(detail.secondary.object_type) ? "var(--level-warning)" : undefined }}>
            {objectTypeLabel(detail.secondary.object_type)}
          </span>
          {detail.secondary.object_group ? `，编目组 ${detail.secondary.object_group}` : ""}）
        </Field>
        <Field label="TCA（UTC）">
          <UtcTime value={detail.tca_utc} />
        </Field>
        <Field label="最小距离">{numText(detail.miss_distance_km, 3)} km</Field>
        <Field label="相对速度">{numText(detail.relative_speed_km_s, 3)} km/s</Field>
        <Field label="RTN 分量">
          {rtn
            ? `径向 ${numText(rtn.radial_km, 3)} km · 沿迹 ${numText(rtn.in_track_km, 3)} km · 法向 ${numText(rtn.cross_track_km, 3)} km`
            : "—"}
        </Field>
        <Field label="相对位置 TEME">{relativePos ? `${relativePos} km` : "—"}</Field>
        <Field label="轨道高度">
          主星 {numText(detail.primary_altitude_km, 1)} km / 次星{" "}
          {numText(detail.secondary_altitude_km, 1)} km
        </Field>
        <Field label="历元年龄">
          <span style={{ color: stale ? "var(--level-warning)" : undefined }}>
            主星 {numText(detail.primary_epoch_age_days, 2)} 天 / 次星{" "}
            {numText(detail.secondary_epoch_age_days, 2)} 天
            {stale ? "（含 >7 天陈旧星历，可靠性下降）" : ""}
          </span>
        </Field>
        <Field label="筛选阶段">{detail.filter_stage}</Field>
        <Field label="数据来源">
          {detail.data_source}（数据截至 <UtcTime value={detail.data_as_of_utc} />）
        </Field>
        <Field label="Pc 演示值">{pcText(detail.pc_demo)}（{detail.pc_basis ?? "—"}）</Field>
      </dl>
      <InfoBanner type="warning" message={`Pc 免责声明：${detail.pc_disclaimer}`} />
      <div>
        <div
          style={{
            fontSize: 12,
            color: "var(--text-secondary)",
            marginBottom: 6,
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
          }}
        >
          <span>事件简报</span>
          <Space size={6}>
            <Button
              size="small"
              icon={<CopyOutlined />}
              onClick={copyBriefing}
              disabled={!detail.briefing_markdown}
            >
              {copied ? "已复制" : "复制"}
            </Button>
            <Button
              size="small"
              icon={<DownloadOutlined />}
              onClick={() => downloadMarkdown(`${detail.event_id}.md`, detail.briefing_markdown ?? "")}
              disabled={!detail.briefing_markdown}
            >
              下载 .md
            </Button>
          </Space>
        </div>
        {detail.briefing_markdown ? (
          <MarkdownView content={detail.briefing_markdown} />
        ) : (
          <span style={{ color: "var(--text-muted)" }}>—</span>
        )}
      </div>
      <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{detail.disclaimer}</div>
    </div>
  );
}

/** 事件详情抽屉：由 URL 的 event_id 驱动，可深链接复现。 */
export function EventDrawer({
  eventId,
  query,
  onClose,
}: {
  eventId: string | null;
  query: QueryLike<ConjunctionDetail>;
  onClose: () => void;
}) {
  return (
    <Drawer
      open={Boolean(eventId)}
      onClose={onClose}
      width={520}
      title={eventId ? `事件详情 · ${eventId}` : "事件详情"}
      destroyOnClose
    >
      {eventId ? (
        <QueryState query={query} isEmpty={(d) => !d.event_id} emptyText="事件不存在">
          {(detail) => <DetailBody detail={detail} />}
        </QueryState>
      ) : null}
    </Drawer>
  );
}
