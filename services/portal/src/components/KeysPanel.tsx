"use client";

/** 密钥管理面板：创建（明文仅展示一次）/ 挂起恢复（L3 自动挂起后的人工恢复入口）/ 轮换 / 吊销。 */

import { useCallback, useEffect, useState } from "react";
import { api, type KeyCreated, type KeyRecord } from "@/lib/api";

const STATUS_STYLE: Record<KeyRecord["status"], string> = {
  active: "text-emerald-700",
  suspended: "text-amber-700",
  revoked: "text-rose-700",
};

function fmtTime(iso: string): string {
  return new Date(iso).toLocaleString("zh-CN", { dateStyle: "short", timeStyle: "short" });
}

/** 明文仅出现一次的展示条（创建/轮换后） */
function PlaintextOnce({ plaintext, onDone }: { plaintext: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="mt-3 rounded-xl border border-amber-200 bg-amber-50 p-4">
      <p className="text-sm font-medium text-amber-700">
        密钥明文仅此一次显示，请立即保存（离开即不可再取）
      </p>
      <div className="mt-2 flex items-center gap-3">
        <code className="flex-1 overflow-x-auto rounded bg-card px-3 py-2 font-mono text-sm text-ink">
          {plaintext}
        </code>
        <button
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(plaintext);
              setCopied(true);
            } catch {
              setCopied(false);
            }
          }}
          className="rounded-md bg-brand-600 px-3 py-1.5 text-sm text-white hover:bg-brand-700"
        >
          {copied ? "已复制" : "复制"}
        </button>
      </div>
      <button onClick={onDone} className="mt-2 text-xs text-fog-600 underline hover:text-ink">
        我已保存
      </button>
    </div>
  );
}

export default function KeysPanel({ workspaceId }: { workspaceId: number }) {
  const [keys, setKeys] = useState<KeyRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [actionError, setActionError] = useState("");
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState("");
  const [secret, setSecret] = useState<KeyCreated | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const data = await api.get<KeyRecord[]>(`/api/v1/keys?workspace_id=${workspaceId}`);
      setKeys(data);
      setError("");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [workspaceId]);

  useEffect(() => {
    reload();
  }, [reload]);

  async function run(label: string, fn: () => Promise<KeyCreated | void>) {
    try {
      const result = await fn();
      if (result && "plaintext" in result) setSecret(result);
      setActionError("");
      await reload();
    } catch (e) {
      setActionError(`${label}失败：${e instanceof Error ? e.message : String(e)}`);
    }
  }

  return (
    <section aria-label="密钥">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">密钥</h2>
        <button
          onClick={() => setCreating(true)}
          className="rounded-md bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700"
        >
          新建密钥
        </button>
      </div>

      {error && <p className="mt-3 text-sm text-rose-700">加载失败：{error}</p>}
      {actionError && <p className="mt-3 text-sm text-rose-700">{actionError}</p>}

      {creating && (
        <div className="mt-3 flex items-end gap-3 rounded-xl border border-rule bg-card p-4">
          <label className="text-sm text-fog-600">
            名称
            <input
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="如 production-key"
              className="mt-1 block w-56 rounded border border-rule-strong bg-card px-2 py-1.5 text-sm text-ink"
            />
          </label>
          <button
            onClick={() => {
              if (!newName.trim()) return;
              run("创建", () =>
                api.post<KeyCreated>("/api/v1/keys", {
                  workspace_id: workspaceId,
                  name: newName.trim(),
                }),
              ).then(() => {
                setCreating(false);
                setNewName("");
              });
            }}
            disabled={!newName.trim()}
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
      )}

      {secret && <PlaintextOnce plaintext={secret.plaintext} onDone={() => setSecret(null)} />}

      <div className="overflow-x-auto mt-4">
        <table className="w-full min-w-[560px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">名称</th>
              <th>前缀</th>
              <th>状态</th>
              <th>创建时间</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {keys.map((k) => (
              <tr key={k.id} className="border-b border-rule">
                <td className="py-2.5">{k.name}</td>
                <td>
                  <code className="rounded bg-card px-1.5 py-0.5 font-mono text-xs text-fog-600">
                    {k.key_prefix}
                  </code>
                </td>
                <td>
                  <span className={`inline-flex items-center gap-1.5 ${STATUS_STYLE[k.status]}`}>
                    <span className="h-1.5 w-1.5 rounded-full bg-current" />
                    {k.status}
                  </span>
                </td>
                <td className="text-fog-600">{fmtTime(k.created_at)}</td>
                <td className="whitespace-nowrap text-right">
                  {k.status === "active" && (
                    <button
                      onClick={() => run("挂起", () => api.patch(`/api/v1/keys/${k.id}`, { status: "suspended" }))}
                      className="rounded border border-rule-strong px-2 py-1 text-xs text-amber-700 hover:bg-brand-50"
                    >
                      挂起
                    </button>
                  )}
                  {k.status === "suspended" && (
                    <button
                      onClick={() => run("恢复", () => api.patch(`/api/v1/keys/${k.id}`, { status: "active" }))}
                      className="rounded border border-rule-strong px-2 py-1 text-xs text-emerald-700 hover:bg-brand-50"
                    >
                      恢复
                    </button>
                  )}
                  {k.status !== "revoked" && (
                    <>
                      <button
                        onClick={() => run("轮换", () => api.post<KeyCreated>(`/api/v1/keys/${k.id}/rotate`, {}))}
                        className="ml-1 rounded border border-rule-strong px-2 py-1 text-xs text-fog-600 hover:bg-brand-50"
                      >
                        轮换
                      </button>
                      <button
                        onClick={() => {
                          if (window.confirm(`吊销 ${k.name}（${k.key_prefix}…）？生效中的调用将立即 401。`))
                            run("吊销", () => api.del(`/api/v1/keys/${k.id}`));
                        }}
                        className="ml-1 rounded border border-rule-strong px-2 py-1 text-xs text-rose-700 hover:bg-brand-50"
                      >
                        吊销
                      </button>
                    </>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!loading && keys.length === 0 && !error && (
        <p className="mt-3 text-sm text-fog-400">该工作区暂无密钥</p>
      )}
      {loading && <p className="mt-3 text-xs text-fog-400">加载中…</p>}
    </section>
  );
}
