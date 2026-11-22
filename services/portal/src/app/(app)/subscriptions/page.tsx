"use client";

/** 订阅与密钥管理（对标 OpenAI Platform 的 project → API keys / limits）。
 *  顶栏工作区切换器选定范围；未选择时本页内联选择。 */

import { useEffect, useState } from "react";
import KeysPanel from "@/components/KeysPanel";
import SubscriptionsPanel from "@/components/SubscriptionsPanel";
import { listTenants, type TenantTree } from "@/lib/api";
import { useWorkspaceSelection, writeSelection } from "@/lib/workspace";

function WorkspacePicker({ tenants }: { tenants: TenantTree[] }) {
  return (
    <div className="rounded-xl border border-rule bg-card p-6">
      <p className="text-sm text-fog-600">先选择一个工作区，管理它的订阅与密钥：</p>
      <select
        defaultValue=""
        onChange={(e) => {
          const [tid, wid] = e.target.value.split(":").map(Number);
          if (Number.isFinite(tid) && Number.isFinite(wid))
            writeSelection({ tenantId: tid, workspaceId: wid });
        }}
        className="mt-3 w-72 rounded border border-rule-strong bg-card px-2 py-1.5 text-sm text-ink"
      >
        <option value="">选择租户 / 工作区…</option>
        {tenants.flatMap((t) =>
          t.workspaces.map((w) => (
            <option key={w.id} value={`${t.id}:${w.id}`}>
              {t.name} / {w.name}
            </option>
          )),
        )}
      </select>
      <p className="mt-2 text-xs text-fog-400">也可用顶栏右侧的切换器，全站共用同一选择</p>
    </div>
  );
}

export default function SubscriptionsPage() {
  const selection = useWorkspaceSelection();
  const [tenants, setTenants] = useState<TenantTree[] | null>(null);

  useEffect(() => {
    listTenants()
      .then(setTenants)
      .catch(() => setTenants([]));
  }, []);

  return (
    <div className="space-y-10">
      <div>
        <h1 className="text-2xl font-semibold">订阅与密钥</h1>
        <p className="mt-1 text-sm text-fog-600">
          订阅即配额（L1 限流 / L2 并发 / L3 日配额 / L4 月预算），变更立即生效于该工作区全部密钥
        </p>
      </div>

      {selection ? (
        <>
          <SubscriptionsPanel workspaceId={selection.workspaceId} />
          <KeysPanel workspaceId={selection.workspaceId} />
        </>
      ) : tenants === null ? (
        <p className="text-sm text-fog-400">加载租户…</p>
      ) : tenants.length === 0 ? (
        <p className="text-sm text-fog-400">暂无租户——先在管理页创建租户与工作区</p>
      ) : (
        <WorkspacePicker tenants={tenants} />
      )}
    </div>
  );
}
