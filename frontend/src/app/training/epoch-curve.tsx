"use client";

import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import styles from "./training.module.css";

export function EpochCurve({ title, data, selected }: { title: string; data: { epoch: number; mae: number }[]; selected: number }) {
  return (
    <div className={styles.curvePlot} role="group" aria-label={title}>
      <ResponsiveContainer width="100%" height={150} minWidth={0}>
        <LineChart data={data} margin={{ top: 9, right: 12, bottom: 1, left: 0 }} accessibilityLayer>
          <CartesianGrid stroke="var(--rule)" strokeDasharray="2 4" vertical={false} />
          <XAxis dataKey="epoch" allowDecimals={false} tickFormatter={(value) => `E${value}`} stroke="var(--muted)" tickLine={false} />
          <YAxis domain={["auto", "auto"]} tickCount={4} width={50} tickFormatter={(value) => Number(value).toPrecision(3)} stroke="var(--muted)" tickLine={false} axisLine={false} />
          <Tooltip labelFormatter={(value) => `Epoch ${value}`} formatter={(value) => [typeof value === "number" ? value.toFixed(5) : "—", "Validation MAE"]} contentStyle={{ background: "var(--paper)", borderColor: "var(--ink)", color: "var(--ink)" }} />
          <ReferenceLine x={selected} stroke="var(--red)" strokeDasharray="4 3" />
          <Line type="linear" dataKey="mae" stroke="var(--ink)" strokeWidth={2} dot={{ fill: "var(--yellow)", strokeWidth: 1.5, r: 4 }} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
