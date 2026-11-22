"use client";

/** 审计日志面板（管理面）：谁在什么时候对什么做了什么。
 *  数据源 GET /ops/audit-logs（id 倒序，最新在前；limit≤200）。
 *  过滤 = target_type 下拉 + action 精确匹配（词表见各 API _audit 调用点）。 */

import { useCallback, useEffect, useState } from "react";
import { api, CONTROL_PLANE_URL, type AuditListReport } from "@/lib/api";

const TARGET_TYPES = [
  "",
  "tenant",
  "workspace",
  "subscription",
  "api_key",
  "capability",
  "capability_version",
] as const;

/** detail JSON 压成一行短文本（过长截断，完整值在 title 悬浮） */
function detailText(d: Record<string, unknown>): string {
  const s = JSON.stringify(d);
  return s === "{}" ? "—" : s.length > 60 ? s.slice(0, 60) + "…" : s;
}

function fmtTime(iso: string): string {
  return iso.replace("T", " ").replace("Z", "").slice(0, 19);
}

export default function AuditPanel({ refreshKey = 0 }: { refreshKey?: number }) {
  const [report, setReport] = useState<AuditListReport | null>(null);
  const [targetType, setTargetType] = useState<string>("");
  const [action, setAction] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);

  const load = useCallback((tt: string, act: string) => {
    setLoading(true);
    const params = new URLSearchParams({ limit: "50" });
    if (tt) params.set("target_type", tt);
    if (act.trim()) params.set("action", act.trim());
    api
      .get<AuditListReport>(`/api/v1/ops/audit-logs?${params}`)
      .then((data) => {
        setReport(data);
        setError("");
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    load(targetType, action);
  }, [load, targetType, action, refreshKey]);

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
        <h2 className="text-lg font-semibold">审计日志</h2>
        <select
          value={targetType}
          onChange={(e) => setTargetType(e.target.value)}
          className="rounded-md border border-rule-strong bg-card px-2 py-0.5 text-sm text-fog-600"
        >
          {TARGET_TYPES.map((t) => (
            <option key={t} value={t}>
              {t === "" ? "全部对象" : t}
            </option>
          ))}
        </select>
        <input
          value={action}
          onChange={(e) => setAction(e.target.value)}
          placeholder="action 精确匹配，如 key.create"
          className="w-56 rounded-md border border-rule-strong bg-card px-2 py-0.5 font-mono text-xs text-fog-600"
        />
        <span className="text-sm text-fog-600">共 {report.total} 条</span>
        {loading && <span className="text-xs text-fog-400">刷新中…</span>}
      </div>

      <div className="overflow-x-auto mt-4">
        <table className="w-full min-w-[640px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">时间（UTC）</th>
              <th>actor</th>
              <th>action</th>
              <th>对象</th>
              <th>detail</th>
            </tr>
          </thead>
          <tbody>
            {report.items.map((row) => (
              <tr key={row.id} className="border-b border-rule">
                <td className="py-2.5 tabular-nums text-fog-600">{fmtTime(row.ts)}</td>
                <td>{row.actor}</td>
                <td className="font-mono text-xs">{row.action}</td>
                <td className="font-mono text-xs text-fog-600">
                  {row.target_type}/{row.target_id}
                </td>
                <td className="max-w-xs truncate font-mono text-xs text-fog-400" title={JSON.stringify(row.detail)}>
                  {detailText(row.detail)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!loading && report.items.length === 0 && (
        <p className="mt-4 text-sm text-fog-400">无匹配审计记录</p>
      )}
    </div>
  );
}
