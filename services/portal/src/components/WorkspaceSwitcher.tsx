"use client";

/** 顶栏租户/工作区切换器 —— 多租户门户的全局上下文。
 *  选择持久化在 localStorage，各页面经 useWorkspaceSelection() 订阅。 */

import { useEffect, useState } from "react";
import { listTenants, type TenantTree } from "@/lib/api";
import { readSelection, useWorkspaceSelection, writeSelection } from "@/lib/workspace";

export default function WorkspaceSwitcher() {
  const [tenants, setTenants] = useState<TenantTree[] | null>(null);
  const [error, setError] = useState("");
  const selected = useWorkspaceSelection();

  useEffect(() => {
    let alive = true;
    listTenants()
      .then((tree) => alive && setTenants(tree))
      .catch((e) => alive && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      alive = false;
    };
  }, []);

  // 数据到达后校正默认选择：无效/缺失 → 第一个可用工作区
  useEffect(() => {
    if (!tenants?.length) return;
    const cur = readSelection();
    const stillValid =
      cur !== null &&
      tenants.some(
        (t) => t.id === cur.tenantId && t.workspaces.some((w) => w.id === cur.workspaceId),
      );
    if (stillValid) return;
    for (const t of tenants) {
      const w = t.workspaces[0];
      if (w) {
        writeSelection({ tenantId: t.id, workspaceId: w.id });
        return;
      }
    }
  }, [tenants]);

  if (error) {
    return <span className="text-xs text-rose-700">租户加载失败</span>;
  }
  if (!tenants) {
    // 骨架占位：读作“正在加载”而不是“卡住了”
    return <span aria-label="工作区加载中" className="block h-[26px] w-36 animate-pulse rounded bg-rule" />;
  }
  if (tenants.every((t) => t.workspaces.length === 0)) {
    return <span className="text-xs text-fog-400">尚无工作区（请先在管理页创建）</span>;
  }

  return (
    <label className="flex shrink-0 items-center gap-2 text-sm text-fog-600">
      <span className="hidden sm:inline">工作区</span>
      <select
        aria-label="切换租户与工作区"
        value={selected ? String(selected.workspaceId) : ""}
        onChange={(e) => {
          const wsId = Number(e.target.value);
          const tenant = tenants.find((t) => t.workspaces.some((w) => w.id === wsId));
          if (tenant) writeSelection({ tenantId: tenant.id, workspaceId: wsId });
        }}
        className="max-w-52 rounded border border-rule-strong bg-card px-2 py-1 text-xs text-ink"
      >
        {!selected && (
          <option value="" disabled>
            选择工作区…
          </option>
        )}
        {tenants.map((t) => (
          <optgroup key={t.id} label={t.name}>
            {t.workspaces.map((w) => (
              <option key={w.id} value={w.id}>
                {w.name}
              </option>
            ))}
          </optgroup>
        ))}
      </select>
    </label>
  );
}
