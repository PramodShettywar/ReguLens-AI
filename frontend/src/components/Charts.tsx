import { Bar, BarChart, CartesianGrid, LabelList, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import type { Count } from "../lib/types";

const SERIES = "#257de0"; // validated single-series blue from the chart palette
const tick = { fill: "#55637a", fontSize: 12 };
const tooltip = {
  cursor: { fill: "#eef2f8" },
  contentStyle: { borderRadius: 6, border: "1px solid #dbe1ea", fontSize: 13, color: "#14233b" },
  itemStyle: { color: "#14233b" },
};

/** Magnitude by name: one hue, direct value labels, no value axis needed. */
export function RankedBars({ data, unit }: { data: Count[]; unit: string }) {
  return (
    <div role="img" aria-label={data.map((d) => `${d.name}: ${d.count} ${unit}`).join("; ")}>
      <ResponsiveContainer width="100%" height={Math.max(120, data.length * 34)}>
        <BarChart data={data} layout="vertical" margin={{ left: 0, right: 40, top: 0, bottom: 0 }} accessibilityLayer={false}>
          <XAxis type="number" hide />
          <YAxis type="category" dataKey="name" width={148} tick={tick} axisLine={false} tickLine={false} interval={0} />
          <Tooltip {...tooltip} formatter={(v) => [`${v} ${unit}`, ""]} separator="" />
          <Bar dataKey="count" fill={SERIES} barSize={14} radius={[0, 4, 4, 0]} isAnimationActive={false}>
            <LabelList dataKey="count" position="right" fill="#14233b" fontSize={12} />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}

/** Count per publication year. */
export function YearColumns({ data, unit }: { data: Count[]; unit: string }) {
  return (
    <div role="img" aria-label={data.map((d) => `${d.name}: ${d.count} ${unit}`).join("; ")}>
      <ResponsiveContainer width="100%" height={220}>
        <BarChart data={data} margin={{ left: -24, right: 8, top: 16, bottom: 0 }} accessibilityLayer={false}>
          <CartesianGrid vertical={false} stroke="#e8ecf2" />
          <XAxis dataKey="name" tick={tick} axisLine={{ stroke: "#dbe1ea" }} tickLine={false} />
          <YAxis allowDecimals={false} tick={tick} axisLine={false} tickLine={false} />
          <Tooltip {...tooltip} formatter={(v) => [`${v} ${unit}`, ""]} separator="" />
          <Bar dataKey="count" fill={SERIES} maxBarSize={28} radius={[4, 4, 0, 0]} isAnimationActive={false} />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}
