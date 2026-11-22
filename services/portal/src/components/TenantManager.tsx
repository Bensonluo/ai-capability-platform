"use client";

/** 租户与工作区管理（admin 区，对接 /api/v1/tenants）——多租户平台的管理面。 */

import { useCallback, useEffect, useState } from "react";
import { api, type TenantTree } from "@/lib/api";

export default function TenantManager() {
  const [tenants, setTenants] = useState<TenantTree[]>([]);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  // 创建租户表单
  const [tenantName, setTenantName] = useState("");
  const [tenantKind, setTenantKind] = useState<"internal" | "customer">("internal");
  const [tenantContact, setTenantContact] = useState("");
  // 创建工作区：目标租户 id + 名称
  const [wsTenantId, setWsTenantId] = useState<number | null>(null);
  const [wsName, setWsName] = useState("");

  const reload = useCallback(async () => {
    try {
      setTenants(await api.get<TenantTree[]>("/api/v1/tenants"));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function run(action: () => Promise<string>) {
    setBusy(true);
    setMsg("");
    try {
      setMsg(await action());
      await reload();
    } catch (e) {
      const detail = e instanceof Error ? e.message : String(e);
      setMsg(`操作失败：${detail.includes("409") ? "名称已存在" : detail}`);
    } finally {
      setBusy(false);
    }
  }

  const createTenant = () =>
    run(async () => {
      await api.post("/api/v1/tenants", {
        name: tenantName.trim(),
        kind: tenantKind,
        contact: tenantContact.trim(),
      });
      const name = tenantName.trim();
      setTenantName("");
      setTenantContact("");
      return `租户「${name}」已创建`;
    });

  const createWorkspace = () =>
    run(async () => {
      if (wsTenantId === null) return "请先选择租户";
      await api.post(`/api/v1/tenants/${wsTenantId}/workspaces`, { name: wsName.trim() });
      const name = wsName.trim();
      setWsName("");
      return `工作区「${name}」已创建`;
    });

  const toggleStatus = (t: TenantTree) =>
    run(async () => {
      const next = t.status === "active" ? "disabled" : "active";
      await api.patch(`/api/v1/tenants/${t.id}`, { status: next });
      return `租户「${t.name}」已${next === "active" ? "启用" : "停用"}`;
    });

  return (
    <section className="mt-8">
      <h2 className="text-lg font-semibold">租户与工作区</h2>
      <p className="mt-1 text-xs text-fog-400">
        层级：租户 → 工作区 → 密钥。密钥与订阅挂在具体工作区上（对齐 OpenAI org → project → key）。
      </p>

      {error && <p className="mt-2 text-sm text-rose-700">租户列表加载失败：{error}</p>}

      <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
        <div className="space-y-3 rounded-xl border border-rule bg-card p-4">
          <p className="text-sm font-medium text-ink">新建租户</p>
          <input
            value={tenantName}
            onChange={(e) => setTenantName(e.target.value)}
            placeholder="租户名称（唯一）"
            className="w-full rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
          />
          <div className="flex min-w-0 gap-3">
            <select
              value={tenantKind}
              onChange={(e) => setTenantKind(e.target.value as "internal" | "customer")}
              className="min-w-0 flex-1 rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
            >
              <option value="internal">内部（internal）</option>
              <option value="customer">外部客户（customer）</option>
            </select>
            <input
              value={tenantContact}
              onChange={(e) => setTenantContact(e.target.value)}
              placeholder="联系方式（可空）"
              className="min-w-0 flex-1 rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
            />
          </div>
          <button
            onClick={createTenant}
            disabled={busy || !tenantName.trim()}
            className="rounded bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
          >
            创建租户
          </button>
        </div>

        <div className="space-y-3 rounded-xl border border-rule bg-card p-4">
          <p className="text-sm font-medium text-ink">新建工作区</p>
          <select
            value={wsTenantId ?? ""}
            onChange={(e) => setWsTenantId(e.target.value ? Number(e.target.value) : null)}
            className="w-full rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
          >
            <option value="">选择租户…</option>
            {tenants.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
          <input
            value={wsName}
            onChange={(e) => setWsName(e.target.value)}
            placeholder="工作区名称（租户内唯一）"
            className="w-full rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
          />
          <button
            onClick={createWorkspace}
            disabled={busy || wsTenantId === null || !wsName.trim()}
            className="rounded bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
          >
            创建工作区
          </button>
        </div>
      </div>

      {msg && <p className="mt-3 text-sm text-fog-600">{msg}</p>}

      <div className="mt-5 space-y-3">
        {tenants.map((t) => (
          <div key={t.id} className="rounded-xl border border-rule bg-card p-4">
            <div className="flex flex-wrap items-center gap-3">
              <span className="font-medium">{t.name}</span>
              <span className="rounded bg-paper px-2 py-0.5 text-xs text-fog-600">
                {t.kind === "internal" ? "内部" : "外部客户"}
              </span>
              <span
                className={`rounded-full px-2.5 py-0.5 text-xs ${
                  t.status === "active"
                    ? "bg-emerald-100 text-emerald-700"
                    : "bg-slate-500/15 text-fog-600"
                }`}
              >
                {t.status === "active" ? "启用" : "停用"}
              </span>
              <button
                onClick={() => toggleStatus(t)}
                disabled={busy}
                className="ml-auto text-xs text-fog-600 hover:text-ink disabled:opacity-50"
              >
                {t.status === "active" ? "停用" : "启用"}
              </button>
            </div>
            {t.workspaces.length > 0 ? (
              <div className="mt-3 flex flex-wrap gap-2">
                {t.workspaces.map((w) => (
                  <span
                    key={w.id}
                    className="rounded border border-rule-strong bg-card px-2.5 py-1 text-xs text-fog-600"
                  >
                    {w.name}
                    <span className="ml-1.5 font-mono text-fog-600">#{w.id}</span>
                  </span>
                ))}
              </div>
            ) : (
              <p className="mt-2 text-xs text-fog-400">尚无工作区</p>
            )}
          </div>
        ))}
        {tenants.length === 0 && !error && (
          <p className="text-sm text-fog-400">暂无租户</p>
        )}
      </div>
    </section>
  );
}
