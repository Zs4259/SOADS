import type { ReactNode } from "react";
import { FreshnessBadge } from "../ui/FreshnessBadge";

export interface PageHeaderProps {
  title: string;
  subtitle?: string;
  actions?: ReactNode;
  asOfUtc?: string | null;
  children?: ReactNode;
}

export function PageHeader({ title, subtitle, actions, asOfUtc, children }: PageHeaderProps) {
  return (
    <header className="soads-page-header">
      <div>
        <h1 className="soads-page-title">{title}</h1>
        {subtitle ? <div className="soads-page-subtitle">{subtitle}</div> : null}
        {asOfUtc !== undefined ? (
          <div className="soads-page-asof">
            <FreshnessBadge asOfUtc={asOfUtc} />
          </div>
        ) : null}
        {children}
      </div>
      {actions ? (
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          {actions}
        </div>
      ) : null}
    </header>
  );
}
