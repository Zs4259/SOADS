import { useMemo, useState } from "react";
import { Button, Input, Segmented, Tag, Tabs } from "antd";
import { ReloadOutlined } from "@ant-design/icons";
import type { ColumnsType } from "antd/es/table";
import {
  usePlatformEndpoints,
  usePlatformLogs,
  type LogLevel,
} from "../api/hooks";
import type { EndpointInfo, LogEntry } from "../api/types";
import { DataTable } from "../ui/DataTable";
import { QueryState } from "../ui/QueryState";
import { UtcTime } from "../ui/UtcTime";
import { PageHeader } from "../shell/PageHeader";

const METHOD_COLOR: Record<string, string> = {
  GET: "blue",
  POST: "green",
  PUT: "orange",
  PATCH: "gold",
  DELETE: "red",
};

const LEVEL_COLOR: Record<string, string> = {
  CRITICAL: "red",
  ERROR: "red",
  WARNING: "orange",
  INFO: "blue",
  DEBUG: "default",
};

const LOG_LEVEL_OPTIONS: { label: string; value: "ALL" | LogLevel }[] = [
  { label: "全部", value: "ALL" },
  { label: "INFO+", value: "INFO" },
  { label: "WARNING+", value: "WARNING" },
  { label: "ERROR+", value: "ERROR" },
];

const MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";

/** 接口与日志：后端接口清单（OpenAPI）与运行日志的后台二级页面。 */
export function SystemPage() {
  const endpoints = usePlatformEndpoints();
  const [keyword, setKeyword] = useState("");
  const [level, setLevel] = useState<"ALL" | LogLevel>("ALL");
  const logs = usePlatformLogs(level === "ALL" ? undefined : level, 200, 5000);

  const endpointRows = useMemo(() => {
    const rows = endpoints.data?.items ?? [];
    const kw = keyword.trim().toLowerCase();
    if (!kw) return rows;
    return rows.filter((e) =>
      [e.method, e.path, e.summary, (e.tags ?? []).join(" ")].join(" ").toLowerCase().includes(kw),
    );
  }, [endpoints.data, keyword]);

  const endpointColumns: ColumnsType<EndpointInfo> = [
    {
      title: "方法",
      dataIndex: "method",
      key: "method",
      width: 90,
      render: (value: string) => <Tag color={METHOD_COLOR[value] ?? "default"}>{value}</Tag>,
    },
    {
      title: "路径",
      dataIndex: "path",
      key: "path",
      render: (value: string) => <span style={{ fontFamily: MONO }}>{value}</span>,
    },
    { title: "说明", dataIndex: "summary", key: "summary", render: (v: string) => v || "—" },
    {
      title: "分组",
      dataIndex: "tags",
      key: "tags",
      width: 150,
      render: (tags: string[]) => (tags ?? []).join(" / ") || "—",
    },
  ];

  const logItems = logs.data?.items ?? [];
  const logRows = [...logItems].reverse();

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <PageHeader
        title="接口与日志"
        subtitle="后端接口清单（OpenAPI）与运行日志（内存环形缓冲，最近 500 条）"
        asOfUtc={logs.data?.as_of_utc}
        actions={
          <>
            <Button
              size="small"
              icon={<ReloadOutlined />}
              onClick={() => {
                endpoints.refetch();
                logs.refetch();
              }}
            >
              刷新
            </Button>
            <Button size="small" href="/api/docs" target="_blank" rel="noreferrer">
              Swagger 文档
            </Button>
            <Button size="small" href="/api/openapi.json" target="_blank" rel="noreferrer">
              OpenAPI JSON
            </Button>
          </>
        }
      />
      <div className="soads-window-card">
        <Tabs
          defaultActiveKey="endpoints"
          items={[
            {
              key: "endpoints",
              label: `后端接口（${endpoints.data?.total ?? "…"}）`,
              children: (
                <div style={{ display: "grid", gap: 12 }}>
                  <Input.Search
                    allowClear
                    placeholder="搜索方法 / 路径 / 说明 / 分组"
                    value={keyword}
                    onChange={(e) => setKeyword(e.target.value)}
                    style={{ maxWidth: 360 }}
                    aria-label="搜索后端接口"
                  />
                  <QueryState
                    query={endpoints}
                    isEmpty={(d) => d.items.length === 0}
                    emptyText="后端未暴露任何接口"
                  >
                    {() => (
                      <DataTable<EndpointInfo>
                        rowKey={(row) => `${row.method} ${row.path}`}
                        columns={endpointColumns}
                        dataSource={endpointRows}
                        emptyText="没有匹配的接口"
                        pagination={
                          endpointRows.length > 15 ? { pageSize: 15, showSizeChanger: false } : false
                        }
                      />
                    )}
                  </QueryState>
                </div>
              ),
            },
            {
              key: "logs",
              label: `运行日志（${logs.data?.total ?? "…"}）`,
              children: (
                <div style={{ display: "grid", gap: 12 }}>
                  <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                    <Segmented
                      options={LOG_LEVEL_OPTIONS}
                      value={level}
                      onChange={(v) => setLevel(v as "ALL" | LogLevel)}
                    />
                    <span style={{ fontSize: 12, color: "var(--text-muted)" }}>
                      每 5 秒自动刷新 · 时间均为 UTC · 最新在上
                    </span>
                  </div>
                  <QueryState
                    query={logs}
                    isEmpty={(d) => d.items.length === 0}
                    emptyText="暂无日志记录"
                  >
                    {() => (
                      <div
                        role="log"
                        aria-label="后端运行日志"
                        style={{
                          maxHeight: 520,
                          overflow: "auto",
                          border: "1px solid var(--border)",
                          borderRadius: "var(--radius)",
                          background: "var(--bg-base)",
                          fontFamily: MONO,
                          fontSize: 12,
                          lineHeight: 1.6,
                        }}
                      >
                        {logRows.map((entry: LogEntry, idx: number) => (
                          <div
                            key={`${entry.time_utc}-${idx}`}
                            style={{
                              display: "grid",
                              gridTemplateColumns: "168px 76px 132px 1fr",
                              gap: 8,
                              padding: "3px 10px",
                              borderBottom: "1px solid var(--border)",
                            }}
                          >
                            <span style={{ color: "var(--text-muted)" }}>
                              <UtcTime
                                value={entry.time_utc}
                                format="YYYY-MM-DD HH:mm:ss"
                                withUtcSuffix={false}
                              />
                            </span>
                            <span>
                              <Tag
                                color={LEVEL_COLOR[entry.level] ?? "default"}
                                style={{ marginInlineEnd: 0, fontFamily: MONO }}
                              >
                                {entry.level}
                              </Tag>
                            </span>
                            <span style={{ color: "var(--text-secondary)" }}>{entry.logger}</span>
                            <span style={{ color: "var(--text-primary)", wordBreak: "break-word" }}>
                              {entry.message}
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                  </QueryState>
                </div>
              ),
            },
          ]}
        />
      </div>
    </div>
  );
}
