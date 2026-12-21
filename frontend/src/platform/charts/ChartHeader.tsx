export function ChartHeader({ title, subtitle }: { title: string; subtitle?: string | null }) {
  return (
    <div>
      <div className="soads-chart-title">{title}</div>
      {subtitle ? <div className="soads-chart-subtitle">{subtitle}</div> : null}
    </div>
  );
}
