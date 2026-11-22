"use client";

/** 订阅管理面板：四级配额（L1 RPM / L2 并发 / L3 日配额 / L4 月预算）的可视化与编辑。
 *  变更走 PATCH —— 控制面会立即重推该工作区全部 key 的网关 consumer（秒级生效，§3.2）。 */

import { useCallback, useEffect, useState } from "react";
import {
  api,
  type CapabilitySummary,
  type SubscriptionRecord,
} from "@/lib/api";

/** "image_count=1000, video_seconds=60" → {image_count:1000,...}；非法片段忽略 */
function parseQuotaDaily(s: string): Record<string, number> {
  const out: Record<string, number> = {};
  for (const part of s.split(/[,，]/)) {
    const [k, v] = part.split("=");
    const key = k?.trim();
    const num = Number(v?.trim());
    if (key && Number.isFinite(num) && num > 0) out[key] = num;
  }
  return out;
}

function formatQuotaDaily(qd: Record<string, number>): string {
  const entries = Object.entries(qd ?? {});
  return entries.length === 0 ? "—" : entries.map(([d, v]) => `${d} ≤ ${v}`).join("，");
}

interface FormState {
  quotaRpm: string;
  quotaConc: string;
  quotaDaily: string;
  budgetMonthly: string;
}

function formFromSub(sub: SubscriptionRecord): FormState {
  return {
    quotaRpm: String(sub.quota_rpm),
    quotaConc: String(sub.quota_concurrency),
    quotaDaily: Object.entries(sub.quota_daily ?? {})
      .map(([d, v]) => `${d}=${v}`)
      .join(", "),
    budgetMonthly: String(sub.budget_monthly),
  };
}

const inputCls =
  "w-28 rounded border border-rule-strong bg-card px-2 py-1.5 text-sm text-ink";

export default function SubscriptionsPanel({ workspaceId }: { workspaceId: number }) {
  const [subs, setSubs] = useState<SubscriptionRecord[]>([]);
  const [caps, setCaps] = useState<CapabilitySummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");

  const [editingId, setEditingId] = useState<number | null>(null);
  const [form, setForm] = useState<FormState | null>(null);
  const [creating, setCreating] = useState(false);
  const [createForm, setCreateForm] = useState({ capabilityId: "", rpm: "60", conc: "8", budget: "0" });

  const capName = useCallback(
    (id: number) => caps.find((c) => c.id === id)?.display_name ?? `能力 #${id}`,
    [caps],
  );

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.get<SubscriptionRecord[]>(
        `/api/v1/subscriptions?workspace_id=${workspaceId}`,
      );
      setSubs(data);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [workspaceId]);

  useEffect(() => {
    reload();
    api
      .get<CapabilitySummary[]>("/api/v1/catalog/capabilities")
      .then(setCaps)
      .catch(() => setCaps([]));
  }, [reload]);

  async function saveEdit(sub: SubscriptionRecord) {
    if (!form) return;
    try {
      await api.patch(`/api/v1/subscriptions/${sub.id}`, {
        quota_rpm: Number(form.quotaRpm) || undefined,
        quota_concurrency: Number(form.quotaConc) || undefined,
        quota_daily: parseQuotaDaily(form.quotaDaily),
        budget_monthly: Number(form.budgetMonthly) || 0,
      });
      setEditingId(null);
      setActionError("");
      await reload();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e));
    }
  }

  async function create() {
    try {
      await api.post("/api/v1/subscriptions", {
        workspace_id: workspaceId,
        capability_id: Number(createForm.capabilityId),
        quota_rpm: Number(createForm.rpm) || 60,
        quota_concurrency: Number(createForm.conc) || 8,
        budget_monthly: Number(createForm.budget) || 0,
      });
      setCreating(false);
      setActionError("");
      await reload();
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <section aria-label="订阅">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">订阅（配额）</h2>
        <button
          onClick={() => setCreating(true)}
          className="rounded-md bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700"
        >
          新建订阅
        </button>
      </div>

      {error && <p className="mt-3 text-sm text-rose-700">加载失败：{error}</p>}
      {actionError && <p className="mt-3 text-sm text-rose-700">操作失败：{actionError}</p>}

      {creating && (
        <div className="mt-3 flex flex-wrap items-end gap-3 rounded-xl border border-rule bg-card p-4">
          <label className="text-sm text-fog-600">
            能力
            <select
              value={createForm.capabilityId}
              onChange={(e) => setCreateForm({ ...createForm, capabilityId: e.target.value })}
              className={`${inputCls} w-52`}
            >
              <option value="">选择能力…</option>
              {caps.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.display_name}
                </option>
              ))}
            </select>
          </label>
          {[
            { key: "rpm" as const, label: "RPM" },
            { key: "conc" as const, label: "并发" },
            { key: "budget" as const, label: "月预算(0=不限)" },
          ].map((f) => (
            <label key={f.key} className="text-sm text-fog-600">
              {f.label}
              <input
                value={createForm[f.key]}
                onChange={(e) => setCreateForm({ ...createForm, [f.key]: e.target.value })}
                className={`${inputCls} mt-1 block`}
              />
            </label>
          ))}
          <div className="flex gap-2">
            <button
              onClick={create}
              disabled={!createForm.capabilityId}
              className="rounded-md bg-brand-600 px-3 py-1.5 text-sm text-white hover:bg-brand-700 disabled:opacity-50"
            >
              创建
            </button>
            <button
              onClick={() => setCreating(false)}
              className="rounded-md border border-rule-strong px-3 py-1.5 text-sm text-fog-600 hover:bg-brand-50"
            >
              取消
            </button>
          </div>
        </div>
      )}

      <div className="overflow-x-auto mt-4">
        <table className="w-full min-w-[640px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">能力</th>
              <th>SLA</th>
              <th className="text-right">RPM (L1)</th>
              <th className="text-right">并发 (L2)</th>
              <th>日配额 (L3)</th>
              <th className="text-right">月预算 (L4)</th>
              <th>状态</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {subs.map((sub) => {
              const editing = editingId === sub.id;
              return (
                <tr key={sub.id} className="border-b border-rule">
                  <td className="py-2.5">{capName(sub.capability_id)}</td>
                  {editing && form ? (
                    <>
                      <td className="text-fog-600">{sub.sla_tier}</td>
                      <td className="text-right">
                        <input value={form.quotaRpm} onChange={(e) => setForm({ ...form, quotaRpm: e.target.value })} className={`${inputCls} w-16 text-right`} />
                      </td>
                      <td className="text-right">
                        <input value={form.quotaConc} onChange={(e) => setForm({ ...form, quotaConc: e.target.value })} className={`${inputCls} w-16 text-right`} />
                      </td>
                      <td colSpan={2}>
                        <input value={form.quotaDaily} onChange={(e) => setForm({ ...form, quotaDaily: e.target.value })} placeholder="image_count=1000, …" className={`${inputCls} w-56`} />
                        <input value={form.budgetMonthly} onChange={(e) => setForm({ ...form, budgetMonthly: e.target.value })} className={`${inputCls} mt-1 w-24 text-right`} title="月预算，0=不限" />
                      </td>
                      <td className="text-fog-600">{sub.status}</td>
                      <td className="whitespace-nowrap text-right">
                        <button onClick={() => saveEdit(sub)} className="rounded bg-brand-600 px-2 py-1 text-xs text-white hover:bg-brand-700">保存</button>
                        <button onClick={() => setEditingId(null)} className="ml-1 rounded border border-rule-strong px-2 py-1 text-xs text-fog-600 hover:bg-brand-50">取消</button>
                      </td>
                    </>
                  ) : (
                    <>
                      <td className="text-fog-600">{sub.sla_tier}</td>
                      <td className="text-right tabular-nums">{sub.quota_rpm}</td>
                      <td className="text-right tabular-nums">{sub.quota_concurrency}</td>
                      <td className="text-fog-600">{formatQuotaDaily(sub.quota_daily)}</td>
                      <td className="text-right tabular-nums text-fog-600">
                        {sub.budget_monthly > 0 ? sub.budget_monthly : "不限"}
                      </td>
                      <td className="text-fog-600">{sub.status}</td>
                      <td className="text-right">
                        <button
                          onClick={() => {
                            setEditingId(sub.id);
                            setForm(formFromSub(sub));
                            setActionError("");
                          }}
                          className="rounded border border-rule-strong px-2 py-1 text-xs text-fog-600 hover:bg-brand-50"
                        >
                          编辑
                        </button>
                      </td>
                    </>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {!loading && subs.length === 0 && !error && (
        <p className="mt-3 text-sm text-fog-400">该工作区暂无订阅——订阅后密钥即继承配额</p>
      )}
      {loading && <p className="mt-3 text-xs text-fog-400">加载中…</p>}
    </section>
  );
}
