"use client";

import { useCallback, useEffect, useState } from "react";
import { api, type KeyCreated, type KeyRecord } from "@/lib/api";
import { useWorkspaceSelection } from "@/lib/workspace";

export default function WorkbenchPage() {
  const [keys, setKeys] = useState<KeyRecord[]>([]);
  const [keyName, setKeyName] = useState("");
  const [created, setCreated] = useState<KeyCreated | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const selection = useWorkspaceSelection();
  const workspaceId = selection?.workspaceId ?? null;

  const reload = useCallback(async () => {
    if (workspaceId === null) return;
    try {
      setKeys(await api.get<KeyRecord[]>(`/api/v1/keys?workspace_id=${workspaceId}`));
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [workspaceId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  async function createKey() {
    if (!keyName.trim() || workspaceId === null) return;
    setBusy(true);
    setError("");
    try {
      const result = await api.post<KeyCreated>("/api/v1/keys", {
        workspace_id: workspaceId,
        name: keyName.trim(),
      });
      setCreated(result);
      // 与 Playground 共用同一个 sessionStorage key —— 创建后去试用免粘贴
      try {
        sessionStorage.setItem("cap.playgroundKey", result.plaintext);
      } catch {
        /* 隐私模式下 sessionStorage 不可用，忽略 */
      }
      setKeyName("");
      await reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: number) {
    setBusy(true);
    try {
      await api.del(`/api/v1/keys/${id}`);
      await reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <h1 className="text-2xl font-semibold">工作台 · API 密钥</h1>
      <p className="mt-1 text-sm text-fog-600">
        密钥归属当前工作区（右上角切换）；明文只在创建时显示一次，网关侧（APISIX key-auth）即时生效
      </p>
      {workspaceId === null && (
        <p className="mt-3 text-sm text-amber-700">正在等待工作区选择（右上角）…</p>
      )}

      {created && (
        <div className="mt-4 rounded-lg border border-emerald-200 bg-emerald-50 p-4">
          <p className="text-sm text-emerald-700">
            「{created.name}」已创建 —— 请立即复制，之后无法再次查看：
          </p>
          <p className="mt-1 text-xs text-emerald-700">
            已自动填入本标签页的 Playground（关闭标签页即清除）
          </p>
          <div className="mt-2 flex items-center gap-3">
            <code className="flex-1 overflow-x-auto rounded bg-card px-3 py-2 font-mono text-xs text-emerald-700">
              {created.plaintext}
            </code>
            <button
              onClick={() => navigator.clipboard.writeText(created.plaintext)}
              className="shrink-0 rounded border border-emerald-200 px-3 py-1.5 text-xs text-emerald-700 hover:bg-emerald-50"
            >
              复制
            </button>
          </div>
        </div>
      )}

      <div className="mt-6 flex flex-wrap items-end gap-3 rounded-xl border border-rule bg-card p-4">
        <label className="flex-1 text-sm">
          <span className="block text-fog-600">密钥名称</span>
          <input
            value={keyName}
            onChange={(e) => setKeyName(e.target.value)}
            placeholder="如：订单系统-生产"
            className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
          />
        </label>
        <button
          onClick={createKey}
          disabled={busy || !keyName.trim() || workspaceId === null}
          className="rounded bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
        >
          创建密钥
        </button>
      </div>

      {error && <p className="mt-4 text-sm text-rose-700">操作失败：{error}</p>}

      <div className="overflow-x-auto mt-6">
        <table className="w-full min-w-[560px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">前缀</th>
              <th>名称</th>
              <th>状态</th>
              <th>创建时间</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.id} className="border-b border-rule">
                <td className="py-2.5 font-mono text-xs text-fog-600">{k.key_prefix}…</td>
                <td>{k.name}</td>
                <td>
                  <span
                    className={
                      k.status === "active"
                        ? "rounded-full bg-emerald-100 px-2 py-0.5 text-xs text-emerald-700"
                        : "rounded-full bg-slate-500/15 px-2 py-0.5 text-xs text-fog-600"
                    }
                  >
                    {k.status === "active" ? "活跃" : k.status}
                  </span>
                </td>
                <td className="text-fog-600">{new Date(k.created_at).toLocaleString("zh-CN")}</td>
                <td className="text-right">
                  {k.status === "active" && (
                    <button
                      onClick={() => revoke(k.id)}
                      disabled={busy}
                      className="text-xs text-rose-700 hover:text-rose-700 disabled:opacity-50"
                    >
                      吊销
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {keys.length === 0 && !error && (
        <p className="mt-4 text-sm text-fog-400">暂无密钥</p>
      )}
    </div>
  );
}
