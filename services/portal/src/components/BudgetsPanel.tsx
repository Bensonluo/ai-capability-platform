"use client";

/** L4 月预算监控（运营视图）：全租户 月累计 vs 预算 + 超限标记。
 *  数据源 GET /ops/budgets（rollup 滞后值 + ingest 实时计数；实时到线 = 任务提交硬闸 429）。
 *  dataviz 规范：状态色带标签不裸色、数字 tabular-nums、meter 4px 细条。 */

import { useCallback, useEffect, useState } from "react";
import { api, CONTROL_PLANE_URL, type BudgetsReport, type TenantBudgetRow } from "@/lib/api";

function fmt(n: number): string {
  return n.toLocaleString("zh-CN", { maximumFractionDigits: 1 });
}

function StatusBadge({ row }: { row: TenantBudgetRow }) {
  // 与任务硬闸同口径:实时用量(优先)到线即"已到限";rollup 是滞后核对值
  const used = row.used_realtime ?? row.total_quantity;
  const over = row.budget !== null && used >= row.budget;
  if (row.budget === null) {
    return (
      <span className="inline-flex items-center gap-1.5 text-sm text-fog-600">
        <span className="h-1.5 w-1.5 rounded-full bg-slate-500" />
        无预算限制
      </span>
    );
  }
  return over ? (
    <span className="inline-flex items-center gap-1.5 text-sm text-rose-700">
      <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
      到限（新任务将被拒绝）
    </span>
  ) : (
    <span className="inline-flex items-center gap-1.5 text-sm text-emerald-700">
      <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
      正常
    </span>
  );
}

/** 预算用量细条：<80% emerald / 80-100% amber / >100% rose（到 100% 封顶渲染） */
function UsageMeter({ row }: { row: TenantBudgetRow }) {
  if (row.budget === null || row.budget <= 0) return <span className="text-fog-400">—</span>;
  const pct = Math.min((row.total_quantity / row.budget) * 100, 100);
  const color = pct >= 100 ? "bg-rose-500" : pct >= 80 ? "bg-amber-500" : "bg-emerald-500";
  return (
    <div className="flex items-center gap-2">
      <div className="h-1 w-24 overflow-hidden rounded bg-paper">
        <div className={`h-1 rounded ${color}`} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-xs tabular-nums text-fog-600">
        {((row.total_quantity / row.budget) * 100).toFixed(0)}%
      </span>
    </div>
  );
}

export default function BudgetsPanel({ refreshKey = 0 }: { refreshKey?: number }) {
  const [report, setReport] = useState<BudgetsReport | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback(() => {
    setLoading(true);
    api
      .get<BudgetsReport>("/api/v1/ops/budgets")
      .then((data) => {
        setReport(data);
        setError("");
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  if (error) {
    return (
      <p className="mt-4 text-sm text-rose-700">
        控制面不可达（{error}）—— {CONTROL_PLANE_URL}
      </p>
    );
  }
  if (!report) {
    return loading ? <p className="mt-4 text-sm text-fog-400">加载中…</p> : null;
  }

  return (
    <div>
      <div className="flex flex-wrap items-baseline gap-3">
        <h2 className="text-lg font-semibold">{report.month} 月度预算</h2>
        <span className="text-sm text-fog-600">{report.tenants_checked} 个租户</span>
        {report.breaches.length > 0 ? (
          <span className="text-sm text-rose-700">{report.breaches.length} 个超限</span>
        ) : (
          <span className="text-sm text-emerald-700">无超限</span>
        )}
        {loading && <span className="text-xs text-fog-400">刷新中…</span>}
      </div>

      <div className="overflow-x-auto mt-4">
        <table className="w-full min-w-[760px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">租户</th>
              <th className="text-right">本月累计（rollup，T+1）</th>
              <th className="text-right">实时用量</th>
              <th className="text-right">月预算</th>
              <th>预算用量</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {report.overview.map((row) => (
              <tr key={row.tenant_id} className="border-b border-rule">
                <td className="py-2.5">{row.name}</td>
                <td className="text-right tabular-nums">{fmt(row.total_quantity)}</td>
                <td className="text-right tabular-nums text-fog-600">
                  {row.used_realtime === null ? "—" : fmt(row.used_realtime)}
                </td>
                <td className="text-right tabular-nums text-fog-600">
                  {row.budget === null ? "不限" : fmt(row.budget)}
                </td>
                <td className="py-2.5">
                  <UsageMeter row={row} />
                </td>
                <td>
                  <StatusBadge row={row} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!loading && report.overview.length === 0 && (
        <p className="mt-4 text-sm text-fog-400">
          当月暂无用量与预算数据（rollup 后出现）
        </p>
      )}
    </div>
  );
}
