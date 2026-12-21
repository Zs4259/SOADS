import type { CSSProperties, ReactNode } from "react";

export function SectionCard({
  title,
  extra,
  children,
  style,
  bodyStyle,
}: {
  title?: ReactNode;
  extra?: ReactNode;
  children: ReactNode;
  style?: CSSProperties;
  bodyStyle?: CSSProperties;
}) {
  return (
    <section className="soads-card" style={style}>
      {title ? (
        <div className="soads-card-header">
          <div className="soads-card-title">{title}</div>
          {extra ? <div>{extra}</div> : null}
        </div>
      ) : null}
      <div className="soads-card-body" style={bodyStyle}>
        {children}
      </div>
    </section>
  );
}
