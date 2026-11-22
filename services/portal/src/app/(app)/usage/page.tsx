"use client";

/** 用量看板：筛选行 → KPI tiles → 分组明细表（dataviz 规范：tile 值用文本色、
 *  状态色仅用于有标签的状态、表格数字列 tabular-nums、tile 值紧凑计数）。 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  api,
  CONTROL_PLANE_URL,
  listTenants,
  type CapabilitySummary,
  type KeyRecord,
  type TenantTree,
  type UsageDailyRow,
  type UsageSummaryRow,
} from "@/lib/api";
import UsageChart from "@/components/UsageChart";

type GroupBy = "capability" | "tenant" | "workspace" | "dimension" | "key";

const GROUP_OPTIONS: { value: GroupBy; label: string }[] = [
  { value: "capability", label: "按能力" },
  { value: "tenant", label: "按租户" },
  { value: "workspace", label: "按工作区" },
  { value: "dimension", label: "按计量维度" },
  { value: "key", label: "按密钥" },
];

const RANGE_OPTIONS = [
  { value: "all", label: "全部时间" },
  { value: "today", label: "今日" },
  { value: "7d", label: "近 7 天" },
  { value: "30d", label: "近 30 天" },
] as const;
type RangeValue = (typeof RANGE_OPTIONS)[number]["value"];

function rangeToSince(range: RangeValue): string | null {
  if (range === "all") return null;
  const now = new Date();
  if (range === "today") now.setHours(0, 0, 0, 0);
  if (range === "7d") now.setDate(now.getDate() - 7);
  if (range === "30d") now.setDate(now.getDate() - 30);
  return now.toISOString();
}

/** 紧凑计数：1,284 → 1.28K，12.9M 等（stat tile 值规范） */
function compact(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return n.toLocaleString("zh-CN");
}

export default function UsagePage() {
  const [rows, setRows] = useState<UsageSummaryRow[]>([]);
  const [groupBy, setGroupBy] = useState<GroupBy>("capability");
  const [range, setRange] = useState<RangeValue>("all");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [daily, setDaily] = useState<UsageDailyRow[]>([]);

  // ID → 显示名：能力（目录）、租户/工作区（租户树）、密钥（keys API）
  const [capabilities, setCapabilities] = useState<CapabilitySummary[]>([]);
  const [tenants, setTenants] = useState<TenantTree[]>([]);
  const [keys, setKeys] = useState<KeyRecord[]>([]);

  const nameOf = useCallback(
    (row: UsageSummaryRow): string => {
      const id = row.group_value;
      switch (groupBy) {
        case "capability":
          return (
            capabilities.find((c) => String(c.id) === id)?.display_name ??
            `能力 #${id}`
          );
        case "tenant":
          return tenants.find((t) => String(t.id) === id)?.name ?? `租户 #${id}`;
        case "workspace":
          for (const t of tenants) {
            const w = t.workspaces.find((x) => String(x.id) === id);
            if (w) return `${t.name} / ${w.name}`;
          }
          return `工作区 #${id}`;
        case "key":
          if (id === "none") return "未归因（无网关 consumer）";
          return (
            keys.find((k) => String(k.id) === id)?.name ??
            `密钥 #${id}`
          );
        default:
          return id;
      }
    },
    [capabilities, tenants, keys, groupBy],
  );

  useEffect(() => {
    api
      .get<CapabilitySummary[]>("/api/v1/catalog/capabilities")
      .then(setCapabilities)
      .catch(() => setCapabilities([]));
    listTenants()
      .then(setTenants)
      .catch(() => setTenants([]));
    api
      .get<KeyRecord[]>("/api/v1/keys")
      .then(setKeys)
      .catch(() => setKeys([]));
    api
      .get<UsageDailyRow[]>("/api/v1/usage/daily?days=14")
      .then(setDaily)
      .catch(() => setDaily([])); // 图表缺数据不阻塞页面
  }, []);

  useEffect(() => {
    const since = rangeToSince(range);
    const qs = new URLSearchParams({ group_by: groupBy });
    if (since) qs.set("since", since);
    setLoading(true);
    api
      .get<UsageSummaryRow[]>(`/api/v1/usage/summary?${qs}`)
      .then((data) => {
        setRows(data);
        setError("");
      })
      .catch((e) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => setLoading(false));
  }, [groupBy, range]);

  const totals = useMemo(() => {
    const calls = rows.reduce((s, r) => s + r.call_count, 0);
    const errors = rows.reduce((s, r) => s + r.error_count, 0);
    const quantity = rows.reduce((s, r) => s + Number(r.total_quantity), 0);
    // 花费（§12-⑨）：仅能力分组行携带 cost；未定价能力为 null 不计入
    const cost = rows.reduce((s, r) => s + (r.cost ?? 0), 0);
    const priced = rows.some((r) => r.cost !== null);
    return { calls, errors, quantity, errorRate: calls > 0 ? errors / calls : 0, cost, priced };
  }, [rows]);

  return (
    <div>
      <h1 className="text-2xl font-semibold">用量</h1>
      <p className="mt-1 text-sm text-fog-600">
        网关 reporter 回传的调用量（at-least-once，控制面按 event_id 去重）
      </p>

      {error && (
        <p className="mt-4 text-sm text-rose-700">
          控制面不可达（{error}）—— {CONTROL_PLANE_URL}
        </p>
      )}

      {/* 筛选行：分组维度 × 时间范围（置于数据之上、单行排布） */}
      <div className="mt-6 flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-sm text-fog-600">
          分组
          <select
            value={groupBy}
            onChange={(e) => setGroupBy(e.target.value as GroupBy)}
            className="rounded border border-rule-strong bg-card px-2 py-1.5 text-sm text-ink"
          >
            {GROUP_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 text-sm text-fog-600">
          时间范围
          <select
            value={range}
            onChange={(e) => setRange(e.target.value as RangeValue)}
            className="rounded border border-rule-strong bg-card px-2 py-1.5 text-sm text-ink"
          >
            {RANGE_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
        {loading && <span className="text-xs text-fog-400">加载中…</span>}
      </div>

      {/* KPI 读数行（仪器读数：无盒子，竖细线分隔；值用文本色，状态色不用于数值） */}
      <dl className="mt-4 grid grid-cols-2 border-y border-rule sm:grid-cols-3 lg:grid-cols-5 lg:divide-x lg:divide-rule">
        {[
          { label: "总调用次数", value: compact(totals.calls) },
          { label: "失败次数", value: compact(totals.errors) },
          { label: "失败率", value: `${(totals.errorRate * 100).toFixed(2)}%` },
          { label: "计量总量", value: compact(totals.quantity) },
          {
            label: "预估花费",
            value: totals.priced
              ? `¥${totals.cost.toFixed(2)}`
              : "—",
          },
        ].map((tile) => (
          <div key={tile.label} className="py-4 pr-4 pl-5 first:pl-0 last:pr-0">
            <dt className="text-xs text-fog-400">{tile.label}</dt>
            <dd className="mt-1 text-2xl font-semibold tabular-nums">{tile.value}</dd>
          </div>
        ))}
      </dl>

      {/* 近 14 天用量折线（rollup 口径；单序列 → 无图例，标题即名） */}
      <UsageChart rows={daily} days={14} />

      {/* 明细表（数字列 tabular-nums；失败列有表头标签，非零才着色；能力分组附单价/花费列） */}
      <div className="overflow-x-auto mt-6">
        <table className="w-full min-w-[640px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">{GROUP_OPTIONS.find((o) => o.value === groupBy)?.label.slice(1)}</th>
              <th>计量维度</th>
              <th className="text-right">总量</th>
              <th className="text-right">调用次数</th>
              <th className="text-right">失败次数</th>
              <th className="text-right">失败率</th>
              {groupBy === "capability" && <th className="text-right">单价</th>}
              {groupBy === "capability" && <th className="text-right">花费</th>}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const rate = r.call_count > 0 ? r.error_count / r.call_count : 0;
              return (
                <tr key={`${r.group_value}-${r.dimension}`} className="border-b border-rule">
                  <td className="py-2.5">{nameOf(r)}</td>
                  <td className="text-fog-600">{r.dimension}</td>
                  <td className="text-right tabular-nums">{Number(r.total_quantity).toLocaleString("zh-CN")}</td>
                  <td className="text-right tabular-nums">{r.call_count.toLocaleString("zh-CN")}</td>
                  <td className={`text-right tabular-nums ${r.error_count > 0 ? "text-amber-700" : ""}`}>
                    {r.error_count.toLocaleString("zh-CN")}
                  </td>
                  <td className="text-right tabular-nums text-fog-600">{(rate * 100).toFixed(2)}%</td>
                  {groupBy === "capability" && (
                    <td className="text-right tabular-nums text-fog-600">
                      {r.unit_price === null ? "—" : `¥${r.unit_price}`}
                    </td>
                  )}
                  {groupBy === "capability" && (
                    <td className="text-right tabular-nums">
                      {r.cost === null ? "—" : `¥${r.cost.toFixed(2)}`}
                    </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {!loading && rows.length === 0 && !error && (
        <p className="mt-4 text-sm text-fog-400">该筛选条件下暂无用量数据</p>
      )}
    </div>
  );
}
