"use client";

/** 运营页实时监控区(§15-②):双数据源聚合视图。
 *  ① 控制面 /dashboard/overview(24h 窗口):调用量/成功率/p50/p95/排队深度/算力池健康
 *  ② Prometheus 服务端代理(lib/monitoring.ts):网关 5m QPS / 错误率 / 近 1h 走势
 *  任一数据源缺失独立降级为 "—",不阻塞另一侧与其他面板。 */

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
import { api, type DashboardOverview } from "@/lib/api";

interface AbilityRow {
  slug: string;
  // 控制面 24h 窗口
  calls24h: number | null;
  successRate: number | null; // 0-1
  p50Ms: number | null;
  p95Ms: number | null;
  queuePending: number | null;
  queueRunning: number | null;
  backendsHealthy: number | null;
  backendsTotal: number | null;
  // Prometheus 实时
  qps: number | null;
  errorRate: number | null; // 0-1
  series: number[]; // 近 1h QPS 走势(60 点,降采样)
}

interface QueueSummary {
  totalPending: number;
  totalRunning: number;
  oldestPendingSeconds: number | null;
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

function pct(v: number | null): string {
  return v === null ? "—" : `${(v * 100).toFixed(1)}%`;
}

function ms(v: number | null): string {
  return v === null ? "—" : `${v.toFixed(0)} ms`;
}

function age(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds < 60) return `${seconds.toFixed(0)} 秒`;
  if (seconds < 3600) return `${(seconds / 60).toFixed(0)} 分钟`;
  return `${(seconds / 3600).toFixed(1)} 小时`;
}

const GRAPH_COLOR = "#16645a";

function QueueStrip({ q }: { q: QueueSummary | null }) {
  if (q === null) return null;
  return (
    <div className="mb-4 flex flex-wrap gap-x-8 gap-y-2 rounded-md border border-rule bg-white px-4 py-3 text-sm">
      <span>
        排队中 <span className="font-semibold tabular-nums">{q.totalPending}</span>
      </span>
      <span>
        执行中 <span className="font-semibold tabular-nums">{q.totalRunning}</span>
      </span>
      <span>
        最老等待 <span className="font-semibold tabular-nums">{age(q.oldestPendingSeconds)}</span>
      </span>
      <span className="text-xs text-fog-400 self-center">
        积压告警线 30 分钟；持续增长说明所有后端满载或不健康
      </span>
    </div>
  );
}

export default function LiveMonitorPanel({ refreshKey = 0 }: { refreshKey?: number }) {
  const [rows, setRows] = useState<AbilityRow[] | null>(null);
  const [queue, setQueue] = useState<QueueSummary | null>(null);
  const [error, setError] = useState("");
  const [overviewFailed, setOverviewFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;

    // 控制面聚合(24h 窗口 + 队列 + 后端健康);失败独立降级
    const overview = api
      .get<DashboardOverview>("/api/v1/dashboard/overview?hours=24")
      .then((o) => {
        if (cancelled) return;
        setOverviewFailed(false);
        setQueue({
          totalPending: o.queue.total_pending,
          totalRunning: o.queue.total_running,
          oldestPendingSeconds:
            o.queue.rows.reduce<number | null>(
              (acc, r) => (r.oldest_pending_seconds === null ? acc : acc === null ? r.oldest_pending_seconds : Math.max(acc, r.oldest_pending_seconds)),
              null,
            ) ?? null,
        });
        return o;
      })
      .catch((e) => {
        if (cancelled) return;
        setOverviewFailed(true);
        return undefined;
      });

    // Prometheus 实时(既有通道);缺失降级为 "—" 列
    const prom = Promise.all([
      queryInstant(QPS_BY_URI),
      queryInstant(ERROR_RATE_BY_URI).catch(() => [] as InstantSample[]),
      queryInstant(P99_BY_SERVICE).catch(() => [] as InstantSample[]),
      queryRange(QPS_BY_URI).catch(() => [] as RangeSample[]),
    ])
      .then(([qps, errs, , qpsRange]) => {
        if (cancelled) return { qpsMap: {}, errMap: {}, seriesBySlug: {} } as const;
        const qpsMap = parseInstant(qps, (m) => slugFromUri(m.matched_uri));
        const errMap = parseInstant(errs, (m) => slugFromUri(m.matched_uri));
        const seriesBySlug: Record<string, number[]> = {};
        for (const r of qpsRange) {
          const slug = slugFromUri(r.metric.matched_uri);
          if (!slug) continue;
          const vals = r.values.map(([, v]) => Number(v));
          seriesBySlug[slug] = seriesBySlug[slug]
            ? seriesBySlug[slug].map((v, i) => v + (vals[i] ?? 0))
            : vals;
        }
        return { qpsMap, errMap, seriesBySlug } as const;
      })
      .catch(
        () =>
          ({
            qpsMap: {},
            errMap: {},
            seriesBySlug: {},
          }) as {
            qpsMap: Record<string, number>;
            errMap: Record<string, number>;
            seriesBySlug: Record<string, number[]>;
          },
      );

    Promise.all([overview, prom])
      .then(([ov, promData]) => {
        if (cancelled) return;
        const { qpsMap, errMap, seriesBySlug } = promData;
        const bySlug = new Map<string, AbilityRow>();
        if (ov) {
          for (const c of ov.capabilities) {
            bySlug.set(c.slug, {
              slug: c.slug,
              calls24h: c.calls_window,
              successRate: c.success_rate,
              p50Ms: c.p50_ms,
              p95Ms: c.p95_ms,
              queuePending: c.queue_pending,
              queueRunning: c.queue_running,
              backendsHealthy: c.backends_healthy,
              backendsTotal: c.backends_total,
              qps: null,
              errorRate: null,
              series: [],
            });
          }
        }
        const slugs = new Set([...bySlug.keys(), ...Object.keys(qpsMap)]);
        for (const slug of slugs) {
          const existing = bySlug.get(slug);
          const promRow = {
            qps: qpsMap[slug] ?? null,
            errorRate: errMap[slug] ?? null,
            series: seriesBySlug[slug] ?? [],
          };
          if (existing) {
            bySlug.set(slug, { ...existing, ...promRow });
          } else {
            bySlug.set(slug, {
              slug,
              calls24h: null,
              successRate: null,
              p50Ms: null,
              p95Ms: null,
              queuePending: null,
              queueRunning: null,
              backendsHealthy: null,
              backendsTotal: null,
              ...promRow,
            });
          }
        }
        const merged = Array.from(bySlug.values()).sort((a, b) => a.slug.localeCompare(b.slug));
        setRows(merged);
        if (!ov && merged.every((r) => r.qps === null && r.errorRate === null)) {
          setError("监控数据全部不可达");
        }
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));

    return () => {
      cancelled = true;
    };
  }, [refreshKey]);

  if (error) {
    return (
      <p className="text-sm text-fog-400">
        {error}—— 监控数据缺失不影响运营功能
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
    <div>
      {overviewFailed && (
        <p className="mb-3 text-xs text-amber-700">
          控制面聚合不可达(24h 窗口/排队/算力池列缺失),Prometheus 实时列正常
        </p>
      )}
      <QueueStrip q={queue} />
      <div className="overflow-x-auto">
        <table className="w-full min-w-[860px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">能力</th>
              <th className="text-right">24h 调用</th>
              <th className="text-right">成功率</th>
              <th className="text-right">P50 / P95</th>
              <th className="text-right">排队 / 执行中</th>
              <th className="text-right">算力池</th>
              <th className="text-right">QPS（5m）</th>
              <th className="text-right">错误率（5m）</th>
              <th>近 1h 走势</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const backends =
                r.backendsTotal === null
                  ? "—"
                  : `${r.backendsHealthy}/${r.backendsTotal}`;
              const backendsOk =
                r.backendsTotal !== null && r.backendsHealthy !== null && r.backendsHealthy === 0;
              return (
                <tr key={r.slug} className="border-b border-rule">
                  <td className="py-2.5 font-mono text-xs">{r.slug}</td>
                  <td className="text-right tabular-nums">{r.calls24h ?? "—"}</td>
                  <td className="text-right tabular-nums">
                    {r.successRate === null ? (
                      "—"
                    ) : (
                      <span className={r.successRate < 0.99 ? "text-amber-700" : "text-emerald-700"}>
                        {pct(r.successRate)}
                      </span>
                    )}
                  </td>
                  <td className="text-right tabular-nums">
                    {r.p50Ms === null && r.p95Ms === null ? "—" : `${ms(r.p50Ms)} / ${ms(r.p95Ms)}`}
                  </td>
                  <td className="text-right tabular-nums">
                    {r.queuePending === null && r.queueRunning === null
                      ? "—"
                      : `${r.queuePending ?? 0} / ${r.queueRunning ?? 0}`}
                  </td>
                  <td className="text-right tabular-nums">
                    <span className={backendsOk ? "text-amber-700" : ""}>{backends}</span>
                  </td>
                  <td className="text-right tabular-nums">{r.qps === null ? "—" : r.qps.toFixed(2)}</td>
                  <td className="text-right tabular-nums">
                    {r.errorRate === null ? (
                      "—"
                    ) : (
                      <span className={r.errorRate > 0.01 ? "text-amber-700" : "text-emerald-700"}>
                        {pct(r.errorRate)}
                      </span>
                    )}
                  </td>
                  <td>{r.series.length > 1 ? <Sparkline points={r.series} color={GRAPH_COLOR} /> : "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}
