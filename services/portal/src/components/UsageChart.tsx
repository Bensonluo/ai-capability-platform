"use client";

/** 近 N 天用量折线（rollup 日聚合口径）——dataviz 规范：单序列无图例（标题即名）、
 *  2px 细线、悬停十字线 + 悬停点 + tooltip、单一 Y 轴、网格退居规线色、
 *  文本用文本色不用系列色；线色 #0d9488 过浅面校验（L∈0.48-0.67 + chroma≥0.1 + 对比度≥3:1）。 */

import { useMemo, useState } from "react";
import type { UsageDailyRow } from "@/lib/api";

const LINE = "#0d9488";
const GRID = "#E3E7E5"; // 规线
const TICK = "#98A2A0"; // 弱提示文本（轴刻度）
const CROSSHAIR = "#C9D0CE"; // 强规线
const W = 720;
const H = 220;
const PAD = { l: 46, r: 14, t: 16, b: 26 };

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const base = 10 ** Math.floor(Math.log10(v));
  for (const m of [1, 2, 5, 10]) {
    if (v <= m * base) return m * base;
  }
  return 10 * base;
}

interface DayPoint {
  day: string;
  quantity: number;
  calls: number;
}

export default function UsageChart({
  rows,
  days = 14,
}: {
  rows: UsageDailyRow[];
  days?: number;
}) {
  // 连续日轴 + 缺日补零；多能力同日合并（单序列 = 全平台合计口径）
  const series = useMemo<DayPoint[]>(() => {
    const byDay = new Map<string, DayPoint>();
    for (const r of rows) {
      const cur = byDay.get(r.day) ?? { day: r.day, quantity: 0, calls: 0 };
      cur.quantity += r.total_quantity;
      cur.calls += r.call_count;
      byDay.set(r.day, cur);
    }
    const out: DayPoint[] = [];
    const today = new Date();
    for (let i = days - 1; i >= 0; i--) {
      const d = new Date(today);
      d.setDate(d.getDate() - i);
      const key = d.toISOString().slice(0, 10);
      const v = byDay.get(key);
      out.push({ day: key, quantity: v?.quantity ?? 0, calls: v?.calls ?? 0 });
    }
    return out;
  }, [rows, days]);

  const [hover, setHover] = useState<number | null>(null);

  if (series.every((p) => p.quantity === 0)) {
    return (
      <div className="mt-4 rounded-xl border border-rule bg-card p-5 text-sm text-fog-400">
        近 {days} 天暂无日聚合数据（rollup 未产出）
      </div>
    );
  }

  const max = niceMax(Math.max(...series.map((p) => p.quantity)));
  const iw = W - PAD.l - PAD.r;
  const ih = H - PAD.t - PAD.b;
  const x = (i: number) => PAD.l + (iw * i) / Math.max(series.length - 1, 1);
  const y = (v: number) => PAD.t + ih - (ih * v) / max;
  const pts = series.map((p, i) => `${x(i)},${y(p.quantity)}`).join(" ");
  const tickStep = Math.ceil(series.length / 7);
  const yTicks = [0, max / 2, max];
  const peak = series.reduce((a, b) => (b.quantity > a.quantity ? b : a));
  const last = series[series.length - 1];

  return (
    <div className="mt-4 rounded-xl border border-rule bg-card p-5">
      <div className="flex items-baseline justify-between">
        <p className="text-sm text-fog-600">
          近 {days} 天用量（rollup 日聚合 · 全能力合计）
        </p>
        <p className="text-xs text-fog-400">
          峰值 <span className="tabular-nums">{peak.day.slice(5)}</span> ·{" "}
          <span className="tabular-nums">{peak.quantity}</span>
        </p>
      </div>
      <div className="relative mt-2">
        <svg
          viewBox={`0 0 ${W} ${H}`}
          className="w-full"
          role="img"
          aria-label={`近 ${days} 天用量折线图`}
        >
          {yTicks.map((t) => (
            <g key={t}>
              <line
                x1={PAD.l}
                x2={W - PAD.r}
                y1={y(t)}
                y2={y(t)}
                stroke={GRID}
                strokeWidth="1"
              />
              <text
                x={PAD.l - 6}
                y={y(t) + 3}
                textAnchor="end"
                fontSize="10"
                fill={TICK}
              >
                {t}
              </text>
            </g>
          ))}
          {series.map((p, i) =>
            i % tickStep === 0 ? (
              <text
                key={p.day}
                x={x(i)}
                y={H - 8}
                textAnchor="middle"
                fontSize="10"
                fill={TICK}
              >
                {p.day.slice(5)}
              </text>
            ) : null
          )}
          <polyline
            points={pts}
            fill="none"
            stroke={LINE}
            strokeWidth="2"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
          {hover !== null && (
            <g>
              <line
                x1={x(hover)}
                x2={x(hover)}
                y1={PAD.t}
                y2={PAD.t + ih}
                stroke={CROSSHAIR}
                strokeWidth="1"
              />
              <circle
                cx={x(hover)}
                cy={y(series[hover].quantity)}
                r="5"
                fill={LINE}
                stroke="#FFFFFF"
                strokeWidth="2"
              />
            </g>
          )}
          {/* 悬停捕捉层：按最近日对齐 */}
          <rect
            x={PAD.l - 10}
            y={PAD.t}
            width={iw + 20}
            height={ih}
            fill="transparent"
            onMouseLeave={() => setHover(null)}
            onMouseMove={(e) => {
              const svg = (e.target as SVGRectElement).ownerSVGElement;
              if (!svg) return;
              const rect = svg.getBoundingClientRect();
              const rel = ((e.clientX - rect.left) / rect.width) * W;
              const idx = Math.round(((rel - PAD.l) / iw) * (series.length - 1));
              setHover(Math.max(0, Math.min(series.length - 1, idx)));
            }}
          />
          {/* 末点直接标注（选择性标注，非每点标数） */}
          <text
            x={x(series.length - 1)}
            y={y(last.quantity) - 8}
            textAnchor="end"
            fontSize="10"
            fill="#17211F"
          >
            {last.quantity}
          </text>
        </svg>
        {hover !== null && (
          <div
            className="pointer-events-none absolute -translate-x-1/2 rounded border border-rule-strong bg-card px-2 py-1 text-xs shadow-card"
            style={{ left: `${(x(hover) / W) * 100}%`, top: 0 }}
          >
            <span className="text-fog-600">{series[hover].day}</span>
            <span className="ml-2 text-ink tabular-nums">
              用量 {series[hover].quantity}
            </span>
            <span className="ml-2 text-fog-600 tabular-nums">
              调用 {series[hover].calls}
            </span>
          </div>
        )}
      </div>
    </div>
  );
}
