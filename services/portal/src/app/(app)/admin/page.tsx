"use client";

import { useEffect, useState } from "react";
import { api, type CapabilitySummary } from "@/lib/api";
import AuditPanel from "@/components/AuditPanel";
import TenantManager from "@/components/TenantManager";

const CATEGORIES = ["cv", "ocr", "asr", "llm", "rag", "data"] as const;

export default function AdminPage() {
  const [capabilities, setCapabilities] = useState<CapabilitySummary[]>([]);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  // 注册表单
  const [slug, setSlug] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [category, setCategory] = useState<string>("cv");
  const [upstreamService, setUpstreamService] = useState("");
  const [upstreamPort, setUpstreamPort] = useState(3000);
  const [pricing, setPricing] = useState(""); // JSON，如 {"image_count": 0.05}；可空 = 未定价

  async function reload() {
    try {
      setCapabilities(await api.get<CapabilitySummary[]>("/api/v1/catalog/capabilities"));
    } catch {
      /* 控制面不可达时保持空列表 */
    }
  }

  useEffect(() => {
    void reload();
  }, []);

  async function register() {
    setBusy(true);
    setMsg("");
    let parsedPricing: Record<string, number> | undefined;
    if (pricing.trim()) {
      try {
        parsedPricing = JSON.parse(pricing);
      } catch {
        setMsg("注册失败：定价不是合法 JSON（如 {\"image_count\": 0.05}）");
        setBusy(false);
        return;
      }
    }
    try {
      await api.post("/api/v1/capabilities", {
        slug,
        display_name: displayName,
        category,
        upstream_service: upstreamService || undefined,
        upstream_port: upstreamPort,
        pricing: parsedPricing,
      });
      setMsg(`已注册 ${slug}，网关路由已创建`);
      setSlug("");
      setDisplayName("");
      setUpstreamService("");
      setPricing("");
      await reload();
    } catch (e) {
      setMsg(`注册失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <h1 className="text-2xl font-semibold">管理 · 平台治理</h1>
      <p className="mt-1 text-sm text-fog-600">
        能力注册 + 租户/工作区管理。注册即建路由（dev 状态）；版本发布/灰度/回滚走控制面 API（promote
        门禁：eval_baseline）
      </p>

      <div className="mt-6 grid grid-cols-1 gap-4 rounded-xl border border-rule bg-card p-5 md:grid-cols-2">
        <label className="text-sm">
          <span className="text-fog-600">slug（路由路径即 /api/&lt;slug&gt;/*）</span>
          <input
            value={slug}
            onChange={(e) => setSlug(e.target.value)}
            placeholder="cv-order-recognizer"
            className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 font-mono text-xs"
          />
        </label>
        <label className="text-sm">
          <span className="text-fog-600">显示名称</span>
          <input
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            placeholder="订单小票识别"
            className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
          />
        </label>
        <label className="text-sm">
          <span className="text-fog-600">类别</span>
          <select
            value={category}
            onChange={(e) => setCategory(e.target.value)}
            className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
          >
            {CATEGORIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </label>
        <div className="grid grid-cols-2 gap-3">
          <label className="text-sm">
            <span className="text-fog-600">上游 Service（裸 Service 名，不带 http://）</span>
            <input
              value={upstreamService}
              onChange={(e) => setUpstreamService(e.target.value)}
              placeholder={slug ? `${slug}-svc` : "默认 = slug"}
              className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 font-mono text-xs"
            />
          </label>
          <label className="text-sm">
            <span className="text-fog-600">端口</span>
            <input
              type="number"
              value={upstreamPort}
              onChange={(e) => setUpstreamPort(Number(e.target.value))}
              className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
            />
          </label>
        </div>
        <label className="text-sm md:col-span-2">
          <span className="text-fog-600">定价（JSON，计量维度 → 元/单位，可空）</span>
          <input
            value={pricing}
            onChange={(e) => setPricing(e.target.value)}
            placeholder='{"image_count": 0.05}'
            className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 font-mono text-xs"
          />
        </label>
        <div className="md:col-span-2">
          <button
            onClick={register}
            disabled={busy || !slug || !displayName}
            className="rounded bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
          >
            {busy ? "注册中…" : "注册能力"}
          </button>
          {msg && <span className="ml-3 text-sm text-fog-600">{msg}</span>}
        </div>
      </div>

      <TenantManager />

      <div className="mt-10">
        <AuditPanel />
      </div>

      <h2 className="mt-8 text-lg font-semibold">已注册能力</h2>
      <div className="overflow-x-auto mt-3">
        <table className="w-full min-w-[480px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">slug</th>
              <th>名称</th>
              <th>类别</th>
              <th>状态</th>
              <th>定价</th>
              <th>路由</th>
            </tr>
          </thead>
          <tbody>
            {capabilities.map((c) => (
              <tr key={c.slug} className="border-b border-rule">
              <td className="py-2.5 font-mono text-xs">{c.slug}</td>
              <td>{c.display_name}</td>
              <td>{c.category}</td>
              <td>{c.status}</td>
              <td className="text-xs text-fog-600">
                {c.pricing
                  ? Object.entries(c.pricing).map(([dim, price]) => `${dim} ¥${price}`).join("、")
                  : "—"}
              </td>
              <td className="font-mono text-xs text-fog-400">/api/{c.slug}/*</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {capabilities.length === 0 && (
        <p className="mt-4 text-sm text-fog-400">暂无能力（控制面不可达或未注册）</p>
      )}
    </div>
  );
}
