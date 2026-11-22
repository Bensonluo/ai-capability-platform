"use client";

/** 双口径对账（运营视图）：Loki 日志口径 vs reporter push 口径，按能力。
 *  数据源 GET /ops/usage-log-check?minutes=N（spike #2 产品化）。
 *  口径：两侧都只数成功调用（日志行带 cap= 计量头 / push 事件 status<400）。
 *  差异 ≠ 立即事故：reporter 重试窗口、直连旁路、手工注入事件都会造成
 *  暂态或永久差值 —— 该面板用于圈出可疑区间，供人工核对。 */

import { useCallback, useEffect, useState } from "react";
import { api, CONTROL_PLANE_URL, type LogCheckReport, type LogCheckRow } from "@/lib/api";

const WINDOWS = [5, 10, 30, 60];

function MatchBadge({ row }: { row: LogCheckRow }) {
  if (row.match === null) {
    return (
      <span className="inline-flex items-center gap-1.5 text-sm text-fog-600">
        <span className="h-1.5 w-1.5 rounded-full bg-slate-500" />
        无法对账
      </span>
    );
  }
  return row.match ? (
    <span className="inline-flex items-center gap-1.5 text-sm text-emerald-700">
      <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
      一致
    </span>
  ) : (
    <span className="inline-flex items-center gap-1.5 text-sm text-rose-700">
      <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
      差异
    </span>
  );
}

export default function LogCheckPanel({ refreshKey = 0 }: { refreshKey?: number }) {
  const [report, setReport] = useState<LogCheckReport | null>(null);
  const [minutes, setMinutes] = useState(10);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback((m: number) => {
    setLoading(true);
    api
      .get<LogCheckReport>(`/api/v1/ops/usage-log-check?minutes=${m}`)
      .then((data) => {
        setReport(data);
        setError("");
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    load(minutes);
  }, [load, minutes, refreshKey]);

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

  const diffs = report.rows.filter((r) => r.match === false).length;

  return (
    <div>
      <div className="flex flex-wrap items-baseline gap-3">
        <h2 className="text-lg font-semibold">用量双口径对账</h2>
        <select
          value={minutes}
          onChange={(e) => setMinutes(Number(e.target.value))}
          className="rounded-md border border-rule-strong bg-card px-2 py-0.5 text-sm text-fog-600"
        >
          {WINDOWS.map((w) => (
            <option key={w} value={w}>
              近 {w} 分钟
            </option>
          ))}
        </select>
        {!report.loki_configured ? (
          <span className="text-sm text-amber-700">Loki 未配置（对账降级）</span>
        ) : diffs > 0 ? (
          <span className="text-sm text-rose-700">{diffs} 个能力有差异</span>
        ) : (
          <span className="text-sm text-emerald-700">全部一致</span>
        )}
        {loading && <span className="text-xs text-fog-400">刷新中…</span>}
      </div>

      <div className="overflow-x-auto mt-4">
        <table className="w-full min-w-[520px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">能力</th>
              <th className="text-right">日志侧（Loki）</th>
              <th className="text-right">push 侧（控制面）</th>
              <th>一致性</th>
            </tr>
          </thead>
          <tbody>
            {report.rows.map((row) => (
              <tr key={row.slug} className="border-b border-rule">
                <td className="py-2.5">{row.slug}</td>
                <td className="text-right tabular-nums">
                  {row.log_count === null ? (
                    <span className="text-fog-400">—</span>
                  ) : (
                    row.log_count
                  )}
                </td>
                <td className="text-right tabular-nums">{row.push_count}</td>
                <td>
                  <MatchBadge row={row} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!loading && report.rows.length === 0 && (
        <p className="mt-4 text-sm text-fog-400">暂无已注册能力</p>
      )}
    </div>
  );
}
