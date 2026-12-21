import { useEffect, useMemo } from "react";
import { Segmented } from "antd";
import { usePatchContext, usePlatformContext } from "../context";
import { nowUtc, toIsoZ, utcEpochMs } from "../utils/time";

export interface TimeRangePreset {
  label: string;
  hours: number;
}

export const DEFAULT_PRESETS: TimeRangePreset[] = [
  { label: "24h", hours: 24 },
  { label: "48h", hours: 48 },
  { label: "72h", hours: 72 },
];

/** 时间窗预设：基于 nowUtc() 计算并写回 URL start_utc/end_utc；未设置时默认最后一项。 */
export function TimeRangePicker({ presets = DEFAULT_PRESETS }: { presets?: TimeRangePreset[] }) {
  const { startUtc, endUtc } = usePlatformContext();
  const patch = usePatchContext();
  const options = presets.length ? presets : DEFAULT_PRESETS;
  const lastPreset = options[options.length - 1];

  const selected = useMemo(() => {
    const start = utcEpochMs(startUtc);
    const end = utcEpochMs(endUtc);
    if (start === null || end === null || end <= start) return undefined;
    const hours = Math.round((end - start) / 3_600_000);
    return options.find((p) => p.hours === hours)?.label;
  }, [startUtc, endUtc, options]);

  const applyPreset = (preset: TimeRangePreset) => {
    const end = nowUtc();
    const start = end.subtract(preset.hours, "hour");
    patch({ start_utc: toIsoZ(start), end_utc: toIsoZ(end) });
  };

  useEffect(() => {
    if (!startUtc || !endUtc) applyPreset(lastPreset);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return (
    <Segmented
      options={options.map((p) => ({ label: p.label, value: p.label }))}
      value={selected ?? ""}
      onChange={(value) => {
        const preset = options.find((p) => p.label === value);
        if (preset) applyPreset(preset);
      }}
    />
  );
}
