"use client";

/** 目录搜索筛选（§12-⑦ round 2）：纯前端过滤，数据仍由服务端页一次性取回。
 *  搜索匹配 display_name / slug / description / owner_team（大小写不敏感）；
 *  类别 / 状态 chip 从数据去重派生，不硬编码词表。 */

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { api, type CapabilitySummary, type CapabilityStatus } from "@/lib/api";
import { STATUS_LABEL, STATUS_STYLE, statusLabel } from "@/lib/capability-status";

const DIM_CN: Record<string, string> = { image_count: "张", page_count: "页", token_count: "帧" };
const INTERACTION_CN: Record<string, string> = {
  sync: "同步",
  stream: "流式",
  "async-job": "异步任务",
};

const STATUS_ORDER: (CapabilityStatus | "")[] = ["", "ga", "canary", "dev", "deprecated"];

function chipClass(active: boolean): string {
  return [
    "rounded-full px-3 py-1 text-xs transition",
    active
      ? "bg-brand-600/10 font-medium text-brand-700"
      : "text-fog-600 hover:bg-paper hover:text-ink-900",
  ].join(" ");
}

export default function CatalogGrid({
  capabilities,
  callsByCapability = {},
}: {
  capabilities: CapabilitySummary[];
  callsByCapability?: Record<number, number>;
}) {
  // 市场口碑数据(ARCHITECTURE ④):登录会话下拉取累计调用;未登录/失败静默
  const [liveCalls, setLiveCalls] = useState<Record<number, number>>(callsByCapability);
  useEffect(() => {
    api
      .get<import("@/lib/api").UsageSummaryRow[]>("/api/v1/usage/summary?group_by=capability")
      .then((usage) =>
        setLiveCalls(
          Object.fromEntries(usage.map((r) => [Number(r.group_value), Number(r.call_count) || 0])),
        ),
      )
      .catch(() => {});
  }, []);
  const callsOf = (c: CapabilitySummary) => liveCalls[c.id];
  const priceOf = (c: CapabilitySummary) => {
    if (!c.pricing) return null;
    const [dim, price] = Object.entries(c.pricing)[0];
    return { dim: DIM_CN[dim] ?? dim, price };
  };
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [status, setStatus] = useState<CapabilityStatus | "">("");

  const categories = useMemo(
    () => Array.from(new Set(capabilities.map((c) => c.category))).sort(),
    [capabilities],
  );

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return capabilities.filter((c) => {
      if (category && c.category !== category) return false;
      if (status && c.status !== status) return false;
      if (!q) return true;
      return [c.display_name, c.slug, c.description, c.owner_team]
        .some((field) => field.toLowerCase().includes(q));
    });
  }, [capabilities, query, category, status]);

  const hasFilter = query.trim() !== "" || category !== "" || status !== "";

  return (
    <div>
      <div className="flex flex-wrap items-center gap-3">
        <input
          type="search"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          aria-label="搜索能力"
          placeholder="搜索名称 / slug / 描述 / 团队…"
          className="w-full rounded-md border border-rule-strong bg-card px-3 py-1.5 text-sm placeholder:text-fog-400 sm:w-72"
        />
        <div role="group" aria-label="按类别筛选" className="flex flex-wrap items-center gap-1">
          <button type="button" onClick={() => setCategory("")} className={chipClass(category === "")}>
            全部类别
          </button>
          {categories.map((cat) => (
            <button
              key={cat}
              type="button"
              onClick={() => setCategory(category === cat ? "" : cat)}
              className={chipClass(category === cat)}
            >
              {cat}
            </button>
          ))}
        </div>
        <div role="group" aria-label="按状态筛选" className="flex flex-wrap items-center gap-1">
          {STATUS_ORDER.map((s) => (
            <button
              key={s}
              type="button"
              onClick={() => setStatus(s)}
              className={chipClass(status === s)}
            >
              {s === "" ? "全部状态" : STATUS_LABEL[s]}
            </button>
          ))}
        </div>
        <span className="text-sm tabular-nums text-fog-600">
          {hasFilter ? `${filtered.length} / ${capabilities.length} 个能力` : `${capabilities.length} 个能力`}
        </span>
      </div>

      {filtered.length === 0 ? (
        <div className="mt-6 rounded-lg border border-dashed border-rule-strong p-10 text-center text-sm text-fog-600">
          无匹配能力
          {hasFilter && (
            <>
              {" —— "}
              <button
                type="button"
                onClick={() => {
                  setQuery("");
                  setCategory("");
                  setStatus("");
                }}
                className="text-brand-700 underline underline-offset-2"
              >
                清除筛选
              </button>
            </>
          )}
        </div>
      ) : (
        <div className="mt-6 grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {filtered.map((cap) => (
            <Link
              key={cap.slug}
              href={`/catalog/${cap.slug}`}
              className="block rounded-xl border border-rule bg-card p-5 transition hover:border-brand-600"
            >
              <div className="flex items-center justify-between">
                <span className="rounded bg-paper px-2 py-0.5 font-mono text-xs text-brand-700">
                  {cap.category}
                </span>
                <span
                  className={`rounded px-2 py-0.5 text-xs ${
                    cap.interaction === "stream"
                      ? "bg-sky-50 text-sky-700"
                      : cap.interaction === "async-job"
                        ? "bg-violet-50 text-violet-700"
                        : "bg-paper text-fog-600"
                  }`}
                  title={`交互模式:${INTERACTION_CN[cap.interaction] ?? cap.interaction}`}
                >
                  {INTERACTION_CN[cap.interaction] ?? cap.interaction}
                </span>
                <span
                  className={`rounded px-2 py-0.5 text-xs ${
                    cap.implementation === "real"
                      ? "bg-emerald-50 text-emerald-700 font-medium"
                      : "bg-amber-50 text-amber-700 border border-amber-200"
                  }`}
                  title={cap.implementation === "real" ? "真实算法内核(可交付)" : "确定性 mock 示例(管道验证用,待真实算法接入)"}
                >
                  {cap.implementation === "real" ? "真实算法" : "mock 示例"}
                </span>
                <span
                  className={`rounded-full px-2.5 py-0.5 text-xs ${
                    STATUS_STYLE[cap.status] ?? STATUS_STYLE.dev
                  }`}
                >
                  {statusLabel(cap.status)}
                </span>
              </div>
              <h2 className="mt-3 font-semibold">{cap.display_name}</h2>
              <p className="mt-1 font-mono text-xs text-fog-400">{cap.slug}</p>
              <p className="mt-2 line-clamp-2 min-h-10 text-sm text-fog-600">
                {cap.description || "稳定 HTTP 接口 · 按量计量"}
              </p>
              <div className="mt-3 flex items-center justify-between text-xs text-fog-400">
                {cap.latest_version && (
                  <span>
                    最新版本 <span className="font-mono text-fog-600">{cap.latest_version}</span>
                  </span>
                )}
                {callsOf(cap) !== undefined && (
                  <span className="tabular-nums">
                    累计调用{" "}
                    <span className="font-medium text-fog-600">
                      {callsOf(cap)!.toLocaleString("zh-CN")}
                    </span>
                  </span>
                )}
              </div>
              {priceOf(cap) && (
                <p className="mt-1.5 text-xs text-brand-700">
                  定价 ¥{priceOf(cap)!.price}/{priceOf(cap)!.dim}
                </p>
              )}
            </Link>
          ))}
        </div>
      )}
    </div>
  );
}
