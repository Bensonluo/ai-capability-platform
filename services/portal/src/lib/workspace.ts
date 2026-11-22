"use client";

/** 租户/工作区选择 store：localStorage 持久化 + 自定义事件广播。
 *  顶栏切换器写入；workbench / usage / playground 页读取并按工作区过滤。 */

import { useSyncExternalStore } from "react";

export interface Selection {
  tenantId: number;
  workspaceId: number;
}

const STORAGE_KEY = "cap.workspace.v1";
const EVENT = "cap:workspace";

// getSnapshot 必须缓存引用：同一 raw 返回同一对象，否则 useSyncExternalStore 死循环
let cachedRaw: string | null = null;
let cached: Selection | null = null;

export function readSelection(): Selection | null {
  const raw = localStorage.getItem(STORAGE_KEY) ?? "";
  if (raw !== cachedRaw) {
    cachedRaw = raw;
    try {
      const parsed = raw ? (JSON.parse(raw) as Partial<Selection>) : null;
      cached =
        parsed && typeof parsed.tenantId === "number" && typeof parsed.workspaceId === "number"
          ? { tenantId: parsed.tenantId, workspaceId: parsed.workspaceId }
          : null;
    } catch {
      // 损坏的 localStorage 条目当作未选择
      cached = null;
    }
  }
  return cached;
}

export function writeSelection(s: Selection): void {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(s));
  window.dispatchEvent(new Event(EVENT));
}

function subscribe(callback: () => void): () => void {
  window.addEventListener(EVENT, callback);
  window.addEventListener("storage", callback);
  return () => {
    window.removeEventListener(EVENT, callback);
    window.removeEventListener("storage", callback);
  };
}

/** 当前选中工作区；SSR / 未选择时为 null（页面自行给 loading/空态）。 */
export function useWorkspaceSelection(): Selection | null {
  return useSyncExternalStore(subscribe, readSelection, () => null);
}
