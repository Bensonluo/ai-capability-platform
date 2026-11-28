"use client";

/** 运营视图：实时健康(按能力切面) + L4 租户月预算 + 用量双口径对账。 */

import { useState } from "react";
import BudgetsPanel from "@/components/BudgetsPanel";
import LiveMonitorPanel from "@/components/LiveMonitorPanel";
import JobsPanel from "@/components/JobsPanel";
import LogCheckPanel from "@/components/LogCheckPanel";

export default function OpsPage() {
  const [refreshKey, setRefreshKey] = useState(0);

  return (
    <div>
      <div className="flex items-center gap-4">
        <h1 className="text-2xl font-semibold">运营</h1>
        <button
          onClick={() => setRefreshKey((k) => k + 1)}
          className="rounded-md border border-rule-strong px-3 py-1 text-sm text-fog-600 transition hover:bg-brand-50"
        >
          刷新
        </button>
      </div>
      <p className="mt-1 text-sm text-fog-600">
        L4 租户月预算（日 rollup 聚合口径，UTC 月；超限不自动降档，由运营决策）
      </p>

      {/* 实时健康(§15-② 门户原生监控):控制面 24h 聚合 + Prometheus 实时,双源独立降级 */}
      <div className="mt-8">
        <h2 className="text-lg font-semibold">实时健康（按能力切面）</h2>
        <p className="mt-1 text-sm text-fog-600">
          24h 调用量 / 成功率 / 延迟 / 异步排队 / 算力池健康 + 网关 5m QPS 与错误率 ——
          SRE 深潜用 Grafana(vanilla),产品看板在此
        </p>
        <div className="mt-4">
          <LiveMonitorPanel refreshKey={refreshKey} />
        </div>
      </div>

      <div className="mt-10">
        <BudgetsPanel refreshKey={refreshKey} />
      </div>
      <div className="mt-10">
        <JobsPanel />
      </div>

      <div className="mt-10">
        <LogCheckPanel refreshKey={refreshKey} />
      </div>
    </div>
  );
}
