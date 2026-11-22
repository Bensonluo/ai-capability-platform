"use client";

/** 运营页实时监控区(§15-②):按能力切面的 QPS/P99/错误率 + 1h 走势。
 *  数据源 Prometheus(服务端代理,见 lib/monitoring.ts);数据缺失降级为空态,
 *  不阻塞运营页其他面板。 */

import { useEffect, useState } from "react";
import {
  ERROR_RATE_BY_URI,
  P99_BY_SERVICE,
  QPS_BY_URI,
  queryInstant,
  queryRange,
  slugFromUri,
  type InstantSample,
  type RangeSample,
} from "@/lib/monitoring";

interface AbilityRow {
  slug: string;
  qps: number | null;
  p99: number | null; // 秒
  errorRate: number | null; // 0-1
  series: number[]; // 近 1h QPS 走势(60 点,降采样)
}

function parseInstant(samples: InstantSample[], key: (m: Record<string, string>) => string | null) {
  const out: Record<string, number> = {};
  for (const s of samples) {
    const k = key(s.metric);
    if (k) out[k] = Number(s.value[1]);
  }
  return out;
}

function Sparkline({ points, color }: { points: number[]; color: string }) {
  const max = Math.max(...points, 0.0001);
  const w = 220;
  const h = 40;
  const step = w / Math.max(points.length - 1, 1);
  const path = points
    .map((v, i) => `${i === 0 ? "M" : "L"}${(i * step).toFixed(1)},${(h - (v / max) * (h - 4) - 2).toFixed(1)}`)
    .join(" ");
  return (
    <svg width={w} height={h} className="overflow-visible" aria-hidden>
      <path d={path} fill="none" stroke={color} strokeWidth="1.5" />
    </svg>
  );
}

const GRAPH_COLOR = "#16645a";

export default function LiveMonitorPanel() {
  const [rows, setRows] = useState<AbilityRow[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    Promise.all([
      queryInstant(QPS_BY_URI),
      queryInstant(ERROR_RATE_BY_URI).catch(() => [] as InstantSample[]),
      queryInstant(P99_BY_SERVICE).catch(() => [] as InstantSample[]),
      queryRange(QPS_BY_URI).catch(() => [] as RangeSample[]),
    ])
      .then(([qps, errs, p99s, qpsRange]) => {
        const qpsMap = parseInstant(qps, (m) => slugFromUri(m.matched_uri));
        const errMap = parseInstant(errs, (m) => slugFromUri(m.matched_uri));
        const p99Map = parseInstant(p99s, (m) => m.service_name);

        // 走势:按 slug 聚合 query_range 序列
        const seriesBySlug: Record<string, number[]> = {};
        for (const r of qpsRange) {
          const slug = slugFromUri(r.metric.matched_uri);
          if (!slug) continue;
          const vals = r.values.map(([, v]) => Number(v));
          seriesBySlug[slug] = seriesBySlug[slug]
            ? seriesBySlug[slug].map((v, i) => v + (vals[i] ?? 0))
            : vals;
        }

        const slugs = new Set([...Object.keys(qpsMap), ...Object.keys(p99Map)]);
        if (slugs.size === 0) {
          setRows([]);
          return;
        }
        setRows(
          Array.from(slugs).map((slug) => ({
            slug,
            qps: qpsMap[slug] ?? null,
            p99: p99Map[slug] ?? null,
            errorRate: errMap[slug] ?? null,
            series: seriesBySlug[slug] ?? [],
          })),
        );
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  if (error) {
    return (
      <p className="text-sm text-fog-400">
        Prometheus 不可达({error})—— 监控数据缺失不影响运营功能
      </p>
    );
  }
  if (rows === null) return <p className="text-sm text-fog-400">加载中…</p>;
  if (rows.length === 0) {
    return (
      <p className="text-sm text-fog-400">
        暂无线上流量(网关指标按路由切面自动出现)
      </p>
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[560px] text-left text-sm">
        <thead className="border-b border-rule text-xs text-fog-400">
          <tr>
            <th className="py-2">能力</th>
            <th>QPS（5m 均值）</th>
            <th className="text-right">P99 延迟</th>
            <th className="text-right">错误率（5m）</th>
            <th>近 1h 走势</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.slug} className="border-b border-rule">
              <td className="py-2.5 font-mono text-xs">{r.slug}</td>
              <td className="tabular-nums">{r.qps === null ? "—" : r.qps.toFixed(2)}</td>
              <td className="text-right tabular-nums">
                {r.p99 === null ? "—" : `${(r.p99 * 1000).toFixed(0)} ms`}
              </td>
              <td className="text-right tabular-nums">
                {r.errorRate === null ? (
                  "—"
                ) : (
                  <span className={r.errorRate > 0.01 ? "text-amber-700" : "text-emerald-700"}>
                    {(r.errorRate * 100).toFixed(2)}%
                  </span>
                )}
              </td>
              <td>{r.series.length > 1 ? <Sparkline points={r.series} color={GRAPH_COLOR} /> : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
